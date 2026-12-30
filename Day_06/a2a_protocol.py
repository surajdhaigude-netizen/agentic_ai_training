from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal
import uuid

TaskState = Literal["submitted", "working", "completed", "failed", "halted"]


@dataclass(frozen=True)
class AgentCard:
    name: str
    description: str
    skill: str
    endpoint: str
    auth_scheme: str = "bearer-task-scoped"


@dataclass
class A2ATask:
    task_id: str
    sender: str
    recipient: str
    skill: str
    input_payload: dict[str, Any]
    state: TaskState = "submitted"
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None

    @classmethod
    def create(cls, sender: str, recipient: str, skill: str, payload: dict[str, Any]) -> "A2ATask":
        return cls(
            task_id=f"task-{uuid.uuid4().hex[:8]}",
            sender=sender,
            recipient=recipient,
            skill=skill,
            input_payload=payload,
        )


REGISTRY: dict[str, AgentCard] = {
    "search": AgentCard(
        name="search-subagent",
        description="Parallel web/MCP evidence gatherer.",
        skill="search_evidence",
        endpoint="a2a://local/agents/search",
    ),
    "analysis": AgentCard(
        name="analysis-subagent",
        description="Cross-checks claims, scores confidence, flags contradictions.",
        skill="analyze_conflicts",
        endpoint="a2a://local/agents/analysis",
    ),
    "writer": AgentCard(
        name="writer-subagent",
        description="Produces cited brief with explicit gaps and caveats.",
        skill="draft_report",
        endpoint="a2a://local/agents/writer",
    ),
}