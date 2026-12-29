"""Tenant API: authentication, org-scoped RBAC and the tool engine.

All business logic and every authorization decision lives here. The MCP
gateway in front of it is a thin, stateful proxy.
"""

from __future__ import annotations

import logging
import time
import uuid

from fastapi import Depends, FastAPI, HTTPException, Request, status
from pydantic import BaseModel, Field

from backend.auth import CurrentUser, get_current_user, issue_token
from backend.config import BackendSettings, get_settings
from backend.directory import ORGS, Directory, org_family
from backend.engine import ParamError, ToolEngine
from backend.lock_store import OrgLockStore, build_lock_store
from backend.rbac import AccessResolver, require_org_access
from backend.sources import SourceError

audit = logging.getLogger("audit")


class LoginRequest(BaseModel):
    username: str
    password: str


class OrgLock(BaseModel):
    org_id: str
    family_root: str


class ToolRequest(BaseModel):
    org_id: str = Field(description="The org the caller selected; re-checked on every request")
    params: dict = Field(default_factory=dict)


class RevokeRequest(BaseModel):
    username: str
    org_id: str
    product: str | None = None


def create_app(
    settings: BackendSettings | None = None,
    directory: Directory | None = None,
    lock_store: OrgLockStore | None = None,
    engine: ToolEngine | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    directory = directory or Directory()
    resolver = AccessResolver(directory, settings.access_cache_ttl_seconds)
    locks = lock_store or build_lock_store(settings.redis_url)
    engine = engine or ToolEngine()

    app = FastAPI(title="Tenant API", version="1.0.0")
    app.dependency_overrides[get_settings] = lambda: settings
    app.state.directory = directory
    app.state.resolver = resolver

    @app.middleware("http")
    async def audit_log(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        started = time.perf_counter()
        response = await call_next(request)
        # Parameters and outcome only. Response bodies are never logged.
        audit.info(
            "request_id=%s user=%s %s %s status=%s latency_ms=%.1f",
            request_id,
            getattr(request.state, "user_id", "-"),
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - started) * 1000,
        )
        response.headers["x-request-id"] = request_id
        return response

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "tools": sorted(engine.tools), "lock_store": type(locks).__name__}

    @app.post("/auth/login")
    def login(body: LoginRequest) -> dict:
        user = directory.authenticate(body.username, body.password)
        if user is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid credentials")
        token, ttl = issue_token(user.user_id, settings)
        return {"access_token": token, "token_type": "bearer", "expires_in": ttl, "user": user.user_id}

    @app.get("/orgs")
    def selectable_orgs(family_root: str, user: CurrentUser = Depends(get_current_user)) -> dict:
        """Orgs in one deployment's family that this user may act on."""
        family = org_family(family_root)
        if not family:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown org family '{family_root}'")
        access = resolver.accessible_orgs(user.user_id)
        orgs = [
            {"org_id": o, "name": ORGS[o]["name"], "parent": ORGS[o]["parent"], "products": sorted(access[o])}
            for o in family
            if o in access
        ]
        return {"family_root": family_root, "orgs": orgs}

    @app.get("/auth/org-lock")
    def get_org_lock(user: CurrentUser = Depends(get_current_user)) -> dict:
        return {"lock": locks.get(user.user_id)}

    @app.put("/auth/org-lock")
    def put_org_lock(body: OrgLock, user: CurrentUser = Depends(get_current_user)) -> dict:
        # Never persist a lock the user couldn't use right now.
        if body.org_id not in org_family(body.family_root):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Org is not in this family")
        if body.org_id not in resolver.accessible_orgs(user.user_id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"No access to org '{body.org_id}'")
        locks.put(user.user_id, body.model_dump())
        return {"lock": body.model_dump()}

    @app.delete("/auth/org-lock")
    def delete_org_lock(user: CurrentUser = Depends(get_current_user)) -> dict:
        locks.delete(user.user_id)
        return {"lock": None}

    @app.get("/tools")
    def list_tools(user: CurrentUser = Depends(get_current_user)) -> dict:
        return {
            "tools": [
                {"name": t.name, "product": t.product, "description": t.description} for t in engine.tools.values()
            ]
        }

    @app.post("/tools/{tool_name}")
    def run_tool(tool_name: str, body: ToolRequest, user: CurrentUser = Depends(get_current_user)) -> dict:
        cfg = engine.get(tool_name)
        if cfg is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown tool '{tool_name}'")
        # Authorize against the org named in the request, every time.
        stamp = require_org_access(resolver, user.user_id, body.org_id, cfg.product)
        try:
            data = engine.run(cfg, body.org_id, body.params)
        except ParamError as e:
            raise HTTPException(422, str(e)) from None
        except SourceError as e:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(e)) from None
        return {"data": data, "_rbac": {**stamp, "tool": tool_name}}

    if settings.enable_admin_routes:

        @app.post("/admin/revoke")
        def revoke(body: RevokeRequest) -> dict:
            """Dev-only: revoke a grant to demonstrate mid-session revocation."""
            if not directory.revoke(body.username, body.org_id, body.product):
                raise HTTPException(status.HTTP_404_NOT_FOUND, "No such grant")
            resolver.invalidate(body.username)
            return {"revoked": body.model_dump()}

    return app
