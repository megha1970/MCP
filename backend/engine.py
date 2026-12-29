"""Config-driven tool engine.

Each tool is a JSON file in ``tool_configs/`` that declares:

* ``product``: the entitlement a caller needs in the selected org
* ``source``: which data source function answers it
* ``params``: a small schema (type, required, default, enum, min/max)
* ``response_fields``: an allowlist applied to every returned record

Adding a read-only tool is a config file plus a thin MCP wrapper: no new auth
code, no new client class. The allowlist means a source can grow a sensitive
field without it leaking: new fields are dropped until someone opts them in.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.directory import PRODUCTS
from backend.sources import SOURCES

CONFIG_DIR = Path(__file__).parent / "tool_configs"

_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "boolean": (bool,),
    "array": (list,),
}


class ParamError(ValueError):
    pass


@dataclass(frozen=True)
class ToolConfig:
    name: str
    description: str
    product: str
    source: str
    params: dict[str, dict]
    response_fields: tuple[str, ...]
    record_path: str = "items"

    @classmethod
    def load(cls, path: Path) -> ToolConfig:
        raw = json.loads(path.read_text())
        cfg = cls(
            name=raw["name"],
            description=raw["description"],
            product=raw["product"],
            source=raw["source"],
            params=raw.get("params", {}),
            response_fields=tuple(raw["response_fields"]),
            record_path=raw.get("record_path", "items"),
        )
        if cfg.product not in PRODUCTS:
            raise ValueError(f"{path.name}: unknown product '{cfg.product}'")
        if cfg.source not in SOURCES:
            raise ValueError(f"{path.name}: unknown source '{cfg.source}'")
        for pname, spec in cfg.params.items():
            if spec.get("type") not in _TYPES:
                raise ValueError(f"{path.name}: param '{pname}' has unsupported type {spec.get('type')!r}")
        return cfg

    def validate(self, params: dict[str, Any]) -> dict[str, Any]:
        unknown = set(params) - set(self.params)
        if unknown:
            raise ParamError(f"Unknown parameter(s): {sorted(unknown)}")
        clean: dict[str, Any] = {}
        for pname, spec in self.params.items():
            if params.get(pname) is None:
                if spec.get("required"):
                    raise ParamError(f"'{pname}' is required")
                if "default" in spec:
                    clean[pname] = spec["default"]
                continue
            value = params[pname]
            expected = _TYPES[spec["type"]]
            # bool is a subclass of int; don't let True pass as an integer.
            if not isinstance(value, expected) or (spec["type"] == "integer" and isinstance(value, bool)):
                raise ParamError(f"'{pname}' must be {spec['type']}")
            if "enum" in spec and value not in spec["enum"]:
                raise ParamError(f"'{pname}' must be one of {spec['enum']}")
            if "min" in spec and value < spec["min"]:
                raise ParamError(f"'{pname}' must be >= {spec['min']}")
            if "max" in spec and value > spec["max"]:
                raise ParamError(f"'{pname}' must be <= {spec['max']}")
            if spec["type"] == "array":
                if "max_items" in spec and len(value) > spec["max_items"]:
                    raise ParamError(f"'{pname}' allows at most {spec['max_items']} items")
                if not all(isinstance(v, str) for v in value):
                    raise ParamError(f"'{pname}' must be a list of strings")
            clean[pname] = value
        return clean

    def project(self, result: dict) -> dict:
        """Apply the response allowlist to each record under ``record_path``."""
        out = dict(result)
        records = result.get(self.record_path)
        if isinstance(records, list):
            out[self.record_path] = [{k: r[k] for k in self.response_fields if k in r} for r in records]
        return out


class ToolEngine:
    def __init__(self, config_dir: Path = CONFIG_DIR) -> None:
        self.tools: dict[str, ToolConfig] = {}
        for path in sorted(config_dir.glob("*.json")):
            cfg = ToolConfig.load(path)
            if cfg.name in self.tools:
                raise ValueError(f"Duplicate tool name '{cfg.name}'")
            self.tools[cfg.name] = cfg

    def get(self, name: str) -> ToolConfig | None:
        return self.tools.get(name)

    def run(self, cfg: ToolConfig, org_id: str, params: dict[str, Any]) -> dict:
        clean = cfg.validate(params)
        return cfg.project(SOURCES[cfg.source](org_id, **clean))
