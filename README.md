# mcp-tenant-gateway

An [MCP](https://modelcontextprotocol.io) server that lets an AI assistant query a
multi-tenant data platform safely. It puts per-session authentication, explicit org
selection and org-scoped RBAC in front of a FastAPI backend.

The data is mocked: two datasets and five pipelines per org, generated deterministically.
The data isn't the point of the project. The point is the access-control layer you need
before an LLM can be pointed at tenant data.

## The problem

An LLM client calling tools on behalf of a user creates three risks that a normal API
client doesn't:

- **The model picks the arguments.** If a tool takes `org_id`, a prompt can talk the
  model into querying a tenant the user never chose.
- **Sessions aren't stable.** MCP clients reconnect, and replicas share no memory, so
  "the org this session selected" can't live only in process memory.
- **Access changes mid-conversation.** A user who loses access to an org at minute 5
  must not keep querying it until minute 60.

## Architecture

```mermaid
flowchart LR
    C[MCP client<br/>Claude, an IDE, etc.] -- MCP: stdio or streamable HTTP --> G
    subgraph G[Gateway: python -m gateway]
        T[Tool wrappers<br/>no org_id arguments] --> P[call_tool:<br/>the single choke point]
    end
    P -- "Bearer token + org_id from session" --> B
    subgraph B[Tenant API: python -m backend]
        A[JWT check] --> R[Org-scoped RBAC<br/>every request] --> E[Config-driven<br/>tool engine] --> S[(Data sources)]
        L[(Org lock store<br/>Redis or in-memory)]
    end
```

Every data tool goes through one function, `Gateway.call_tool`, which checks these in order:

1. **Authenticated.** Logs in on first use. On a 401 it logs in again and retries once.
2. **Org selected.** Checks the local session first, then the user's shared lock in the backend.
3. **Lock still valid.** Re-checks the selected org against live grants at most every 60s,
   and fails closed if that check can't run.
4. **Proxied.** Sends `org_id` from the session, never from tool arguments.

The backend then authorizes that `org_id` against the caller's grants again, on every
request. The gateway's lock is a convenience, not an authority.

## Tools

| Tool | Needs | What it does |
|---|---|---|
| `select_org` | login | No args: list selectable orgs. With `org_id`: lock the session to it |
| `list_datasets` | `catalog` | Datasets with row counts and PII column counts |
| `describe_dataset` | `catalog` | Columns, types and PII flags |
| `column_stats` | `catalog` | Null rate, distinct count, min/max/mean. Never sample values |
| `pipeline_health` | `pipelines` | Verdict per pipeline (failing, degraded, unknown, healthy) with reasons |
| `pipeline_runs` | `pipelines` | Recent runs of one pipeline |
| `list_playbooks` / `load_playbook` | none | Multi-step recipes the model loads on demand |
| `health_check` | none | Gateway, backend and session state |

## Run it

```bash
python -m venv .venv && source .venv/bin/activate
```

```bash
pip install -e ".[dev]"
```

Start the backend:

```bash
python -m backend
```

Connect the gateway to Claude Desktop or Claude Code over stdio. Add this to the client's MCP config:

```json
{
  "mcpServers": {
    "tenant-gateway": {
      "command": "/path/to/.venv/bin/python",
      "args": ["-m", "gateway"],
      "cwd": "/path/to/mcp-tenant-gateway",
      "env": { "GATEWAY_USERNAME": "alice", "GATEWAY_PASSWORD": "alice-demo" }
    }
  }
}
```

Or run everything, including Redis and two gateway replicas, with Docker:

```bash
docker compose up --build
```

### Demo users

| User | Grants | Shows |
|---|---|---|
| `alice` | `acme`, `acme-eu`, `acme-us`: catalog + pipelines | Family admin |
| `bob` | `acme-eu`: catalog only | Child-org access, product gating |
| `carol` | `globex`: catalog + pipelines | A different tenant, invisible from the `acme` gateway |

### A two-minute live demo

1. Ask the assistant "which of my pipelines are broken?" It is told to select an org
   first, calls `select_org`, then follows the `triage-failing-pipelines` playbook.
2. Revoke access while the conversation is open:

   ```bash
   curl -X POST localhost:4200/admin/revoke -H 'content-type: application/json' -d '{"username":"alice","org_id":"acme"}'
   ```

3. Ask again. The backend refuses at once (`FORBIDDEN`), the gateway revalidates, clears
   the lock for every replica and tells the model to pick another org (`ORG_ACCESS_REVOKED`).

## Tests

```bash
pytest --cov=backend --cov=gateway
```

52 tests, about 90% coverage, no network. The gateway talks to the backend through
httpx's in-process ASGI transport, and the MCP layer is tested through a real MCP client.
Each test name states the property it protects, for example
`test_revalidation_fails_closed_when_access_check_is_unreachable` and
`test_losing_one_product_does_not_remove_org_membership`.

## Layout

```
backend/            Tenant API (FastAPI)
  app.py            routes; every tool route authorizes the requested org
  auth.py           JWT issue and verify
  rbac.py           grant resolution with a TTL cache; require_org_access
  engine.py         config-driven tools: param validation + response allowlist
  tool_configs/     one JSON file per tool
  lock_store.py     org lock persistence (Redis or in-memory)
  directory.py      mock identity directory (orgs, users, grants)
  sources.py        mock data sources
gateway/            MCP server
  core.py           sessions, auth, org lock, the call_tool choke point
  server.py         MCP tool wrappers (thin)
  playbooks.py      markdown playbook loader
playbooks/          the playbooks themselves
docs/DESIGN.md      design decisions and trade-offs
```

See [docs/DESIGN.md](docs/DESIGN.md) for why it is built this way and what a production
version would change.
