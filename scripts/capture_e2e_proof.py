#!/usr/bin/env python3
"""Record one E2E workflow result as #174 evidence (issue #174).

Usage (from a CI job or an owner machine, at the exact commit being
claimed):

    python scripts/capture_e2e_proof.py --workflow voice --status passed \
        --ref https://ci.example/run/123 --provider openai

The platform, Python version and commit SHA are observed here, never
typed by hand: a record cannot claim a platform it did not run on or
a commit it is not at. `--evaluate` additionally prints the proof
report for this commit on windows+linux read back from the store.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.e2e_capture import (DEFAULT_STORE, evaluate_store, record_result)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workflow", required=True,
                        help="workflow name (see core.e2e_proof.WORKFLOWS)")
    parser.add_argument("--status", required=True, choices=("passed", "failed"))
    parser.add_argument("--store", default=str(DEFAULT_STORE),
                        help="evidence JSON store path")
    parser.add_argument("--provider", default="",
                        help="model/provider context, if any")
    parser.add_argument("--ref", action="append", default=[],
                        help="evidence reference (run URL, log path); repeatable")
    parser.add_argument("--evaluate", action="store_true",
                        help="also print the proof report for this commit")
    args = parser.parse_args(argv)

    record = record_result(args.workflow, args.status,
                           store_path=args.store, provider=args.provider,
                           evidence_refs=args.ref)
    print(f"recorded: {record.workflow} on {record.platform} "
          f"@ {record.commit_sha or '(no sha)'} -> {record.status}")
    if args.evaluate:
        report = evaluate_store(args.store)
        print(report.render_markdown())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
