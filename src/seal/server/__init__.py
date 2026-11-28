"""Optional receiving and analysis service; import does not start a server."""

from .app import create_app

__all__ = ["create_app"]
