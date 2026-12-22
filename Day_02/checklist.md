ACI & Schemas: Tool descriptions state when to use, when not to use, and exact ID/enum constraints; strict schemas avoid unsupported union-enum combos.

Parallelism & IDs: Every tool_use block in a turn executes concurrently and returns a matching tool_result (tool_use_id) + is_error.

Error Separation: Transient faults (timeout, 429, 5xx) retry in Python with backoff + jitter; domain faults (404, 422) return actionable recovery hints without retrying blindly.

Context Bounds: Hard limit defaults/caps, cursor pagination, and truncation notices prevent context bloat.

Thinking & Outputs: Thinking blocks stay preserved across turns, tool_choice stays compatible, and final structured reports validate stop_reason before parsing.