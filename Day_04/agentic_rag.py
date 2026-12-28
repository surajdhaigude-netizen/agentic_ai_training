from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from context_packer import EvidenceChunk, pack_context
from memory_store import TieredMemoryStore

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SERVER_PATH = BASE_DIR.parent / "Day_03" / "server.py"
DEFAULT_PYTHON_BIN = os.getenv("MCP_PYTHON", sys.executable)
DEFAULT_DOCS_DIR = BASE_DIR.parent / "Day_03" / "docs"
DEFAULT_STATE_PATH = BASE_DIR / ".state" / "memory.json"

STOPWORDS = {
    "the", "and", "for", "with", "what", "when", "where", "which",
    "how", "are", "is", "our", "of", "in", "on", "to", "a", "an",
}

TICKET_SQL_QUERY = (
    "SELECT t.ticket_id, t.status, t.priority, t.subject, "
    "c.customer_id, c.name AS customer_name, c.tier "
    "FROM tickets t "
    "LEFT JOIN customers c ON c.customer_id = t.customer_id "
    "ORDER BY t.ticket_id LIMIT 25"
)


@dataclass(frozen=True)
class RagResult:
    status: str
    retrieval_mode: str
    queries_used: list[str]
    telemetry: dict[str, int]
    gaps: list[str]
    packed_context: str

    def format_output(self) -> str:
        gaps_text = "\n".join(f"- {g}" for g in self.gaps) if self.gaps else "- none detected"
        queries_text = ", ".join(repr(q) for q in self.queries_used)
        return (
            f"{self.packed_context}\n\n"
            f"RETRIEVAL_MODE: {self.retrieval_mode}\n"
            f"RAG_STATUS: {self.status}\n"
            f"QUERIES_USED: [{queries_text}]\n"
            f"TELEMETRY: {self.telemetry}\n"
            f"EVIDENCE_GAPS:\n{gaps_text}"
        )


def _tokenize(text: str) -> set[str]:
    tokens = {t.lower() for t in re.findall(r"[a-zA-Z0-9_-]{2,}", text)}
    return {t for t in tokens if t not in STOPWORDS}


def _score_text(query_terms: set[str], text: str, *, base_floor: float = 0.0) -> float:
    doc_terms = _tokenize(text)
    overlap = len(query_terms & doc_terms)
    score = overlap / max(len(query_terms), 1) if query_terms else 0.0
    lower_text = text.lower()
    for term in query_terms:
        if len(term) >= 3 and term in lower_text:
            score = min(1.0, score + 0.08)
    return round(max(score, base_floor), 4)


def _extract_mcp_text(content: list[Any]) -> str:
    parts: list[str] = []
    for item in content:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(text)
        else:
            parts.append(json.dumps(item, default=str))
    return "\n".join(parts).strip()


def _should_query_sql(question: str, *, force_sql: bool) -> bool:
    if force_sql:
        return True
    lower = question.lower()
    return any(
        k in lower
        for k in ("ticket", "tkt-", "customer", "tier", "enterprise", "escalat", "incident", "sla")
    )


def rewrite_queries(question: str, *, max_queries: int = 3) -> list[str]:
    """Generate bounded query variants to improve recall without blowing up loops."""
    cleaned = " ".join(question.strip().split())
    variants: list[str] = [cleaned]
    lower = cleaned.lower()

    if any(k in lower for k in ("sla", "refund", "credit", "tier")):
        variants.append("enterprise priority SLA review refund eligibility window")
    if any(k in lower for k in ("ticket", "tkt-", "escalat", "incident", "webhook")):
        variants.append("open tickets customer tier escalation runbook")
    if len(variants) < max_queries and "?" in cleaned:
        variants.append(" ".join(sorted(_tokenize(cleaned))))

    deduped: list[str] = []
    for q in variants:
        if q and q not in deduped:
            deduped.append(q)
    return deduped[:max_queries]


