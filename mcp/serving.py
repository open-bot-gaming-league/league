"""How this image's web servers (server.py, session_worker.py) keep idle
connections.

Their callers reach them through Google's front end. Idle connections
are kept longer than the load balancer's documented 600 s backend
keep-alive, so that a backend doesn't close a connection the load
balancer may still reuse; Cloud Run's own front-end figure isn't
documented. uvicorn's default is 5 s.
(https://cloud.google.com/load-balancing/docs/https/request-distribution,
"Backend HTTP keepalive timeout")
"""

import uvicorn

KEEP_ALIVE_S = 620  # seconds an idle connection is kept: past the load balancer's documented 600


def config(app, **kw) -> uvicorn.Config:
    """uvicorn's config for `app`, with idle connections kept KEEP_ALIVE_S."""
    return uvicorn.Config(app, timeout_keep_alive=KEEP_ALIVE_S, **kw)
