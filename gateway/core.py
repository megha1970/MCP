"""Gateway core: per-session auth, org locking and the single proxy choke point.

Kept free of any MCP SDK types so it can be unit tested directly and survive SDK
upgrades. ``gateway/server.py`` is a thin layer that maps MCP tools onto it.

Every data tool goes through :meth:`Gateway.call_tool`, which enforces, in order:

1. authenticated (logs in on first use, re-logs in once on a 401)
2. an org is selected (local session first, then the shared lock store)
3. the selected org is still accessible (re-checked at most every N seconds,
   failing closed if the check itself fails)
4. the backend call carries the org from the session, never from tool arguments

Errors are returned as structured dicts rather than raised, because the caller
is a language model that has to explain them to a person.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from gateway.config import GatewaySettings

log = logging.getLogger(__name__)


def error(code: str, message: str, **extra: Any) -> dict:
    return {"error": {"code": code, "message": message, **extra}}


@dataclass
class Session:
    token: str | None = None
    token_expires_at: float = 0.0
    user: str | None = None
    locked_org: str | None = None
    lock_checked_at: float = 0.0
    # Correlates every call in this session in backend logs and traces.
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    login_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class BackendUnavailable(Exception):
    pass


class Gateway:
    def __init__(
        self,
        settings: GatewaySettings,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._clock = clock
        self._http = httpx.AsyncClient(
            base_url=settings.api_url, timeout=settings.request_timeout_seconds, transport=transport
        )
        # Keyed by transport session id. Never a single global: concurrent MCP
        # sessions must not see each other's token or org.
        self._sessions: dict[str, Session] = {}

    def session(self, key: str) -> Session:
        return self._sessions.setdefault(key, Session())

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- auth ------------------------------------------------------------

    async def _login(self, s: Session) -> dict | None:
        async with s.login_lock:
            if s.token and self._clock() < s.token_expires_at:
                return None  # another coroutine already logged in
            try:
                r = await self._http.post(
                    "/auth/login",
                    json={"username": self.settings.username, "password": self.settings.password},
                )
            except httpx.HTTPError as e:
                return error("BACKEND_UNAVAILABLE", f"Login failed: {e.__class__.__name__}")
            if r.status_code != 200:
                return error("AUTH_FAILED", "Login was rejected. Check the gateway credentials.")
            body = r.json()
            s.token = body["access_token"]
            # Refresh slightly early so a token never expires mid-request.
            s.token_expires_at = self._clock() + body["expires_in"] - 30
            s.user = body["user"]
            # A fresh token forces the org lock to be re-checked before use.
            s.lock_checked_at = 0.0
            return None

    async def ensure_authenticated(self, s: Session) -> dict | None:
        if s.token and self._clock() < s.token_expires_at:
            return None
        s.token = None
        return await self._login(s)

    async def _request(self, s: Session, method: str, path: str, **kw: Any) -> httpx.Response:
        """Authenticated request; on 401, log in again and retry exactly once."""
        for attempt in (1, 2):
            headers = {"Authorization": f"Bearer {s.token}", "x-request-id": f"{s.run_id[:8]}-{uuid.uuid4().hex[:6]}"}
            try:
                r = await self._http.request(method, path, headers=headers, **kw)
            except httpx.HTTPError as e:
                raise BackendUnavailable(e.__class__.__name__) from e
            if r.status_code != 401 or attempt == 2:
                return r
            s.token = None
            if err := await self._login(s):
                raise BackendUnavailable(err["error"]["message"])
        raise AssertionError("unreachable")

    # --- org selection ---------------------------------------------------

    async def _selectable_orgs(self, s: Session) -> list[dict]:
        r = await self._request(s, "GET", "/orgs", params={"family_root": self.settings.home_org})
        if r.status_code != 200:
            raise BackendUnavailable(f"/orgs returned {r.status_code}")
        return r.json()["orgs"]

    async def select_org(self, key: str, org_id: str | None = None) -> dict:
        s = self.session(key)
        if err := await self.ensure_authenticated(s):
            return err
        try:
            orgs = await self._selectable_orgs(s)
        except BackendUnavailable as e:
            return error("ACCESS_CHECK_UNAVAILABLE", f"Could not list organizations: {e}")
        if org_id is None:
            return {
                "selected": s.locked_org,
                "orgs": orgs,
                "hint": "Call select_org with one of these org_id values to continue.",
            }
        if org_id not in {o["org_id"] for o in orgs}:
            # Same answer for "doesn't exist" and "not yours": no tenant enumeration.
            return error(
                "ORG_NOT_ALLOWED",
                f"'{org_id}' is not an organization you can select here.",
                selectable=[o["org_id"] for o in orgs],
            )
        try:
            r = await self._request(
                s, "PUT", "/auth/org-lock", json={"org_id": org_id, "family_root": self.settings.home_org}
            )
        except BackendUnavailable as e:
            return error("BACKEND_UNAVAILABLE", f"Could not save the selection: {e}")
        if r.status_code != 200:
            return error("ORG_NOT_ALLOWED", r.json().get("detail", "Selection rejected"))
        s.locked_org, s.lock_checked_at = org_id, self._clock()
        org = next(o for o in orgs if o["org_id"] == org_id)
        return {"selected": org_id, "org": org}

    async def _ensure_org_selected(self, s: Session) -> dict | None:
        if s.locked_org:
            return None
        # The transport session may be new while the user's selection is not.
        try:
            r = await self._request(s, "GET", "/auth/org-lock")
        except BackendUnavailable as e:
            return error("ACCESS_CHECK_UNAVAILABLE", f"Could not read the org selection: {e}")
        lock = r.json().get("lock") if r.status_code == 200 else None
        if lock and lock.get("family_root") == self.settings.home_org:
            s.locked_org, s.lock_checked_at = lock["org_id"], 0.0  # adopt, but revalidate first
            return None
        return error("ORG_NOT_SELECTED", "No organization selected. Call select_org first.")

    async def _revalidate_org_lock(self, s: Session) -> dict | None:
        if self._clock() - s.lock_checked_at < self.settings.lock_revalidate_seconds:
            return None
        try:
            orgs = await self._selectable_orgs(s)
        except BackendUnavailable as e:
            # Fail closed: an unverifiable lock is not a valid lock. The lock is
            # kept so the next call can succeed once the check works again.
            return error("ACCESS_CHECK_UNAVAILABLE", f"Could not verify access to '{s.locked_org}': {e}")
        if s.locked_org not in {o["org_id"] for o in orgs}:
            revoked = s.locked_org
            s.locked_org = None
            try:
                await self._request(s, "DELETE", "/auth/org-lock")
            except BackendUnavailable:
                log.warning("Could not clear remote org lock after revocation")
            return error(
                "ORG_ACCESS_REVOKED",
                f"Access to '{revoked}' was revoked. Select another organization.",
                selectable=[o["org_id"] for o in orgs],
            )
        s.lock_checked_at = self._clock()
        return None

    # --- the choke point -------------------------------------------------

    async def call_tool(self, key: str, tool: str, params: dict[str, Any]) -> dict:
        s = self.session(key)
        for gate in (self.ensure_authenticated, self._ensure_org_selected, self._revalidate_org_lock):
            if err := await gate(s):
                return err
        # Drop unset optional args so backend defaults apply.
        clean = {k: v for k, v in params.items() if v is not None}
        try:
            r = await self._request(s, "POST", f"/tools/{tool}", json={"org_id": s.locked_org, "params": clean})
        except BackendUnavailable as e:
            return error("BACKEND_UNAVAILABLE", str(e))
        if r.status_code == 200:
            return r.json()
        is_json = r.headers.get("content-type", "").startswith("application/json")
        detail = r.json().get("detail", r.text) if is_json else r.text
        if r.status_code == 403:
            # The backend is the authority; force a recheck on the next call.
            s.lock_checked_at = 0.0
            return error("FORBIDDEN", str(detail))
        code = {404: "NOT_FOUND", 422: "INVALID_PARAMS"}.get(r.status_code, "BACKEND_ERROR")
        return error(code, str(detail))

    async def status(self, key: str) -> dict:
        s = self.session(key)
        try:
            r = await self._http.get("/health")
            backend = r.json() if r.status_code == 200 else {"status": f"http {r.status_code}"}
        except httpx.HTTPError as e:
            backend = {"status": "unreachable", "error": e.__class__.__name__}
        return {
            "gateway": "ok",
            "backend": backend,
            "logged_in": bool(s.token and self._clock() < s.token_expires_at),
            "user": s.user,
            "selected_org": s.locked_org,
            "home_org": self.settings.home_org,
        }
