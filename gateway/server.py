"""MCP layer: tool definitions only.

Each tool is a thin wrapper that names a backend tool and passes its arguments
through :meth:`Gateway.call_tool`. No tool takes an ``org_id`` argument: the org
always comes from the session's selection, so a model cannot be talked into
querying a tenant the user never selected.
"""

from __future__ import annotations

from typing import Literal

from mcp.server.mcpserver import Context, MCPServer

from gateway.config import GatewaySettings, get_settings
from gateway.core import Gateway, error
from gateway.playbooks import load_playbooks

INSTRUCTIONS = """\
This server answers questions about one tenant's datasets and data pipelines.
1. Call select_org first. With no arguments it lists the organizations you may use.
2. Before a multi-step or ambiguous request, call list_playbooks and load the one that fits.
3. Every data response includes an `_rbac` block. Tell the user which org the answer is for.
4. Errors come back as {"error": {"code", "message"}}. Explain them plainly; never retry
   with a different org unless the user asks to switch.
"""


def _session_key(ctx: Context) -> str:
    # Streamable HTTP assigns each client session an id; stdio is one session per process.
    # The key only selects in-memory state. Identity always comes from the login token.
    headers = ctx.headers
    return (headers.get("mcp-session-id") if headers else None) or "stdio"


def build_server(settings: GatewaySettings | None = None, gateway: Gateway | None = None) -> MCPServer:
    settings = settings or get_settings()
    gw = gateway or Gateway(settings)
    playbooks = load_playbooks(settings.playbooks_dir)
    mcp = MCPServer(name="tenant-gateway", instructions=INSTRUCTIONS, version="1.0.0")

    # --- org selection & status (no org lock required) -------------------

    @mcp.tool()
    async def select_org(ctx: Context, org_id: str | None = None) -> dict:
        """List the organizations you can work in, or select one.

        Call with no arguments to list them. Call with org_id to select one;
        every data tool then acts on that org until you select another.
        """
        result = await gw.select_org(_session_key(ctx), org_id)
        if "selected" in result and org_id and not result.get("error"):
            result["playbooks"] = [{"name": p.name, "description": p.description} for p in playbooks.values()]
        return result

    @mcp.tool()
    async def health_check(ctx: Context) -> dict:
        """Gateway and backend health, login state and the selected org."""
        return await gw.status(_session_key(ctx))

    # --- playbooks (no auth: static, non-tenant content) -----------------

    @mcp.tool()
    def list_playbooks() -> list[dict]:
        """Names and one-line descriptions of step-by-step playbooks for complex requests."""
        return [{"name": p.name, "description": p.description} for p in playbooks.values()]

    @mcp.tool()
    def load_playbook(name: str) -> dict:
        """Load the full instructions of one playbook by name."""
        book = playbooks.get(name)
        if book is None:
            return error("NOT_FOUND", f"No playbook '{name}'", available=sorted(playbooks))
        return {"name": book.name, "instructions": book.body}

    # --- data tools: all through the single choke point ------------------

    @mcp.tool()
    async def list_datasets(ctx: Context) -> dict:
        """List datasets in the selected org with row counts and PII column counts."""
        return await gw.call_tool(_session_key(ctx), "list_datasets", {})

    @mcp.tool()
    async def describe_dataset(ctx: Context, dataset: str, pii_only: bool = False) -> dict:
        """Columns, types and PII flags for one dataset. Set pii_only to list only PII columns."""
        return await gw.call_tool(_session_key(ctx), "describe_dataset", {"dataset": dataset, "pii_only": pii_only})

    @mcp.tool()
    async def column_stats(ctx: Context, dataset: str, columns: list[str]) -> dict:
        """Aggregate statistics for up to 10 columns: null rate, distinct count, min/max/mean.

        Never returns sample values, so it is safe on PII columns.
        """
        return await gw.call_tool(_session_key(ctx), "column_stats", {"dataset": dataset, "columns": columns})

    @mcp.tool()
    async def pipeline_health(
        ctx: Context,
        status: Literal["healthy", "degraded", "failing", "unknown"] | None = None,
        limit: int | None = None,
    ) -> dict:
        """Health verdict for each data pipeline, worst first, with reasons.

        `unknown` means there is no run data. It is not the same as healthy.
        """
        return await gw.call_tool(_session_key(ctx), "pipeline_health", {"status": status, "limit": limit})

    @mcp.tool()
    async def pipeline_runs(ctx: Context, pipeline_id: str, limit: int | None = None) -> dict:
        """Recent runs of one pipeline, newest first. Get ids from pipeline_health."""
        return await gw.call_tool(_session_key(ctx), "pipeline_runs", {"pipeline_id": pipeline_id, "limit": limit})

    return mcp
