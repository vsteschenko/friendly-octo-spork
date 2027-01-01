import os

class BaseConfig:
    SECRET_KEY = os.getenv("SECRET_KEY")
    # A form works as long as the session it belongs to. Sessions have their own limits (store/sessions.py).
    WTF_CSRF_TIME_LIMIT = None
    SESSION_COOKIE_NAME = "ledger"
    DEVICE_COOKIE_NAME = "device"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 8
    TEMPLATES_AUTO_RELOAD = False
    DEBUG = False

class DevelopmentConfig(BaseConfig):
    DEBUG = True
    TEMPLATES_AUTO_RELOAD = True
    SESSION_COOKIE_SECURE = False
    PREFERRED_URL_SCHEME = "http"
    BASE_URL = "http://127.0.0.1:5001"

class ProductionConfig(BaseConfig):
    # Browsers accept this name only over HTTPS and only from this exact site
    SESSION_COOKIE_NAME = "__Host-ledger"
    DEVICE_COOKIE_NAME = "__Host-device"
    SESSION_COOKIE_SECURE = True
    PREFERRED_URL_SCHEME = "https"
    BASE_URL = "https://ledger.vsteschenko.me"