"""Gateway: the auth and org-lock gates in front of every data tool."""

from __future__ import annotations

import httpx

from backend.config import BackendSettings


async def test_data_tool_is_blocked_until_an_org_is_selected(make_gateway):
    gw = make_gateway()
    r = await gw.call_tool("s1", "list_datasets", {})
    assert r["error"]["code"] == "ORG_NOT_SELECTED"


async def test_select_org_without_args_lists_only_accessible_family_orgs(make_gateway):
    r = await make_gateway("bob").select_org("s1")
    assert [o["org_id"] for o in r["orgs"]] == ["acme-eu"]


async def test_selecting_an_org_outside_your_grants_is_refused(make_gateway):
    gw = make_gateway("bob")
    r = await gw.select_org("s1", "acme")
    assert r["error"]["code"] == "ORG_NOT_ALLOWED"
    assert gw.session("s1").locked_org is None


async def test_selected_org_is_what_the_backend_receives(make_gateway):
    gw = make_gateway()
    await gw.select_org("s1", "acme-us")
    r = await gw.call_tool("s1", "list_datasets", {})
    assert r["_rbac"]["org_id"] == "acme-us"


async def test_sessions_are_isolated(make_gateway):
    gw = make_gateway()
    await gw.select_org("s1", "acme-eu")
    s2 = gw.session("s2")
    assert s2.locked_org is None and s2.token is None


async def test_new_transport_session_adopts_the_users_shared_lock(make_gateway):
    """A client may reconnect with a new session id, or hit another replica."""
    replica_a, replica_b = make_gateway(), make_gateway()
    await replica_a.select_org("s1", "acme-eu")
    r = await replica_b.call_tool("other-session", "list_datasets", {})
    assert r["_rbac"]["org_id"] == "acme-eu"


async def test_shared_lock_from_another_family_is_ignored(make_gateway, lock_store):
    lock_store.put("alice", {"org_id": "globex", "family_root": "globex"})
    r = await make_gateway().call_tool("s1", "list_datasets", {})
    assert r["error"]["code"] == "ORG_NOT_SELECTED"


async def test_revocation_mid_session_clears_the_lock_on_next_revalidation(make_gateway, directory, clock, lock_store):
    gw = make_gateway()
    await gw.select_org("s1", "acme-eu")
    assert "data" in await gw.call_tool("s1", "list_datasets", {})

    directory.revoke("alice", "acme-eu")
    clock.advance(61)
    r = await gw.call_tool("s1", "list_datasets", {})

    assert r["error"]["code"] == "ORG_ACCESS_REVOKED"
    assert gw.session("s1").locked_org is None
    assert lock_store.get("alice") is None  # cleared for other replicas too


async def test_backend_denies_revoked_org_even_before_gateway_revalidates(make_gateway, directory):
    """Defense in depth: the gateway's cached lock is never the authority."""
    gw = make_gateway()
    await gw.select_org("s1", "acme-eu")
    directory.revoke("alice", "acme-eu")  # no clock advance: gateway still trusts its lock
    r = await gw.call_tool("s1", "list_datasets", {})
    assert r["error"]["code"] == "FORBIDDEN"
    assert gw.session("s1").lock_checked_at == 0.0  # next call revalidates


async def test_revalidation_fails_closed_when_access_check_is_unreachable(make_gateway, app, clock):
    gw = make_gateway()
    await gw.select_org("s1", "acme-eu")
    clock.advance(61)

    inner = httpx.ASGITransport(app=app)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/orgs":
            raise httpx.ConnectError("down")
        return await inner.handle_async_request(request)

    gw._http._transport = httpx.MockTransport(handler)
    r = await gw.call_tool("s1", "list_datasets", {})
    assert r["error"]["code"] == "ACCESS_CHECK_UNAVAILABLE"
    assert gw.session("s1").locked_org == "acme-eu"  # kept, but unusable until verified


async def test_expired_token_triggers_relogin_and_forces_lock_recheck(make_gateway, clock):
    gw = make_gateway()
    await gw.select_org("s1", "acme-eu")
    first_token = gw.session("s1").token
    clock.advance(10_000)
    r = await gw.call_tool("s1", "list_datasets", {})
    assert "data" in r
    assert gw.session("s1").token != first_token


async def test_backend_401_causes_one_relogin_and_retry(make_gateway, app):
    gw = make_gateway()
    await gw.select_org("s1", "acme-eu")
    gw.session("s1").token = "garbage"  # e.g. signing key rotated server-side
    r = await gw.call_tool("s1", "list_datasets", {})
    assert "data" in r


async def test_wrong_gateway_credentials_surface_as_auth_failed(make_gateway):
    gw = make_gateway()
    gw.settings.password = "wrong"
    r = await gw.call_tool("s1", "list_datasets", {})
    assert r["error"]["code"] == "AUTH_FAILED"


async def test_unreachable_backend_surfaces_as_structured_error(make_gateway):
    def down(request):
        raise httpx.ConnectError("refused")

    gw = make_gateway(transport=httpx.MockTransport(down))
    r = await gw.call_tool("s1", "list_datasets", {})
    assert r["error"]["code"] == "BACKEND_UNAVAILABLE"


async def test_backend_validation_errors_are_mapped(make_gateway):
    gw = make_gateway()
    await gw.select_org("s1", "acme")
    r = await gw.call_tool("s1", "describe_dataset", {"dataset": "nope"})
    assert r["error"]["code"] == "NOT_FOUND"
    r = await gw.call_tool("s1", "pipeline_health", {"limit": 500})
    assert r["error"]["code"] == "INVALID_PARAMS"


async def test_status_reports_session_state(make_gateway):
    gw = make_gateway()
    assert (await gw.status("s1"))["logged_in"] is False
    await gw.select_org("s1", "acme")
    st = await gw.status("s1")
    assert st["logged_in"] and st["selected_org"] == "acme" and st["backend"]["status"] == "ok"


def test_backend_settings_default_secret_is_long_enough_for_hs256():
    assert len(BackendSettings().jwt_secret) >= 32
