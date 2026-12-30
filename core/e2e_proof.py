"""End-to-end proof accounting: release claims must match evidence (#174).

A green unit suite does not prove a workflow; a passing Windows run
does not prove Linux. This module is the accounting core behind the
release gate (scripts/proof_gate.py is protected and consumes this
via the owner-applied hunk in docs/engineering/POLICY_PATCH_PROPOSAL.md):

* WORKFLOWS is the canonical required suite from #174 — voice,
  desktop, browser-to-file, multi-step, recovery, authorization,
  memory, provider routing, self-change, install/relaunch;
* an EvidenceRecord is one workflow's result on one platform at one
  exact commit, with OS/Python/provider context and evidence links;
* evaluate_proof answers per workflow x platform: proven (passed at
  the exact commit being claimed, fresh), failed, stale (older than
  the freshness window), wrong-commit (evidence exists but for a
  different SHA — a claim about THIS build cannot borrow it), or
  missing. None of stale/wrong-commit/missing is ever read as proven;
* supported_claims() returns only workflows proven on every claimed
  platform — a release note may claim exactly those, no more.

This module records and judges evidence; running the workflows on
real hardware stays with the CI proof jobs and owner-machine runs,
labelled by platform exactly as the evidence says.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

WORKFLOWS = (
    "voice",
    "desktop",
    "browser_artifact",
    "multi_step",
    "recovery",
    "authorization",
    "memory",
    "provider_routing",
    "self_change",
    "install_relaunch",
)

PASSED = "passed"
FAILED = "failed"

PROVEN = "proven"
MISSING = "missing"
STALE = "stale"
WRONG_COMMIT = "wrong-commit"


@dataclass(frozen=True)
class EvidenceRecord:
    """One workflow attempt's recorded outcome on one platform."""

    workflow: str
    platform: str                       # "windows" | "linux" | ...
    status: str                         # PASSED | FAILED
    commit_sha: str = ""
    os_name: str = ""
    python_version: str = ""
    provider: str = ""                  # model/provider context, "" when n/a
    evidence_refs: tuple = ()           # run URLs, artifact paths, log names
    recorded_at: float = 0.0


@dataclass
class WorkflowVerdict:
    """Per-platform proof state for one workflow."""

    workflow: str
    by_platform: dict = field(default_factory=dict)   # platform -> PROVEN/FAILED/...

    def proven_on_all(self, platforms) -> bool:
        return bool(platforms) and all(
            self.by_platform.get(p) == PROVEN for p in platforms)


@dataclass
class ProofReport:
    commit_sha: str
    platforms: tuple
    verdicts: dict = field(default_factory=dict)      # workflow -> WorkflowVerdict
    freshness_s: float = 0.0

    @property
    def ok(self) -> bool:
        """True when every required workflow is proven on every claimed platform."""
        return all(v.proven_on_all(self.platforms) for v in self.verdicts.values()) \
            and bool(self.verdicts)

    def supported_claims(self) -> list[str]:
        """Workflows a release note may honestly claim for these platforms."""
        return [name for name in WORKFLOWS
                if name in self.verdicts
                and self.verdicts[name].proven_on_all(self.platforms)]

    def gaps(self) -> list[str]:
        """One line per unproven workflow/platform — the exact shortfall."""
        lines = []
        for name in WORKFLOWS:
            verdict = self.verdicts.get(name)
            for platform in self.platforms:
                state = verdict.by_platform.get(platform, MISSING) if verdict else MISSING
                if state != PROVEN:
                    lines.append(f"{name} on {platform}: {state}")
        return lines

    def render_markdown(self) -> str:
        lines = [
            f"## E2E proof — commit `{self.commit_sha}`, platforms: "
            f"{', '.join(self.platforms)}",
            "",
            "| Workflow | " + " | ".join(self.platforms) + " |",
            "|" + "---|" * (len(self.platforms) + 1),
        ]
        for name in WORKFLOWS:
            verdict = self.verdicts.get(name)
            cells = [(verdict.by_platform.get(p, MISSING) if verdict else MISSING)
                     for p in self.platforms]
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
        gap_lines = self.gaps()
        lines.append("")
        lines.append("Claimable: " + (", ".join(self.supported_claims()) or "none"))
        lines.append("Gaps: " + ("; ".join(gap_lines) if gap_lines else "none"))
        return "\n".join(lines) + "\n"


def _classify(record: EvidenceRecord, commit_sha: str, now: float,
              freshness_s: float) -> str:
    if record.status != PASSED:
        return FAILED
    if record.commit_sha != commit_sha:
        return WRONG_COMMIT
    if freshness_s > 0 and now - float(record.recorded_at or 0.0) > freshness_s:
        return STALE
    return PROVEN


def evaluate_proof(evidence, *, commit_sha: str, platforms,
                   workflows=WORKFLOWS, freshness_s: float = 0.0,
                   now: float | None = None) -> ProofReport:
    """Judge recorded evidence for one exact commit on the claimed platforms.

    When a workflow/platform has several records, the most honest one
    wins: a failure at this commit anywhere overrides a pass, then
    wrong-commit over stale over proven (worst-first ordering below
    means the verdict never flatters the build).
    """
    stamp = time.time() if now is None else float(now)
    claimed = tuple(str(p) for p in platforms)
    verdicts = {name: WorkflowVerdict(workflow=name,
                                      by_platform={p: MISSING for p in claimed})
                for name in workflows}
    rank = {FAILED: 0, WRONG_COMMIT: 1, STALE: 2, PROVEN: 3, MISSING: 4}
    for record in evidence or []:
        if not isinstance(record, EvidenceRecord):
            continue
        verdict = verdicts.get(record.workflow)
        if verdict is None or record.platform not in claimed:
            continue
        state = _classify(record, commit_sha, stamp, freshness_s)
        current = verdict.by_platform.get(record.platform, MISSING)
        if rank[state] < rank[current]:
            verdict.by_platform[record.platform] = state
    return ProofReport(commit_sha=commit_sha, platforms=claimed,
                       verdicts=verdicts, freshness_s=float(freshness_s))
