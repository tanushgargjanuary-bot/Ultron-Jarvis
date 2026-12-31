"""Issue #166: PAI context packs are read-only, active-only, provenance-first.

Candidate/contested/historical/superseded/expired/stale records never
enter a pack as active rules; budgets truncate loudly; a dead source
becomes a stated limitation instead of invented context; retrieved
text is marked untrusted data.
"""

from __future__ import annotations

import json
import unittest

from core.pai_gateway import (GatewayPolicy, McpSearchTransport, PaiGateway,
                              pai_gateway_from_mcp)

NOW = 1_700_000_000.0
DAY = 86400.0


def record(rid, status="active", age_days=1, **over):
    row = {"id": rid, "title": f"title-{rid}", "text": f"text-{rid}",
           "status": status, "updated_at": NOW - age_days * DAY,
           "source_url": f"https://example.invalid/{rid}"}
    row.update(over)
    return row


class FakeTransport:
    def __init__(self, by_db, failing=()):
        self.by_db = by_db
        self.failing = set(failing)
        self.queries = []

    def search(self, database_id, query):
        self.queries.append((database_id, query))
        if database_id in self.failing:
            raise RuntimeError("denied")
        return list(self.by_db.get(database_id, []))


class PaiGatewayTests(unittest.TestCase):
    def _gateway(self, records, failing=(), **policy_kw):
        transport = FakeTransport({"db1": records}, failing=failing)
        return PaiGateway(transport, {"claims": "db1"},
                          policy=GatewayPolicy(**policy_kw))

    def test_active_fresh_record_enters_with_provenance(self):
        pack = self._gateway([record("a")]).get_context_pack("q", now=NOW)
        self.assertTrue(pack.ok)
        self.assertEqual(len(pack.items), 1)
        item = pack.items[0]
        self.assertEqual(item.source_url, "https://example.invalid/a")
        self.assertEqual(item.status, "active")
        self.assertTrue(item.untrusted)
        self.assertEqual(pack.limitations, [])

    def test_non_active_statuses_never_become_rules(self):
        records = [record("c", status="candidate"),
                   record("x", status="contested"),
                   record("h", status="historical"),
                   record("ok")]
        pack = self._gateway(records).get_context_pack("q", now=NOW)
        self.assertEqual([i.record_id for i in pack.items], ["ok"])
        self.assertEqual(pack.skipped.get("status:candidate"), 1)
        self.assertEqual(pack.skipped.get("status:contested"), 1)
        self.assertEqual(pack.skipped.get("status:historical"), 1)

    def test_superseded_expired_and_not_yet_valid_are_skipped(self):
        records = [record("s", superseded_by="b"),
                   record("e", valid_until=NOW - 1),
                   record("f", valid_from=NOW + DAY),
                   record("ok")]
        pack = self._gateway(records).get_context_pack("q", now=NOW)
        self.assertEqual([i.record_id for i in pack.items], ["ok"])
        self.assertEqual(pack.skipped.get("superseded"), 1)
        self.assertEqual(pack.skipped.get("expired"), 1)
        self.assertEqual(pack.skipped.get("not_yet_valid"), 1)

    def test_stale_records_are_skipped_and_reported(self):
        pack = self._gateway([record("old", age_days=90)]).get_context_pack(
            "q", now=NOW)
        self.assertEqual(pack.items, [])
        self.assertEqual(pack.skipped.get("stale"), 1)

    def test_dead_source_is_a_limitation_not_invented_context(self):
        pack = self._gateway([], failing={"db1"}).get_context_pack("q", now=NOW)
        self.assertEqual(pack.items, [])
        self.assertFalse(pack.ok)
        self.assertTrue(any("unavailable" in line for line in pack.limitations))

    def test_unknown_category_is_a_limitation(self):
        gateway = self._gateway([record("a")])
        pack = gateway.get_context_pack("q", categories=["nope"], now=NOW)
        self.assertTrue(any("unknown category" in line
                            for line in pack.limitations))

    def test_char_budget_truncates_loudly(self):
        records = [record("a", text="x" * 100), record("b", text="y" * 100)]
        pack = self._gateway(records, max_chars=150).get_context_pack("q", now=NOW)
        self.assertEqual(len(pack.items), 1)
        self.assertTrue(pack.truncated)

    def test_duplicates_fold(self):
        pack = self._gateway([record("a"), record("a")]).get_context_pack(
            "q", now=NOW)
        self.assertEqual(len(pack.items), 1)
        self.assertEqual(pack.skipped.get("duplicate"), 1)

    def test_contract_is_read_only_retrieval(self):
        contract = self._gateway([]).contract()
        self.assertEqual(contract.name, "pai_context")
        self.assertTrue(contract.read_only)
        self.assertTrue(contract.safe_to_retry_blind)

    def test_pack_dict_is_planner_shaped(self):
        pack = self._gateway([record("a")]).get_context_pack("q", now=NOW)
        data = pack.to_dict()
        self.assertEqual(data["items"][0]["id"], "a")
        self.assertTrue(data["items"][0]["untrusted"])


