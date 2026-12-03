"""Multimodal reference workflows (Phase 48; documented in docs/workflows/multimodal.md).

A. document-review-evidence   - document fields with page evidence; a router sends
   anything missing, unverified or conflicting to human review, else approves.
B. visual-incident-triage     - a vision model reads an alert screenshot; retrieval
   finds the matching runbook page; an agent plans; an idempotent ticket is opened.
C. audio-support-intelligence - whisper.cpp transcribes a call; an agent classifies
   the transcript; urgent calls open a ticket and page on-call, others get a reply.
D. cross-modal-briefing       - a document, a screenshot and a call are processed in
   parallel branches and joined into one briefing.

Each runs on Stagehand-hosted local models by default (resourceMode free_only).
Inputs are artifacts named in ``input.artifacts`` (upload them first).
"""

from __future__ import annotations

from typing import Any

from app.services.reference_workflows import _e, _n

_INVOICE_FIELDS = [
    {"name": "invoice_number", "type": "string", "description": "the invoice's own number"},
    {"name": "total", "type": "number", "description": "the total amount due"},
    {"name": "date", "type": "date", "description": "the invoice date"},
    {"name": "po_number", "type": "string", "description": "the purchase order number, if printed"},
]

DOCUMENT_REVIEW = {
    "nodes": [
        _n("in", "input", 0, 150, "Invoice (PDF or scan)"),
        _n("doc", "document", 220, 150, "Read invoice", artifacts="invoice", mode="auto", fields=_INVOICE_FIELDS,
           minOcrConfidence=70, maxTokens=256),
        _n("check", "router", 460, 150, "Evidence complete?", mode="first_match", default="approve",
           branches=[
               {"id": "review", "label": "Needs review",
                "condition": {"field": "needs_review", "op": "eq", "value": True}},
               {"id": "approve", "label": "Approve",
                "condition": {"field": "needs_review", "op": "eq", "value": False}},
           ]),
        _n("review", "tool", 700, 60, "Review ticket", toolName="mock_create_ticket",
           title="Review invoice {{fields.invoice_number}}", severity="medium",
           description="Reasons: {{review_reasons}}"),
        _n("approve", "tool", 700, 240, "Approve", toolName="mock_send_notification",
           recipient="ap@example.com",
           message="Invoice {{fields.invoice_number}} approved: total {{fields.total}} (evidence on file)"),
        _n("out", "output", 940, 150, "Result"),
    ],
    "edges": [_e("in", "doc"), _e("doc", "check"), _e("check", "review", "review"),
              _e("check", "approve", "approve"), _e("review", "out"), _e("approve", "out")],
}

_ALERT_SCHEMA = {
    "type": "object",
    "properties": {"service": {"type": "string"}, "error_code": {"type": "string"},
                   "region": {"type": "string"}, "headline": {"type": "string"}},
    "required": ["service", "error_code", "region", "headline"],
}

VISUAL_TRIAGE = {
    "nodes": [
        _n("in", "input", 0, 150, "Alert screenshot + runbooks"),
        _n("see", "vision", 220, 150, "Read alert", artifacts="screenshot", responseFormat=_ALERT_SCHEMA,
           maxTokens=128,
           prompt=("Read this alert screenshot. Extract the affected service, the error code, the region and "
                   "a one-line headline as JSON. Copy values exactly as shown.")),
        _n("find", "retrieve", 460, 60, "Find runbook", artifacts=["runbook"], topK=2, minScore=0.2,
           query="{{json.service}} {{json.headline}} error {{json.error_code}}"),
        _n("plan", "agent", 700, 150, "Plan response", modelPolicy="strong", maxTokens=200, temperature=0,
           prompt=("You are on call. Using only the alert and the runbook excerpts, give the first three "
                   "actions as a short numbered list. Cite runbook excerpts as [1], [2]."),
           inputTemplate="Alert: {{see.json}}\n\nRunbook excerpts:\n{{find.context}}"),
        _n("ticket", "tool", 940, 150, "Incident ticket", toolName="mock_create_ticket",
           title="[{{input.see.json.service}}] {{input.see.json.error_code}} in {{input.see.json.region}}",
           severity="high", description="{{text}}"),
        _n("out", "output", 1160, 150, "Result"),
    ],
    "edges": [_e("in", "see"), _e("see", "find"), _e("see", "plan"), _e("find", "plan"), _e("plan", "ticket"),
              _e("ticket", "out")],
}

_CALL_SCHEMA = {
    "type": "object",
    "properties": {"intent": {"type": "string", "enum": ["billing", "technical", "cancellation", "other"]},
                   "urgency": {"type": "string", "enum": ["low", "normal", "urgent"]},
                   "summary": {"type": "string", "description": "one sentence: what the caller needs"}},
    "required": ["intent", "urgency", "summary"],
}

