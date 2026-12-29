"""Playbooks: markdown instructions the model can load on demand.

A playbook is a ``.md`` file with a small front-matter block::

    ---
    name: triage-failing-pipelines
    description: One line the model uses to decide whether to load it.
    ---
    body...

Only names and descriptions are listed up front; the body is loaded when needed.
That keeps the tool list short while still giving the model multi-step recipes.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Playbook:
    name: str
    description: str
    body: str


def _parse(path: Path) -> Playbook | None:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return None
    header, sep, body = text[4:].partition("\n---\n")
    if not sep:
        return None
    meta = {}
    for line in header.splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    if not meta.get("name") or not meta.get("description"):
        return None
    return Playbook(meta["name"], meta["description"], body.strip())


def load_playbooks(directory: Path) -> dict[str, Playbook]:
    """Fail open: a malformed or missing playbook is logged and skipped, never fatal."""
    books: dict[str, Playbook] = {}
    if not directory.is_dir():
        log.warning("Playbook directory %s not found; no playbooks loaded", directory)
        return books
    for path in sorted(directory.glob("*.md")):
        try:
            book = _parse(path)
        except OSError as e:
            log.warning("Skipping playbook %s: %s", path.name, e)
            continue
        if book is None:
            log.warning("Skipping playbook %s: missing front matter", path.name)
            continue
        books[book.name] = book
    return books
