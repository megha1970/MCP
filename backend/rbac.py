"""Org-scoped authorization.

Every tool request names the org it wants to act on. That org is checked against
the caller's grants on *every* request; nothing the gateway says about its own
org lock is trusted on its own.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from fastapi import HTTPException, status

from backend.directory import ORGS, Directory


class AccessResolver:
    """Resolves a user's grants, with a short TTL cache in front of the directory.

    The TTL bounds how stale an authorization decision can be after a grant is
    revoked. Revocations made through this service invalidate the cache at once.
    """

    def __init__(self, directory: Directory, ttl_seconds: int, clock: Callable[[], float] = time.monotonic):
        self._directory = directory
        self._ttl = ttl_seconds
        self._clock = clock
        self._cache: dict[str, tuple[float, dict[str, frozenset[str]]]] = {}
        self._lock = threading.Lock()

    def grants(self, user_id: str) -> dict[str, frozenset[str]]:
        now = self._clock()
        with self._lock:
            hit = self._cache.get(user_id)
            if hit and hit[0] > now:
                return hit[1]
        fresh = self._directory.grants_for(user_id)
        with self._lock:
            self._cache[user_id] = (now + self._ttl, fresh)
        return fresh

    def invalidate(self, user_id: str) -> None:
        with self._lock:
            self._cache.pop(user_id, None)

    def accessible_orgs(self, user_id: str) -> dict[str, frozenset[str]]:
        # An org counts as accessible if the user holds ANY product there.
        # Checking membership through a single product would lock a user out of
        # the whole org the moment they lost that one product.
        return {org: products for org, products in self.grants(user_id).items() if org in ORGS}


def require_org_access(resolver: AccessResolver, user_id: str, org_id: str, product: str) -> dict:
    """Raise 403 unless ``user_id`` holds ``product`` in ``org_id``. Returns an audit stamp."""
    products = resolver.accessible_orgs(user_id).get(org_id)
    if not products:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"No access to org '{org_id}'")
    if product not in products:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"No '{product}' access in org '{org_id}'")
    # Returned with every response so the calling model can tell the user
    # exactly what the answer was authorized against.
    return {"user": user_id, "org_id": org_id, "product": product, "decision": "allow"}
