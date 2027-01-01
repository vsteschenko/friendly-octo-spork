"""What happens when the database can't be reached, and how others find out."""
import psycopg
from flask import request
from app import app
from store.db import transaction


@app.route('/healthz')
def healthz():
    """For the deploy script and the alerts. An unreachable database ends up in the handler below."""
    with transaction() as con:
        con.execute("SELECT 1 FROM users LIMIT 1")
    return 'ok'


@app.errorhandler(psycopg.OperationalError)  # includes waiting too long for a connection or an answer
def database_unavailable(error):
    app.logger.error(f"Database unavailable on {request.path}: {type(error).__name__}")
    message = 'Ledger is not available right now. Try again in a minute.'
    if request.accept_mimetypes.best == 'application/json':
        return {'error': message}, 503
    return message, 503, {'Retry-After': '60'}


@app.before_request
def refuse_zero_characters():
    """No keyboard can type them, and PostgreSQL can't store them."""
    if any('\0' in value for values in (request.args, request.form) for _, value in values.items(multi=True)):
        return {'error': 'Invalid request'}, 400
