"""FastAPI REST API and interactive dashboard for QorHub x Meko."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from qorhub_meko.config import load_settings
from qorhub_meko.meko_client import MekoMCPClient, MockMekoClient
from qorhub_meko.receipts import ReceiptEngine
from qorhub_meko.scenarios import SCENARIO_CATALOG, run_scenario

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def create_app(force_mock: bool = False) -> FastAPI:
    settings = load_settings(force_mock=force_mock)
    receipts = ReceiptEngine(qorhub_bin=settings.qorhub_bin)

    def make_client() -> MekoMCPClient | MockMekoClient:
        if settings.mock_meko or not settings.meko_api_key:
            return MockMekoClient(datapack_id=settings.meko_datapack_id)
        return MekoMCPClient(
            api_key=settings.meko_api_key,
            mcp_url=settings.meko_mcp_url,
            datapack_id=settings.meko_datapack_id,
        )

    # Shared mock store when running in offline mock mode so memory browser sees prior runs
    shared_mock = MockMekoClient(datapack_id=settings.meko_datapack_id) if (settings.mock_meko or not settings.meko_api_key) else None

    def get_client() -> tuple[MekoMCPClient | MockMekoClient, bool]:
        if shared_mock is not None:
            return shared_mock, False
        return make_client(), True

    app = FastAPI(
        title="QorHub x Meko — Fail-Closed Multi-Agent Audit & Handoff Memory",
        version="0.1.0",
    )

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        mode = "mock" if shared_mock is not None else "meko-cloud"
        return {
            "status": "ok",
            "mode": mode,
            "meko_connected": mode == "meko-cloud",
            "mcp_url": settings.meko_mcp_url if mode == "meko-cloud" else "mock://meko-local",
            "datapack_id": settings.meko_datapack_id,
            "algorithm": receipts.algorithm_label,
            "using_qorhub_mldsa": receipts.using_qorhub_mldsa,
            "scenarios": [s["id"] for s in SCENARIO_CATALOG],
        }

    @app.get("/api/scenarios")
    def list_scenarios() -> dict[str, Any]:
        return {"scenarios": SCENARIO_CATALOG}

    @app.post("/api/scenarios/{scenario_id}/run")
    def execute_scenario(scenario_id: str) -> dict[str, Any]:
        valid_ids = {s["id"] for s in SCENARIO_CATALOG}
        if scenario_id not in valid_ids:
            raise HTTPException(status_code=404, detail=f"Unknown scenario: {scenario_id}")
        client, should_close = get_client()
        try:
            return run_scenario(scenario_id, client, receipts)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        finally:
            if should_close:
                client.close()

    @app.get("/api/memories")
    def list_memories(
        q: str | None = Query(default=None, max_length=200),
        agent_id: str | None = Query(default=None, max_length=80),
        limit: int = Query(default=20, ge=1, le=50),
    ) -> dict[str, Any]:
        client, should_close = get_client()
        try:
            conv = client.conversation_create(title="qorhub-memory-inspector", agent_id=agent_id)
            cid = conv.get("id")
            if q and q.strip():
                res = client.memory_search(
                    query=q.strip(),
                    conversation_id=cid,
                    agent_id=agent_id or None,
                    limit=limit,
                )
                items = res.get("results") or []
                return {
                    "mode": client.mode,
                    "datapack_id": client.datapack_id,
                    "query": q.strip(),
                    "agent_id": agent_id,
                    "memories": items,
                    "count": len(items),
                }
            res = client.memory_get_all(
                conversation_id=cid,
                agent_id=agent_id or None,
                page=1,
                page_size=limit,
            )
            items = res.get("memories") or []
            return {
                "mode": client.mode,
                "datapack_id": client.datapack_id,
                "query": None,
                "agent_id": agent_id,
                "memories": items,
                "total": res.get("total", len(items)),
                "count": len(items),
            }
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        finally:
            if should_close:
                client.close()

    return app


app = create_app()
