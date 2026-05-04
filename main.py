"""ASGI entry point.

Run with:
    uvicorn main:app --host 0.0.0.0 --port 8000
or via:
    make run
"""

from app.main import app  # noqa: F401  (re-exported for uvicorn)
