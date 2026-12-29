"""Shared fixtures. Nothing here touches the network: the gateway talks to the
backend through httpx's in-process ASGI transport."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import BackendSettings
from backend.directory import Directory
from backend.lock_store import InMemoryOrgLockStore
from gateway.config import GatewaySettings
from gateway.core import Gateway


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def backend_settings() -> BackendSettings:
    return BackendSettings(access_cache_ttl_seconds=0)


@pytest.fixture
def directory() -> Directory:
    return Directory()


@pytest.fixture
def lock_store() -> InMemoryOrgLockStore:
    return InMemoryOrgLockStore()


@pytest.fixture
def app(backend_settings, directory, lock_store):
    return create_app(backend_settings, directory=directory, lock_store=lock_store)


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def login(client: TestClient, user: str) -> dict:
    r = client.post("/auth/login", json={"username": user, "password": f"{user}-demo"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def make_gateway(app, clock):
    """Build a gateway for a given user, wired to the in-process backend."""
    created: list[Gateway] = []

    def _make(user: str = "alice", home_org: str = "acme", transport: httpx.AsyncBaseTransport | None = None):
        settings = GatewaySettings(
            api_url="http://backend.test",
            home_org=home_org,
            username=user,
            password=f"{user}-demo",
            lock_revalidate_seconds=60,
        )
        gw = Gateway(settings, transport=transport or httpx.ASGITransport(app=app), clock=clock)
        created.append(gw)
        return gw

    yield _make
