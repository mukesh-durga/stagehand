"""Reference workflows (seeded as templates; documented in docs/workflows/).

A. support-incident-triage — classify (adaptive model) -> route by queue ->
   parallel technical extraction -> idempotent ticket -> notification.
B. invoice-processing      — parallel field extraction (cheap model) -> grounding
   check (values must appear in the document) -> escalate to the strong model
   only when a field is missing or invented.
C. resilient-ops-runbook   — parallel diagnostics -> plan -> idempotent ticket
   -> summary; used to demonstrate crash recovery, replay and diff.
"""

from __future__ import annotations

from typing import Any


def _n(nid: str, typ: str, x: int, y: int, label: str, **config: Any) -> dict[str, Any]:
    return {"id": nid, "type": typ, "position": {"x": x, "y": y}, "config": {"label": label, **config}}


def _e(src: str, tgt: str, handle: str | None = None) -> dict[str, Any]:
    edge: dict[str, Any] = {"id": f"{src}-{tgt}", "source": src, "target": tgt}
    if handle:
        edge["sourceHandle"] = handle
    return edge


_TRIAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "queue": {"type": "string", "enum": ["billing", "technical", "account", "other"]},
        "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
        "summary": {"type": "string"},
    },
    "required": ["queue", "severity", "summary"],
}

SUPPORT_TRIAGE = {
    "nodes": [
        _n("in", "input", 0, 150, "Support message"),
        _n("classify", "agent", 220, 150, "Classify",
           modelPolicy="adaptive", maxTokens=96, temperature=0, maxRetries=2, fallbackModel="strong",
           responseFormat=_TRIAGE_SCHEMA,
           prompt=("Classify the support message. queue: billing (charges, invoices, refunds), "
                   "technical (errors, outages, bugs), account (login, access, profile), or other. "
                   "severity: critical if many users are blocked, high if one user is blocked, "
                   "else medium or low. Reply with JSON only.")),
        _n("route", "router", 460, 150, "Route by queue", mode="first_match", default="general",
           branches=[
               {"id": "technical", "label": "Technical",
                "condition": {"field": "json.queue", "op": "eq", "value": "technical", "ci": True}},
               {"id": "billing", "label": "Billing",
                "condition": {"field": "json.queue", "op": "eq", "value": "billing", "ci": True}},
               {"id": "general", "label": "General",
                "condition": {"field": "json.queue", "op": "in", "value": ["account", "other"]}},
           ]),
        _n("component", "agent", 700, 0, "Affected component", modelPolicy="cheap", maxTokens=48,
           temperature=0, maxRetries=1,
           responseFormat={"type": "object", "properties": {"component": {"type": "string"}},
                           "required": ["component"]},
           prompt="Name the affected product component in 1-3 words. Reply with JSON only."),
        _n("impact", "agent", 700, 110, "Impact", modelPolicy="cheap", maxTokens=48, temperature=0,
           maxRetries=1,
           responseFormat={"type": "object", "properties": {"scope": {"type": "string",
                           "enum": ["single_user", "some_users", "all_users"]}}, "required": ["scope"]},
           prompt="Who is affected: single_user, some_users or all_users? Reply with JSON only."),
        _n("tech_ticket", "tool", 940, 50, "Engineering ticket", toolName="mock_create_ticket",
           title="[{{component.json.component}}] {{impact.input.json.summary}}", severity="high",
           description="Impact: {{impact.json.scope}}"),
        _n("notify", "tool", 1160, 50, "Page on-call", toolName="mock_send_notification",
           recipient="oncall@example.com", message="Ticket {{result.ticket_id}}: {{result.title}}"),
        _n("billing_ticket", "tool", 940, 220, "Billing ticket", toolName="mock_create_ticket",
           title="Billing: {{json.summary}}", severity="medium", description="{{json.summary}}"),
        _n("reply", "agent", 940, 330, "Draft reply", modelPolicy="cheap", maxTokens=96,
           prompt="Write a two-sentence friendly reply acknowledging the request."),
        _n("out", "output", 1380, 150, "Result"),
    ],
    "edges": [
        _e("in", "classify"), _e("classify", "route"),
        _e("route", "component", "technical"), _e("route", "impact", "technical"),
        _e("component", "tech_ticket"), _e("impact", "tech_ticket"), _e("tech_ticket", "notify"),
        _e("route", "billing_ticket", "billing"),
        _e("route", "reply", "general"),
        _e("notify", "out"), _e("billing_ticket", "out"), _e("reply", "out"),
    ],
}


def _field(name: str, schema: dict[str, Any], prompt: str) -> dict[str, Any]:
    return {"modelPolicy": "cheap", "maxTokens": 64, "temperature": 0, "maxRetries": 1,
            "responseFormat": {"type": "object", "properties": {name: schema}, "required": [name]},
            "prompt": prompt + " Reply with JSON only."}


