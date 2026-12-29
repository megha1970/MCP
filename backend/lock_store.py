"""Where a user's selected org ("org lock") is persisted.

The MCP layer keeps per-session state in memory, but a client is not guaranteed
to keep the same transport session id across calls, and replicas share no
memory. The lock is therefore mirrored here, keyed by user id.
"""

from __future__ import annotations

import json
import threading
from typing import Protocol


class OrgLockStore(Protocol):
    def get(self, user_id: str) -> dict | None: ...
    def put(self, user_id: str, value: dict) -> None: ...
    def delete(self, user_id: str) -> None: ...


class InMemoryOrgLockStore:
    def __init__(self) -> None:
        self._data: dict[str, dict] = {}
        self._lock = threading.Lock()

    def get(self, user_id: str) -> dict | None:
        with self._lock:
            value = self._data.get(user_id)
            return dict(value) if value else None

    def put(self, user_id: str, value: dict) -> None:
        with self._lock:
            self._data[user_id] = dict(value)

    def delete(self, user_id: str) -> None:
        with self._lock:
            self._data.pop(user_id, None)


class RedisOrgLockStore:
    """Redis-backed store. The TTL is a garbage-collection bound, not a security
    control: the gateway revalidates the lock against live grants regardless."""

    _PREFIX = "org-lock:"

    def __init__(self, url: str, ttl_seconds: int = 7 * 24 * 3600) -> None:
        import redis  # imported lazily so the in-memory mode has no Redis dependency

        self._redis = redis.Redis.from_url(url, decode_responses=True)
        self._ttl = ttl_seconds

    def get(self, user_id: str) -> dict | None:
        raw = self._redis.get(self._PREFIX + user_id)
        return json.loads(raw) if raw else None

    def put(self, user_id: str, value: dict) -> None:
        self._redis.set(self._PREFIX + user_id, json.dumps(value), ex=self._ttl)

    def delete(self, user_id: str) -> None:
        self._redis.delete(self._PREFIX + user_id)


def build_lock_store(redis_url: str | None) -> OrgLockStore:
    return RedisOrgLockStore(redis_url) if redis_url else InMemoryOrgLockStore()
