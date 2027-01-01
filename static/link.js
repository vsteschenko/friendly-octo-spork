"use strict";
// The secret code of an emailed link comes after "#", a part of the address that browsers never send to a server.
(() => {
  const field = document.querySelector('[name="token"]');
  if (!field) return;
  if (location.hash.length > 1) field.value = location.hash.slice(1);
  if (!field.value) return; // the page already says what is missing
  document.getElementById("no-code").hidden = true;
  field.form.hidden = false;
})();
