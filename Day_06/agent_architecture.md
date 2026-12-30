# Day 6 Architecture — Multi-Agent Research Assistant

## 1. Overview

The `Day_06/` repository implements an **orchestrator–subagent** research pipeline with **parallel search fan-out**, **conflict-aware analysis**, **grounded synthesis**, and **A2A-style task/artifact envelopes**. All cost accounting, loop detection, and budget halts are enforced deterministically in the orchestrator rather than inside subagent system prompts.

## 2. Architecture Diagram

```text
                    +----------------------------------+
                    |      Client / CLI / A2A Caller   |
                    +----------------+-----------------+
                                     |
                                     v
+-----------------------------------------------------------------------+
|                       ORCHESTRATOR (orchestrator.py)                |
|  - Enforces BudgetPolicy (max_total_tokens, max_cost_usd, max_steps)|
|  - Enforces LoopGuard (repeat & ping-pong cycle detection)            |
|  - Tracks A2ATask records, conflicts, audit log, and CostLedger       |
+-------+-------------------------+--------------------------+--------+
        | (parallel fan-out)        | (after evidence)         | (gated)
        v                         v                          v
+---------------+         +---------------+          +---------------+
| Search Agent  |         | Analysis Agent|          | Writer Agent  |
| (A2A Task)    |         | (A2A Task)    |          | (A2A Task)    |
| - ThreadPool  |         | - Claim check |          | - Citations   |
| - Web/MCP     |         | - Contradicts |          | - Gap/caveat  |
+-------+-------+         +-------+-------+          +-------+-------+
        |                         |                          |
        +------------+------------+--------------------------+
                     |
                     v
       +-----------------------------+
       |  A2A Artifact & Audit Log   |
       |  - Per-agent token/USD split|
       |  - Explicit halt_reason     |
       +-----------------------------+
```

## 3. Repository Modules

| File | Responsibility |
| :--- | :--- |
| `budgets.py` | `ModelPricing`, `BudgetPolicy`, and `CostLedger` (per-agent call, token, and USD accounting). |
| `loop_guard.py` | Canonical SHA-256 fingerprinting, exact-repeat caps, and `A <-> B` ping-pong cycle detection. |
| `a2a_protocol.py` | `AgentCard` discovery metadata, `A2ATask` lifecycle envelopes, artifact payloads, and `REGISTRY`. |
| `agents.py` | `search` (parallel `ThreadPoolExecutor`), `analysis` (conflict detection), and `writer` (cited brief). |
| `orchestrator.py` | End-to-end execution, budget/loop gates, audit trail, and `ResearchRunResult`. |
| `run_research.py` | CLI entrypoint supporting `--model`, `--queries`, `--max-tokens`, `--max-usd`, and `--simulate-loop`. |

## 4. A2A vs. MCP Boundary

* **MCP (Tool & Data Access):** Connects an agent to external tools, files, databases, or search APIs with scoped permissions.
* **A2A (Agent-to-Agent Coordination):** Standardizes discovery (`AgentCard`) and delegated work (`A2ATask` + `artifacts`) across distinct agent boundaries.
* **Security Note:** Treat `AgentCard` discovery and task envelopes as coordination metadata; enforce auth, tenant scoping, and rate limits at the transport and tool boundaries.

## 5. Failure Modes & Containment

1. **Infinite / Ping-Pong Loops:** `LoopGuard` halts with `repeat_loop:<agent>:<fp>` or `ping_pong_loop:<a><-><b>` before additional model/tool spend.
2. **Cost Blow-Ups:** `CostLedger.check_cap()` halts on `token_budget_exceeded`, `cost_budget_exceeded`, or `step_budget_exceeded`.
   * *Operational caveat:* In the current pipeline, `_check_halt("search")` runs after the parallel batch completes. For high-cost or wide query fan-outs, add pre-flight token estimation or check inside `_fetch`.
3. **Conflicting Outputs:** `analysis` surfaces contradictions explicitly in `conflicts` so `writer` renders `## Conflicting Outputs (Unresolved)` rather than silently picking one source.

## 6. Verified Benchmark Runs

| Scenario | Command | Status / Halt Reason | Tokens | Est. Cost (USD) |
| :--- | :--- | :--- | :---: | :---: |
| **Happy-path parallel run** | `python run_research.py "Multi-agent topologies" --model claude-sonnet-5-6` | `completed` (`None`) | 2,080 | `$0.020352` |
| **Loop-guard drill** | `python run_research.py "Multi-agent topologies" --simulate-loop` | `halted` (`repeat_loop:search:6c8be0c23d8a1d9c`) | 936 | `$0.000000` (`mock-local`) |
| **Token-budget cap drill** | `python run_research.py "Multi-agent topologies" --model claude-sonnet-5-6 --max-tokens 500` | `halted` (`token_budget_exceeded:936>500`) | 936 | `$0.011640` |

## 7. Next Enhancements

* Replace `default_mock_search` in `agents.py` with a real web search or MCP-backed provider while preserving `BudgetPolicy` caps.
* Add mid-fan-out budget checks for large `queries` lists.
* Persist `ResearchRunResult` and `audit_events` to JSONL/SQLite for cross-run regression evals.