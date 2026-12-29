"""Backend: authentication and org-scoped authorization on every tool route."""

from __future__ import annotations

import time

import jwt

from backend.config import BackendSettings
from tests.conftest import login


def test_tool_route_rejects_missing_token(client):
    r = client.post("/tools/list_datasets", json={"org_id": "acme", "params": {}})
    assert r.status_code == 401


def test_tool_route_rejects_token_signed_with_another_key(client):
    forged = jwt.encode(
        {"sub": "alice", "iss": "mcp-tenant-gateway", "aud": "tenant-api", "exp": int(time.time()) + 60},
        "an-attacker-chosen-secret-of-sufficient-length",
        algorithm="HS256",
    )
    r = client.post(
        "/tools/list_datasets", json={"org_id": "acme", "params": {}}, headers={"Authorization": f"Bearer {forged}"}
    )
    assert r.status_code == 401


def test_tool_route_rejects_expired_token(client, backend_settings: BackendSettings):
    expired = jwt.encode(
        {
            "sub": "alice",
            "iss": backend_settings.jwt_issuer,
            "aud": backend_settings.jwt_audience,
            "exp": int(time.time()) - 5,
        },
        backend_settings.jwt_secret,
        algorithm="HS256",
    )
    r = client.post(
        "/tools/list_datasets", json={"org_id": "acme", "params": {}}, headers={"Authorization": f"Bearer {expired}"}
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "Token expired"


def test_login_rejects_wrong_password_and_unknown_user(client):
    assert client.post("/auth/login", json={"username": "alice", "password": "nope"}).status_code == 401
    assert client.post("/auth/login", json={"username": "mallory", "password": "x"}).status_code == 401


def test_cross_tenant_request_is_forbidden_even_with_valid_token(client):
    """The org in the request body is checked against the caller's grants every time."""
    r = client.post("/tools/list_datasets", json={"org_id": "globex", "params": {}}, headers=login(client, "alice"))
    assert r.status_code == 403


def test_child_org_access_comes_from_its_own_grant(client):
    bob = login(client, "bob")
    assert client.post("/tools/list_datasets", json={"org_id": "acme-eu", "params": {}}, headers=bob).status_code == 200
    # Bob has a child org, not the parent: no implicit inheritance upward.
    assert client.post("/tools/list_datasets", json={"org_id": "acme", "params": {}}, headers=bob).status_code == 403


def test_product_gate_is_enforced_within_an_accessible_org(client):
    r = client.post("/tools/pipeline_health", json={"org_id": "acme-eu", "params": {}}, headers=login(client, "bob"))
    assert r.status_code == 403
    assert "pipelines" in r.json()["detail"]


def test_successful_response_carries_rbac_stamp(client):
    r = client.post("/tools/list_datasets", json={"org_id": "acme-us", "params": {}}, headers=login(client, "alice"))
    assert r.status_code == 200
    assert r.json()["_rbac"] == {
        "user": "alice",
        "org_id": "acme-us",
        "product": "catalog",
        "decision": "allow",
        "tool": "list_datasets",
    }


def test_response_allowlist_strips_internal_and_pii_fields(client):
    alice = login(client, "alice")
    health = client.post("/tools/pipeline_health", json={"org_id": "acme", "params": {}}, headers=alice).json()
    for item in health["data"]["items"]:
        assert "owner_email" not in item and "runs" not in item
    pid = health["data"]["items"][0]["id"]
    runs = client.post(
        "/tools/pipeline_runs", json={"org_id": "acme", "params": {"pipeline_id": pid}}, headers=alice
    ).json()
    assert runs["data"]["items"] and all("error_detail" not in r for r in runs["data"]["items"])


def test_other_tenants_pipeline_id_looks_unknown_not_forbidden(client):
    """No cross-tenant probing: a foreign id gets the same answer as a made-up one."""
    alice = login(client, "alice")
    foreign = client.post(
        "/tools/pipeline_runs", json={"org_id": "acme", "params": {"pipeline_id": "globex-p1"}}, headers=alice
    )
    made_up = client.post(
        "/tools/pipeline_runs", json={"org_id": "acme", "params": {"pipeline_id": "zzz"}}, headers=alice
    )
    assert foreign.status_code == made_up.status_code == 404


def test_selectable_orgs_are_family_intersected_with_grants(client):
    assert [
        o["org_id"]
        for o in client.get("/orgs", params={"family_root": "acme"}, headers=login(client, "bob")).json()["orgs"]
    ] == ["acme-eu"]
    assert client.get("/orgs", params={"family_root": "acme"}, headers=login(client, "carol")).json()["orgs"] == []


def test_org_lock_cannot_be_saved_for_an_inaccessible_org(client):
    r = client.put("/auth/org-lock", json={"org_id": "acme", "family_root": "acme"}, headers=login(client, "bob"))
    assert r.status_code == 403


def test_org_lock_cannot_point_outside_the_family(client):
    r = client.put("/auth/org-lock", json={"org_id": "globex", "family_root": "acme"}, headers=login(client, "carol"))
    assert r.status_code == 400


def test_revoke_takes_effect_immediately(client):
    alice = login(client, "alice")
    body = {"org_id": "acme-us", "params": {}}
    assert client.post("/tools/list_datasets", json=body, headers=alice).status_code == 200
    client.post("/admin/revoke", json={"username": "alice", "org_id": "acme-us"})
    assert client.post("/tools/list_datasets", json=body, headers=alice).status_code == 403


def test_losing_one_product_does_not_remove_org_membership(client):
    """Membership is the union of products. Losing 'pipelines' must not lock out 'catalog'."""
    alice = login(client, "alice")
    client.post("/admin/revoke", json={"username": "alice", "org_id": "acme", "product": "pipelines"})
    orgs = client.get("/orgs", params={"family_root": "acme"}, headers=alice).json()["orgs"]
    assert "acme" in [o["org_id"] for o in orgs]
    assert client.post("/tools/list_datasets", json={"org_id": "acme", "params": {}}, headers=alice).status_code == 200
    assert (
        client.post("/tools/pipeline_health", json={"org_id": "acme", "params": {}}, headers=alice).status_code == 403
    )


def test_admin_routes_absent_when_disabled(directory, lock_store):
    from fastapi.testclient import TestClient

    from backend.app import create_app

    app = create_app(BackendSettings(enable_admin_routes=False), directory=directory, lock_store=lock_store)
    r = TestClient(app).post("/admin/revoke", json={"username": "alice", "org_id": "acme"})
    assert r.status_code == 404


def test_access_cache_is_bounded_by_ttl(directory):
    from backend.rbac import AccessResolver

    now = [0.0]
    resolver = AccessResolver(directory, ttl_seconds=60, clock=lambda: now[0])
    assert "acme" in resolver.accessible_orgs("alice")
    directory.revoke("alice", "acme")  # out-of-band change: cache not invalidated
    assert "acme" in resolver.accessible_orgs("alice")
    now[0] = 61
    assert "acme" not in resolver.accessible_orgs("alice")
