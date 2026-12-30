from flask import render_template, request
from flask_wtf.csrf import CSRFError, CSRFProtect
from app import app

csrf = CSRFProtect(app)

@app.errorhandler(CSRFError)
def csrf_failed(error):
    """Usually a page the browser restored after its session cookie was gone. The request is still refused."""
    app.logger.warning(f"CSRF check failed on {request.path}: {error.description}")
    if request.accept_mimetypes.best == 'application/json':
        return {'error': 'This page is out of date. Reload the page and try again.'}, 400
    if request.endpoint == 'login':
        # The form is rendered with a new token, so the next try works.
        return render_template('login.html', error='This page was out of date. Log in once more.'), 400
    return 'This page is out of date. Go back, reload it and try again.', 400

@app.after_request
def add_security_headers(response):
    response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains; preload'
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = ("geolocation=(), microphone=(), camera=(), payment=(), usb=(), fullscreen=(self)")
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    # Everything is served from this site: no CDNs, no inline scripts or styles.
    csp = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data:; "
        "font-src 'self' data:; "
        "object-src 'none'; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    response.headers["Content-Security-Policy"] = csp
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
    return response
