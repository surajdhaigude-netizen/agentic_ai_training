from __future__ import annotations

import argparse
import json

from budgets import BudgetPolicy
from orchestrator import run_research_pipeline


def main() -> None:
    parser = argparse.ArgumentParser(description="Day 6 Multi-Agent Research Assistant")
    parser.add_argument("topic", nargs="?", default="Multi-agent topologies vs single agent")
    parser.add_argument("--queries", nargs="+", default=["A2A protocol governance", "conflict latency benchmarks"])
    parser.add_argument("--max-tokens", type=int, default=25_000)
    parser.add_argument("--max-usd", type=float, default=0.50)
    parser.add_argument("--model", default="mock-local")
    parser.add_argument("--simulate-loop", action="store_true")
    args = parser.parse_args()

    res = run_research_pipeline(
        args.topic,
        args.queries,
        policy=BudgetPolicy(max_total_tokens=args.max_tokens, max_cost_usd=args.max_usd),
        model=args.model,
        force_repeat_search=args.simulate_loop,
    )

    print(f"Status: {res.status} | Halt Reason: {res.halt_reason}")
    print("Cost Summary:", json.dumps(res.cost_summary, indent=2))
    if res.report_markdown:
        print("\n" + res.report_markdown)


if __name__ == "__main__":
    main()