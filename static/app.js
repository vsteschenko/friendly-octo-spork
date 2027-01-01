"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const two = (n) => String(n).padStart(2, "0");
  const isoDate = (d) => `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
  const money = (n) => Math.abs(n).toFixed(2).replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0") + "\u00a0€";
  const wide = matchMedia("(min-width: 760px)");

  // Account menu: close on outside click or Escape
  const menu = document.querySelector(".menu");
  document.addEventListener("click", (e) => { if (!menu.contains(e.target)) menu.open = false; });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") menu.open = false; });

  $("go")?.addEventListener("change", (e) => {
    const [year, month, day] = e.target.value.split("-").map(Number);
    if (year >= 1900 && year <= 2200) location.href = `/?year=${year}&month=${month}&day=${day}`;
  });

  // The Day tab opens today by the phone's own clock, even if the page was left open overnight
  $("today").addEventListener("click", (e) => {
    const now = new Date();
    e.currentTarget.href = `/?year=${now.getFullYear()}&month=${now.getMonth() + 1}&day=${now.getDate()}`;
  });

  // Sorting: by date is the order the server sends, by amount is largest first
  const sort = $("sort"), byDate = new WeakMap();
  const sortList = (list) => {
    if (!byDate.has(list)) byDate.set(list, [...list.children]);
    const rows = [...byDate.get(list)], amount = (li) => Number(li.firstElementChild.dataset.amount);
    if (sort?.querySelector(":checked").value === "amount") rows.sort((a, b) => amount(b) - amount(a));
    list.append(...rows);
  };
  if (sort) {
    const sortAll = () => document.querySelectorAll("[data-sort]").forEach((list) => { if (list.children.length) sortList(list); });
    // Remembered until the tab is closed
    if (sessionStorage.getItem("sort") === "amount") { sort.querySelector("[value=amount]").checked = true; sortAll(); }
    sort.addEventListener("change", (e) => { sessionStorage.setItem("sort", e.target.value); sortAll(); });
  }

  // The search text stays out of the address the server sees, and after "#" it survives Back and Reload
  let searches = 0;
  const search = async () => {
    const number = ++searches, form = document.querySelector(".find");
    try {
      form.q.value = decodeURIComponent(location.hash.slice(1));
      const response = await fetch(form.action, { method: "POST", body: new FormData(form) });
      if (response.redirected) { location.href = response.url; return; }
      if (!response.ok) throw new Error(response.status);
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (number === searches) document.querySelector("main").replaceWith(page.querySelector("main"));
    } catch {
      if (number === searches) location.replace(location.pathname); // an empty form that works
    }
  };
  if (document.querySelector(".find")) {
    document.addEventListener("submit", (e) => {
      if (!e.target.matches(".find")) return;
      e.preventDefault();
      const hash = `#${encodeURIComponent(e.target.q.value.trim())}`;
      if (hash === location.hash) search(); else location.hash = hash;
    });
    addEventListener("hashchange", search);
    if (location.hash) search();
  }

  // Category cards
  const loadYearEntries = async (button) => {
    const list = button.closest(".card").querySelector("ul");
    const note = (text) => { const li = document.createElement("li"); li.textContent = text; list.replaceChildren(li); };
    note("Loading…");
    try {
      const response = await fetch(button.dataset.load);
      if (!response.ok || response.redirected) throw new Error(response.status);
      const items = await response.json();
      list.replaceChildren(...items.reverse().map((tx) => {
        const [year, month, day] = tx.timestamp.slice(0, 10).split("-").map(Number);
        const li = document.createElement("li"), a = document.createElement("a");
        const what = document.createElement("span"), when = document.createElement("small"), sum = document.createElement("b");
        a.className = "entry"; what.className = "what"; sum.className = "sum";
        a.href = `/?year=${year}&month=${month}&day=${day}`;
        a.dataset.amount = Math.abs(tx.amount);
        what.textContent = tx.place || "No place";
        when.textContent = `${day} ${new Date(year, month - 1, day).toLocaleString("en", { month: "short" })}`;
        sum.textContent = money(tx.amount);
        a.append(what, when, sum); li.append(a);
        return li;
      }));
      sortList(list);
      button.dataset.loaded = "1";
    } catch {
      note("Could not load. Close the card and open it again.");
    }
  };

  document.querySelectorAll("[data-more]").forEach((button) => {
    const inside = button.parentElement;
    inside.classList.add("short");
    button.addEventListener("click", () => { inside.classList.remove("short"); button.remove(); });
  });

  document.querySelectorAll("[data-open]").forEach((button) => button.addEventListener("click", () => {
    const loads = "load" in button.dataset;
    if (wide.matches && !loads) return; // every card is already open
    const card = button.closest(".card"), opening = !card.classList.contains("open");
    document.querySelectorAll("#cards .card.open").forEach((other) => {
      other.classList.remove("open");
      other.querySelector("[data-open]").setAttribute("aria-expanded", "false");
    });
    card.classList.toggle("open", opening);
    button.setAttribute("aria-expanded", String(opening));
    if (opening && loads && !button.dataset.loaded) loadYearEntries(button);
  }));

  // Add / edit dialog
  const dialog = $("dialog");
  if (!dialog) return;
  const form = $("entry-form"), fields = form.elements, paper = $("paper");
  const save = $("save"), remove = $("delete"), error = $("form-error");
  const touch = matchMedia("(pointer: coarse)");

  const showError = (text) => { error.textContent = text; error.hidden = !text; if (text) error.scrollIntoView({ block: "nearest" }); };

  const refresh = () => {
    const kind = fields.type.value;
    form.querySelectorAll(".chips").forEach((set) => { set.hidden = set.dataset.kind !== kind; });
    const chosen = form.querySelector(`[name="${kind}-category"]:checked`);
    paper.className = "card paper " + (chosen ? chosen.parentElement.className : "");
    $("paper-title").textContent = chosen ? chosen.nextElementSibling.textContent : "Choose a category";
  };

  const open = (entry) => {
    form.reset();
    showError("");
    const now = new Date(), kind = entry?.type || "expense", add = $("add");
    form.action = entry ? form.dataset.edit : form.dataset.add;
    fields.tx_id.value = entry?.id || "";
    fields.type.value = kind;
    if (entry) {
      fields.amount.value = entry.amount;
      fields.place.value = entry.place;
      fields.comment.value = entry.comment;
      const chip = form.querySelector(`[name="${kind}-category"][value="${CSS.escape(entry.category)}"]`);
      if (chip) chip.checked = true;
    }
    const today = isoDate(now), shown = add.dataset.date;
    const useToday = "month" in add.dataset && shown.slice(0, 7) === today.slice(0, 7);
    fields.date.value = entry ? entry.date : useToday ? today : shown;
    fields.tx_time.value = entry ? entry.time : `${two(now.getHours())}:${two(now.getMinutes())}`;
    $("dialog-title").textContent = entry ? "Edit entry" : "New entry";
    remove.hidden = !entry;
    remove.textContent = "Delete";
    save.disabled = remove.disabled = false;
    // The on-screen pad replaces the phone keyboard for the amount.
    fields.amount.inputMode = touch.matches && !wide.matches ? "none" : "decimal";
    refresh();
    dialog.showModal();
    fields.amount.focus();
    form.querySelector(`[name="${kind}-category"]:checked`)?.parentElement.scrollIntoView({ inline: "center", block: "nearest" });
  };

  $("add").addEventListener("click", () => open());
  document.querySelectorAll("[data-entry]").forEach((row) => row.addEventListener("click", () => open(row.dataset)));
  $("close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
  form.addEventListener("change", () => { refresh(); showError(""); });

  const tidyAmount = (text) => {
    const [whole, ...rest] = text.replace(/,/g, ".").replace(/[^\d.]/g, "").split(".");
    return whole.slice(0, 10) + (rest.length ? "." + rest.join("").slice(0, 2) : "");
  };
  fields.amount.addEventListener("input", () => {
    const clean = tidyAmount(fields.amount.value);
    if (clean !== fields.amount.value) fields.amount.value = clean;
  });
  form.querySelector(".pad").addEventListener("click", (e) => {
    const key = e.target.dataset.key;
    if (!key) return;
    const value = fields.amount.value;
    fields.amount.value = key === "back" ? value.slice(0, -1)
      : tidyAmount(value === "0" && key !== "." ? key : (value === "" && key === "." ? "0" : value) + key);
  });

  // The server takes the day as separate year, month and day values.
  const send = async (url) => {
    const [year, month, day] = fields.date.value.split("-").map(Number);
    const body = new FormData(form);
    body.delete("date");
    for (const [name, value] of Object.entries({ year, month, day })) body.set(name, value);
    if (url === form.dataset.add) url += `?${new URLSearchParams({ year, month, day })}`;
    save.disabled = remove.disabled = true;
    try {
      // Success is always a redirect; then reload to show the new numbers.
      const response = await fetch(url, { method: "POST", body, headers: { Accept: "application/json" }, redirect: "manual" });
      if (response.type === "opaqueredirect") { location.reload(); return; }
      const data = await response.json().catch(() => null);
      showError(data?.error || "Could not save. Reload the page and try again.");
    } catch {
      showError("No connection. Your entry is not saved yet.");
    }
    save.disabled = remove.disabled = false;
  };

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (!(parseFloat(fields.amount.value) > 0)) { showError("Enter an amount"); fields.amount.focus(); return; }
    if (!form.querySelector(`[name="${fields.type.value}-category"]:checked`)) { showError("Choose a category"); return; }
    showError("");
    send(fields.tx_id.value ? form.dataset.edit : form.dataset.add);
  });
  remove.addEventListener("click", () => {
    if (remove.textContent === "Delete") { remove.textContent = "Sure?"; return; }
    send(form.dataset.delete);
  });
})();
