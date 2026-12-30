# Epic batch, round 33 — first slices for #165, #167, #172 (2026-12-29)

Honest scope note: these are the first *completable* slices of three
epics, not the epics done. Each issue stays open until its remaining
work lands.

## #165 — sandbox hardening (partial)

Landed in `core/sandbox.py` (`tests/test_sandbox_hardening.py`):

- A failed `AssignProcessToJobObject` now raises and the child is
  killed — uncontained no longer masquerades as contained.
- POSIX timeouts kill the whole process group (`start_new_session` +
  `killpg`), so grandchildren do not survive a timeout.
- `env=None` now means a scrubbed minimal environment
  (`scrubbed_env()`): parent API keys/tokens, `HOME`, and `PYTHONPATH`
  are not inherited. Callers pass explicit env deliberately
  (`core/code_checks.py` already does).

Remaining for #165: a disposable low-privilege worker with a read-only
base and one writable candidate workspace, no network, and routing
`core/self_change.py::rehearse()` (protected; direct `subprocess.run`
today) through `run_sandboxed` — that last step needs an owner-applied
proposal against the protected file.

## #167 — measured routing foundation (partial)

Landed in `core/route_scorecard.py` (`tests/test_route_scorecard.py`):
per-route aggregation of attempts vs independently *verified*
successes (completed ≠ verified), Wilson lower bound on the verified
rate, mean latency, and cost per verified success; `rank()` orders
only routes with enough verified samples and reports the rest as
insufficient-data instead of guessing.

Remaining for #167: recording live outcomes from `RoutedLLM.chat`
with a verifier defining "verified", the capability matrix from
configured providers, and ranking wired into route choice under the
existing quota/consent rules.

## #172 — opportunity radar dedupe core (partial)

Landed in `core/opportunity_radar.py` (`tests/test_opportunity_radar.py`):
signal normalization (SHAs, timestamps, UUIDs, line refs stripped so a
rerun fingerprints identically), stable fingerprints, a stateful
dedupe/threshold gate that surfaces each finding once per window and
counts repeats silently, and impact×confidence×(1+urgency) scoring.

Remaining for #172: the signal producers (exact-head CI, stale PRs,
repeated tool failures, health issues), persistence of radar state,
and the surfacing surface itself. The existing meta-tool radar
(`custom_jarvis/meta_tool_radar.py`) keeps its own sequence mining;
this core is the cross-source dedupe layer it and future producers
feed.
