"""Manual entry point, independent of the review CLI and worker."""

import argparse
import json
import sys

from app.sandbox.runner import CASES, reproduce


def verify() -> tuple[dict, bool]:
    reports = {}
    for case, reason in (
        ("reject", "preflight_failed"),
        ("last", "index_out_of_range"),
        ("control", "expected_last_value"),
        ("timeout", "probe_timeout"),
    ):
        reject = case == "reject"
        result = reproduce("last" if reject else case, enabled=True, reject_check=reject)
        reports[case] = result
        ok = result["reason"] == reason and result["cleaned"] and result["evidence"]["unchanged"]
        if reject:
            ok = ok and result["exit_code"] == 20 and not result["stdout"]
        if case == "timeout":
            ok = ok and result["killed"] and result["stdout"] == "sleeping"
        if not ok:
            return reports, False
    return reports, True


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m app.sandbox", allow_abbrev=False)
    parser.add_argument("case", choices=[*CASES, "verify"])
    parser.add_argument(
        "--enable", action="store_true", help="Explicitly allow isolated Docker probes"
    )
    args = parser.parse_args(argv)
    if args.case == "verify" and args.enable:
        reports, ok = verify()
        print(json.dumps({"passed": ok, "results": reports}))
    else:
        result = reproduce(args.case, enabled=args.enable)
        ok = result["status"] != "unverifiable"
        print(json.dumps(result))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
