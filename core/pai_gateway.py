"""PAI context gateway: read-only, provenance-bearing context packs (#166).

ULTRON's planner should reason over live, scoped PAI/Notion context — not
a second memory database, and never stale or invented records posing
as active rules. This module is the gateway core ULTRON consumes:

* retrieval goes through an injected transport (the canonical PAI
  service / Notion MCP client plugs in there; no copy of any retrieval
  engine lives in this repository, and none is created here);
* only ACTIVE, in-validity, unsuperseded, fresh records enter a pack —
  candidate/contested/historical records are counted as skipped,
  never silently promoted;
* every item carries provenance (record id, database, source URL,
  updated-at, status), and retrieved text is marked untrusted data,
  never instructions;
* a token budget caps the pack; truncation is reported, not hidden;
* a denied/missing/stale source becomes an explicit limitation in the
  pack — the caller decides whether missing context blocks its action,
  the gateway never guesses to fill the gap.

Read-only by construction: the gateway exposes search and pack
retrieval only. There is no create/update/delete surface to misuse,
and authorization is never cached as authority — each pack call goes
to the transport.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from core.capability_contract import CapabilityContract


@dataclass(frozen=True)
class GatewayPolicy:
    """Freshness, status and budget rules enforced on every pack."""

    max_age_s: float = 30 * 86400.0       # records older than this are stale
    max_records: int = 12
    max_chars: int = 6000                 # rough token budget for the pack


@dataclass(frozen=True)
class ContextItem:
    """One provenance-bearing record inside a context pack."""

    record_id: str
    category: str
    title: str
    text: str
    source_url: str = ""
    updated_at: float = 0.0
    status: str = "active"
    untrusted: bool = True                # retrieved content is data, not instructions

    def to_dict(self) -> dict:
        return {
            "id": self.record_id,
            "category": self.category,
            "title": self.title,
            "text": self.text,
            "source_url": self.source_url,
            "updated_at": self.updated_at,
            "status": self.status,
            "untrusted": self.untrusted,
        }


@dataclass
class ContextPack:
    """The stable contract handed to the planner/provider route."""

    query: str
    items: list = field(default_factory=list)
    limitations: list = field(default_factory=list)
    skipped: dict = field(default_factory=dict)   # reason -> count
    truncated: bool = False

    @property
    def ok(self) -> bool:
        """True when at least one source answered (limitations may still apply)."""
        return not self.limitations or bool(self.items)

    def to_dict(self) -> dict:
        return {
            "query": self.query,
            "items": [item.to_dict() for item in self.items],
            "limitations": list(self.limitations),
            "skipped": dict(self.skipped),
            "truncated": self.truncated,
        }


def _skip_reason(record: dict, now: float, policy: GatewayPolicy) -> str:
    """Why a record may not enter a pack, or "" when it may."""
    status = str(record.get("status") or "").strip().lower()
    if status != "active":
        return f"status:{status or 'unknown'}"
    if record.get("superseded_by"):
        return "superseded"
    valid_from = record.get("valid_from")
    valid_until = record.get("valid_until")
    if valid_from is not None and now < float(valid_from):
        return "not_yet_valid"
    if valid_until is not None and now > float(valid_until):
        return "expired"
    updated_at = record.get("updated_at")
    if updated_at is None or now - float(updated_at) > policy.max_age_s:
        return "stale"
    return ""


def _to_item(record: dict, category: str) -> ContextItem:
    return ContextItem(
        record_id=str(record.get("id") or ""),
        category=category,
        title=str(record.get("title") or ""),
        text=str(record.get("text") or record.get("summary") or ""),
        source_url=str(record.get("source_url") or record.get("url") or ""),
        updated_at=float(record.get("updated_at") or 0.0),
        status=str(record.get("status") or "active"),
    )


class PaiGateway:
    """Read-only context packs over an injected PAI/Notion transport.

    The transport needs one method: search(database_id, query) ->
    iterable of record dicts (id/title/text/status/updated_at/...).
    """

    def __init__(self, transport, databases: dict, *,
                 policy: GatewayPolicy | None = None) -> None:
        self._transport = transport
        self._databases = {str(k): str(v) for k, v in (databases or {}).items()}
        self._policy = policy or GatewayPolicy()

    def contract(self) -> CapabilityContract:
        """The capability this gateway exposes: read-only retrieval."""
        return CapabilityContract(name="pai_context", kind="bridge",
                                  required_args=("query",), read_only=True)

    def get_context_pack(self, query: str, *, categories=None,
                         now: float | None = None) -> ContextPack:
        """Retrieve a filtered, budgeted, provenance-bearing pack for *query*."""
        stamp = time.time() if now is None else float(now)
        pack = ContextPack(query=str(query or ""))
        wanted = categories or list(self._databases)
        candidates: list[ContextItem] = []
        for category in wanted:
            database_id = self._databases.get(category)
            if not database_id:
                pack.limitations.append(f"unknown category: {category}")
                continue
            try:
                records = list(self._transport.search(database_id, pack.query))
            except Exception as error:  # transport failure is a limitation, not a crash
                pack.limitations.append(
                    f"{category} unavailable ({type(error).__name__})")
                continue
            for record in records:
                if not isinstance(record, dict):
                    pack.skipped["malformed"] = pack.skipped.get("malformed", 0) + 1
                    continue
                reason = _skip_reason(record, stamp, self._policy)
                if reason:
                    pack.skipped[reason] = pack.skipped.get(reason, 0) + 1
                    continue
                candidates.append(_to_item(record, category))
        candidates.sort(key=lambda item: -item.updated_at)
        seen: set[str] = set()
        total_chars = 0
        for item in candidates:
            if item.record_id and item.record_id in seen:
                pack.skipped["duplicate"] = pack.skipped.get("duplicate", 0) + 1
                continue
            seen.add(item.record_id)
            if len(pack.items) >= self._policy.max_records:
                pack.truncated = True
                continue
            if total_chars + len(item.text) > self._policy.max_chars and pack.items:
                pack.truncated = True
                continue
            pack.items.append(item)
            total_chars += len(item.text)
        return pack


# -- MCP transport adapter (#166) ----------------------------------------------
#
# PaiGateway speaks one transport verb: search(database_id, query) ->
# record dicts. The canonical PAI service is reached in this codebase
# through the MCP client (custom_jarvis.mcp_client.Client.call), whose
# answers arrive flattened to {"text": ..., "is_error": ...}. This
# adapter bridges the two shapes WITHOUT inventing a retrieval engine:
# the server does the searching; we only map the database to the
# server's tool, pass the query through, and decode the record list
# out of whatever container the answer arrived in. Every failure —
# unmapped database, dead client, undecodable answer — raises, and
# PaiGateway turns that into an explicit per-category limitation. The
# adapter never fabricates a record to fill a gap.


def _records_from_payload(payload) -> list | None:
    """Record list out of one decoded JSON value, or None: not records."""
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("records", "results", "items", "data"):
            rows = payload.get(key)
            if isinstance(rows, list):
                return [row for row in rows if isinstance(row, dict)]
    return None


def _records_from_mcp_result(result) -> list:
    """Decode record dicts from an MCP client answer.

    Accepts the shapes Client.call produces ({"text": <json>}) and
    raw tools/call results (content blocks / structuredContent).
    Anything else raises ValueError — an undecodable answer is a
    limitation in the pack, never an invented record.
    """
    if isinstance(result, dict) and "text" in result and "content" not in result:
        if result.get("is_error"):
            raise RuntimeError("MCP search tool reported an error")
        rows = _records_from_payload(_json_or_text(result.get("text")))
        if rows is not None:
            return rows
        raise ValueError("MCP search answer carries no record list")
    if isinstance(result, dict):
        structured = result.get("structuredContent")
        rows = _records_from_payload(structured)
        if rows is not None:
            return rows
        texts = [str(item.get("text") or "")
                 for item in (result.get("content") or [])
                 if isinstance(item, dict) and item.get("type") == "text"]
        for text in texts:
            rows = _records_from_payload(_json_or_text(text))
            if rows is not None:
                return rows
    rows = _records_from_payload(result)
    if rows is not None:
        return rows
    raise ValueError("unrecognised MCP search result shape")


def _json_or_text(text):
    text = str(text or "").strip()
    if text.startswith(("{", "[")):
        try:
            return json.loads(text)
        except ValueError:
            return text
    return text


class McpSearchTransport:
    """PaiGateway transport over an MCP client (#166, read-only).

    `tool_by_database` maps each PAI database id to the MCP tool that
    searches it; the tool receives {"database_id", "query"} arguments.
    The client is any object with call(tool, arguments) — the real
    custom_jarvis.mcp_client.Client, or a test double. A missing
    client (service not configured) raises on every search, which the
    gateway reports as a limitation per category.
    """

    def __init__(self, client, tool_by_database: dict) -> None:
        self._client = client
        self._tools = {str(k): str(v) for k, v in (tool_by_database or {}).items()}

    def search(self, database_id, query):
        if self._client is None:
            raise RuntimeError("PAI MCP client is not configured")
        tool = self._tools.get(str(database_id))
        if not tool:
            raise LookupError(f"no MCP tool mapped for database {database_id}")
        call = getattr(self._client, "call", None) or getattr(
            self._client, "call_tool", None)
        if call is None:
            raise TypeError("MCP client exposes neither call() nor call_tool()")
        result = call(tool, {"database_id": str(database_id),
                             "query": str(query or "")})
        return _records_from_mcp_result(result)


def pai_gateway_from_mcp(client, databases: dict, tool_by_database: dict,
                         *, policy: GatewayPolicy | None = None) -> PaiGateway:
    """Build the read-only gateway over an MCP transport in one step."""
    return PaiGateway(McpSearchTransport(client, tool_by_database), databases,
                      policy=policy)
