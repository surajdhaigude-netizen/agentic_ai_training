from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from typing import Any

from claude_agent_sdk import ClaudeAgentOptions, HookMatcher, create_sdk_mcp_server, query, tool
from dotenv import load_dotenv

DAY2_DIR = Path(__file__).resolve().parent.parent / "Day_02"
if str(DAY2_DIR) not in sys.path:
    sys.path.insert(0, str(DAY2_DIR))

import tools as day2_tools  # noqa: E402

load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
load_dotenv(override=True)

WRITE_TOOL_SUFFIXES = {"update_ticket", "create_escalation"}


def build_crm_server(fail_mode: str | None, fail_rate: float | None):
    @tool("search_customers", "Search CRM customers by name, domain, or email.", {"query": str, "limit": int, "cursor": str})
    async def search_customers_tool(args: dict[str, Any]) -> dict[str, Any]:
        out, is_err = day2_tools.execute_tool("search_customers", args, fail_mode=fail_mode, fail_rate=fail_rate)
        return {"content": [{"type": "text", "text": out}], "is_error": is_err}

    @tool("get_customer_profile", "Fetch CRM profile, tier, owner, and ticket counts.", {"customer_id": str})
    async def get_customer_profile_tool(args: dict[str, Any]) -> dict[str, Any]:
        out, is_err = day2_tools.execute_tool("get_customer_profile", args, fail_mode=fail_mode, fail_rate=fail_rate)
        return {"content": [{"type": "text", "text": out}], "is_error": is_err}

    @tool("list_tickets", "List support tickets with optional filters.", {"customer_id": str, "status": str, "limit": int, "cursor": str})
    async def list_tickets_tool(args: dict[str, Any]) -> dict[str, Any]:
        out, is_err = day2_tools.execute_tool("list_tickets", args, fail_mode=fail_mode, fail_rate=fail_rate)
        return {"content": [{"type": "text", "text": out}], "is_error": is_err}

    @tool("update_ticket", "Update ticket status, priority, or internal_note.", {"ticket_id": str, "status": str, "priority": str, "internal_note": str})
    async def update_ticket_tool(args: dict[str, Any]) -> dict[str, Any]:
        out, is_err = day2_tools.execute_tool("update_ticket", args, fail_mode=fail_mode, fail_rate=fail_rate)
        return {"content": [{"type": "text", "text": out}], "is_error": is_err}

    @tool("create_escalation", "Escalate a verified ticket to a specialist team.", {"ticket_id": str, "reason": str, "target_team": str})
    async def create_escalation_tool(args: dict[str, Any]) -> dict[str, Any]:
        out, is_err = day2_tools.execute_tool("create_escalation", args, fail_mode=fail_mode, fail_rate=fail_rate)
        return {"content": [{"type": "text", "text": out}], "is_error": is_err}

    return create_sdk_mcp_server(
        name="crm",
        version="1.0.0",
        tools=[
            search_customers_tool,
            get_customer_profile_tool,
            list_tickets_tool,
            update_ticket_tool,
            create_escalation_tool,
        ],
    )


def make_approval_hook(auto_approve: bool):
    async def approval_hook(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        tool_name = str(input_data.get("tool_name", ""))
        short_name = tool_name.split("__")[-1]
        if short_name not in WRITE_TOOL_SUFFIXES:
            return {}

        tool_input = input_data.get("tool_input", {})
        print(f"\n[SDK PRE-TOOL APPROVAL] {short_name}({json.dumps(tool_input)})")
        approved = auto_approve or (input("Approve write? [y/N]: ").strip().lower() in {"y", "yes"})
        if approved:
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "Rejected by human reviewer.",
            }
        }

    return approval_hook


async def run_sdk_agent(prompt: str, *, auto_approve: bool, fail_mode: str | None, fail_rate: float | None) -> None:
    crm_server = build_crm_server(fail_mode, fail_rate)
    options = ClaudeAgentOptions(
        model=os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-20250514"),
        system_prompt="Verify IDs before mutating tickets or escalating. Note any pagination truncation.",
        mcp_servers={"crm": crm_server},
        allowed_tools=[
            "mcp__crm__search_customers",
            "mcp__crm__get_customer_profile",
            "mcp__crm__list_tickets",
            "mcp__crm__update_ticket",
            "mcp__crm__create_escalation",
        ],
        hooks={"PreToolUse": [HookMatcher(hooks=[make_approval_hook(auto_approve)])]},
        max_turns=8,
    )

    async for message in query(prompt=prompt, options=options):
        if hasattr(message, "result"):
            print("\nFinal Answer:\n", message.result)


def main() -> None:
    parser = argparse.ArgumentParser(description="Day 5 Claude Agent SDK CRM Agent")
    parser.add_argument("prompt")
    parser.add_argument("--auto-approve", action="store_true")
    parser.add_argument("--fail-mode", default=None)
    parser.add_argument("--fail-rate", type=float, default=None)
    args = parser.parse_args()
    asyncio.run(run_sdk_agent(args.prompt, auto_approve=args.auto_approve, fail_mode=args.fail_mode, fail_rate=args.fail_rate))


if __name__ == "__main__":
    main()