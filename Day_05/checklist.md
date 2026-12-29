Day 5 Verification Checklist — LangGraph & Claude Agent SDK

Scope: Rebuilding the Day 2 CRM/ticketing agent (mock_api.py, errors.py, tools.py) in LangGraph (state graph + interrupt() + checkpointer) and Claude Agent SDK (SDK MCP server + PreToolUse hook), plus evidence collection for the Week-1 comparison matrix.

0. One-Time Setup & Mock API

[x] Verify target scripts exist in /home/surajks1038/Desktop/agentic_ai/Day_05/:

langgraph_agent.py

claude_sdk_agent.py

[x] Confirm .env / environment provides ANTHROPIC_API_KEY (and optional MOCK_API_URL=http://127.0.0.1:8000).

[x] Start the mock CRM/ticketing API in Terminal 1:

cd /home/surajks1038/Desktop/agentic_ai/Day_02
/home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/uvicorn mock_api:app --host 127.0.0.1 --port 8000 --reload


[ ] Note on fixture isolation: mock_api.py keeps TICKETS and ESCALATIONS in memory; restart uvicorn between test suites if you want a clean baseline without duplicate escalations (e.g., ESC-001 / ESC-002).

1. LangGraph Agent (langgraph_agent.py)

1.1 Environment, Model & Code Hygiene

[x] Install LangGraph dependencies into Day_01/.venv:

/home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/pip install langgraph langchain-anthropic langchain-core


[x] Compile-check the script:

cd /home/surajks1038/Desktop/agentic_ai/Day_05
/home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python -m py_compile langgraph_agent.py


[x] Resolve model/API compatibility gotchas:

Remove temperature=0 from ChatAnthropic(...) (avoids 400 temperature: Extra inputs are not permitted).

Replace retired claude-sonnet-4-20250514 with an active model ID (claude-sonnet-5-6).

Normalize result["messages"][-1].content via _extract_text() so thinking blocks/signatures do not leak into CLI output.

Move Final Answer: print after the while "__interrupt__" in result: loop so pre-approval drafts do not print prematurely.

[x] Record orchestration line count:

wc -l langgraph_agent.py
# Observed: 245 lines


1.2 Functional & HITL Verification

[x] Read-only baseline (no interrupt):

cd /home/surajks1038/Desktop/agentic_ai/Day_05
ANTHROPIC_MODEL=claude-sonnet-5-6 \
  /home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python langgraph_agent.py \
  --thread-id demo-read-1 \
  "Look up CUST-101 and list its open tickets without mutating anything."


[x] HITL rejection branch (n):

ANTHROPIC_MODEL=claude-sonnet-5-6 \
  /home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python langgraph_agent.py \
  --thread-id hitl-reject-1 \
  "Escalate TKT-501 to engineering because webhook retries are timing out."


Entered n at [HITL INTERRUPT] and confirmed create_escalation was blocked.

[x] HITL approval + resume branch (--auto-approve):

ANTHROPIC_MODEL=claude-sonnet-5-6 \
  /home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python langgraph_agent.py \
  --thread-id hitl-approve-1 \
  --auto-approve \
  "Escalate TKT-501 to engineering because webhook retries are timing out."


Confirmed escalation executed (ESC-002 created against prior in-memory state).

1.3 Durability, Fault Injection & Pagination Checks

[x] Checkpointer SQLite availability:

/home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python -c "import langgraph.checkpoint.sqlite; print('sqlite ok')"
# Observed: sqlite ok


[ ] Optional cross-restart SQLite resume test: Swap InMemorySaver() for SqliteSaver, pause on a --thread-id, exit the process, and resume with Command(resume={"approve": True}).

[x] Fault-injection retry check (server_500 at 50%):

ANTHROPIC_MODEL=claude-sonnet-5-6 \
  /home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python langgraph_agent.py \
  --thread-id fault-500-1 \
  --fail-mode server_500 \
  --fail-rate 0.5 \
  "Look up CUST-101 and summarize its tickets."


[x] Pagination & truncation check (CUST-103, 35 seeded tickets):

ANTHROPIC_MODEL=claude-sonnet-5-6 \
  /home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python langgraph_agent.py \
  --thread-id page-103-1 \
  "List tickets for CUST-103 and tell me whether the results were truncated."


Confirmed reporting of 10/35 items, 25 omitted, and next_cursor = 10.

2. Claude Agent SDK Agent (claude_sdk_agent.py)

2.1 Environment & Code Hygiene

[x] Install Claude Agent SDK into Day_01/.venv:

/home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/pip install claude-agent-sdk


[x] Compile-check and record line count:

cd /home/surajks1038/Desktop/agentic_ai/Day_05
/home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python -m py_compile claude_sdk_agent.py
wc -l claude_sdk_agent.py
# Observed: 120 lines


[ ] Note auth precedence behavior: ANTHROPIC_API_KEY disables claude.ai connectors; document this in client deployment guides.

2.2 Functional & PreToolUse Hook Verification

[x] Read-only baseline:

ANTHROPIC_MODEL=claude-sonnet-5-6 \
  /home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python claude_sdk_agent.py \
  "Look up CUST-102 and list its tickets without modifying anything."


[x] PreToolUse rejection branch (n):

ANTHROPIC_MODEL=claude-sonnet-5-6 \
  /home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python claude_sdk_agent.py \
  "Add an internal note to TKT-503 saying cert rotation is under review."


Entered n at [SDK PRE-TOOL APPROVAL] and confirmed TKT-503 notes remained unchanged.

[x] PreToolUse approval branch (--auto-approve):

ANTHROPIC_MODEL=claude-sonnet-5-6 \
  /home/surajks1038/Desktop/agentic_ai/Day_01/.venv/bin/python claude_sdk_agent.py \
  --auto-approve \
  "Add an internal note to TKT-503 saying cert rotation is under review."


Confirmed update_ticket executed; note draft-like Final Answer: wording for follow-up polish.

3. Side-by-Side Notes for Week-1 Matrix

[ ] LOC: LangGraph 245 vs. Claude Agent SDK 120 (plus shared Day_02 API/error/tool modules).

[ ] HITL & Durability: LangGraph interrupt() + verified SqliteSaver vs. SDK in-flight PreToolUse hook.

[ ] Grounding / Evals: Both models occasionally claimed truncation on small ticket sets—add automated assertions on truncated / next_cursor rather than relying solely on prompt instructions.