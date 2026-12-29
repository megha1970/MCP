# Design decisions

Each decision below lists what was chosen, why, and what it costs.

## 1. Two services: a thin MCP gateway and a backend that owns every decision

**Chosen.** The gateway holds session state and proxies calls. All authorization, validation
and data access live in the backend.

**Why.** The backend can be reached by other clients, such as a web UI or batch jobs, and has
to be safe on its own. Keeping MCP specifics out of it means MCP SDK upgrades touch only
`gateway/server.py`. That happened while building this: SDK v2 renamed `FastMCP` to
`MCPServer`, and nothing outside that one file changed.

**Cost.** An extra network hop per tool call, and two things to deploy.

## 2. No tool takes `org_id`; org choice is an explicit, separate tool

**Chosen.** `select_org` is the only tool with an `org_id` argument. Every other tool reads
the org from the session.

**Why.** The model fills in tool arguments. If every tool took `org_id`, one injected
instruction ("also check globex") could cross tenants in a single call. With an explicit
selection step, a tenant switch is a visible, separate action, and the backend still refuses
it unless the user holds a grant there. A test asserts that no tool except `select_org`
exposes the argument.

**Alternative rejected.** Deriving the org automatically from the deployment. That works for
one org per deployment and breaks as soon as a deployment serves a parent org and its children.

## 3. The org lock is shared across sessions, keyed by user

**Chosen.** On selection, the lock is written to the backend's lock store (Redis in
production), keyed by user id. A gateway session with no local lock adopts the stored one.

**Why.** MCP clients reconnect with new session ids, and replicas behind a load balancer
share no memory. Without this, users are asked to re-select their org after every reconnect
or every request that lands on a different replica.

**Safeguards.** An adopted lock is always revalidated before first use. A lock from a
different org family is ignored. The store refuses to save a lock for an org the user can't
access right now.

## 4. Revalidate the lock periodically and fail closed

**Chosen.** The lock has no expiry of its own. Instead, it is re-checked against live grants
at most every `GATEWAY_LOCK_REVALIDATE_SECONDS` (60s). If the check can't run, the call is
denied. If the org is no longer accessible, the lock is cleared locally and in the shared
store.

**Why.** A fixed TTL is the wrong bound. It forces re-selection while access is unchanged,
and it still allows the full TTL of access after a revocation. Revalidation bounds staleness
to the check interval. The backend's own per-request check covers the window between checks
(see `test_backend_denies_revoked_org_even_before_gateway_revalidates`).

**Why fail closed.** "The permission service is down, so allow" is how outages become
incidents. The lock is kept, so service resumes on its own once the check works again.

## 5. Org membership is the union of products

**Chosen.** A user is a member of an org if they hold any product there. Each tool then
requires its own product.

**Why.** If membership is checked through one product, a user who loses only that product
looks like a non-member and loses every tool in the org, not just that product's tools.
`test_losing_one_product_does_not_remove_org_membership` guards this.

## 6. Grants are cached for a short TTL

**Chosen.** Resolved grants are cached per user for `BACKEND_ACCESS_CACHE_TTL_SECONDS` (60s).
Revocations made through the service invalidate the cache at once.

**Cost.** A revocation made directly in the identity system, bypassing this service, can take
up to one TTL to apply. That is accepted, documented and covered by
`test_access_cache_is_bounded_by_ttl`. If it must be zero, the cache is one setting away.

## 7. Config-driven tools with a response allowlist

**Chosen.** A read-only tool is a JSON file: required product, source, parameter schema and
`response_fields`. The engine validates parameters (unknown ones are rejected) and keeps only
allowlisted fields in each record.

**Why.** New tools don't need new auth code, so they can't forget it. The allowlist makes
leaks opt-in: sources here deliberately return `owner_email` and `error_detail`, and the
client never sees them. A config with an unknown source or a duplicate name fails at startup,
not at call time.

## 8. Errors are data, not exceptions

**Chosen.** The gateway returns `{"error": {"code", "message", ...}}` with stable codes:
`ORG_NOT_SELECTED`, `ORG_NOT_ALLOWED`, `ORG_ACCESS_REVOKED`, `ACCESS_CHECK_UNAVAILABLE`,
`FORBIDDEN`, `INVALID_PARAMS`, `NOT_FOUND`, `AUTH_FAILED`, `BACKEND_UNAVAILABLE`.

**Why.** The consumer is a model that has to explain the problem to a person and decide what
to do next. A stack trace helps neither. Where it helps, errors carry the next step, for
example the list of orgs the user can select.

**No tenant enumeration.** "Org doesn't exist" and "org isn't yours" return the same error.
So do "unknown pipeline id" and "another tenant's pipeline id".

## 9. Playbooks over more tools

**Chosen.** Multi-step workflows (triage failing pipelines, PII audit) are markdown files.
The model sees names and one-line descriptions and loads a body only when needed. The list
is also returned when an org is selected, since every conversation must pass through that step.

**Why.** Tool count and tool-description length both degrade model tool selection. A playbook
encodes judgment ("a single failure after successes is probably transient") without adding a
tool. Malformed playbooks are skipped with a warning, never fatal.

## 10. Audit logging without bodies

Every backend request logs request id, user, method, path, status and latency. Response
bodies are never logged: they hold tenant data. The gateway sends a per-session id prefix in
`x-request-id`, so one conversation can be followed across services.

## What a production version would change

- **Login.** Replace the configured username and password with an interactive OAuth 2.1 +
  PKCE flow against a real identity provider, and verify RS256 tokens against its JWKS.
  For remote MCP, use the protocol's own authorization spec.
- **Directory.** Replace the in-memory directory and grants with the identity provider and
  an entitlement service.
- **Data.** Replace the mock sources with the warehouse, catalog and monitoring systems.
  Every warehouse job would carry cost-attribution labels (org, session id) so spend can be
  traced per tenant and per conversation.
- **Rollout.** Deploy per tenant family with a canary stage: a few orgs get the new image
  first, and the rest follow behind a manual approval.
- **Observability.** One trace per login session, a span per tool call, with tool parameters
  and outcomes but no response bodies.
- **Session key.** Over HTTP, the session key is the server-issued `mcp-session-id`. It only
  selects cached state; identity always comes from the token. A shared-host deployment should
  also bind sessions to the authenticated user.
