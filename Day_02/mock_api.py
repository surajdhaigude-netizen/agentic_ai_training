from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import random
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

app = FastAPI(title="Mock CRM & Ticketing API", version="1.0.0")

TicketStatus = Literal["open", "pending", "escalated", "closed"]
TicketPriority = Literal["low", "medium", "high", "urgent"]
TargetTeam = Literal["billing", "engineering", "security"]

CUSTOMERS: dict[str, dict] = {
    "CUST-101": {
        "customer_id": "CUST-101",
        "name": "Acme Logistics",
        "domain": "acmelogistics.example",
        "email": "ops@acmelogistics.example",
        "tier": "enterprise",
        "account_owner": "Rohan Kulkarni",
    },
    "CUST-102": {
        "customer_id": "CUST-102",
        "name": "Northwind Retail",
        "domain": "northwind.example",
        "email": "it@northwind.example",
        "tier": "growth",
        "account_owner": "Meera Nair",
    },
    "CUST-103": {
        "customer_id": "CUST-103",
        "name": "Solstice Cloud",
        "domain": "solsticecloud.example",
        "email": "platform@solsticecloud.example",
        "tier": "enterprise",
        "account_owner": "Rohan Kulkarni",
    },
}

TICKETS: dict[str, dict] = {
    "TKT-501": {
        "ticket_id": "TKT-501",
        "customer_id": "CUST-101",
        "subject": "Webhook delivery retries timing out",
        "status": "open",
        "priority": "high",
        "notes": ["Initial report from ops team."],
    },
    "TKT-502": {
        "ticket_id": "TKT-502",
        "customer_id": "CUST-101",
        "subject": "Invoice PDF shows stale GSTIN",
        "status": "pending",
        "priority": "medium",
        "notes": ["Requested updated billing record."],
    },
    "TKT-503": {
        "ticket_id": "TKT-503",
        "customer_id": "CUST-102",
        "subject": "SSO SAML assertion rejected after cert rotation",
        "status": "open",
        "priority": "urgent",
        "notes": [],
    },
}

# Seed extra tickets for CUST-103 so pagination & truncation are easy to trigger
for i in range(1, 36):
    tid = f"TKT-{600 + i}"
    TICKETS[tid] = {
        "ticket_id": tid,
        "customer_id": "CUST-103",
        "subject": f"Bulk telemetry ingestion lag #{i} - " + ("x" * 120),
        "status": "open" if i % 3 != 0 else "closed",
        "priority": "medium" if i % 2 == 0 else "low",
        "notes": [f"Log batch {i} diagnostic snapshot."],
    }

ESCALATIONS: list[dict] = []


class TicketUpdateRequest(BaseModel):
    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    internal_note: str | None = Field(default=None, max_length=500)


class EscalationCreateRequest(BaseModel):
    ticket_id: str
    reason: str = Field(min_length=5, max_length=500)
    target_team: TargetTeam


async def _maybe_inject_failure(
    fail_mode: str | None,
    fail_rate: float | None,
) -> None:
    if not fail_mode or fail_mode == "none":
        return
    rate = 1.0 if fail_rate is None else max(0.0, min(1.0, fail_rate))
    if random.random() > rate:
        return

    if fail_mode == "timeout":
        await asyncio.sleep(6.0)  # Exceeds tools.py timeout_s=4.0 -> TransientToolError
    elif fail_mode == "server_500":
        raise HTTPException(status_code=500, detail="Simulated internal server error")
    elif fail_mode == "rate_429":
        raise HTTPException(status_code=429, detail="Simulated rate limit exceeded")
    elif fail_mode == "bad_payload":
        raise HTTPException(status_code=400, detail="Simulated malformed upstream payload")


def _slice_cursor(items: list[dict], limit: int, cursor: str | None) -> dict:
    total = len(items)
    try:
        offset = int(cursor) if cursor is not None else 0
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid cursor: {cursor}")
    if offset < 0:
        raise HTTPException(status_code=400, detail="Cursor must be non-negative")

    bounded_limit = max(1, min(limit, 25))
    page = items[offset : offset + bounded_limit]
    next_offset = offset + len(page)
    return {
        "items": page,
        "returned_count": len(page),
        "total_count": total,
        "offset": offset,
        "next_cursor": str(next_offset) if next_offset < total else None,
        "truncated": next_offset < total,
    }


@app.get("/customers/search")
async def search_customers(
    query: str = Query(min_length=1),
    limit: int = 10,
    cursor: str | None = None,
    x_fail_mode: str | None = Header(default=None),
    x_fail_rate: float | None = Header(default=None),
) -> dict:
    await _maybe_inject_failure(x_fail_mode, x_fail_rate)
    q = query.lower()
    matches = [
        c
        for c in CUSTOMERS.values()
        if q in c["name"].lower() or q in c["domain"].lower() or q in c["email"].lower()
    ]
    return _slice_cursor(matches, limit, cursor)


@app.get("/customers/{customer_id}")
async def get_customer_profile(
    customer_id: str,
    x_fail_mode: str | None = Header(default=None),
    x_fail_rate: float | None = Header(default=None),
) -> dict:
    await _maybe_inject_failure(x_fail_mode, x_fail_rate)
    customer = CUSTOMERS.get(customer_id)
    if not customer:
        raise HTTPException(status_code=404, detail=f"Customer {customer_id} not found")

    customer_tickets = [t for t in TICKETS.values() if t["customer_id"] == customer_id]
    open_count = sum(1 for t in customer_tickets if t["status"] in ("open", "escalated"))
    return {
        **customer,
        "total_tickets": len(customer_tickets),
        "open_or_escalated_tickets": open_count,
    }


@app.get("/tickets")
async def list_tickets(
    customer_id: str | None = None,
    status: TicketStatus | None = None,
    limit: int = 10,
    cursor: str | None = None,
    x_fail_mode: str | None = Header(default=None),
    x_fail_rate: float | None = Header(default=None),
) -> dict:
    await _maybe_inject_failure(x_fail_mode, x_fail_rate)
    if customer_id and customer_id not in CUSTOMERS:
        raise HTTPException(status_code=404, detail=f"Customer {customer_id} not found")

    items = list(TICKETS.values())
    if customer_id:
        items = [t for t in items if t["customer_id"] == customer_id]
    if status:
        items = [t for t in items if t["status"] == status]
    return _slice_cursor(items, limit, cursor)


@app.patch("/tickets/{ticket_id}")
async def update_ticket(
    ticket_id: str,
    body: TicketUpdateRequest,
    x_fail_mode: str | None = Header(default=None),
    x_fail_rate: float | None = Header(default=None),
) -> dict:
    await _maybe_inject_failure(x_fail_mode, x_fail_rate)
    ticket = TICKETS.get(ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found")

    if body.status is not None:
        ticket["status"] = body.status
    if body.priority is not None:
        ticket["priority"] = body.priority
    if body.internal_note is not None:
        ticket["notes"].append(body.internal_note)
    return ticket


@app.post("/escalations", status_code=201)
async def create_escalation(
    body: EscalationCreateRequest,
    x_fail_mode: str | None = Header(default=None),
    x_fail_rate: float | None = Header(default=None),
) -> dict:
    await _maybe_inject_failure(x_fail_mode, x_fail_rate)
    ticket = TICKETS.get(body.ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail=f"Ticket {body.ticket_id} not found")

    ticket["status"] = "escalated"
    record = {
        "escalation_id": f"ESC-{len(ESCALATIONS) + 1:03d}",
        "ticket_id": body.ticket_id,
        "target_team": body.target_team,
        "reason": body.reason,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    ESCALATIONS.append(record)
    return record