"""ASGI entrypoint: ``uvicorn --factory sixsentences_server.api.asgi:create``.

``SIX_SERVICE`` selects the deployable this process serves (see ``api/gateway.py``)
and defaults to ``all``, the single-process topology.
"""

import os

from fastapi import FastAPI

from sixsentences_server.api.services import create_deployable_app
from sixsentences_server.api.startup import warn_about_configuration
from sixsentences_server.config import get_settings


def create() -> FastAPI:
    """Create the application for the deployable named by ``SIX_SERVICE``, then log
    the startup warnings of ``api/startup.py`` once for this process."""
    app = create_deployable_app(os.environ.get("SIX_SERVICE", "all").strip().lower() or "all")
    warn_about_configuration(get_settings())
    return app
