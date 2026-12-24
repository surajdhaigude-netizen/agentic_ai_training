# Permission Model — Internal Postgres & Docs MCP Server

## 1. Purpose & Trust Boundaries
This server exposes internal documentation (`docs/`) and a Postgres database over MCP. **Prompts are never treated as security controls.** Every boundary below is enforced outside the LLM:

- **Host boundary:** Claude Code, Claude Desktop, or custom agent SDK runners own user consent and approval prompts.
- **Client–server isolation:** Each MCP client maps 1:1 to this server and cannot read other servers' credentials or full host chat state.
- **Untrusted content boundary:** Markdown/runbook files in `docs/` are treated as untrusted data (potential prompt injection) and cannot escalate DB privileges.

## 2. Transports & Authentication Posture
- **Local development (`stdio`):** Runs as a local child process under the OS user. Secrets come from environment variables/secret managers (never committed `.env`). Debug logs go strictly to `stderr` so `stdout` JSON-RPC framing is never corrupted.
- **Remote / shared (`Streamable HTTP`):**
  - Require TLS and authenticate callers via **OAuth 2.1 / OIDC** (token validation at the resource server; no static shared admin keys).
  - Enforce audience/resource binding (`resource` / `aud`) and issuer validation (`iss`) so tokens cannot be replayed across servers.
  - Do **not** passthrough client tokens blindly to downstream services.
  - Bind local dev listeners to `127.0.0.1` and validate `Origin` headers.

## 3. Scope & Primitive Matrix
| Primitive | Name | Required Scope | Access Mode | Server-Side Guardrails |
| :--- | :--- | :--- | :--- | :--- |
| Resource | `docs://<path>` | `docs:read` | Read-only | Canonicalize path; reject escapes outside `DOCS_ROOT`; size cap |
| Tool | `search_docs` | `docs:read` | Read-only | Query inside `DOCS_ROOT` only; bounded snippet count/chars |
| Resource | `pg://schema/public` | `db:readonly` | Read-only | Metadata allowlist (no secrets/auth tables) |
| Tool | `query_readonly_sql` | `db:readonly` | Read-only | Dedicated RO role, read-only tx, statement timeout, `LIMIT` cap |

## 4. Database Hardening (Postgres)
- **Dedicated role:** Connect using a least-privilege role (`CONNECT`, `USAGE` on allowed schema, `SELECT` only; no `INSERT`/`UPDATE`/`DELETE`/DDL/superuser).
- **Session & query controls:** Force `READ ONLY` transactions, set a short `statement_timeout` (e.g., `3s`–`5s`), and enforce a hard row/output cap before returning to the client.
- **Statement filtering:** Reject multi-statement strings and non-read queries before execution (defense in depth alongside DB grants).
- **Tenant scoping (multi-user):** Bind `tenant_id` / row-level security (RLS) from the verified auth context—never trust a `tenant_id` argument supplied by the model.

## 5. Filesystem Hardening (`docs/`)
- Resolve paths with `Path.resolve()` and verify `resolved.is_relative_to(DOCS_ROOT)` to block `../` traversal and symlink escapes.
- Enforce an allowlisted extension set (e.g., `.md`, `.txt`) and maximum file byte size.

## 6. Auditability & Known Limitations
- **Audit logging:** Log `(timestamp, transport, caller_subject/client, scopes, primitive, status, duration_ms)` without logging raw secrets or PII dumps.
- **Known limits:**
  - `stdio` lacks per-user OAuth identity; do not expose it over shared network bridges.
  - Read-only SQL checks cannot fully stop expensive unindexed scans without DB-level timeouts and resource limits.
  - Prompt injection inside docs can still trick the model into summarizing wrong policies or asking the user for risky actions—keep Host confirmation enabled.