class FakeMcpClient:
    """Mirrors custom_jarvis.mcp_client.Client.call's flattened answer."""

    def __init__(self, payload=None, *, is_error=False, raw=None):
        self.payload = payload
        self.is_error = is_error
        self.raw = raw
        self.calls = []

    def call(self, tool, arguments=None, timeout=None):
        self.calls.append((tool, arguments))
        if self.raw is not None:
            return self.raw
        return {"text": json.dumps(self.payload), "is_error": self.is_error}


class McpSearchTransportTests(unittest.TestCase):
    """#166: the MCP-shaped transport behind the same read-only gateway."""

    def test_search_maps_database_to_tool_and_returns_records(self):
        client = FakeMcpClient({"records": [record("a"), record("b")]})
        transport = McpSearchTransport(client, {"db1": "pai.search"})
        rows = transport.search("db1", "auth rules")
        self.assertEqual([r["id"] for r in rows], ["a", "b"])
        self.assertEqual(client.calls,
                         [("pai.search", {"database_id": "db1",
                                           "query": "auth rules"})])

    def test_gateway_pack_over_mcp_transport_keeps_provenance(self):
        client = FakeMcpClient({"records": [record("a")]})
        gateway = pai_gateway_from_mcp(client, {"claims": "db1"},
                                       {"db1": "pai.search"})
        pack = gateway.get_context_pack("q", now=NOW)
        self.assertEqual([i.record_id for i in pack.items], ["a"])
        self.assertEqual(pack.items[0].source_url,
                         "https://example.invalid/a")
        self.assertEqual(pack.limitations, [])

    def test_unmapped_database_is_a_limitation_not_a_crash(self):
        client = FakeMcpClient({"records": [record("a")]})
        gateway = pai_gateway_from_mcp(client, {"claims": "dbX"},
                                       {"db1": "pai.search"})
        pack = gateway.get_context_pack("q", now=NOW)
        self.assertEqual(pack.items, [])
        self.assertIn("LookupError", pack.limitations[0])

    def test_unconfigured_client_is_a_limitation(self):
        gateway = pai_gateway_from_mcp(None, {"claims": "db1"},
                                       {"db1": "pai.search"})
        pack = gateway.get_context_pack("q", now=NOW)
        self.assertEqual(pack.items, [])
        self.assertIn("RuntimeError", pack.limitations[0])

    def test_error_answer_and_garbage_answer_are_limitations(self):
        for client in (FakeMcpClient({"records": []}, is_error=True),
                       FakeMcpClient(raw={"text": "not json at all",
                                          "is_error": False})):
            gateway = pai_gateway_from_mcp(client, {"claims": "db1"},
                                           {"db1": "pai.search"})
            pack = gateway.get_context_pack("q", now=NOW)
            self.assertEqual(pack.items, [])
            self.assertEqual(len(pack.limitations), 1)

    def test_raw_structured_content_result_decodes(self):
        client = FakeMcpClient(raw={"structuredContent": {"results": [record("z")]}})
        transport = McpSearchTransport(client, {"db1": "pai.search"})
        self.assertEqual([r["id"] for r in transport.search("db1", "q")], ["z"])


if __name__ == "__main__":
    unittest.main()
