"""Shared fixtures. Tests never touch Render, the real database or real secrets."""

from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from backend.config import Settings
from backend.main import create_app

ADMIN_TOKEN = "test-token"
ADMIN_HEADERS = {"X-Admin-Token": ADMIN_TOKEN}


@dataclass
class Api:
    client: TestClient
    session_factory: sessionmaker[Session]


@pytest.fixture
def api(tmp_path) -> Iterator[Api]:
    """A fresh app on its own empty SQLite file, deleted after the test."""
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        admin_token=ADMIN_TOKEN,
        maintenance_mode=False,
    )
    app = create_app(settings)
    with TestClient(app) as client:  # runs startup: creates the tables
        yield Api(client=client, session_factory=app.state.session_factory)
