from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from a2a_protocol import REGISTRY, A2ATask
from agents import SearchProvider, default_mock_search, run_analysis, run_search_parallel, run_writer
from budgets import BudgetPolicy, CostLedger
from loop_guard import LoopGuard


@dataclass
class ResearchRunResult:
    status: str  # "completed" | "halted"
    halt_reason: str | None
    report_markdown: str
    conflicts: list[dict[str, Any]]
    tasks: list[dict[str, Any]]
    cost_summary: dict[str, Any]
    audit_events: list[str] = field(default_factory=list)


def run_research_pipeline(
    topic: str,
    queries: list[str],
    *,
    policy: BudgetPolicy = BudgetPolicy(),
    model: str = "mock-local",
    provider: SearchProvider = default_mock_search,
    force_repeat_search: bool = False,
) -> ResearchRunResult:
    ledger = CostLedger(policy=policy)
    guard = LoopGuard(max_repeats=1)
    audit: list[str] = []
    task_records: list[dict[str, Any]] = []

    def _check_halt(stage: str) -> str | None:
        cap_err = ledger.check_cap()
        if cap_err:
            audit.append(f"HALT@{stage}: {cap_err}")
            return cap_err
        return None

    # 1. Search (parallel A2A delegation)
    search_payload = {"queries": queries}
    loop_err = guard.check_and_record("search", search_payload)
    if loop_err:
        return ResearchRunResult("halted", loop_err, "", [], task_records, _ledger_dict(ledger), audit)

    search_task = A2ATask.create("orchestrator", REGISTRY["search"].name, REGISTRY["search"].skill, search_payload)
    run_search_parallel(search_task, ledger, model=model, provider=provider, max_workers=policy.max_parallel_searches)
    task_records.append({"task_id": search_task.task_id, "agent": "search", "state": search_task.state})

    if force_repeat_search:
        # Deliberate loop-injection drill for verifying loop_guard catches identical retries
        dup_err = guard.check_and_record("search", search_payload)
        if dup_err:
            audit.append(f"HALT@search_retry: {dup_err}")
            return ResearchRunResult("halted", dup_err, "", [], task_records, _ledger_dict(ledger), audit)

    if halt := _check_halt("search"):
        return ResearchRunResult("halted", halt, "", [], task_records, _ledger_dict(ledger), audit)

    evidence = search_task.artifacts[-1]["evidence"]

    # 2. Analysis (conflict detection)
    analysis_payload = {"evidence_ids": [e["source"] for e in evidence]}
    if loop_err := guard.check_and_record("analysis", analysis_payload):
        return ResearchRunResult("halted", loop_err, "", [], task_records, _ledger_dict(ledger), audit)

    analysis_task = A2ATask.create(
        "orchestrator",
        REGISTRY["analysis"].name,
        REGISTRY["analysis"].skill,
        {"evidence": evidence},
    )
    run_analysis(analysis_task, ledger, model=model)
    task_records.append({"task_id": analysis_task.task_id, "agent": "analysis", "state": analysis_task.state})

    if halt := _check_halt("analysis"):
        return ResearchRunResult("halted", halt, "", [], task_records, _ledger_dict(ledger), audit)

    analysis_art = analysis_task.artifacts[-1]
    conflicts = analysis_art["conflicts"]

    # 3. Writer
    writer_payload = {"topic": topic, "conflict_count": len(conflicts)}
    if loop_err := guard.check_and_record("writer", writer_payload):
        return ResearchRunResult("halted", loop_err, "", conflicts, task_records, _ledger_dict(ledger), audit)

    writer_task = A2ATask.create(
        "orchestrator",
        REGISTRY["writer"].name,
        REGISTRY["writer"].skill,
        {"topic": topic, "evidence": evidence, "conflicts": conflicts},
    )
    run_writer(writer_task, ledger, model=model)
    task_records.append({"task_id": writer_task.task_id, "agent": "writer", "state": writer_task.state})

    if halt := _check_halt("writer"):
        return ResearchRunResult("halted", halt, "", conflicts, task_records, _ledger_dict(ledger), audit)

    report = writer_task.artifacts[-1]["markdown"]
    return ResearchRunResult("completed", None, report, conflicts, task_records, _ledger_dict(ledger), audit)


def _ledger_dict(ledger: CostLedger) -> dict[str, Any]:
    return {
        "steps": ledger.steps,
        "input_tokens": ledger.input_tokens,
        "output_tokens": ledger.output_tokens,
        "total_tokens": ledger.input_tokens + ledger.output_tokens,
        "cost_usd": round(ledger.cost_usd, 6),
        "by_agent": ledger.by_agent,
    }