"""Safe demonstration tools with real (local, durable) side effects.

* ``mock_create_ticket`` — a ticketing system that honors idempotency keys. The
  ticket row and the tool receipt commit in the same transaction
  (``idempotency="transactional"``), and the key is also propagated to the
  ticket's own unique column, as a real ticketing API would accept an
  ``Idempotency-Key`` header.
* ``mock_send_notification`` — a notification service WITHOUT idempotency
  support (``idempotency="none"``, ``reconciliation="manual"``). It commits in
  its own transaction, like an external system. Its ``simulate`` field can
  inject a lost response or a transient failure, to demonstrate reconciliation.
  No messages leave the machine.
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from worker.db import SessionLocal
from worker.models import MockNotification, MockTicket
from worker.tools.base import (
    LenientModel,
    Tool,
    ToolAmbiguousError,
    ToolContext,
    ToolTransientError,
)


class TicketInput(LenientModel):
    title: str = Field(min_length=1, max_length=200)
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    description: str = Field(default="", max_length=4000)


class TicketOutput(BaseModel):
    ticket_id: str
    idempotency_key: str
    created: bool
    title: str
    severity: str


class MockCreateTicketTool(Tool):
    name = "mock_create_ticket"
    description = "Create a support ticket (local demo ticketing system; idempotent)."
    input_model = TicketInput
    output_model = TicketOutput
    side_effect = True
    idempotency = "transactional"
    reconciliation = "not_needed"
    timeout_ms = 5000
    max_retries = 2

    def execute_effect(self, input_data: dict, ctx: ToolContext) -> dict:
        db = ctx.transaction
        new_id = uuid.uuid4()
        inserted = db.execute(
            insert(MockTicket)
            .values(
                id=new_id,
                idempotency_key=ctx.idempotency_key,
                run_id=uuid.UUID(ctx.run_id),
                title=input_data["title"],
                severity=input_data["severity"],
                description=input_data.get("description", ""),
            )
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
            .returning(MockTicket.id)
        ).first()
        ticket_id = inserted[0] if inserted else db.scalar(
            select(MockTicket.id).where(MockTicket.idempotency_key == ctx.idempotency_key)
        )
        return {
            "ticket_id": str(ticket_id),
            "idempotency_key": ctx.idempotency_key,
            "created": inserted is not None,
            "title": input_data["title"],
            "severity": input_data["severity"],
        }

    def reconcile(self, ctx: ToolContext) -> dict | None:
        with SessionLocal() as db:
            t = db.scalar(select(MockTicket).where(MockTicket.idempotency_key == ctx.idempotency_key))
            if t is None:
                return None
            return {
                "ticket_id": str(t.id),
                "idempotency_key": ctx.idempotency_key,
                "created": False,
                "title": t.title,
                "severity": t.severity,
            }


class NotificationInput(LenientModel):
    recipient: str = Field(min_length=3, max_length=255, pattern=r"^[^\s@]+@[^\s@]+$")
    message: str = Field(min_length=1, max_length=2000)
    # Demo-only fault injection, visible in the trace.
    simulate: Literal["none", "lost_response", "transient_failure"] = "none"


class NotificationOutput(BaseModel):
    notification_id: str
    recipient: str


class MockSendNotificationTool(Tool):
    name = "mock_send_notification"
    description = "Send a notification (local demo service; NOT idempotent)."
    input_model = NotificationInput
    output_model = NotificationOutput
    side_effect = True
    idempotency = "none"
    reconciliation = "manual"
    timeout_ms = 5000
    max_retries = 2

    def execute_effect(self, input_data: dict, ctx: ToolContext) -> dict:
        if input_data.get("simulate") == "transient_failure":
            raise ToolTransientError("notification service unavailable (simulated, nothing sent)")
        # The "external" service commits independently of our run transaction.
        with SessionLocal() as db:
            note = MockNotification(
                run_id=uuid.UUID(ctx.run_id),
                recipient=input_data["recipient"],
                message=input_data["message"],
            )
            db.add(note)
            db.commit()
            note_id = str(note.id)
        if input_data.get("simulate") == "lost_response":
            raise ToolAmbiguousError("connection reset after send (simulated lost response)")
        return {"notification_id": note_id, "recipient": input_data["recipient"]}
