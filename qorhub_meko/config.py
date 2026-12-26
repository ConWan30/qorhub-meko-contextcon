"""Runtime configuration and secret loading (never logs secret values)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MCP_URL = "https://mcp.mekodata.ai/mcp"
DEFAULT_DATAPACK_ID = "63653f67-22b0-4fc8-89dc-a2b10ee1111d"
FALLBACK_DATAPACK_ID = "72c8d748-00a0-444e-ae2d-84e2b3a54449"
LOCAL_SECRETS_PATH = Path("/workspace/secrets/meko_qorhub-contextcon.txt")


@dataclass(frozen=True)
class Settings:
    meko_api_key: str | None
    meko_mcp_url: str
    meko_datapack_id: str
    mock_meko: bool
    qorhub_bin: str | None


def _read_local_secrets_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip()
    return values


def load_settings(force_mock: bool = False) -> Settings:
    """Load Meko settings from environment with optional local dev file fallback."""
    env_mock = os.getenv("MEKO_MOCK", "").strip().lower() in {"1", "true", "yes"}
    api_key = os.getenv("MEKO_API_KEY")
    mcp_url = os.getenv("MEKO_MCP_URL")
    datapack_id = os.getenv("MEKO_DATAPACK_ID")
    qorhub_bin = os.getenv("QORHUB_BIN")

    if not api_key and not (force_mock or env_mock):
        file_vals = _read_local_secrets_file(LOCAL_SECRETS_PATH)
        api_key = file_vals.get("api_key")
        if not mcp_url:
            mcp_url = file_vals.get("mcp_url")
        if not datapack_id:
            datapack_id = DEFAULT_DATAPACK_ID

    return Settings(
        meko_api_key=api_key,
        meko_mcp_url=mcp_url or DEFAULT_MCP_URL,
        meko_datapack_id=datapack_id or DEFAULT_DATAPACK_ID,
        mock_meko=bool(force_mock or env_mock),
        qorhub_bin=qorhub_bin,
    )
