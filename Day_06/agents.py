from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from typing import Any, Callable

from a2a_protocol import A2ATask
from budgets import CostLedger

SearchProvider = Callable[[str], list[dict[str, str]]]


def default_mock_search(query: str) -> list[dict[str, str]]:
    """Deterministic offline source adapter so cost/loop/conflict tests run without network."""
    q = query.lower()
    if "conflict" in q or "latency" in q:
        return [
            {
                "source": "doc://bench-a",
                "claim": "Supervisor topology adds ~25-40% token overhead from routing/translation turns.",
            },
            {
                "source": "doc://bench-b",
                "claim": "Swarm/handoff can reduce supervisor translation overhead when direct user replies are allowed.",
            },
        ]
    return [
        {
            "source": "a2a://spec-v1",
            "claim": "A2A standardizes agent discovery via Agent Cards and task/artifact delegation alongside MCP tools.",
        },
        {
            "source": "ops://runbook",
            "claim": "Hard token/USD caps and loop detectors must sit in the orchestrator, not inside subagent prompts.",
        },
    ]


def run_search_parallel(
    task: A2ATask,
    ledger: CostLedger,
    *,
    model: str = "mock-local",
    provider: SearchProvider = default_mock_search,
    max_workers: int = 3,
) -> A2ATask:
    task.state = "working"
    queries: list[str] = list(task.input_payload.get("queries", []))[:max_workers]

    def _fetch(q: str) -> dict[str, Any]:
        hits = provider(q)
        # Rough token accounting for deterministic budgeting
        in_tok = max(40, len(q) * 4)
        out_tok = max(80, sum(len(h.get("claim", "")) for h in hits) * 2)
        ledger.record("search", model, in_tok, out_tok)
        return {"query": q, "hits": hits}

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(queries) or 1))) as pool:
        results = list(pool.map(_fetch, queries))

    evidence = [hit for r in results for hit in r["hits"]]
    task.artifacts.append({"type": "evidence_bundle", "queries": queries, "evidence": evidence})
    task.state = "completed"
    return task


def run_analysis(task: A2ATask, ledger: CostLedger, *, model: str = "mock-local") -> A2ATask:
    task.state = "working"
    evidence: list[dict[str, str]] = list(task.input_payload.get("evidence", []))
    claims = [e.get("claim", "") for e in evidence]

    conflicts: list[dict[str, str]] = []
    if any("overhead" in c.lower() for c in claims) and any("reduce" in c.lower() for c in claims):
        conflicts.append(
            {
                "topic": "multi_agent_token_overhead",
                "positions": claims,
                "resolution": "Require side-by-side benchmark on target workload before choosing topology.",
            }
        )

    in_tok = 120 + sum(len(c) for c in claims)
    out_tok = 180
    ledger.record("analysis", model, in_tok, out_tok)

    task.artifacts.append(
        {
            "type": "analysis_report",
            "evidence_count": len(evidence),
            "conflicts": conflicts,
            "gaps": [] if evidence else ["No evidence retrieved."],
        }
    )
    task.state = "completed"
    return task


def run_writer(task: A2ATask, ledger: CostLedger, *, model: str = "mock-local") -> A2ATask:
    task.state = "working"
    topic = task.input_payload.get("topic", "")
    evidence = task.input_payload.get("evidence", [])
    conflicts = task.input_payload.get("conflicts", [])

    lines = [f"# Research Brief: {topic}", "", "## Grounded Findings"]
    for item in evidence:
        lines.append(f"- [{item.get('source', 'unknown')}] {item.get('claim', '')}")

    if conflicts:
        lines.append("\n## Conflicting Outputs (Unresolved)")
        for c in conflicts:
            lines.append(f"- **{c['topic']}**: {c['resolution']}")

    lines.append("\n## Cost & Governance Note")
    lines.append("- Enforcement lives in orchestrator budget caps and loop guards, not subagent prompts.")

    in_tok = 150 + len(topic) * 3
    out_tok = 260
    ledger.record("writer", model, in_tok, out_tok)

    task.artifacts.append({"type": "final_report", "markdown": "\n".join(lines)})
    task.state = "completed"
    return task


def default_model_name() -> str:
    return os.getenv("ANTHROPIC_MODEL", "mock-local")