"""Unified ASGI entrypoint serving Django (including AG-UI 1.0 SSE streaming) via Uvicorn."""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_asgi_application()
