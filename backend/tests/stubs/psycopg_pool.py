"""Test-only minimal psycopg_pool stub.

The real dependency ``psycopg[pool]`` is declared in requirements.txt and
installed in the container image. Local environments without network access
use this stub so the FastAPI application can be imported and its routing,
schemas and error mapping exercised without a running PostgreSQL server.
"""

from contextlib import contextmanager


class PoolTimeout(Exception):
    pass


class ConnectionPool:
    def __init__(self, *args, **kwargs):
        self._open = False
        self.min_size = kwargs.get("min_size", 1)
        self.max_size = kwargs.get("max_size", 6)
        self.timeout = kwargs.get("timeout", 8)
        self.kwargs = kwargs

    def open(self, wait=False):
        self._open = True

    def close(self):
        self._open = False

    @contextmanager
    def connection(self):
        if not self._open:
            raise RuntimeError("stub pool is not open")
        raise RuntimeError(
            "The psycopg_pool stub cannot execute SQL; run integration tests "
            "against PostgreSQL via docker compose."
        )
