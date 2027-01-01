FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip && pip install --no-cache-dir -r requirements.txt

# Code is owned by root and read-only for the app user.
COPY . .

# Run as an unprivileged user. PostgreSQL recognises the app by APP_UID, see README "Deploying".
ARG APP_UID=1000
RUN useradd --uid ${APP_UID} --no-create-home --shell /usr/sbin/nologin ledger
USER ledger

EXPOSE 5000

# The deploy script only starts images made for the database it runs.
LABEL me.ledger.database=postgres

# One process keeps memory low; threads let others work while someone waits.
CMD ["gunicorn", "-w", "1", "--threads", "8", "-b", "0.0.0.0:5000", "app:app"]
