# Day 3 — Internal Docs & Postgres MCP Server

Exposes path-scoped documentation (`docs/`) and read-only SQL access over the Model Context Protocol (MCP).

## Deliverables
- `server.py` — MCP server (`stdio` transport), `docs://` resources, `search_docs`, `query_readonly_sql`, and `incident_triage` prompt.
- `PERMISSIONS.md` — Trust boundaries, scopes, DB/filesystem hardening, and OAuth/remote notes.
- `docs/` — Runbooks and policy docs indexed by `search_docs` and `docs://` resources.
- `mcp_client_bridge.py` — Client bridge connecting your Day 2 Claude agent loop to `docs-pg` over `stdio`.

## Register with Claude Code (`stdio`)
Pin the `.venv` interpreter explicitly so MCP and DB dependencies resolve cleanly:

```bash
claude mcp remove docs-pg || true
claude mcp add --transport stdio docs-pg -- \
  /home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python \
  /home/surajks1038/Desktop/agentic_ai/Day_03/server.py