INVOICE_PROCESSING = {
    "nodes": [
        _n("in", "input", 0, 150, "Invoice text"),
        _n("vendor", "agent", 220, 0, "Vendor", **_field(
            "vendor", {"type": "string"}, "Extract the vendor (company issuing the invoice).")),
        _n("total", "agent", 220, 150, "Total", **_field(
            "total", {"type": "number"}, "Extract the invoice total amount due as a number.")),
        _n("due", "agent", 220, 300, "Due date", **_field(
            "due_date", {"type": "string"}, "Extract the payment due date as YYYY-MM-DD.")),
        # Deterministic guard: small models invent plausible values for absent
        # fields; schema checks pass those. Grounding checks them against the text.
        _n("ground", "tool", 460, 150, "Grounding check", toolName="field_grounding",
           document="{{vendor.input.document}}",
           fields={"vendor": "{{vendor.json.vendor}}", "total": "{{total.json.total}}",
                   "due_date": "{{due.json.due_date}}"}),
        _n("check", "router", 700, 150, "Accept or escalate", mode="first_match", default="escalate",
           branches=[
               {"id": "accept", "label": "Accept (all fields grounded)",
                "condition": {"field": "result.grounded", "op": "eq", "value": True}},
               {"id": "escalate", "label": "Escalate",
                "condition": {"field": "result.grounded", "op": "eq", "value": False}},
           ]),
        _n("strong", "agent", 940, 50, "Strong re-extraction", modelPolicy="strong", maxTokens=128,
           temperature=0, maxRetries=1,
           responseFormat={"type": "object", "properties": {
               "vendor": {"type": "string"}, "total": {"type": ["number", "null"]},
               "due_date": {"type": ["string", "null"]}},
               "required": ["vendor", "total", "due_date"]},
           prompt=("Extract vendor, total (number) and due_date (YYYY-MM-DD) from result.document. "
                   "Use null for anything the document does not state. Reply with JSON only.")),
        # The strong model can invent values too (measured): re-check, and send
        # anything still ungrounded to human review instead of passing it on.
        _n("reground", "tool", 1160, 50, "Re-check", toolName="field_grounding",
           document="{{input.result.document}}",
           fields={"vendor": "{{json.vendor}}", "total": "{{json.total}}", "due_date": "{{json.due_date}}"}),
        _n("check2", "router", 1380, 50, "Grounded after escalation?", mode="first_match",
           default="review",
           branches=[
               {"id": "ok", "label": "Grounded",
                "condition": {"field": "result.grounded", "op": "eq", "value": True}},
               {"id": "review", "label": "Human review",
                "condition": {"field": "result.grounded", "op": "eq", "value": False}},
           ]),
        _n("out_escalated", "output", 1600, 0, "Escalated result"),
        _n("out_review", "output", 1600, 120, "Needs human review"),
        _n("out_accepted", "output", 1160, 250, "Accepted result"),
    ],
    "edges": [
        _e("in", "vendor"), _e("in", "total"), _e("in", "due"),
        _e("vendor", "ground"), _e("total", "ground"), _e("due", "ground"),
        _e("ground", "check"),
        _e("check", "strong", "escalate"), _e("strong", "reground"), _e("reground", "check2"),
        _e("check2", "out_escalated", "ok"), _e("check2", "out_review", "review"),
        _e("check", "out_accepted", "accept"),
    ],
}

RESILIENT_OPS = {
    "nodes": [
        _n("in", "input", 0, 150, "Alert"),
        _n("search", "tool", 220, 50, "Runbook search", toolName="mock_search", query="{{alert}}"),
        _n("metrics", "agent", 220, 250, "Read metrics", modelPolicy="cheap", maxTokens=64,
           prompt="Summarize the alert's likely cause in one sentence."),
        _n("plan", "agent", 460, 150, "Remediation plan", modelPolicy="cheap", maxTokens=96,
           prompt="Propose a three-step remediation plan."),
        _n("ticket", "tool", 700, 150, "Incident ticket", toolName="mock_create_ticket",
           title="Incident: {{input.metrics.input.alert}}", severity="critical"),
        _n("summary", "agent", 940, 150, "Status update", modelPolicy="cheap", maxTokens=64,
           prompt="Write a one-line status update for the incident channel."),
        _n("out", "output", 1160, 150, "Done"),
    ],
    "edges": [
        _e("in", "search"), _e("in", "metrics"),
        _e("search", "plan"), _e("metrics", "plan"),
        _e("plan", "ticket"), _e("ticket", "summary"), _e("summary", "out"),
    ],
}

REFERENCE_TEMPLATES: list[dict[str, Any]] = [
    {
        "slug": "support-incident-triage",
        "name": "Support Incident Triage",
        "description": ("Classify a support message (adaptive model), route by queue, extract "
                        "technical details in parallel, open an idempotent ticket and page on-call."),
        "category": "Reference",
        "tags": ["router", "parallel", "adaptive", "idempotent-tools"],
        "graph": SUPPORT_TRIAGE,
    },
    {
        "slug": "invoice-processing",
        "name": "Invoice Processing",
        "description": ("Extract vendor, total and due date in parallel with a small model; escalate "
                        "to the strong model only when a value is missing or not found in the document."),
        "category": "Reference",
        "tags": ["extraction", "parallel", "grounding", "escalation", "budget"],
        "graph": INVOICE_PROCESSING,
    },
    {
        "slug": "resilient-ops-runbook",
        "name": "Resilient Ops Runbook",
        "description": ("Parallel diagnostics, a remediation plan, an idempotent incident ticket and "
                        "a status update; built to demonstrate crash recovery, replay and diff."),
        "category": "Reference",
        "tags": ["durability", "recovery", "replay"],
        "graph": RESILIENT_OPS,
    },
]
