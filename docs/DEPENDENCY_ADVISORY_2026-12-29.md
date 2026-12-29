# Dependency advisory check — 2026-12-29

Dated snapshot for issue #154. Re-run the command below to refresh;
treat this file as history, not as a live guarantee.

## Method

1. GitHub dependency graph: **not enabled** on this repository
   (`GET /repos/.../dependency-graph/vulnerabilities` → 404). Enabling
   it (Settings → Security → Dependency graph) plus Dependabot alerts
   is the owner's one-click step and would give continuous advisories
   on every push; until then, manual checks like this one are the net.
2. `pip-audit -s pypi -r requirements.txt` (PyPI vulnerability service;
   the OSV service host is unreachable from restricted environments).
   pip-audit resolves requirements and checks the installed set
   against PyPI's advisory data.

## Findings

| Package | Version audited | Advisory | Fix |
|---|---|---|---|
| pillow | 13.0.0 (latest; pin `>=10,<14`) | CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9 | **none published yet** — PyPI lists no `fixed_in`. Nothing to bump to; recheck on the next advisory pass. |
| soupsieve (transitive, via beautifulsoup4) | 2.10 | CVE-2026-126190 | fixed in 4.0.0 |
| soupsieve | 2.10 | CVE-2026-126191, CVE-2026-126193 | fixed in 3.0.2 |

## Action taken

- `requirements.txt` now carries an explicit floor
  `soupsieve>=4.0.0` beside `beautifulsoup4`, closing all three
  soupsieve advisories on Python ≥3.11.5 (soupsieve 3.0.2+ requires
  ≥3.11.5). Python 3.11.0–3.11.4 can no longer resolve the full
  requirements set — acceptable: every 3.11 patch since Aug 2023
  qualifies, and CI (3.12) is unaffected. The check sandbox ran
  3.11.2, below the floor, so local re-audit of soupsieve was not
  possible; the hosted `install-check` resolves it.
- pillow: no action possible until a fixed release exists. The pin
  already allows the next 13.x/14-boundary release below `<14`;
  when a fix publishes, a normal bump closes it.

## Limits, stated plainly

- The PyPI service only reflects advisories PyPI has ingested;
  GitHub's advisory database (via an enabled dependency graph) is
  broader and continuous — enabling it remains the durable fix.
- This audits `requirements.txt` as resolved today; it says nothing
  about packages installed by other means on the owner's machine.
