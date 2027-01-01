from dotenv import load_dotenv
# Load .env before importing config, which reads environment variables.
load_dotenv()

from flask import Flask
from flask.logging import default_handler
import os
import re
from datetime import date
import logging
from logging.handlers import RotatingFileHandler
from werkzeug.middleware.proxy_fix import ProxyFix
from config import DevelopmentConfig, ProductionConfig
from utils.categories import category_name, income_category_name
from utils.money import format_cents
from utils import two_factor

app = Flask(__name__)
# Trust exactly one proxy (nginx) for the client IP, scheme and host.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

env = os.getenv("FLASK_ENV", "production").lower()

if env == "development":
    app.config.from_object(DevelopmentConfig)
else:
    app.config.from_object(ProductionConfig)

if not app.config.get("SECRET_KEY"):
    raise RuntimeError("SECRET_KEY is not set. Add it to your .env / env file.")
two_factor.check_key()
if not os.getenv("DATABASE_URL"):
    raise RuntimeError("DATABASE_URL is not set. See README, \"Running locally\".")

EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]{1,2})[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")

class MaskingFormatter(logging.Formatter):
    """Logs keep only the first 2 letters of an email: alice@x.com -> al***@x.com.
    Applied to the whole formatted line, so tracebacks are masked too."""
    def format(self, record):
        return EMAIL_RE.sub(r"\1***@\2", super().format(record))

formatter = MaskingFormatter('%(asctime)s - %(levelname)s - %(message)s')
handlers = [logging.StreamHandler()]  # visible with `docker compose logs`
# Optional file log. In Docker, point it at the data volume (e.g. LOG_FILE=/data/app.log)
# so it survives container rebuilds. If it can't be opened, keep running without it.
if os.getenv("LOG_FILE"):
    try:
        handlers.append(RotatingFileHandler(os.getenv("LOG_FILE"), maxBytes=10_000_000, backupCount=3))
    except OSError as e:
        print(f"WARNING: cannot write LOG_FILE ({e}); logging to stdout only", flush=True)
app.logger.removeHandler(default_handler)  # Flask's own handler would log unmasked duplicates
for handler in handlers:
    handler.setFormatter(formatter)
    app.logger.addHandler(handler)
app.logger.setLevel(logging.INFO)

@app.template_filter('money')
def money(cents):
    """123450 -> 1 234.50 € (with non-breaking spaces, without the sign)"""
    euros, rest = format_cents(abs(cents)).split('.')
    return f"{int(euros):,}.{rest} €".replace(',', ' ').replace(' ', '\u00a0')

app.add_template_filter(format_cents, 'euros')

@app.template_filter('category_label')
def category_label(category, tx_type='expense'):
    names = income_category_name if tx_type == 'income' else category_name
    # older rows may hold unknown categories
    return names.get(category) or (category or 'other').replace('_', ' ').capitalize()

@app.template_filter('category_class')
def category_class(category, tx_type='expense'):
    if tx_type == 'income':
        return 'c-income'
    return f"c-{category}" if category in category_name else 'c-other'

@app.context_processor
def template_globals():
    return {'now': date.today, 'expense_categories': category_name, 'income_categories': income_category_name}

# health.py first: its checks run before anything reads the request
import health
from CRUD import user, two_factor as second_step, transactions
import security