def retrieve_docs_local(
    query: str,
    *,
    docs_dir: Path = DEFAULT_DOCS_DIR,
    top_k: int = 5,
) -> list[EvidenceChunk]:
    """Fallback local retriever when MCP stdio retrieval is unavailable."""
    query_terms = _tokenize(query)
    if not docs_dir.exists():
        return []

    scored: list[EvidenceChunk] = []
    for path in sorted(docs_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in {".md", ".txt"}:
            continue
        raw_text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not raw_text:
            continue
        floor = 0.25 if path.name == "refund-policy.md" else 0.0
        score = _score_text(query_terms, raw_text, base_floor=floor)
        if score > 0:
            scored.append(
                EvidenceChunk(
                    source=f"docs://{path.name}",
                    text=raw_text,
                    score=score,
                    trust="local_fallback",
                )
            )
    scored.sort(key=lambda c: c.score, reverse=True)
    return scored[:top_k]


async def _retrieve_via_mcp(
    queries: list[str],
    *,
    question: str,
    server_path: Path,
    python_bin: str,
    pg_dsn: str | None,
    include_sql: bool,
) -> tuple[list[EvidenceChunk], list[str]]:
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    if pg_dsn:
        env["MCP_PG_DSN"] = pg_dsn

    params = StdioServerParameters(
        command=python_bin,
        args=[str(server_path)],
        env=env,
    )
    query_terms = _tokenize(" ".join([question, *queries]))
    chunks: list[EvidenceChunk] = []
    mcp_notes: list[str] = []

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools_resp = await session.list_tools()
            tool_names = {t.name for t in tools_resp.tools}

            resources_resp = await session.list_resources()
            for res in resources_resp.resources:
                uri = str(res.uri)
                if not uri.startswith("docs://"):
                    continue
                res_data = await session.read_resource(res.uri)
                text = _extract_mcp_text(list(res_data.contents))
                if not text:
                    continue
                floor = 0.25 if uri.endswith("refund-policy.md") else 0.0
                chunks.append(
                    EvidenceChunk(
                        source=uri,
                        text=text,
                        score=_score_text(query_terms, text, base_floor=floor),
                        trust="mcp_resource",
                    )
                )

            if "search_docs" in tool_names:
                for q in queries:
                    try:
                        call_res = await session.call_tool("search_docs", {"query": q})
                        is_err = bool(getattr(call_res, "isError", False))
                        text = _extract_mcp_text(list(call_res.content))
                        if not is_err and text:
                            chunks.append(
                                EvidenceChunk(
                                    source=f"mcp://search_docs?q={q}",
                                    text=text[:1200],
                                    score=_score_text(query_terms, text, base_floor=0.2),
                                    trust="mcp_tool",
                                )
                            )
                    except Exception as exc:  # noqa: BLE001
                        mcp_notes.append(f"search_docs failed for {q!r}: {exc}")

            if include_sql and "query_readonly_sql" in tool_names:
                try:
                    sql_res = await session.call_tool(
                        "query_readonly_sql",
                        {"sql": TICKET_SQL_QUERY},
                    )
                    is_err = bool(getattr(sql_res, "isError", False))
                    sql_text = _extract_mcp_text(list(sql_res.content))
                    if is_err:
                        mcp_notes.append(f"query_readonly_sql rejected: {sql_text or 'error'}")
                    elif sql_text:
                        chunks.append(
                            EvidenceChunk(
                                source="mcp://sql/tickets_customers",
                                text=sql_text[:1600],
                                score=0.75,
                                trust="verified_sql",
                            )
                        )
                except Exception as exc:  # noqa: BLE001
                    mcp_notes.append(f"query_readonly_sql error: {exc}")

    return chunks, mcp_notes


def grade_evidence(question: str, chunks: list[EvidenceChunk]) -> tuple[str, list[str]]:
    """Determine sufficiency status and explicit coverage gaps."""
    q_terms = _tokenize(question)
    gaps: list[str] = []

    if not chunks:
        return "INSUFFICIENT_EVIDENCE", ["No matching documents or SQL rows retrieved."]

    top_score = max(c.score for c in chunks)
    combined_lower = "\n".join(c.text.lower() for c in chunks)

    for term in sorted(q_terms):
        if len(term) >= 3 and term not in combined_lower:
            gaps.append(f"Missing explicit coverage for '{term}' in retrieved evidence.")

    if "sla" in q_terms and not any(k in combined_lower for k in ("minutes", "hours", "uptime", "99.")):
        gaps.append("No numeric SLA response/resolution times or uptime credits found.")

    if "refund" in q_terms and not any(k in combined_lower for k in ("days", "eligible", "prorat", "window")):
        gaps.append("No refund window, eligibility criteria, or credit rules found.")

    if top_score < 0.20:
        status = "INSUFFICIENT_EVIDENCE"
    elif gaps:
        status = "PARTIAL_EVIDENCE"
    else:
        status = "GROUNDED"

    return status, gaps


def run_agentic_rag(
    question: str,
    *,
    server_path: Path = DEFAULT_SERVER_PATH,
    python_bin: str = DEFAULT_PYTHON_BIN,
    pg_dsn: str | None = None,
    docs_dir: Path = DEFAULT_DOCS_DIR,
    state_path: Path = DEFAULT_STATE_PATH,
    max_queries: int = 3,
    max_evidence_chars: int = 2800,
    include_sql: bool | None = None,
    allow_local_fallback: bool = True,
) -> RagResult:
    store = TieredMemoryStore(state_path)
    queries = rewrite_queries(question, max_queries=max_queries)
    use_sql = _should_query_sql(question, force_sql=bool(include_sql)) if include_sql is None else include_sql

    retrieval_mode = "mcp_stdio"
    raw_chunks: list[EvidenceChunk] = []
    mcp_notes: list[str] = []

    try:
        raw_chunks, mcp_notes = asyncio.run(
            _retrieve_via_mcp(
                queries,
                question=question,
                server_path=server_path,
                python_bin=python_bin,
                pg_dsn=pg_dsn,
                include_sql=use_sql,
            )
        )
    except Exception as exc:  # noqa: BLE001
        mcp_notes.append(f"MCP stdio retrieval failed: {exc}")
        if allow_local_fallback:
            retrieval_mode = "local_fallback"
            merged_local: dict[str, EvidenceChunk] = {}
            for q in queries:
                for chunk in retrieve_docs_local(q, docs_dir=docs_dir):
                    prev = merged_local.get(chunk.source)
                    if prev is None or chunk.score > prev.score:
                        merged_local[chunk.source] = chunk
            raw_chunks = list(merged_local.values())
        else:
            retrieval_mode = "mcp_error"

    # Deduplicate by source, keeping highest score.
    merged: dict[str, EvidenceChunk] = {}
    for chunk in raw_chunks:
        prev = merged.get(chunk.source)
        if prev is None or chunk.score > prev.score:
            merged[chunk.source] = chunk
    chunks = sorted(merged.values(), key=lambda c: c.score, reverse=True)

    status, gaps = grade_evidence(question, chunks)
    gaps.extend(mcp_notes)

    for chunk in chunks:
        if chunk.source == "docs://refund-policy.md" and chunk.text:
            store.upsert_semantic(
                key="policy_refund_sla_doc",
                value=chunk.text[:240],
                trust="authoritative_doc",
                source=chunk.source,
            )
        elif chunk.source == "mcp://sql/tickets_customers" and chunk.text:
            store.upsert_semantic(
                key="tickets_snapshot",
                value=chunk.text[:240],
                trust="verified_sql",
                source=chunk.source,
            )

    semantic_facts = [
        f"{rec.key}: {rec.value} [trust={rec.trust}, src={rec.source}]"
        for rec in store.ranked_semantic()
    ]
    episodic_notes = [rec.value for rec in store.episodic[-3:]]

    packed, telemetry = pack_context(
        question=question,
        semantic_facts=semantic_facts,
        episodic_notes=episodic_notes,
        chunks=chunks,
        max_evidence_chars=max_evidence_chars,
    )

    episode_summary = (
        f"[{retrieval_mode}] {status} for {question!r} "
        f"(queries={len(queries)}, chunks={len(chunks)}, gaps={len(gaps)})"
    )
    store.append_episode(episode_summary, source="agentic_rag.py")

    return RagResult(
        status=status,
        retrieval_mode=retrieval_mode,
        queries_used=queries,
        telemetry=telemetry,
        gaps=gaps,
        packed_context=packed,
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Day 4 Agentic RAG backed by Day 3 MCP stdio.")
    parser.add_argument(
        "question",
        nargs="*",
        default=["What is our SLA policy and which open tickets are enterprise?"],
    )
    parser.add_argument("--server", type=Path, default=DEFAULT_SERVER_PATH)
    parser.add_argument("--python", dest="python_bin", default=DEFAULT_PYTHON_BIN)
    parser.add_argument("--pg-dsn", default=os.getenv("MCP_PG_DSN"))
    parser.add_argument("--docs-dir", type=Path, default=DEFAULT_DOCS_DIR)
    parser.add_argument("--state-path", type=Path, default=DEFAULT_STATE_PATH)
    parser.add_argument("--max-queries", type=int, default=3)
    parser.add_argument("--max-evidence-chars", type=int, default=2800)
    parser.add_argument("--include-sql", action="store_true", default=None)
    parser.add_argument("--no-sql", dest="include_sql", action="store_false")
    parser.add_argument("--strict-mcp", action="store_true", help="Disable local fallback.")
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    result = run_agentic_rag(
        " ".join(args.question),
        server_path=args.server,
        python_bin=args.python_bin,
        pg_dsn=args.pg_dsn,
        docs_dir=args.docs_dir,
        state_path=args.state_path,
        max_queries=args.max_queries,
        max_evidence_chars=args.max_evidence_chars,
        include_sql=args.include_sql,
        allow_local_fallback=not args.strict_mcp,
    )
    print(result.format_output())