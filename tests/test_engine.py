"""Tool engine: config loading, parameter validation and response allowlisting."""

from __future__ import annotations

import json

import pytest

from backend.engine import ParamError, ToolConfig, ToolEngine


@pytest.fixture
def engine() -> ToolEngine:
    return ToolEngine()


def test_every_shipped_config_loads(engine):
    assert set(engine.tools) == {
        "list_datasets",
        "describe_dataset",
        "column_stats",
        "pipeline_health",
        "pipeline_runs",
    }


@pytest.mark.parametrize(
    ("tool", "params", "message"),
    [
        ("describe_dataset", {}, "'dataset' is required"),
        ("describe_dataset", {"dataset": "customers", "drop_table": True}, "Unknown parameter"),
        ("pipeline_health", {"status": "on_fire"}, "must be one of"),
        ("pipeline_health", {"limit": 0}, ">= 1"),
        ("pipeline_health", {"limit": 101}, "<= 100"),
        ("pipeline_health", {"limit": True}, "must be integer"),
        ("column_stats", {"dataset": "customers", "columns": [f"c{i}" for i in range(11)]}, "at most 10"),
        ("column_stats", {"dataset": "customers", "columns": [1]}, "list of strings"),
    ],
)
def test_invalid_params_are_rejected(engine, tool, params, message):
    with pytest.raises(ParamError, match=message):
        engine.tools[tool].validate(params)


def test_defaults_are_applied(engine):
    assert engine.tools["pipeline_health"].validate({}) == {"limit": 50}


def test_unlisted_fields_are_dropped_from_records():
    cfg = ToolConfig("t", "d", "catalog", "catalog.list_datasets", {}, ("keep",))
    assert cfg.project({"items": [{"keep": 1, "secret": 2}], "total": 1}) == {"items": [{"keep": 1}], "total": 1}


def test_config_with_unknown_source_fails_at_startup(tmp_path):
    (tmp_path / "bad.json").write_text(
        json.dumps(
            {
                "name": "bad",
                "description": "x",
                "product": "catalog",
                "source": "nope.nothing",
                "response_fields": [],
            }
        )
    )
    with pytest.raises(ValueError, match="unknown source"):
        ToolEngine(tmp_path)


def test_duplicate_tool_names_fail_at_startup(tmp_path):
    cfg = {
        "name": "dup",
        "description": "x",
        "product": "catalog",
        "source": "catalog.list_datasets",
        "response_fields": [],
    }
    (tmp_path / "a.json").write_text(json.dumps(cfg))
    (tmp_path / "b.json").write_text(json.dumps(cfg))
    with pytest.raises(ValueError, match="Duplicate"):
        ToolEngine(tmp_path)


def test_stats_on_pii_columns_never_include_samples(engine):
    out = engine.run(engine.tools["column_stats"], "acme", {"dataset": "customers", "columns": ["email"]})
    (stat,) = out["items"]
    assert set(stat) <= {"column", "type", "null_rate", "distinct_count", "note"}
