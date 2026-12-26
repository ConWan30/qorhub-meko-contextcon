#!/usr/bin/env python3
"""Run all 4 QorHub x Meko scenarios from the command line."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from qorhub_meko.config import load_settings
from qorhub_meko.meko_client import MekoMCPClient, MockMekoClient
from qorhub_meko.receipts import ReceiptEngine
from qorhub_meko.scenarios import SCENARIO_CATALOG, run_scenario


def main() -> int:
    parser = argparse.ArgumentParser(description="Run QorHub x Meko audit scenarios")
    parser.add_argument("--mock-meko", action="store_true", help="Run against deterministic offline mock")
    parser.add_argument("--scenario", help="Run a single scenario ID instead of all 4")
    parser.add_argument("--json", action="store_true", help="Print full JSON report")
    args = parser.parse_args()

    settings = load_settings(force_mock=args.mock_meko)
    receipts = ReceiptEngine(qorhub_bin=settings.qorhub_bin)

    if settings.mock_meko or not settings.meko_api_key:
        client: MekoMCPClient | MockMekoClient = MockMekoClient(datapack_id=settings.meko_datapack_id)
    else:
        client = MekoMCPClient(
            api_key=settings.meko_api_key,
            mcp_url=settings.meko_mcp_url,
            datapack_id=settings.meko_datapack_id,
        )

    ids = [args.scenario] if args.scenario else [s["id"] for s in SCENARIO_CATALOG]
    results = []
    all_ok = True
    try:
        for sid in ids:
            out = run_scenario(sid, client, receipts)
            results.append(out)
            if not out["passed_expectation"]:
                all_ok = False
            if not args.json:
                passed_checks = sum(1 for c in out["checks"] if c["passed"])
                print(
                    f"[{out['mode'].upper()}] {sid:<28} "
                    f"expected={out['expected_decision']:<18} "
                    f"actual={out['actual_decision']:<18} "
                    f"checks={passed_checks}/5 "
                    f"mcp_calls={len(out['mcp_trace'])} "
                    f"ok={out['passed_expectation']}"
                )
    finally:
        client.close()

    if args.json:
        print(json.dumps(results, indent=2))
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
