"""Test setup: point the app at a throwaway SQLite DB, never the demo one.

The DATABASE_URL env var must be set before `app.config` is imported (it reads
settings at import time), so this runs at conftest import — before any test
module pulls in the app.
"""
import os
import tempfile

import pytest

_TMP_DB = os.path.join(tempfile.gettempdir(), "incident_agent_test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP_DB}"

# Start from a clean slate even if a prior run left the file behind.
if os.path.exists(_TMP_DB):
    os.remove(_TMP_DB)


@pytest.fixture(scope="session", autouse=True)
def _cleanup_test_db():
    yield
    if os.path.exists(_TMP_DB):
        os.remove(_TMP_DB)
