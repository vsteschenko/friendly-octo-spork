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
- **Database:** PostgreSQL 14
- **Frontend:** Jinja templates, one CSS file and one JavaScript file, no third-party libraries or CDNs
- **Authentication:** Flask, passwords stored with Argon2id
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
   DATABASE_URL=dbname=ledger user=ledger_app
   SECRET_KEY=<output of: python -c "import secrets; print(secrets.token_hex(32))">
   TWO_FACTOR_KEY=<run the same command again>
   BREVO_API_KEY=<optional locally; without it emails fail and are logged>
   # LOG_FILE=app.log   (optional: also write logs to a file)
   ```

4. **Create the database** (PostgreSQL 14 must be installed and running):
   ```
   createdb -T template0 -E UTF8 --lc-collate=C --lc-ctype=en_US.UTF-8 ledger
   psql -d ledger -f migrations/roles.sql
   DATABASE_URL="dbname=ledger user=ledger_owner" python migrate.py
   ```
   Run the last line again after pulling new files in `migrations/`.

5. **Run:** `flask run`

6. **Tests:** `pytest -q`. They start their own temporary PostgreSQL, or use the one in `TEST_DATABASE_URL`.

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
backs up the database, tries new migrations and undoes them, runs them, starts the new version and goes
back to the previous one if it doesn't answer.

The container gets `DATABASE_URL`, `SECRET_KEY`, `TWO_FACTOR_KEY` and `BREVO_API_KEY`. `TWO_FACTOR_KEY` encrypts
the secrets of the authenticator apps. Keep a copy outside the server. With another key `/healthz` fails and
codes from the apps are not accepted. People still get in with a recovery code and connect their app again, or with `reset_2fa.py`.
Someone who lost both the phone and the recovery codes: make sure who is asking, then run `python reset_2fa.py` in the
container. It keeps the entries and the password, and the person gets an email.
The container's file system is read-only except `/tmp`, and PostgreSQL recognises it by its user (build argument `APP_UID`).

`utils/known_passwords.txt` holds leaked passwords that new accounts can't use: the lines with 10 or more
characters of `Pwdb_top-1000000.txt` from [SecLists](https://github.com/danielmiessler/SecLists) (MIT licence,
Copyright (c) 2018 Daniel Miessler).

Rate limits use the client IP from nginx. The nginx `location` that proxies to the app
must contain `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`, and nothing
else (e.g. Cloudflare) may sit in front of nginx, otherwise `ProxyFix` in `app.py` needs
adjusting.

**The database** is PostgreSQL 14 on the same server, reachable only through its socket and
without passwords: it lets each system user in as one role (`migrations/roles.sql`).
`ledger_app` runs the app and sees one person's entries at a time, `ledger_owner` changes the
tables while deploying, `ledger_backup` only reads. To change the tables, add the next numbered
file to `migrations/`; never edit one that already ran. `python migrate.py --check` tries the
new files and undoes them. The previous version of the app must still work on the changed tables,
because a failed deploy goes back to it. Amounts are whole euro cents.

`GET /healthz` answers `ok` while the app can reach its database.

**Brevo API keys expire after 90 days without use.** If the app sends no emails for a
long time, send yourself a password reset now and then, or the key has to be rotated.

---

Pull requests are welcome! Feel free to open issues or suggest features.
