"""Test bootstrap: expose the local psycopg_pool stub when the wheel is absent.

The container image installs the real ``psycopg[pool]``. On network-restricted
development machines this inserts the lightweight stub before application
modules import psycopg_pool. Domain tests never touch a database.
"""

import sys
from pathlib import Path

STUBS = Path(__file__).resolve().parent / "stubs"
if STUBS.is_dir() and str(STUBS) not in sys.path:
    sys.path.insert(0, str(STUBS))
