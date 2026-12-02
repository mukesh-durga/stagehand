"""Example connectors (contract ``stagehand.connector/v1``).

They talk to the local mock enterprise systems in ``demos/mock_enterprise``.
They are examples of the connector contract, not integrations with any
commercial product. Each shows a different safety class:

* ``helpdesk@1`` (ticket management)
  - ``create_ticket``: side effect; the target deduplicates by
    ``Idempotency-Key`` (``idempotency="key"``), so an ambiguous attempt is
    simply retried.
  - ``get_ticket``: read-only.
  - Options adapt it per customer: priority scheme, queue, default tags.
* ``docstore@1`` (document ingestion)
  - ``ingest_document``: a legacy-style API without idempotency keys
    (``idempotency="none"``), but documents can be found by an external
    reference (``reconciliation="lookup"``). An ambiguous attempt is resolved
    by a lookup after the attempt's deadline (A-TL-7), then executed again only
    if nothing was applied.
* ``knowledge@1`` (internal knowledge retrieval)
  - ``search``: read-only, ranked passages from a collection.
"""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from worker.integrations.connector import Call, Connector, Operation, register_connector
from worker.tools.base import LenientModel

Severity = Literal["low", "medium", "high", "critical"]


# --- helpdesk@1 ------------------------------------------------------------------------------


class HelpdeskOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Stagehand severity -> this customer's priority value.
    priority_map: dict[Severity, str] = Field(
        default={"low": "low", "medium": "normal", "high": "high", "critical": "urgent"})
    queue: str = Field(default="support", pattern=r"^[A-Za-z0-9_-]{1,40}$")
    default_tags: list[str] = Field(default=[], max_length=10)


class CreateTicketInput(LenientModel):
    title: str = Field(min_length=1, max_length=200)
    severity: Severity = "medium"
    description: str = Field(default="", max_length=8000)
    tags: list[str] = Field(default=[], max_length=10)


class TicketOutput(BaseModel):
    ticket_id: str
    number: str
    status: str
    priority: str
    queue: str
    url_path: str
    replayed: bool = False


class GetTicketInput(LenientModel):
    ticket_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


def _ticket(data: dict[str, Any], replayed: bool = False) -> dict[str, Any]:
    return {"ticket_id": str(data["id"]), "number": str(data["number"]), "status": str(data["status"]),
            "priority": str(data["priority"]), "queue": str(data["queue"]),
            "url_path": f"/tickets/{data['id']}", "replayed": bool(data.get("replayed", replayed))}


class HelpdeskConnector(Connector):
    system = "helpdesk"
    version = 1
    description = "Ticket management (local mock helpdesk)."
    options_model = HelpdeskOptions
    operations = (
        Operation("create_ticket", "Open a ticket in the helpdesk.", CreateTicketInput, TicketOutput,
                  handler="create_ticket", side_effect=True, idempotency="key"),
        Operation("get_ticket", "Read a ticket's current state.", GetTicketInput, TicketOutput,
                  handler="get_ticket"),
    )

    def create_ticket(self, data: dict[str, Any], call: Call) -> dict[str, Any]:
        opts: HelpdeskOptions = self.options  # type: ignore[assignment]
        body = {
            "subject": data["title"],
            "body": data.get("description", ""),
            "priority": opts.priority_map[data.get("severity", "medium")],
            "queue": opts.queue,
            "tags": sorted({*opts.default_tags, *data.get("tags", [])}),
        }
        resp = self.http.request("POST", "/v1/tickets", body=body,
                                 idempotency_key=call.idempotency_key, deadline_ms=call.deadline_ms)
        return _ticket(resp)

    def get_ticket(self, data: dict[str, Any], call: Call) -> dict[str, Any]:
        resp = self.http.request("GET", f"/v1/tickets/{quote(data['ticket_id'], safe='')}",
                                 deadline_ms=call.deadline_ms)
        return _ticket(resp)


# --- docstore@1 ------------------------------------------------------------------------------


class DocstoreOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collection: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    max_document_chars: int = Field(default=20_000, ge=100, le=200_000)


class IngestInput(LenientModel):
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=200_000)
    source: str = Field(default="", max_length=200)


class IngestOutput(BaseModel):
    document_id: str
    collection: str
    chunks: int
    external_ref: str


def _doc(data: dict[str, Any]) -> dict[str, Any]:
    return {"document_id": str(data["id"]), "collection": str(data["collection"]),
            "chunks": int(data["chunks"]), "external_ref": str(data["external_ref"])}


class DocstoreConnector(Connector):
    system = "docstore"
    version = 1
    description = "Document ingestion (local mock document store, no idempotency keys)."
    options_model = DocstoreOptions
    operations = (
        Operation("ingest_document", "Ingest a document into the knowledge collection.", IngestInput,
                  IngestOutput, handler="ingest", side_effect=True, idempotency="none",
                  reconciliation="lookup", lookup="find_ingested"),
    )

    def ingest(self, data: dict[str, Any], call: Call) -> dict[str, Any]:
        opts: DocstoreOptions = self.options  # type: ignore[assignment]
        text = data["text"][: opts.max_document_chars]
        body = {"collection": opts.collection, "title": data["title"], "text": text,
                "external_ref": call.idempotency_key or "", "metadata": {"source": data.get("source", "")}}
        return _doc(self.http.request("POST", "/v1/documents", body=body, deadline_ms=call.deadline_ms))

    def find_ingested(self, data: dict[str, Any], call: Call) -> dict[str, Any] | None:
        """The document this invocation created, if any (searched by external_ref)."""
        resp = self.http.request("GET", "/v1/documents", query={"external_ref": call.idempotency_key or ""},
                                 deadline_ms=call.deadline_ms)
        docs = resp.get("documents") or []
        return _doc(docs[0]) if docs else None


# --- knowledge@1 -----------------------------------------------------------------------------


class KnowledgeOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collection: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    max_top_k: int = Field(default=5, ge=1, le=20)


class SearchInput(LenientModel):
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=3, ge=1, le=20)


class Passage(BaseModel):
    document_id: str
    title: str
    text: str
    score: float


class SearchOutput(BaseModel):
    collection: str
    passages: list[Passage]
    context: str  # passages joined, for an agent prompt


class KnowledgeConnector(Connector):
    system = "knowledge"
    version = 1
    description = "Internal knowledge retrieval (local mock search over ingested documents)."
    options_model = KnowledgeOptions
    operations = (
        Operation("search", "Search the internal knowledge collection.", SearchInput, SearchOutput,
                  handler="search"),
    )

    def search(self, data: dict[str, Any], call: Call) -> dict[str, Any]:
        opts: KnowledgeOptions = self.options  # type: ignore[assignment]
        top_k = min(int(data.get("top_k", 3)), opts.max_top_k)
        resp = self.http.request("POST", "/v1/search",
                                 body={"collection": opts.collection, "query": data["query"], "top_k": top_k},
                                 deadline_ms=call.deadline_ms)
        passages = [{"document_id": str(p["document_id"]), "title": str(p["title"]), "text": str(p["text"]),
                     "score": float(p["score"])} for p in resp.get("results") or []]
        context = "\n\n".join(f"[{p['title']}] {p['text']}" for p in passages)
        return {"collection": opts.collection, "passages": passages, "context": context}


for _cls in (HelpdeskConnector, DocstoreConnector, KnowledgeConnector):
    register_connector(_cls)
