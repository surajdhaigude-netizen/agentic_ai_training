from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import sqlite3
from typing import Any

from mcp.server import MCPServer  # v2 SDK; use `from mcp.server.fastmcp import FastMCP` on v1

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("day03-mcp")

BASE_DIR = Path(__file__).resolve().parent
DOCS_ROOT = (BASE_DIR / "docs").resolve()
MAX_DOC_BYTES = 64_000
MAX_SQL_ROWS = 50
ALLOWED_EXTS = {".md", ".txt"}

DATABASE_URL = os.getenv("MCP_PG_DSN", "")
SQLITE_FALLBACK = BASE_DIR / "demo_readonly.sqlite"

mcp = MCPServer("internal-docs-postgres")

_FORBIDDEN_SQL = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|call|do|vacuum|analyze|attach|detach|pragma)\b",
    re.IGNORECASE,
)


def _resolve_doc_path(rel_path: str) -> Path:
    cleaned = rel_path.lstrip("/")
    target = (DOCS_ROOT / cleaned).resolve()
    if not target.is_relative_to(DOCS_ROOT):
        raise ValueError("Path escapes DOCS_ROOT.")
    if not target.is_file() or target.suffix.lower() not in ALLOWED_EXTS:
        raise FileNotFoundError(f"Document not found or unsupported type: {rel_path}")
    return target


def _ensure_demo_sqlite() -> Path:
    if SQLITE_FALLBACK.exists():
        return SQLITE_FALLBACK
    conn = sqlite3.connect(SQLITE_FALLBACK)
    try:
        conn.executescript(
            """
            CREATE TABLE customers (customer_id TEXT PRIMARY KEY, name TEXT, tier TEXT);
            CREATE TABLE tickets (ticket_id TEXT PRIMARY KEY, customer_id TEXT, status TEXT, priority TEXT, subject TEXT);
            INSERT INTO customers VALUES
              ('CUST-101', 'Acme Logistics', 'enterprise'),
              ('CUST-102', 'Northwind Retail', 'growth');
            INSERT INTO tickets VALUES
              ('TKT-501', 'CUST-101', 'open', 'high', 'Webhook delivery retries timing out'),
              ('TKT-502', 'CUST-101', 'pending', 'medium', 'Invoice PDF shows stale GSTIN'),
              ('TKT-503', 'CUST-102', 'open', 'urgent', 'SSO SAML assertion rejected');
            """
        )
        conn.commit()
    finally:
        conn.close()
    return SQLITE_FALLBACK


def _validate_readonly_sql(sql: str) -> str:
    stmt = sql.strip().rstrip(";").strip()
    if not stmt:
        raise ValueError("SQL query cannot be empty.")
    if ";" in stmt:
        raise ValueError("Multi-statement SQL is not allowed.")
    if not re.match(r"^(select|with)\b", stmt, re.IGNORECASE):
        raise ValueError("Only read-only SELECT or CTE (WITH) queries are allowed.")
    if _FORBIDDEN_SQL.search(stmt):
        raise ValueError("Forbidden SQL keyword detected.")
    return stmt


def _run_readonly_query(sql: str, limit: int) -> dict[str, Any]:
    stmt = _validate_readonly_sql(sql)
    bounded_limit = max(1, min(limit, MAX_SQL_ROWS))
    wrapped = f"SELECT * FROM ({stmt}) AS _q LIMIT {bounded_limit}"

    if DATABASE_URL:
        try:
            import psycopg  # type: ignore
        except ImportError as exc:
            raise RuntimeError("Install psycopg[binary] to query Postgres via MCP_PG_DSN.") from exc

        with psycopg.connect(DATABASE_URL) as conn:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute("SET LOCAL statement_timeout = '3000ms'")
                cur.execute(wrapped)
                cols = [d.name for d in cur.description or []]
                rows = cur.fetchall()
        return {"backend": "postgres", "columns": cols, "rows": rows, "row_count": len(rows)}

    db_path = _ensure_demo_sqlite()
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        cur = conn.execute(wrapped)
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchall()
    finally:
        conn.close()
    return {"backend": "sqlite-readonly-fallback", "columns": cols, "rows": rows, "row_count": len(rows)}


@mcp.resource("docs://list")
def list_docs() -> str:
    """List available markdown/text runbooks inside docs/."""
    DOCS_ROOT.mkdir(parents=True, exist_ok=True)
    files = sorted(
        str(p.relative_to(DOCS_ROOT))
        for p in DOCS_ROOT.rglob("*")
        if p.is_file() and p.suffix.lower() in ALLOWED_EXTS
    )
    return json.dumps({"docs": files}, indent=2)


@mcp.resource("docs://{+path}")
def read_doc(path: str) -> str:
    """Read a single document from docs/ safely."""
    target = _resolve_doc_path(path)
    data = target.read_bytes()[:MAX_DOC_BYTES]
    return data.decode("utf-8", errors="replace")


@mcp.resource("pg://schema/public")
def pg_schema_summary() -> str:
    """Expose safe read-only table/column metadata."""
    if DATABASE_URL:
        try:
            import psycopg  # type: ignore

            sql = (
                "SELECT table_name, column_name, data_type "
                "FROM information_schema.columns WHERE table_schema = 'public' "
                "ORDER BY table_name, ordinal_position LIMIT 200"
            )
            with psycopg.connect(DATABASE_URL) as conn:
                with conn.cursor() as cur:
                    cur.execute("SET TRANSACTION READ ONLY")
                    cur.execute(sql)
                    rows = cur.fetchall()
            return json.dumps({"backend": "postgres", "columns": rows}, indent=2)
        except Exception as exc:
            logger.warning("Schema lookup fallback: %s", exc)

    return json.dumps(
        {
            "backend": "sqlite-readonly-fallback",
            "tables": {
                "customers": ["customer_id", "name", "tier"],
                "tickets": ["ticket_id", "customer_id", "status", "priority", "subject"],
            },
        },
        indent=2,
    )


@mcp.tool()
def search_docs(query: str, max_results: int = 5) -> dict[str, Any]:
    """Search docs/ for matching lines without leaving DOCS_ROOT."""
    DOCS_ROOT.mkdir(parents=True, exist_ok=True)
    q = query.strip().lower()
    if not q:
        return {"matches": []}
    cap = max(1, min(max_results, 20))
    matches: list[dict[str, Any]] = []
    for path in sorted(DOCS_ROOT.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in ALLOWED_EXTS:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for idx, line in enumerate(text.splitlines(), start=1):
            if q in line.lower():
                matches.append(
                    {
                        "doc": str(path.relative_to(DOCS_ROOT)),
                        "line": idx,
                        "snippet": line[:240],
                    }
                )
                if len(matches) >= cap:
                    return {"query": query, "matches": matches}
    return {"query": query, "matches": matches}


@mcp.tool()
def query_readonly_sql(sql: str, limit: int = 20) -> dict[str, Any]:
    """Execute a bounded read-only SELECT/WITH query against Postgres (or local RO fallback)."""
    return _run_readonly_query(sql, limit)


@mcp.prompt()
def incident_triage(ticket_id: str) -> str:
    """Guided triage prompt referencing docs/ runbooks and read-only DB checks."""
    return (
        f"Triage ticket {ticket_id}: (1) check docs://list for relevant runbooks, "
        f"(2) query_readonly_sql for the ticket and customer tier, "
        f"(3) summarize impact and ask for approval before any write action."
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")