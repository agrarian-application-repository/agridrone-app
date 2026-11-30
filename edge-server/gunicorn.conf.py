"""gunicorn settings from .env. One worker on purpose: the DroneKit links and mission threads live in it."""
from app.settings import Settings

settings = Settings()
bind = '0.0.0.0:%d' % settings.web_port
workers = 1
threads = settings.gunicorn_threads
timeout = settings.gunicorn_timeout_s
keepalive = settings.gunicorn_keepalive_s
accesslog = '-'


def post_worker_init(worker):
    if settings.fleet_autoconnect:
        from app.fleet import fleet
        from run import app
        fleet.start(app)
