"""Production WSGI entrypoint (Gunicorn)."""

from app import create_app

app = create_app()
