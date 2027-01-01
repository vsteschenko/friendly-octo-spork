# Ledger Documentation

**Ledger** is a personal finance tracking web application. It helps me track income and expenses, and analyze my spending.

---

## Features

- Add, edit, and delete income and expense records
- Categorize transactions, shown as colored cards
- Daily, monthly and yearly views

---

## Tech Stack

- **Backend:** Flask
- **Database:** SQLite
- **Frontend:** Jinja templates, one CSS file and one JavaScript file, no third-party libraries or CDNs
- **Authentication:** Flask + bcrypt
- **Email:** Brevo transactional API

---

## Running locally

1. **Clone the repo:**
   ```
   git clone https://github.com/vsteschenko/friendly-octo-spork.git
   cd friendly-octo-spork
   ```

2. **Create a venv and install dependencies:**
   ```
   python -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt -r requirements-dev.txt
   ```

3. **Create `.env`** in the project folder (it is git-ignored, never commit it):
   ```
   FLASK_ENV=development
   DATABASE=ledger.db
   SECRET_KEY=<output of: python -c "import secrets; print(secrets.token_hex(32))">
   BCRYPT_ROUNDS=12
   BREVO_API_KEY=<optional locally; without it emails fail and are logged>
   # LOG_FILE=app.log   (optional: also write logs to a file)
   ```
   The database tables are created automatically on first start (see `schema.sql`).

4. **Run:** `flask run`

5. **Tests:** `pytest -q`

`tests/look/` holds every page as it looks with made-up data, and the tests fail if one changes.
After a change you wanted, run `UPDATE_LOOK=1 pytest tests/test_look.py` and read the diff before committing.

---

## Deploying

Pushing to `main` runs the tests and, if they pass, deploys over SSH
(`.github/workflows/deploy.yml`). Pull requests only run the tests.

**GitHub secrets** (Settings → Secrets and variables → Actions):

| Secret | Value |
|---|---|
| `VPS_HOST` | server IP or hostname |
| `DEPLOY_SSH_KEY` | private key that can only start the deploy script |
| `VPS_KNOWN_HOSTS` | output of `ssh-keyscan -H <server>` (check the fingerprint matches the server) |

**On the server**, the deploy script and the production compose file are kept outside this
repository, so a change here can't widen what the container may do. GitHub builds the image
and publishes it as `ghcr.io/vsteschenko/friendly-octo-spork:<commit>`; the script downloads the one for `main`,
backs up the database, tries any database upgrade on a copy, starts the new version and goes
back to the previous one if it doesn't answer.

The env file holds `DATABASE=/data/<name>.db`, `SECRET_KEY`, `BCRYPT_ROUNDS` and
`BREVO_API_KEY`. The container has a read-only file system: it can write only to `/data`
and `/tmp`, and its user (build argument `APP_UID`) must own the data folder.

Rate limits use the client IP from nginx. The nginx `location` that proxies to the app
must contain `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`, and nothing
else (e.g. Cloudflare) may sit in front of nginx, otherwise `ProxyFix` in `app.py` needs
adjusting.

**Amounts are stored as whole euro cents** (`transactions.amount_cents`). A database from before
this change is upgraded on the first request. The original is first copied next to it as
`<name>.before-cents-<time>.db`; if anything doesn't add up, nothing is changed. To try it
without changing anything: `python create_db.py --check`. To go back to an older version of
the app, stop it and put that copy back in place of the database (entries added since then
are lost). The copy holds personal data, including accounts deleted later, so remove it once
you have checked that everything is fine.

**Brevo API keys expire after 90 days without use.** If the app sends no emails for a
long time, send yourself a password reset now and then, or the key has to be rotated.

---

Pull requests are welcome! Feel free to open issues or suggest features.
