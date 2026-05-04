"""Shared rate-limiter instance.

We expose a single ``Limiter`` so all routers share state, and attach
it to ``app.state.limiter`` in ``app.main`` (the default slowapi
exception handler reads from there to add ``Retry-After`` headers).

NOTE: storage is in-memory per worker process. With multiple uvicorn
workers each worker tracks its own counters, so the effective limit
is ``rate * num_workers``. That's still good enough as a brute-force
speed bump. Switch to a Redis storage backend if you want strict
shared limits across workers.
"""

from __future__ import annotations

from slowapi import Limiter
from slowapi.util import get_remote_address

limiter = Limiter(key_func=get_remote_address)
