from __future__ import annotations

import json
import os
from typing import Any
from urllib import error, parse, request

from errors import (
    DEFAULT_PAGE_LIMIT,
    DomainToolError,
    MAX_PAGE_LIMIT,
    TransientToolError,
    bound_tool_output,
    call_with_retry,
)

DEFAULT_BASE_URL = os.getenv("MOCK_API_URL", "http://127.0.0.1:8000")


def _request_json(
    method: str,
    path: str,
    *,
    base_url: str = DEFAULT_BASE_URL,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    fail_mode: str | None = None,
    fail_rate: float | None = None,
    timeout_s: float = 4.0,
) -> dict[str, Any]:
    """Perform an HTTP request to the mock CRM/ticketing API and classify errors."""
    query = {k: v for k, v in (params or {}).items() if v is not None}
    url = f"{base_url.rstrip('/')}{path}"
    if query:
        url = f"{url}?{parse.urlencode(query)}"

    headers = {"Accept": "application/json"}
    data: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    if fail_mode:
        headers["X-Fail-Mode"] = fail_mode
    if fail_rate is not None:
        headers["X-Fail-Rate"] = str(fail_rate)

    req = request.Request(url, data=data, headers=headers, method=method)

    try:
        with request.urlopen(req, timeout=timeout_s) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else {}
    except error.HTTPError as exc:
        raw_body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            parsed = {"detail": raw_body}
        detail = parsed.get("detail") if isinstance(parsed, dict) else raw_body

        if exc.code in (408, 429) or exc.code >= 500:
            raise TransientToolError(
                f"Upstream HTTP {exc.code} on {method} {path}: {detail}",
                code=f"http_{exc.code}",
                details={"status": exc.code, "path": path, "response": parsed},
            ) from exc

        hint = None
        if exc.code == 404:
            hint = "Verify the ID first using search_customers or list_tickets before retrying."
        elif exc.code in (400, 422):
            hint = "Check enum values and required fields against the tool schema."
        raise DomainToolError(
            f"Request rejected (HTTP {exc.code}) on {method} {path}: {detail}",
            code=f"http_{exc.code}",
            hint=hint,
            details={"status": exc.code, "path": path, "response": parsed},
        ) from exc
    except (error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise TransientToolError(
            f"Transport/timeout error on {method} {path}: {exc}",
            code="transport_error",
            details={"path": path, "reason": str(exc)},
        ) from exc


def _call_api(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    fail_mode: str | None = None,
    fail_rate: float | None = None,
) -> dict[str, Any]:
    return call_with_retry(
        lambda: _request_json(
            method,
            path,
            params=params,
            payload=payload,
            fail_mode=fail_mode,
            fail_rate=fail_rate,
        )
    )


def search_customers(
    query: str,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
    *,
    fail_mode: str | None = None,
    fail_rate: float | None = None,
) -> dict[str, Any]:
    return _call_api(
        "GET",
        "/customers/search",
        params={"query": query, "limit": limit, "cursor": cursor},
        fail_mode=fail_mode,
        fail_rate=fail_rate,
    )


def get_customer_profile(
    customer_id: str,
    *,
    fail_mode: str | None = None,
    fail_rate: float | None = None,
) -> dict[str, Any]:
    return _call_api(
        "GET",
        f"/customers/{parse.quote(customer_id)}",
        fail_mode=fail_mode,
        fail_rate=fail_rate,
    )


def list_tickets(
    customer_id: str | None = None,
    status: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
    *,
    fail_mode: str | None = None,
    fail_rate: float | None = None,
) -> dict[str, Any]:
    return _call_api(
        "GET",
        "/tickets",
        params={
            "customer_id": customer_id,
            "status": status,
            "limit": limit,
            "cursor": cursor,
        },
        fail_mode=fail_mode,
        fail_rate=fail_rate,
    )


def update_ticket(
    ticket_id: str,
    status: str | None = None,
    priority: str | None = None,
    internal_note: str | None = None,
    *,
    fail_mode: str | None = None,
    fail_rate: float | None = None,
) -> dict[str, Any]:
    if status is None and priority is None and internal_note is None:
        raise DomainToolError(
            "No update fields provided.",
            code="empty_update",
            hint="Supply at least one of status, priority, or internal_note.",
        )
    payload = {
        k: v
        for k, v in {
            "status": status,
            "priority": priority,
            "internal_note": internal_note,
        }.items()
        if v is not None
    }
    return _call_api(
        "PATCH",
        f"/tickets/{parse.quote(ticket_id)}",
        payload=payload,
        fail_mode=fail_mode,
        fail_rate=fail_rate,
    )


def create_escalation(
    ticket_id: str,
    reason: str,
    target_team: str,
    *,
    fail_mode: str | None = None,
    fail_rate: float | None = None,
) -> dict[str, Any]:
    return _call_api(
        "POST",
        "/escalations",
        payload={
            "ticket_id": ticket_id,
            "reason": reason,
            "target_team": target_team,
        },
        fail_mode=fail_mode,
        fail_rate=fail_rate,
    )


# 5 Claude Messages API tool definitions (strict-compatible object schemas)
TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_customers",
        "description": (
            "Search CRM customers by name, domain, or email substring. Use first when you "
            "do not know the exact customer_id. Returns paginated matches."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search term for customer lookup."},
                "limit": {
                    "type": "integer",
                    "description": f"Page size (1..{MAX_PAGE_LIMIT}, default {DEFAULT_PAGE_LIMIT}).",
                },
                "cursor": {
                    "type": ["string", "null"],
                    "description": "Pagination cursor from a previous response, or null for page 1.",
                },
            },
            "required": ["query", "limit", "cursor"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_customer_profile",
        "description": (
            "Fetch consolidated CRM profile, SLA tier, account owner, and ticket counts for a "
            "known customer_id (e.g. CUST-101). Prefer this over separate profile lookups."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "Exact CRM customer ID."}
            },
            "required": ["customer_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_tickets",
        "description": (
            "List support tickets with optional customer_id and status filters. Always use this "
            "to verify real ticket_ids before updating or escalating."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {
                    "type": ["string", "null"],
                    "description": "Filter by customer ID, or null for all customers.",
                },
                "status": {
                    "anyOf": [
                        {"type": "string", "enum": ["open", "pending", "escalated", "closed"]},
                        {"type": "null"},
                    ],
                    "description": "Optional ticket status filter.",
                },
                "limit": {
                    "type": "integer",
                    "description": f"Page size (1..{MAX_PAGE_LIMIT}, default {DEFAULT_PAGE_LIMIT}).",
                },
                "cursor": {
                    "type": ["string", "null"],
                    "description": "Pagination cursor from a previous response, or null.",
                },
            },
            "required": ["customer_id", "status", "limit", "cursor"],
            "additionalProperties": False,
        },
    },
    {
        "name": "update_ticket",
        "description": (
            "Update a ticket's status, priority, or internal_note. Pass null for fields you do "
            "not want to change; at least one field must be non-null."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "ticket_id": {"type": "string", "description": "Existing ticket ID (e.g. TKT-501)."},
                "status": {
                    "anyOf": [
                        {"type": "string", "enum": ["open", "pending", "escalated", "closed"]},
                        {"type": "null"},
                    ],
                },
                "priority": {
                    "anyOf": [
                        {"type": "string", "enum": ["low", "medium", "high", "urgent"]},
                        {"type": "null"},
                    ],
                },
                "internal_note": {
                    "type": ["string", "null"],
                    "description": "Short audit note explaining the update.",
                },
            },
            "required": ["ticket_id", "status", "priority", "internal_note"],
            "additionalProperties": False,
        },
    },
    {
        "name": "create_escalation",
        "description": (
            "Escalate a verified ticket to a specialist team. Use only after confirming the "
            "ticket exists and stating a concrete reason."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "ticket_id": {"type": "string", "description": "Verified ticket ID."},
                "reason": {"type": "string", "description": "Concise justification for escalation."},
                "target_team": {
                    "type": "string",
                    "enum": ["billing", "engineering", "security"],
                },
            },
            "required": ["ticket_id", "reason", "target_team"],
            "additionalProperties": False,
        },
    },
]

TOOL_DISPATCH = {
    "search_customers": search_customers,
    "get_customer_profile": get_customer_profile,
    "list_tickets": list_tickets,
    "update_ticket": update_ticket,
    "create_escalation": create_escalation,
}


def execute_tool(
    name: str,
    args: dict[str, Any],
    *,
    fail_mode: str | None = None,
    fail_rate: float | None = None,
) -> tuple[str, bool]:
    """Execute a tool and return (bounded_json_string, is_error)."""
    fn = TOOL_DISPATCH.get(name)
    if fn is None:
        err = DomainToolError(
            f"Unknown tool '{name}'.",
            code="unknown_tool",
            hint=f"Choose from: {', '.join(TOOL_DISPATCH.keys())}.",
        )
        return bound_tool_output(
            {"error": True, "tool": name, "code": err.code, "message": err.message, "hint": err.hint}
        ), True

    try:
        result = fn(**args, fail_mode=fail_mode, fail_rate=fail_rate)
        return bound_tool_output(result), False
    except Exception as exc:
        from errors import format_tool_error

        return format_tool_error(name, exc)