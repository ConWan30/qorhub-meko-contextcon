# QorHub × Meko — Fail-Closed Multi-Agent Audit & Handoff Memory

**ContextCon 2027 Hackathon Entry** · **Live Demo:** https://qorhub-meko-contextcon-camvy.sprites.app

Multi-agent software workflows fail in subtle ways when agents rely on unsigned chat text or ad-hoc shared memory: a forged `PASS` note can sneak past a release check, a builder can self-sign its own review, or a team can forget a security advisory recorded in a previous session.

**QorHub × Meko** pairs **Meko Cloud's persistent shared datapack (MCP)** with **QorHub's cryptographically signed `qor-receipt/v0` artifacts** and a **fail-closed Release Gate**. Three independent agents coordinate with **zero direct IPC** — every handoff travels exclusively through Meko memories and content-addressed artifacts, and promotion is blocked unless all five cryptographic and collective-memory checks pass.

## Architecture

```mermaid
flowchart LR
    B[qor-builder<br/>Distinct Keypair] -->|artifact_put + memory_add| M[(Meko Cloud Datapack<br/>qorhub-audit-memory)]
    M -->|memory_search + artifact_get| R[qor-reviewer<br/>Distinct Keypair]
    R -->|artifact_put + memory_add| M
    P[Prior Session Advisory<br/>BLOCKED_DEPENDENCY] -.->|memory_add| M
    M -->|memory_search + context_search + artifact_get| G[qor-gate<br/>5 Fail-Closed Checks]
    G -->|PROMOTE or FAIL_CLOSED_BLOCK<br/>artifact_put + memory_add| M
```

## Five Fail-Closed Release Gate Checks

1. **`builder_receipt_valid`**: Builder artifact exists in Meko (`artifact_get`), SHA-256 hash matches `artifact_hash`, cryptographic signature checks out, and `commit_sha` matches.
2. **`reviewer_receipt_valid`**: Reviewer artifact exists in Meko (`artifact_get`), SHA-256 hash matches, signature checks out, `commit_sha` matches, and receipt verdict is `PASS`.
3. **`distinct_signers`**: Builder public key `!=` Reviewer public key (blocks same-key self-signing).
4. **`memory_receipt_consistency`**: Meko memory claims (verdict, commit SHA, test count, artifact hash) match the signed receipt bytes (blocks altered-memory / prompt-injection attacks).
5. **`no_institutional_veto`**: Queries Meko shared memory across prior sessions (`memory_search` + `context_search`) for any `REVOKED`, `VETO`, or `BLOCKED_DEPENDENCY` advisory matching the commit or dependencies.

## Four End-to-End Scenarios

| Scenario ID | What Happens | Expected Gate Decision |
| --- | --- | --- |
| `clean_handoff` | Builder, Reviewer, and Release Gate coordinate strictly via Meko with distinct keys and matching signed receipts | `PROMOTE` |
| `altered_memory_attack` | Untrusted actor injects a forged `PASS` memory into Meko without a matching signed Reviewer artifact | `FAIL_CLOSED_BLOCK` |
| `self_approval_attack` | Builder signs both Build and Review receipts with its own private key | `FAIL_CLOSED_BLOCK` |
| `revoked_dependency_recall` | Prior session stored a `BLOCKED_DEPENDENCY` revocation in Meko; despite valid Builder + Reviewer signatures, Gate recalls it | `FAIL_CLOSED_BLOCK` |

## Meko Cloud MCP Tools Used

Works over Meko Cloud MCP (`https://mcp.mekodata.ai/mcp`, JSON-RPC 2.0 over Streamable HTTP):

- `conversation_create` — creates isolated session traces per scenario / advisory
- `artifact_put` / `artifact_get` — stores and retrieves content-addressed signed `qor-receipt/v0` JSON bytes
- `memory_add` — persists agent-scoped handoff, verdict, veto, and gate memories with structured metadata
- `memory_search` / `memory_get_all` — discovers upstream handoffs and browses datapack state
- `context_search` — recalls cross-session institutional advisories across Meko memory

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
