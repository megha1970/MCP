"""In-memory identity directory: orgs, users and their per-org product grants.

Stands in for an identity provider plus an entitlement service. The shape is the
part that matters: a user holds a set of *products* per org, and an org can have
a parent, which forms an org *family* that one gateway deployment serves.

Demo credentials are deliberately plain text. Never do this outside a demo.
"""

from __future__ import annotations

import copy
import hmac
import threading
from dataclasses import dataclass

ORGS: dict[str, dict] = {
    "acme": {"name": "Acme Corp", "parent": None},
    "acme-eu": {"name": "Acme Europe", "parent": "acme"},
    "acme-us": {"name": "Acme Americas", "parent": "acme"},
    "globex": {"name": "Globex", "parent": None},
}

PRODUCTS = ("catalog", "pipelines")

_SEED_USERS: dict[str, dict] = {
    # Admin of the whole Acme family.
    "alice": {
        "password": "alice-demo",
        "grants": {
            "acme": {"catalog", "pipelines"},
            "acme-eu": {"catalog", "pipelines"},
            "acme-us": {"catalog", "pipelines"},
        },
    },
    # Analyst in one child org, catalog only: no pipeline access.
    "bob": {"password": "bob-demo", "grants": {"acme-eu": {"catalog"}}},
    # A different tenant entirely.
    "carol": {"password": "carol-demo", "grants": {"globex": {"catalog", "pipelines"}}},
}


@dataclass(frozen=True)
class User:
    user_id: str


class Directory:
    """Thread-safe, mutable copy of the seed data so grants can be revoked live."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._users = copy.deepcopy(_SEED_USERS)

    def authenticate(self, username: str, password: str) -> User | None:
        record = self._users.get(username)
        # Compare against a dummy when the user is unknown so timing doesn't leak existence.
        expected = record["password"] if record else "x" * 16
        if hmac.compare_digest(expected.encode(), password.encode()) and record:
            return User(user_id=username)
        return None

    def grants_for(self, user_id: str) -> dict[str, frozenset[str]]:
        with self._lock:
            grants = self._users.get(user_id, {}).get("grants", {})
            return {org: frozenset(products) for org, products in grants.items() if products}

    def revoke(self, user_id: str, org_id: str, product: str | None = None) -> bool:
        with self._lock:
            grants = self._users.get(user_id, {}).get("grants", {})
            if org_id not in grants:
                return False
            if product is None:
                del grants[org_id]
            else:
                grants[org_id].discard(product)
            return True


def org_family(root_org: str) -> list[str]:
    """The root org plus its direct children, in a stable order."""
    if root_org not in ORGS:
        return []
    children = sorted(o for o, meta in ORGS.items() if meta["parent"] == root_org)
    return [root_org, *children]
