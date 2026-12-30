"""Issue #162 first slice: one contract shape, parity made mechanical.

The real-source test builds contracts from the actual tool catalog
and the planner's actual ToolRegistry and asserts the parity report
computes over both — planner-only capabilities (tools the planner can
run that the catalogued voice/main world does not describe) are the
#162 divergence, as data. Fail-closed validation is proven directly.
"""

from __future__ import annotations

import unittest

from core.capability_contract import (
    CapabilityContract,
    contracts_from_catalog,
    contracts_from_registry,
    parity_report,
    validate_call,
)
from core.tool_catalog import build as build_catalog
from custom_jarvis.tools import registry as planner_registry


class CapabilityContractTests(unittest.TestCase):
    def test_validate_call_allows_complete_call(self):
        contract = CapabilityContract(name="read_file",
                                      required_args=("path",))
        decision = validate_call(contract, {"path": "x.txt"})
        self.assertTrue(decision.allow)
        self.assertEqual(decision.violations, ())

    def test_validate_call_refuses_unknown_capability(self):
        decision = validate_call(None, {})
        self.assertFalse(decision.allow)
        self.assertIn("unknown capability", decision.violations)

    def test_validate_call_refuses_missing_required_and_non_dict(self):
        contract = CapabilityContract(name="read_file",
                                      required_args=("path",))
        self.assertFalse(validate_call(contract, {}).allow)
        self.assertFalse(validate_call(contract, ["path"]).allow)

    def test_unknown_safety_flags_never_read_as_safe(self):
        unknown = CapabilityContract(name="mystery")
        self.assertFalse(unknown.safe_to_retry_blind)
        known = CapabilityContract(name="peek", read_only=True)
        self.assertTrue(known.safe_to_retry_blind)

    def test_parity_report_splits_by_membership(self):
        catalog = {"a": object(), "b": object()}
        registry = {"b": object(), "c": object()}
        report = parity_report(catalog, registry)
        self.assertEqual(report.planner_only, ["c"])
        self.assertEqual(report.catalog_only, ["a"])
        self.assertEqual(report.shared, ["b"])
        self.assertFalse(report.in_parity)

    def test_real_sources_build_and_compare(self):
        catalog = contracts_from_catalog(build_catalog())
        registry = contracts_from_registry(planner_registry.list_tools())
        self.assertTrue(catalog, "tool catalog produced no entries")
        self.assertTrue(registry, "planner registry produced no tools")
        report = parity_report(catalog, registry)
        # The planner registry is populated from real tool modules.
        self.assertTrue(report.shared or report.planner_only,
                        "expected overlap or planner-only divergence")
        for contract in registry.values():
            self.assertEqual(contract.kind, "registry")
            self.assertIsNone(contract.read_only)  # unknown, never assumed


if __name__ == "__main__":
    unittest.main()