AUDIO_SUPPORT = {
    "nodes": [
        _n("in", "input", 0, 150, "Support call (audio)"),
        _n("hear", "transcribe", 220, 150, "Transcribe", artifacts="call", language="auto"),
        _n("classify", "agent", 460, 150, "Classify call", modelPolicy="strong", maxTokens=128, temperature=0,
           responseFormat=_CALL_SCHEMA,
           prompt=("Classify this support call from its transcript (speech only; tone is not available). "
                   "urgency is urgent when the caller is blocked now or reports a failure affecting work; "
                   "normal otherwise; low for questions. summary is one sentence saying what the caller needs. "
                   "Reply with JSON only."),
           inputTemplate="Transcript ({{language}}): {{text}}"),
        _n("route", "router", 700, 150, "Urgent?", mode="first_match", default="reply",
           branches=[{"id": "urgent", "label": "Urgent",
                      "condition": {"field": "json.urgency", "op": "eq", "value": "urgent", "ci": True}},
                     {"id": "reply", "label": "Reply",
                      "condition": {"field": "json.urgency", "op": "in", "value": ["low", "normal"]}}]),
        _n("ticket", "tool", 940, 60, "Ticket", toolName="mock_create_ticket",
           title="Call: {{json.summary}}", severity="high", description="Intent: {{json.intent}}"),
        _n("page", "tool", 1160, 60, "Page on-call", toolName="mock_send_notification",
           recipient="oncall@example.com", message="Urgent call, ticket {{result.ticket_id}}"),
        _n("reply", "agent", 940, 240, "Draft follow-up", modelPolicy="strong", maxTokens=160, temperature=0.2,
           prompt=("Write a short, polite follow-up email (at most three sentences) to the caller, answering "
                   "what they asked for. Do not promise anything the transcript does not support."),
           inputTemplate="Summary: {{json.summary}}\nWhat the caller said: {{input.text}}"),
        _n("out", "output", 1380, 150, "Result"),
    ],
    "edges": [_e("in", "hear"), _e("hear", "classify"), _e("classify", "route"),
              _e("route", "ticket", "urgent"), _e("ticket", "page"), _e("route", "reply", "reply"),
              _e("page", "out"), _e("reply", "out")],
}

CROSS_MODAL = {
    "nodes": [
        _n("in", "input", 0, 200, "Document, screenshot and call"),
        _n("doc", "document", 240, 60, "Contract terms", artifacts="contract", mode="auto",
           fields=[{"name": "customer", "type": "string"}, {"name": "monthly_fee", "type": "number"},
                   {"name": "uptime_commitment", "type": "string", "description": "the promised uptime"}]),
        _n("see", "vision", 240, 200, "Status screenshot", artifacts="screenshot", maxTokens=96,
           prompt="Which service is degraded and what is the current uptime shown? Answer in one sentence."),
        _n("hear", "transcribe", 240, 340, "Customer call", artifacts="call"),
        _n("brief", "agent", 520, 200, "Account briefing", modelPolicy="strong", maxTokens=400, temperature=0,
           prompt=("Write a short account briefing for the account manager: what the contract promises, what the "
                   "status page shows, what the customer said, and whether the commitment looks breached. "
                   "After each fact cite its source in brackets: [contract], [status screenshot] or [call]."),
           inputTemplate=("Contract fields: {{doc.fields}}\n"
                          "Status screenshot: {{see.text}}\nCall transcript: {{hear.text}}")),
        _n("out", "output", 760, 200, "Briefing"),
    ],
    "edges": [_e("in", "doc"), _e("in", "see"), _e("in", "hear"), _e("doc", "brief"), _e("see", "brief"),
              _e("hear", "brief"), _e("brief", "out")],
}

MULTIMODAL_TEMPLATES: list[dict[str, Any]] = [
    {"slug": "document-review-evidence", "name": "Document Review with Evidence",
     "description": ("Extract invoice fields from a PDF or scan with page evidence; anything missing, unverified "
                     "or conflicting goes to human review, the rest is approved."),
     "category": "Multimodal", "tags": ["document", "ocr", "evidence", "router"], "graph": DOCUMENT_REVIEW},
    {"slug": "visual-incident-triage", "name": "Visual Incident Triage",
     "description": ("A local vision model reads an alert screenshot, retrieval finds the matching runbook page, "
                     "an agent plans the response and an idempotent ticket is opened."),
     "category": "Multimodal", "tags": ["vision", "retrieval", "idempotent-tools"], "graph": VISUAL_TRIAGE},
    {"slug": "audio-support-intelligence", "name": "Audio Support Intelligence",
     "description": ("Transcribe a support call locally (speech only), classify it, and open a ticket and page "
                     "on-call for urgent calls or draft a follow-up otherwise."),
     "category": "Multimodal", "tags": ["audio", "transcription", "router"], "graph": AUDIO_SUPPORT},
    {"slug": "cross-modal-briefing", "name": "Cross-Modal Account Briefing",
     "description": ("Process a contract, a status screenshot and a customer call in parallel branches and join "
                     "them into one sourced briefing."),
     "category": "Multimodal", "tags": ["document", "vision", "audio", "parallel"], "graph": CROSS_MODAL},
]
