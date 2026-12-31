"""One machine-readable capability contract every execution path can share.

Issue #162's first slice. Today the paths diverge in enforceable ways:

* voice/main: model declaration -> core.custom_gate (policy.decide,
  freeze/confirm) -> core.tool_gateway.ToolGateway (ExecutionContext
  with args digest, timeout, outcome contract);
* planner (custom_jarvis/planner.py): brain -> ToolRegistry.execute
  directly — no gateway, no policy decision, no ExecutionContext.

This module defines the shared contract shape and the parity report
that makes the divergence mechanical instead of anecdotal:

* CapabilityContract — name, kind (inline/action/plugin/bridge/
  registry/mcp), required-argument names, read-only and idempotent
  flags (None = unknown, and unknown is never treated as safe),
  timeout, and the postcondition-verifier label;
* contracts_from_catalog / contracts_from_registry — build contracts
  from the two existing sources (core/tool_catalog entries and
  custom_jarvis ToolRegistry definitions), without inventing a third
  catalogue;
* parity_report — which capabilities exist on one path but not the
  other (planner-only tools are the #162 finding, as data);
* validate_call — fail-closed pre-flight: unknown tool, non-dict args,
  or missing required arguments refuse before any handler runs.

Enforcement now runs in the planner loop (custom_jarvis/planner.py
pre-flight before execution, and planner execution routes through
ToolGateway by class default) and in the task-DAG executor
(custom_jarvis/task_dag_executor.py). contracts_by_source /
source_coverage / name_collisions map every capability source
(inline/action/plugin/bridge/registry/mcp) as data. See
docs/CAPABILITY_CONTRACT_MAP.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CapabilityContract:
    """The enforceable minimum every execution path must honour."""

    name: str
    kind: str = "registry"          # inline | action | plugin | bridge | registry | mcp
    required_args: tuple = ()
    read_only: bool | None = None   # None = unknown -> never assumed safe
    idempotent: bool | None = None
    timeout_s: float | None = None
    verifier: str = ""              # postcondition label, "" = unverified

    @property
    def safe_to_retry_blind(self) -> bool:
        """Only a known read-only or known idempotent tool may retry."""
        return self.read_only is True or self.idempotent is True


@dataclass(frozen=True)
class ContractDecision:
    allow: bool
    violations: tuple = ()
    contract: CapabilityContract | None = None


@dataclass
class ParityReport:
    """Where the catalogued world and the planner's world disagree."""

    planner_only: list = field(default_factory=list)
    catalog_only: list = field(default_factory=list)
    shared: list = field(default_factory=list)

    @property
    def in_parity(self) -> bool:
        return not self.planner_only and not self.catalog_only


def contracts_from_catalog(entries) -> dict[str, CapabilityContract]:
    """Contracts from core/tool_catalog.Entry rows (name/kind only).

    The catalog carries no argument or safety metadata, so required
    args stay empty and read_only/idempotent stay unknown — the parity
    report makes that poverty visible instead of papering over it.
    """
    out: dict[str, CapabilityContract] = {}
    for entry in entries:
        name = getattr(entry, "name", "")
        if not name:
            continue
        out[name] = CapabilityContract(name=name,
                                       kind=getattr(entry, "kind", "registry"))
    return out


def contracts_from_registry(tools) -> dict[str, CapabilityContract]:
    """Contracts from ToolRegistry.list_tools() rows (name/parameters)."""
    out: dict[str, CapabilityContract] = {}
    for tool in tools:
        name = tool.get("name", "")
        if not name:
            continue
        params = tool.get("parameters") or {}
        required = tuple(params.get("required") or ())
        out[name] = CapabilityContract(name=name, kind="registry",
                                       required_args=required)
    return out


