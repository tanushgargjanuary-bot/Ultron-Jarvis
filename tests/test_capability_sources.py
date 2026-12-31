"""#162: every capability source builds contracts; coverage is measured."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.capability_contract import (
    SOURCE_KINDS,
    contracts_by_source,
    contracts_from_mcp,
    name_collisions,
    source_coverage,
)


class McpContractTests(unittest.TestCase):

    def test_mcp_rows_build_mcp_kind_with_required_args(self):
        tools = [
            {"name": "search", "description": "d",
             "parameters": {"type": "object", "required": ["q"],
                            "properties": {"q": {"type": "string"}}}},
            {"name": "ping", "parameters": {}},
            "not-a-dict",
            {"parameters": {}},
        ]
        contracts = contracts_from_mcp(tools)
        self.assertEqual(sorted(contracts), ["ping", "search"])
        self.assertEqual(contracts["search"].kind, "mcp")
        self.assertEqual(contracts["search"].required_args, ("q",))
        # An MCP server's word is never safety evidence.
        self.assertIsNone(contracts["search"].read_only)
        self.assertIsNone(contracts["search"].idempotent)


class SourceMapTests(unittest.TestCase):

    def test_every_kind_is_present_even_when_empty(self):
        grouped = contracts_by_source()
        self.assertEqual(sorted(grouped), sorted(SOURCE_KINDS))
        for kind in SOURCE_KINDS:
            self.assertEqual(grouped[kind], {})

    def test_coverage_measures_poverty_honestly(self):
        from core.capability_contract import CapabilityContract

        grouped = contracts_by_source(
            registry_tools=[{"name": "t", "parameters": {"required": ["x"]}}],
            mcp_tools=[{"name": "m", "parameters": {}}])
        grouped["registry"]["known"] = CapabilityContract(
            name="known", kind="registry", read_only=True, verifier="v1")
        coverage = source_coverage(grouped)
        self.assertEqual(coverage["registry"]["count"], 2)
        self.assertEqual(coverage["registry"]["with_required_args"], 1)
        self.assertEqual(coverage["registry"]["read_only_known"], 1)
        self.assertEqual(coverage["registry"]["with_verifier"], 1)
        self.assertEqual(coverage["mcp"]["count"], 1)
        self.assertEqual(coverage["inline"]["count"], 0)

    def test_collisions_are_visible(self):
        grouped = contracts_by_source(
            registry_tools=[{"name": "read_file", "parameters": {}}],
            mcp_tools=[{"name": "read_file", "parameters": {}},
                       {"name": "unique", "parameters": {}}])
        collisions = name_collisions(grouped)
        self.assertEqual(collisions, {"read_file": ["mcp", "registry"]})

    def test_real_sources_cover_catalog_kinds(self):
        from core.tool_catalog import build as build_catalog

        grouped = contracts_by_source(catalog_entries=build_catalog())
        coverage = source_coverage(grouped)
        self.assertGreater(coverage["inline"]["count"], 0)
        kinds_seen = {k for k in SOURCE_KINDS if coverage[k]["count"]}
        self.assertLessEqual(
            {"inline", "action", "plugin", "bridge"}, kinds_seen | {"mcp"})


if __name__ == "__main__":
    unittest.main()
