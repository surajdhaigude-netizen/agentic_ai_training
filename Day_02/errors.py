from __future__ import annotations

from dataclasses import dataclass
import json
import random
import time
from typing import Any, Callable, TypeVar

T = TypeVar("T")

DEFAULT_PAGE_LIMIT = 10
MAX_PAGE_LIMIT = 25
MAX_TOOL_OUTPUT_CHARS = 4000


class ToolError(Exception):
    """Base error for tool execution failures."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "tool_error",
        hint: str | None = None,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint
        self.retryable = retryable
        self.details = details or {}


class TransientToolError(ToolError):
    """Network timeouts, 429s, or 5xx responses that Python should retry first."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "transient_error",
        hint: str = "Temporary upstream failure; retry or inform the user if unresolved.",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, hint=hint, retryable=True, details=details)


class DomainToolError(ToolError):
    """Bad IDs, invalid state transitions, or policy violations the model can fix."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "domain_error",
        hint: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, hint=hint, retryable=False, details=details)


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay_s: float = 0.4
    max_delay_s: float = 4.0
    jitter_s: float = 0.2


def call_with_retry(
    fn: Callable[[], T],
    *,
    policy: RetryPolicy = RetryPolicy(),
    on_retry: Callable[[int, float, TransientToolError], None] | None = None,
) -> T:
    """Retry TransientToolError in Python with exponential backoff + jitter."""
    attempt = 1
    while True:
        try:
            return fn()
        except TransientToolError as exc:
            if attempt >= policy.max_attempts:
                raise
            delay = min(policy.max_delay_s, policy.base_delay_s * (2 ** (attempt - 1)))
            delay += random.uniform(0.0, policy.jitter_s)
            if on_retry:
                on_retry(attempt, delay, exc)
            time.sleep(delay)
            attempt += 1


def normalize_limit(limit: int | None, *, default: int = DEFAULT_PAGE_LIMIT, max_limit: int = MAX_PAGE_LIMIT) -> int:
    """Clamp requested page sizes to protect the context window."""
    if limit is None:
        return default
    return max(1, min(int(limit), max_limit))


def paginate_items(
    items: list[dict[str, Any]],
    *,
    limit: int | None = None,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Slice a list using an integer offset cursor and return explicit pagination metadata."""
    page_limit = normalize_limit(limit)
    total_count = len(items)

    try:
        offset = int(cursor) if cursor is not None else 0
    except ValueError as exc:
        raise DomainToolError(
            f"Invalid cursor '{cursor}'.",
            code="invalid_cursor",
            hint="Omit cursor for the first page or pass the exact next_cursor string returned previously.",
        ) from exc

    if offset < 0:
        raise DomainToolError(
            f"Cursor offset cannot be negative ({offset}).",
            code="invalid_cursor",
            hint="Use cursor=None to start from the beginning.",
        )

    page = items[offset : offset + page_limit]
    next_offset = offset + len(page)
    has_more = next_offset < total_count

    return {
        "items": page,
        "returned_count": len(page),
        "total_count": total_count,
        "offset": offset,
        "next_cursor": str(next_offset) if has_more else None,
        "truncated": has_more,
    }


def bound_tool_output(payload: Any, *, max_chars: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    """Serialize a tool result and truncate safely if it exceeds the character budget."""
    raw = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, default=str)
    if len(raw) <= max_chars:
        return raw

    keep = max(0, max_chars - 160)
    omitted = len(raw) - keep
    notice = (
        f"\n... [TRUNCATED: omitted {omitted} chars to protect context budget. "
        "Narrow filters or request the next cursor/page.]"
    )
    return raw[:keep] + notice


def format_tool_error(tool_name: str, exc: Exception) -> tuple[str, bool]:
    """Return (json_error_string, is_error) for Claude's tool_result block."""
    if isinstance(exc, ToolError):
        body = {
            "error": True,
            "tool": tool_name,
            "code": exc.code,
            "message": exc.message,
            "retryable": exc.retryable,
            "hint": exc.hint,
            "details": exc.details,
        }
    else:
        body = {
            "error": True,
            "tool": tool_name,
            "code": "unexpected_error",
            "message": str(exc),
            "retryable": False,
            "hint": "Check arguments or inspect API logs before retrying.",
            "details": {"exception_type": type(exc).__name__},
        }
    return bound_tool_output(body), True