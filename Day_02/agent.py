from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from typing import Any

import anthropic
from dotenv import load_dotenv

from tools import TOOLS, execute_tool
from pathlib import Path
load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
load_dotenv(override=True)

DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")

FINAL_REPORT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "customer_id": {"type": ["string", "null"]},
        "tickets_touched": {"type": "array", "items": {"type": "string"}},
        "escalations_created": {"type": "array", "items": {"type": "string"}},
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "summary",
        "customer_id",
        "tickets_touched",
        "escalations_created",
        "warnings",
    ],
    "additionalProperties": False,
}


def _run_tool_blocks(
    tool_blocks: list[Any],
    *,
    fail_mode: str | None,
    fail_rate: float | None,
) -> list[dict[str, Any]]:
    """Execute all tool_use blocks in parallel and preserve matching tool_use_id order."""
    if not tool_blocks:
        return []

    def _exec(block: Any) -> dict[str, Any]:
        args = block.input if isinstance(block.input, dict) else {}
        print(f"  [Act]     {block.name}({json.dumps(args)})")
        output, is_error = execute_tool(
            block.name,
            args,
            fail_mode=fail_mode,
            fail_rate=fail_rate,
        )
        tag = "ERR" if is_error else "OK "
        preview = output if len(output) <= 180 else output[:180] + "..."
        print(f"  [Observe] {tag} {preview}")
        return {
            "type": "tool_result",
            "tool_use_id": block.id,
            "content": output,
            "is_error": is_error,
        }

    max_workers = min(8, len(tool_blocks))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_exec, b) for b in tool_blocks]
        return [f.result() for f in futures]


def run_agent(
    client: anthropic.Anthropic,
    prompt: str,
    *,
    model: str = DEFAULT_MODEL,
    max_turns: int = 8,
    thinking_budget: int = 0,
    json_report: bool = False,
    fail_mode: str | None = None,
    fail_rate: float | None = None,
) -> str:
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    system = (
        "You are a CRM & ticketing support agent. Verify IDs before mutating tickets or "
        "escalating. If a tool returns an error, read its hint and recover cleanly. "
        "Note any pagination truncation in your final response."
    )

    for turn in range(1, max_turns + 1):
        print(f"\n--- Turn {turn} ---")
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": 2048 if thinking_budget == 0 else max(4096, thinking_budget + 1024),
            "system": system,
            "tools": TOOLS,
            "messages": messages,
        }
        # Keep tool_choice as 'auto' when thinking is enabled; forced specific-tool modes conflict.
        if thinking_budget > 0:
            kwargs["thinking"] = {"type": "enabled", "budget_tokens": thinking_budget}
            kwargs["tool_choice"] = {"type": "auto"}

        response = client.messages.create(**kwargs)

        # Preserve all blocks (thinking, text, tool_use) verbatim for multi-turn continuity.
        messages.append({"role": "assistant", "content": response.content})

        tool_blocks = [b for b in response.content if getattr(b, "type", None) == "tool_use"]
        if response.stop_reason != "tool_use" or not tool_blocks:
            text_parts = [
                b.text for b in response.content if getattr(b, "type", None) == "text"
            ]
            final_text = "\n".join(text_parts).strip()
            if response.stop_reason == "max_tokens":
                final_text += "\n[Warning: response hit max_tokens]"

            if json_report and final_text:
                structured = client.messages.create(
                    model=model,
                    max_tokens=1024,
                    system="Extract a concise JSON report matching the schema from the agent summary.",
                    messages=[{"role": "user", "content": final_text}],
                    output_config={
                        "format": {
                            "type": "json_schema",
                            "schema": FINAL_REPORT_SCHEMA,
                        }
                    },
                )
                return "".join(
                    b.text for b in structured.content if getattr(b, "type", None) == "text"
                ).strip()
            return final_text

        tool_results = _run_tool_blocks(
            tool_blocks,
            fail_mode=fail_mode,
            fail_rate=fail_rate,
        )
        messages.append({"role": "user", "content": tool_results})

    return "Stopped: reached max_turns limit before completing."


def main() -> None:
    parser = argparse.ArgumentParser(description="Day 2 Claude CRM/Ticketing Agent")
    parser.add_argument("prompt", nargs="?", help="Single prompt to run (omit for interactive CLI)")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-turns", type=int, default=8)
    parser.add_argument("--thinking-budget", type=int, default=0, help="0 to disable")
    parser.add_argument("--json-report", action="store_true")
    parser.add_argument(
        "--fail-mode",
        choices=["none", "timeout", "server_500", "rate_429", "bad_payload"],
        default=None,
    )
    parser.add_argument("--fail-rate", type=float, default=None)
    args = parser.parse_args()

    client = anthropic.Anthropic()

    if args.prompt:
        answer = run_agent(
            client,
            args.prompt,
            model=args.model,
            max_turns=args.max_turns,
            thinking_budget=args.thinking_budget,
            json_report=args.json_report,
            fail_mode=args.fail_mode,
            fail_rate=args.fail_rate,
        )
        print(f"\nAgent:\n{answer}")
        return

    print("Day 2 Agent CLI ready. Type 'exit' to quit.")
    while True:
        query = input("\nYou: ").strip()
        if query.lower() in {"exit", "quit"}:
            break
        if not query:
            continue
        answer = run_agent(
            client,
            query,
            model=args.model,
            max_turns=args.max_turns,
            thinking_budget=args.thinking_budget,
            json_report=args.json_report,
            fail_mode=args.fail_mode,
            fail_rate=args.fail_rate,
        )
        print(f"\nAgent:\n{answer}")


if __name__ == "__main__":
    main()