def contracts_from_mcp(tools) -> dict[str, CapabilityContract]:
    """Contracts from MCP tool declarations (name/description/parameters).

    MCP rows arrive as the gateway's mcp_tools values: each carries a
    JSON-Schema-shaped `parameters` mapping, exactly like registry
    rows — so required arguments are knowable, while safety flags stay
    unknown (an MCP server's word is not evidence it is read-only).
    """
    out: dict[str, CapabilityContract] = {}
    for tool in tools or ():
        if not isinstance(tool, dict):
            continue
        name = str(tool.get("name") or "")
        if not name:
            continue
        params = tool.get("parameters") or {}
        required = tuple(params.get("required") or ()) \
            if isinstance(params, dict) else ()
        out[name] = CapabilityContract(
            name=name, kind="mcp", required_args=required)
    return out


# Every capability source the contract covers (issue #162): the map is
# complete only when all six build contracts.
SOURCE_KINDS = ("inline", "action", "plugin", "bridge", "registry", "mcp")


def contracts_by_source(catalog_entries=(), registry_tools=(),
                        mcp_tools=()) -> dict[str, dict[str, CapabilityContract]]:
    """Contracts grouped by source kind, from the three existing sources.

    Catalog entries fan out to inline/action/plugin/bridge by their own
    declared kind; the planner registry is `registry`; MCP declarations
    are `mcp`. Kinds with no tools map to {} — present, never invented.
    """
    catalog = contracts_from_catalog(catalog_entries)
    grouped: dict[str, dict[str, CapabilityContract]] = {
        kind: {} for kind in SOURCE_KINDS}
    for contract in catalog.values():
        grouped.setdefault(contract.kind, {})[contract.name] = contract
    grouped["registry"] = contracts_from_registry(registry_tools)
    grouped["mcp"] = contracts_from_mcp(mcp_tools)
    return grouped


def source_coverage(grouped: dict) -> dict:
    """Measured contract poverty per source (issue #162 map, as data).

    For each source kind: how many capabilities, how many declare
    required arguments, how many have KNOWN safety flags, how many
    name a postcondition verifier. Unknown stays unknown — this
    report exists so the gaps are numbers, not anecdotes.
    """
    report = {}
    for kind in SOURCE_KINDS:
        contracts = (grouped or {}).get(kind) or {}
        rows = list(contracts.values()) if isinstance(contracts, dict) \
            else list(contracts)
        report[kind] = {
            "count": len(rows),
            "with_required_args": sum(
                1 for c in rows if c.required_args),
            "read_only_known": sum(
                1 for c in rows if c.read_only is not None),
            "idempotent_known": sum(
                1 for c in rows if c.idempotent is not None),
            "with_verifier": sum(1 for c in rows if c.verifier),
        }
    return report


def name_collisions(grouped: dict) -> dict:
    """Capability names claimed by more than one source kind.

    A name in two sources is not automatically a bug (the planner's
    `read_file` and the catalog's may be one tool seen twice), but it
    must be visible: enforcement differs per path, so a collision is
    where contract drift hides.
    """
    seen: dict[str, list[str]] = {}
    for kind, contracts in (grouped or {}).items():
        for name in contracts or {}:
            seen.setdefault(str(name), []).append(kind)
    return {name: sorted(kinds) for name, kinds in sorted(seen.items())
            if len(kinds) > 1}


def parity_report(catalog: dict, registry: dict) -> ParityReport:
    """Planner-only and catalog-only capabilities, by name set."""
    catalog_names = set(catalog)
    registry_names = set(registry)
    return ParityReport(
        planner_only=sorted(registry_names - catalog_names),
        catalog_only=sorted(catalog_names - registry_names),
        shared=sorted(catalog_names & registry_names),
    )


def validate_call(contract: CapabilityContract | None, args) -> ContractDecision:
    """Fail-closed pre-flight for one call against its contract."""
    if contract is None:
        return ContractDecision(False, ("unknown capability",))
    if not isinstance(args, dict):
        return ContractDecision(False, ("arguments are not a mapping",),
                                contract)
    missing = [name for name in contract.required_args if name not in args]
    if missing:
        return ContractDecision(
            False,
            tuple(f"missing required argument: {name}" for name in missing),
            contract,
        )
    return ContractDecision(True, (), contract)
