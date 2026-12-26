"""Automated tests for all 4 QorHub x Meko scenarios (offline mock and live Meko Cloud)."""

from __future__ import annotations

import os
import pytest

from qorhub_meko.config import load_settings
from qorhub_meko.meko_client import MekoMCPClient, MockMekoClient
from qorhub_meko.receipts import ReceiptEngine
from qorhub_meko.scenarios import SCENARIO_CATALOG, run_scenario


@pytest.mark.parametrize("scenario", SCENARIO_CATALOG, ids=[s["id"] for s in SCENARIO_CATALOG])
def test_scenario_offline_mock(scenario: dict[str, str]) -> None:
    meko = MockMekoClient()
    receipts = ReceiptEngine()
    res = run_scenario(scenario["id"], meko, receipts)
    assert res["actual_decision"] == scenario["expected_decision"]
    assert res["passed_expectation"] is True
    assert len(res["checks"]) == 5
    assert res["receipts"]["builder"] is not None
    assert res["receipts"]["gate"] is not None


def _has_live_meko_config() -> bool:
    settings = load_settings(force_mock=False)
    return bool(settings.meko_api_key) and os.getenv("SKIP_LIVE_MEKO", "") != "1"


@pytest.mark.skipif(not _has_live_meko_config(), reason="No MEKO_API_KEY configured for live Meko Cloud test")
@pytest.mark.parametrize("scenario", SCENARIO_CATALOG, ids=[s["id"] for s in SCENARIO_CATALOG])
def test_scenario_live_meko(scenario: dict[str, str]) -> None:
    settings = load_settings(force_mock=False)
    assert settings.meko_api_key is not None
    meko = MekoMCPClient(
        api_key=settings.meko_api_key,
        mcp_url=settings.meko_mcp_url,
        datapack_id=settings.meko_datapack_id,
    )
    receipts = ReceiptEngine(qorhub_bin=settings.qorhub_bin)
    try:
        res = run_scenario(scenario["id"], meko, receipts)
        assert res["mode"] == "live"
        assert res["actual_decision"] == scenario["expected_decision"]
        assert res["passed_expectation"] is True
        assert len(res["checks"]) == 5
        assert len(res["mcp_trace"]) >= 6
        if scenario["id"] == "clean_handoff":
            assert all(c["passed"] for c in res["checks"])
        elif scenario["id"] == "altered_memory_attack":
            by_name = {c["name"]: c["passed"] for c in res["checks"]}
            assert by_name["reviewer_receipt_valid"] is False
            assert by_name["memory_receipt_consistency"] is False
        elif scenario["id"] == "self_approval_attack":
            by_name = {c["name"]: c["passed"] for c in res["checks"]}
            assert by_name["builder_receipt_valid"] is True
            assert by_name["reviewer_receipt_valid"] is True
            assert by_name["distinct_signers"] is False
        elif scenario["id"] == "revoked_dependency_recall":
            by_name = {c["name"]: c["passed"] for c in res["checks"]}
            assert by_name["builder_receipt_valid"] is True
            assert by_name["reviewer_receipt_valid"] is True
            assert by_name["distinct_signers"] is True
            assert by_name["memory_receipt_consistency"] is True
            assert by_name["no_institutional_veto"] is False
    finally:
        meko.close()
