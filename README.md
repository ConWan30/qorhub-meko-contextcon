# QorHub × Meko — Fail-Closed Multi-Agent Audit & Handoff Memory

**ContextCon 2027 Hackathon Entry** · **Live Demo:** https://qorhub-meko-contextcon-camvy.sprites.app

Multi-agent software workflows fail in subtle ways when agents rely on unsigned chat text or ad-hoc shared memory: a forged `PASS` note can sneak past a release check, a builder can self-sign its own review, or a team can forget a security advisory recorded in a previous session.

**QorHub × Meko** exercises **all four Meko Cloud primitives** alongside **QorHub's FIPS 204 ML-DSA-65 signed `qor-receipt/v0` artifacts** and a **fail-closed Release Gate**. Three independent agents coordinate with **zero direct IPC** — every handoff, policy lookup, and institutional revocation travels exclusively through Meko Cloud MCP.

## Architecture

```mermaid
flowchart LR
    B[qor-builder<br/>ML-DSA-65 Seat Key] -->|artifact_put + memory_add| M[(Meko Cloud Datapack<br/>qorhub-audit-memory)]
    KB[(Meko Knowledge Base<br/>qorhub-release-policy.md)] -->|knowledgebase_search| R[qor-reviewer<br/>ML-DSA-65 Seat Key]
    KB -->|knowledgebase_search| G[qor-gate<br/>5 Fail-Closed Checks]
    M -->|memory_search + artifact_get| R
    R -->|artifact_put + memory_add| M
    P[Prior Session Advisory<br/>BLOCKED_DEPENDENCY] -.->|memory_add + memory_promote| M
    M -->|memory_search + context_search + artifact_get| G
    G -->|PROMOTE or FAIL_CLOSED_BLOCK<br/>artifact_put + memory_add| M
```

## Full Meko Cloud Stack Coverage

Works over Meko Cloud MCP (`https://mcp.mekodata.ai/mcp`, JSON-RPC 2.0 over Streamable HTTP):

1. **Shared & Promoted Memory:** `memory_add`, `memory_search`, `memory_get_all`, and `memory_promote` (institutional revocation advisories promoted into collective memory).
2. **Knowledge Base RAG:** `docs/qorhub-release-policy.md` indexed in Meko's Knowledge Base (`knowledgebase_upload_document`, `knowledgebase_document_status`, `knowledgebase_search`, and `context_search`), retrieved live by both `qor-reviewer` and `qor-gate` on every run.
3. **Content-Addressed Artifacts:** `artifact_put` / `artifact_get` storing immutable SHA-256-addressed `qor-receipt/v0` JSON envelopes.
4. **Conversation & Decision Traces:** `conversation_create` isolating per-session and cross-session audit traces.

## Five Fail-Closed Release Gate Checks

1. **`builder_receipt_valid`**: Builder artifact exists in Meko (`artifact_get`), SHA-256 hash matches `artifact_hash`, cryptographic signature checks out, and `commit_sha` matches.
2. **`reviewer_receipt_valid`**: Reviewer artifact exists in Meko (`artifact_get`), SHA-256 hash matches, signature checks out, `commit_sha` matches, and receipt verdict is `PASS`.
3. **`distinct_signers`**: Builder key thumbprint `!=` Reviewer key thumbprint (blocks same-key self-signing).
4. **`memory_receipt_consistency`**: Meko memory claims (verdict, commit SHA, test count, artifact hash) match the signed receipt bytes (blocks altered-memory / prompt-injection attacks).
5. **`no_institutional_veto`**: Queries Meko collective memory across prior sessions (`memory_search` + `context_search`) for any `REVOKED`, `VETO`, or `BLOCKED_DEPENDENCY` advisory matching the commit or dependencies.

## Interactive Live Red-Team Playground & REST API

Judges can test custom PR handoffs and live attacks directly in the browser or via REST:

- `GET /api/health` — backend connection status, active `ML-DSA-65` signing mode, and `kb_ready` flag
- `GET /api/kb` — live Meko Knowledge Base status and retrieved policy chunks from `qorhub-release-policy.md`
- `POST /api/scenarios/{scenario_id}/run` — runs any of the 4 preset scenarios (`clean_handoff`, `altered_memory_attack`, `self_approval_attack`, `revoked_dependency_recall`)
- `POST /api/playground/run` — runs a custom PR with selectable mode (`clean`, `altered_memory` with custom forged memory text, `self_approval`, or `revoked_dependency` with custom revoked package)
- `GET /api/memories` — live Meko datapack memory browser (`memory_get_all` / `memory_search`)

## Cryptographic Receipt Layer

- **Default (Post-Quantum FIPS 204 ML-DSA-65):** Uses the native `qorhub` CLI (`ML-DSA-65 (FIPS 204 via qorhub)`, 1952-byte public keys, 3309-byte signatures, built on the same `fips204` crate used in [ConWan30/qorhub](https://github.com/ConWan30/qorhub/releases/tag/v2.0.0-rc.2)). Auto-detected via `QORHUB_BIN`, `PATH`, `/usr/local/bin/qorhub`, or `~/.local/bin/qorhub`.
- Build and install the native `qorhub` ML-DSA-65 binary locally in ~5 seconds:
  ```bash
  cd tools/qorhub-mldsa-cli && cargo build --release
  cp target/release/qorhub ~/.local/bin/qorhub
  ```
- **Fallback (Ed25519):** If no `qorhub` binary is installed, automatically falls back to real cryptographic Ed25519 (`ed25519-fallback` via Python `cryptography`) with canonical JSON SHA-256 hashing so any judge can run offline signature checks immediately.
- Ephemeral seat keypairs for `qor-builder`, `qor-reviewer`, and `qor-gate` are generated at runtime and never committed.

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 1. Run against live Meko Cloud (requires MEKO_API_KEY)
export MEKO_API_KEY="<your-meko-api-key>"
export MEKO_DATAPACK_ID="63653f67-22b0-4fc8-89dc-a2b10ee1111d"
python scripts/run_scenarios.py

# Or run deterministic offline mock without an API key:
python scripts/run_scenarios.py --mock-meko

# 2. Launch the interactive dashboard
uvicorn qorhub_meko.app:app --host 0.0.0.0 --port 8080
# Open http://localhost:8080
```

## Running Tests

```bash
pytest -v
```

## License

Apache-2.0 — see [LICENSE](LICENSE).
