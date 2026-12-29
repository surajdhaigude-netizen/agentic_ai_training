from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Annotated, Any, TypedDict
import uuid

from dotenv import load_dotenv
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt

DAY2_DIR = Path(__file__).resolve().parent.parent / "Day_02"
if str(DAY2_DIR) not in sys.path:
    sys.path.insert(0, str(DAY2_DIR))

from errors import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT  # noqa: E402
import tools as day2_tools  # noqa: E402

load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
load_dotenv(override=True)

WRITE_TOOLS = {"update_ticket", "create_escalation"}
DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-6")


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    fail_mode: str | None
    fail_rate: float | None
    pending_approvals: list[dict[str, Any]]
    audit_log: list[dict[str, Any]]


def _extract_text(content: Any) -> str:
    """Normalize LangChain/Anthropic message content (string or block list) to plain text."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            elif hasattr(block, "type") and getattr(block, "type") == "text":
                parts.append(str(getattr(block, "text", "")))
        return "\n".join(p for p in parts if p).strip()
    return str(content).strip()


def _make_bound_tools(fail_mode: str | None, fail_rate: float | None):
    @tool
    def search_customers(query: str, limit: int = DEFAULT_PAGE_LIMIT, cursor: str | None = None) -> str:
        """Search CRM customers by name, domain, or email substring."""
        out, _ = day2_tools.execute_tool(
            "search_customers",
            {"query": query, "limit": limit, "cursor": cursor},
            fail_mode=fail_mode,
            fail_rate=fail_rate,
        )
        return out

    @tool
    def get_customer_profile(customer_id: str) -> str:
        """Fetch consolidated CRM profile, tier, owner, and ticket counts."""
        out, _ = day2_tools.execute_tool(
            "get_customer_profile",
            {"customer_id": customer_id},
            fail_mode=fail_mode,
            fail_rate=fail_rate,
        )
        return out

    @tool
    def list_tickets(
        customer_id: str | None = None,
        status: str | None = None,
        limit: int = DEFAULT_PAGE_LIMIT,
        cursor: str | None = None,
    ) -> str:
        """List support tickets with optional filters and cursor pagination."""
        out, _ = day2_tools.execute_tool(
            "list_tickets",
            {
                "customer_id": customer_id,
                "status": status,
                "limit": min(limit, MAX_PAGE_LIMIT),
                "cursor": cursor,
            },
            fail_mode=fail_mode,
            fail_rate=fail_rate,
        )
        return out

    @tool
    def update_ticket(
        ticket_id: str,
        status: str | None = None,
        priority: str | None = None,
        internal_note: str | None = None,
    ) -> str:
        """Update a ticket's status, priority, or internal_note (requires HITL approval)."""
        out, _ = day2_tools.execute_tool(
            "update_ticket",
            {
                "ticket_id": ticket_id,
                "status": status,
                "priority": priority,
                "internal_note": internal_note,
            },
            fail_mode=fail_mode,
            fail_rate=fail_rate,
        )
        return out

    @tool
    def create_escalation(ticket_id: str, reason: str, target_team: str) -> str:
        """Escalate a verified ticket to billing, engineering, or security (requires HITL approval)."""
        out, _ = day2_tools.execute_tool(
            "create_escalation",
            {"ticket_id": ticket_id, "reason": reason, "target_team": target_team},
            fail_mode=fail_mode,
            fail_rate=fail_rate,
        )
        return out

    return [search_customers, get_customer_profile, list_tickets, update_ticket, create_escalation]


def build_graph(checkpointer: Any | None = None, model: str = DEFAULT_MODEL):
    llm_base = ChatAnthropic(model=model)

    def call_model(state: AgentState) -> dict[str, Any]:
        bound_tools = _make_bound_tools(state.get("fail_mode"), state.get("fail_rate"))
        system = SystemMessage(
            content=(
                "You are a CRM & ticketing support agent. Verify IDs before mutating tickets "
                "or escalating. Note any pagination truncation in your final response."
            )
        )
        msg = llm_base.bind_tools(bound_tools).invoke([system, *state["messages"]])
        return {"messages": [msg]}

    def route_after_model(state: AgentState) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            return "tools"
        return END

    def tool_node(state: AgentState) -> dict[str, Any]:
        last = state["messages"][-1]
        assert isinstance(last, AIMessage)
        tool_map = {
            t.name: t for t in _make_bound_tools(state.get("fail_mode"), state.get("fail_rate"))
        }

        tool_messages: list[ToolMessage] = []
        audit_entries: list[dict[str, Any]] = []
        pending: list[dict[str, Any]] = []

        for tc in last.tool_calls:
            name = tc["name"]
            args = tc["args"]
            call_id = tc["id"]

            if name in WRITE_TOOLS:
                pending.append({"tool": name, "args": args, "call_id": call_id})
                decision = interrupt({"action": "approve_mutation", "tool": name, "args": args})
                approved = bool(isinstance(decision, dict) and decision.get("approve"))
                audit_entries.append({"tool": name, "args": args, "approved": approved})
                if not approved:
                    tool_messages.append(
                        ToolMessage(
                            tool_call_id=call_id,
                            content=json.dumps(
                                {
                                    "error": True,
                                    "code": "rejected_by_human",
                                    "message": f"Human rejected {name}.",
                                }
                            ),
                        )
                    )
                    continue

            output = tool_map[name].invoke(args)
            tool_messages.append(ToolMessage(tool_call_id=call_id, content=str(output)))

        return {
            "messages": tool_messages,
            "pending_approvals": pending,
            "audit_log": audit_entries,
        }

    graph = StateGraph(AgentState)
    graph.add_node("model", call_model)
    graph.add_node("tools", tool_node)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", route_after_model, {"tools": "tools", END: END})
    graph.add_edge("tools", "model")
    return graph.compile(checkpointer=checkpointer or InMemorySaver())


def main() -> None:
    parser = argparse.ArgumentParser(description="Day 5 LangGraph CRM Agent with HITL Interrupt")
    parser.add_argument("prompt")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--thread-id", default=f"triage-{uuid.uuid4().hex[:8]}")
    parser.add_argument("--auto-approve", action="store_true")
    parser.add_argument("--fail-mode", default=None)
    parser.add_argument("--fail-rate", type=float, default=None)
    args = parser.parse_args()

    app_graph = build_graph(model=args.model)
    config = {"configurable": {"thread_id": args.thread_id}}
    init_state: AgentState = {
        "messages": [HumanMessage(content=args.prompt)],
        "fail_mode": args.fail_mode,
        "fail_rate": args.fail_rate,
        "pending_approvals": [],
        "audit_log": [],
    }

    result = app_graph.invoke(init_state, config=config)
    while "__interrupt__" in result:
        payload = result["__interrupt__"][0].value
        print(f"\n[HITL INTERRUPT] {json.dumps(payload, indent=2)}")
        if args.auto_approve:
            decision = {"approve": True}
        else:
            ans = input("Approve mutation? [y/N]: ").strip().lower()
            decision = {"approve": ans in {"y", "yes"}}
        result = app_graph.invoke(Command(resume=decision), config=config)

    final_text = _extract_text(result["messages"][-1].content)
    print("\nFinal Answer:\n", final_text)


if __name__ == "__main__":
    main()