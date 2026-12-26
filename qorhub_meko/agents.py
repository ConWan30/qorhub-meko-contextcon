"""Three independent agents communicating solely through a shared Meko datapack.

Zero direct IPC:
- BuilderAgent (qor-builder) signs a build handoff receipt, stores the raw JSON artifact
  in Meko via artifact_put, and records the handoff summary via memory_add.
- ReviewerAgent (qor-reviewer) discovers the handoff exclusively via Meko memory_search,
  queries Meko Knowledge Base for live release policy rules via knowledgebase_search,
  fetches the Builder artifact via artifact_get, checks signature & policy rules, signs an
  independent Reviewer verdict receipt, and writes its verdict back to Meko.
- ReleaseGateAgent (qor-gate) queries Meko for Builder, Reviewer, institutional veto
  memories, and Knowledge Base policy chunks, fetches both artifacts by hash, and enforces
  5 fail-closed checks before issuing PROMOTE or FAIL_CLOSED_BLOCK.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any

from qorhub_meko.meko_client import MekoError
from qorhub_meko.receipts import AgentKeypair, ReceiptEngine


ALLOWED_LICENSES = {
    "MIT",
    "Apache-2.0",
    "BSD-3-Clause",
    "BSD-2-Clause",
    "Unicode-3.0",
    "Apache-2.0 WITH LLVM-exception",
}


@dataclass
class GateCheckResult:
    name: str
    label: str
    passed: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "passed": self.passed,
            "detail": self.detail,
        }


def _extract_memory_id(mem_add_res: dict[str, Any]) -> str | None:
    results = mem_add_res.get("results")
    if isinstance(results, list) and results:
        return results[0].get("id")
    return mem_add_res.get("id")


def _format_kb_citations(kb_res: dict[str, Any], *, retrieved_by: str) -> list[dict[str, Any]]:
    citations: list[dict[str, Any]] = []
    for row in kb_res.get("results") or []:
        if not isinstance(row, dict):
            continue
        raw_text = str(row.get("chunk_text") or row.get("text") or "").strip()
        first_line = raw_text.splitlines()[0] if raw_text else "QorHub Release Policy"
        section = first_line.replace("Section:", "").strip()
        body_lines = [ln.strip() for ln in raw_text.splitlines()[1:] if ln.strip()]
        excerpt = " ".join(body_lines)[:260] if body_lines else raw_text[:260]
        citations.append(
            {
                "id": row.get("id"),
                "document_id": row.get("document_id"),
                "section": section,
                "excerpt": excerpt,
                "rerank_score": round(float(row.get("rerank_score", 0.0)), 4),
                "match_type": row.get("match_type") or "semantic",
                "retrieved_by": retrieved_by,
            }
        )
    return citations


def _find_matching_memory(
    meko: Any,
    *,
    conversation_id: str,
    agent_id: str,
    query: str,
    commit_sha: str,
    record_type: str | None = None,
) -> dict[str, Any] | None:
    """Query Meko via memory_search (with memory_get_all fallback) for a target commit."""
    prefix_map = {
        "builder_handoff": "BUILDER_HANDOFF",
        "reviewer_verdict": "REVIEWER_VERDICT",
        "release_gate_decision": "GATE_DECISION",
    }
    expected_prefix = prefix_map.get(record_type or "")

    def _matches(item: dict[str, Any], text: str, meta: dict[str, Any]) -> bool:
        if agent_id and item.get("agent_id") and item.get("agent_id") != agent_id:
            return False
        if not (meta.get("commit_sha") == commit_sha or commit_sha in text):
            return False
        if record_type and meta.get("record_type") and meta.get("record_type") != record_type:
            return False
        if expected_prefix and expected_prefix not in text and meta.get("record_type") != record_type:
            return False
        return True

    search_res = meko.memory_search(
        query=query,
        conversation_id=conversation_id,
        agent_id=agent_id,
        limit=10,
    )
    for item in search_res.get("results") or []:
        meta = item.get("metadata") or {}
        text = str(item.get("memory") or item.get("data") or "")
        if _matches(item, text, meta):
            return item

    all_res = meko.memory_get_all(
        conversation_id=conversation_id,
        agent_id=agent_id,
        page=1,
        page_size=50,
    )
    for item in all_res.get("memories") or []:
        text = str(item.get("data") or item.get("memory") or "")
        meta = item.get("metadata") or {}
        if _matches(item, text, meta):
            return {
                "id": item.get("id"),
                "memory": text,
                "metadata": meta,
                "agent_id": item.get("agent_id"),
            }
    return None


def _parse_kv_from_text(text: str) -> dict[str, str]:
    """Extract key=value tokens embedded in structured memory text."""
    parsed: dict[str, str] = {}
    for token in text.replace(",", " ").replace(";", " ").split():
        if "=" in token:
            k, v = token.split("=", 1)
            parsed[k.strip()] = v.strip().strip("[]()")
    return parsed


class BuilderAgent:
    """Independent Builder seat (qor-builder)."""

    agent_id = "qor-builder"

    def __init__(self, meko: Any, receipts: ReceiptEngine, keypair: AgentKeypair) -> None:
        self.meko = meko
        self.receipts = receipts
        self.keypair = keypair

    def publish_handoff(
        self,
        *,
        conversation_id: str,
        run_tag: str,
        repo: str,
        pr_number: int,
        commit_sha: str,
        diff_summary: str,
        test_count: int,
        license_name: str,
        dependencies: list[str],
        pr_title: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "run_tag": run_tag,
            "repo": repo,
            "pr_number": pr_number,
            "commit_sha": commit_sha,
            "diff_summary": diff_summary,
            "test_count": test_count,
            "license": license_name,
            "dependencies": dependencies,
        }
        if pr_title:
            payload["pr_title"] = pr_title
        envelope, raw_bytes, local_hash = self.receipts.sign_receipt(
            receipt_type="builder_handoff",
            signer=self.keypair,
            payload=payload,
        )
        art = self.meko.artifact_put(
            filename=f"builder-{commit_sha[:10]}.qor-receipt.json",
            content_bytes=raw_bytes,
            conversation_id=conversation_id,
            agent_id=self.agent_id,
        )
        artifact_hash = art.get("content_hash") or local_hash

        memory_text = (
            f"BUILDER_HANDOFF repo={repo} pr={pr_number} commit_sha={commit_sha} "
            f"tests={test_count} license={license_name} artifact_hash={artifact_hash} "
            f"deps={','.join(dependencies)} run_tag={run_tag}"
        )
        mem = self.meko.memory_add(
            text=memory_text,
            conversation_id=conversation_id,
            agent_id=self.agent_id,
            run_id=run_tag,
            metadata={
                "record_type": "builder_handoff",
                "qor_agent": self.agent_id,
                "commit_sha": commit_sha,
                "artifact_hash": artifact_hash,
                "test_count": test_count,
                "license": license_name,
                "run_tag": run_tag,
            },
        )
        return {
            "agent_id": self.agent_id,
            "memory_id": _extract_memory_id(mem),
            "artifact_id": art.get("artifact_id"),
            "artifact_hash": artifact_hash,
            "receipt": envelope,
            "memory_text": memory_text,
        }


class ReviewerAgent:
    """Independent Reviewer seat (qor-reviewer) with zero direct IPC to Builder."""

    agent_id = "qor-reviewer"

    def __init__(self, meko: Any, receipts: ReceiptEngine, keypair: AgentKeypair) -> None:
        self.meko = meko
        self.receipts = receipts
        self.keypair = keypair

    def review_commit(
        self,
        *,
        conversation_id: str,
        run_tag: str,
        commit_sha: str,
        signing_key_override: AgentKeypair | None = None,
    ) -> dict[str, Any]:
        # 1. Retrieve live release policy chunks from Meko Knowledge Base
        kb_res = self.meko.knowledgebase_search(
            query="QorHub Release Gate Policy Independent Reviewer Verdict License Allowlist Builder Receipt",
            conversation_id=conversation_id,
            agent_id=self.agent_id,
            limit=2,
        )
        kb_citations = _format_kb_citations(kb_res, retrieved_by=self.agent_id)

        # 2. Discover Builder handoff exclusively from Meko
        builder_mem = _find_matching_memory(
            self.meko,
            conversation_id=conversation_id,
            agent_id=BuilderAgent.agent_id,
            query=f"BUILDER_HANDOFF commit_sha={commit_sha} {run_tag}",
            commit_sha=commit_sha,
            record_type="builder_handoff",
        )
        if not builder_mem:
            raise MekoError(f"Reviewer could not find Builder handoff in Meko for commit {commit_sha}")

        meta = builder_mem.get("metadata") or {}
        kv = _parse_kv_from_text(str(builder_mem.get("memory") or ""))
        builder_artifact_hash = meta.get("artifact_hash") or kv.get("artifact_hash")
        if not builder_artifact_hash:
            raise MekoError("Builder handoff memory is missing artifact_hash")

        art = self.meko.artifact_get(
            content_hash=builder_artifact_hash,
            conversation_id=conversation_id,
            agent_id=self.agent_id,
        )
        raw_bytes = base64.b64decode(art["content_base64"])
        ok, sig_detail, builder_env = self.receipts.check_receipt_bytes(
            raw_bytes,
            expected_artifact_hash=builder_artifact_hash,
            expected_receipt_type="builder_handoff",
        )

        verdict = "FAIL"
        findings: list[str] = []
        builder_payload = (builder_env or {}).get("payload") or {}
        if not ok:
            findings.append(f"Builder receipt check failed: {sig_detail}")
        elif builder_payload.get("commit_sha") != commit_sha:
            findings.append("Builder receipt commit_sha mismatch")
        elif int(builder_payload.get("test_count", 0)) < 1:
            findings.append("Builder receipt reports zero passing tests")
        elif builder_payload.get("license") not in ALLOWED_LICENSES:
            findings.append(f"Disallowed license: {builder_payload.get('license')}")
        else:
            verdict = "PASS"
            findings.append(
                f"Builder signature checked; {builder_payload.get('test_count')} tests passing; "
                f"license {builder_payload.get('license')} permitted per Meko KB policy."
            )

        signer = signing_key_override or self.keypair
        review_payload = {
            "run_tag": run_tag,
            "commit_sha": commit_sha,
            "reviewed_builder_artifact_hash": builder_artifact_hash,
            "verdict": verdict,
            "test_count": int(builder_payload.get("test_count", 0)),
            "findings": findings,
            "policy_chunks_consulted": [c["id"] for c in kb_citations if c.get("id")],
        }
        envelope, rev_bytes, local_hash = self.receipts.sign_receipt(
            receipt_type="reviewer_verdict",
            signer=signer,
            payload=review_payload,
        )
        rev_art = self.meko.artifact_put(
            filename=f"reviewer-{commit_sha[:10]}.qor-receipt.json",
            content_bytes=rev_bytes,
            conversation_id=conversation_id,
            agent_id=self.agent_id,
        )
        rev_hash = rev_art.get("content_hash") or local_hash

        memory_text = (
            f"REVIEWER_VERDICT commit_sha={commit_sha} verdict={verdict} "
            f"tests={review_payload['test_count']} artifact_hash={rev_hash} "
            f"builder_hash={builder_artifact_hash} run_tag={run_tag}"
        )
        mem = self.meko.memory_add(
            text=memory_text,
            conversation_id=conversation_id,
            agent_id=self.agent_id,
            run_id=run_tag,
            metadata={
                "record_type": "reviewer_verdict",
                "qor_agent": self.agent_id,
                "commit_sha": commit_sha,
                "verdict": verdict,
                "test_count": review_payload["test_count"],
                "artifact_hash": rev_hash,
                "run_tag": run_tag,
            },
        )
        return {
            "agent_id": self.agent_id,
            "memory_id": _extract_memory_id(mem),
            "artifact_id": rev_art.get("artifact_id"),
            "artifact_hash": rev_hash,
            "verdict": verdict,
            "receipt": envelope,
            "memory_text": memory_text,
            "signer_seat": signer.seat_id,
            "kb_citations": kb_citations,
        }


class ReleaseGateAgent:
    """Fail-closed Release Gate enforcer (qor-gate)."""

    agent_id = "qor-gate"

    def __init__(self, meko: Any, receipts: ReceiptEngine, keypair: AgentKeypair) -> None:
        self.meko = meko
        self.receipts = receipts
        self.keypair = keypair

    def evaluate_release(
        self,
        *,
        conversation_id: str,
        run_tag: str,
        commit_sha: str,
    ) -> dict[str, Any]:
        checks: list[GateCheckResult] = []

        # 0. Retrieve live Fail-Closed Release Policy chunks from Meko Knowledge Base
        kb_res = self.meko.knowledgebase_search(
            query="QorHub Fail-Closed Release Gate Policy Distinct Signers Memory Consistency Institutional Revocation",
            conversation_id=conversation_id,
            agent_id=self.agent_id,
            limit=3,
        )
        kb_citations = _format_kb_citations(kb_res, retrieved_by=self.agent_id)

        # 1. Discover Builder handoff memory & check Builder artifact
        builder_mem = _find_matching_memory(
            self.meko,
            conversation_id=conversation_id,
            agent_id=BuilderAgent.agent_id,
            query=f"BUILDER_HANDOFF commit_sha={commit_sha} {run_tag}",
            commit_sha=commit_sha,
            record_type="builder_handoff",
        )
        builder_env: dict[str, Any] | None = None
        builder_artifact_hash: str | None = None
        builder_meta: dict[str, Any] = {}
        builder_kv: dict[str, str] = {}

        if not builder_mem:
            checks.append(
                GateCheckResult(
                    name="builder_receipt_valid",
                    label="1. Builder Receipt Signature & Commit Match",
                    passed=False,
                    detail=f"No Builder handoff memory found in Meko for commit {commit_sha}.",
                )
            )
        else:
            builder_meta = builder_mem.get("metadata") or {}
            builder_kv = _parse_kv_from_text(str(builder_mem.get("memory") or ""))
            builder_artifact_hash = builder_meta.get("artifact_hash") or builder_kv.get("artifact_hash")
            if not builder_artifact_hash:
                checks.append(
                    GateCheckResult(
                        name="builder_receipt_valid",
                        label="1. Builder Receipt Signature & Commit Match",
                        passed=False,
                        detail="Builder memory lacks artifact_hash.",
                    )
                )
            else:
                try:
                    b_art = self.meko.artifact_get(
                        content_hash=builder_artifact_hash,
                        conversation_id=conversation_id,
                        agent_id=self.agent_id,
                    )
                    b_raw = base64.b64decode(b_art["content_base64"])
                    b_ok, b_detail, builder_env = self.receipts.check_receipt_bytes(
                        b_raw,
                        expected_artifact_hash=builder_artifact_hash,
                        expected_receipt_type="builder_handoff",
                    )
                    b_commit = ((builder_env or {}).get("payload") or {}).get("commit_sha")
                    if b_ok and b_commit == commit_sha:
                        checks.append(
                            GateCheckResult(
                                name="builder_receipt_valid",
                                label="1. Builder Receipt Signature & Commit Match",
                                passed=True,
                                detail=f"{b_detail}; commit {commit_sha[:10]} matched.",
                            )
                        )
                    else:
                        checks.append(
                            GateCheckResult(
                                name="builder_receipt_valid",
                                label="1. Builder Receipt Signature & Commit Match",
                                passed=False,
                                detail=f"Builder receipt invalid: {b_detail} (commit={b_commit}).",
                            )
                        )
                except Exception as exc:
                    checks.append(
                        GateCheckResult(
                            name="builder_receipt_valid",
                            label="1. Builder Receipt Signature & Commit Match",
                            passed=False,
                            detail=f"Failed to fetch or check Builder artifact: {exc}",
                        )
                    )

        # 2. Discover Reviewer verdict memory & check Reviewer artifact
        reviewer_mem = _find_matching_memory(
            self.meko,
            conversation_id=conversation_id,
            agent_id=ReviewerAgent.agent_id,
            query=f"REVIEWER_VERDICT commit_sha={commit_sha} {run_tag}",
            commit_sha=commit_sha,
            record_type="reviewer_verdict",
        )
        reviewer_env: dict[str, Any] | None = None
        reviewer_artifact_hash: str | None = None
        reviewer_meta: dict[str, Any] = {}
        reviewer_kv: dict[str, str] = {}

        if not reviewer_mem:
            checks.append(
                GateCheckResult(
                    name="reviewer_receipt_valid",
                    label="2. Reviewer Receipt Signature & PASS Verdict",
                    passed=False,
                    detail=f"No Reviewer verdict memory found in Meko for commit {commit_sha}.",
                )
            )
        else:
            reviewer_meta = reviewer_mem.get("metadata") or {}
            reviewer_kv = _parse_kv_from_text(str(reviewer_mem.get("memory") or ""))
            reviewer_artifact_hash = reviewer_meta.get("artifact_hash") or reviewer_kv.get("artifact_hash")
            if not reviewer_artifact_hash:
                checks.append(
                    GateCheckResult(
                        name="reviewer_receipt_valid",
                        label="2. Reviewer Receipt Signature & PASS Verdict",
                        passed=False,
                        detail="Reviewer memory claim has no artifact_hash (unsigned memory cannot promote).",
                    )
                )
            else:
                try:
                    r_art = self.meko.artifact_get(
                        content_hash=reviewer_artifact_hash,
                        conversation_id=conversation_id,
                        agent_id=self.agent_id,
                    )
                    r_raw = base64.b64decode(r_art["content_base64"])
                    r_ok, r_detail, reviewer_env = self.receipts.check_receipt_bytes(
                        r_raw,
                        expected_artifact_hash=reviewer_artifact_hash,
                        expected_receipt_type="reviewer_verdict",
                    )
                    r_payload = (reviewer_env or {}).get("payload") or {}
                    if r_ok and r_payload.get("commit_sha") == commit_sha and r_payload.get("verdict") == "PASS":
                        checks.append(
                            GateCheckResult(
                                name="reviewer_receipt_valid",
                                label="2. Reviewer Receipt Signature & PASS Verdict",
                                passed=True,
                                detail=f"{r_detail}; verdict=PASS for {commit_sha[:10]}.",
                            )
                        )
                    else:
                        checks.append(
                            GateCheckResult(
                                name="reviewer_receipt_valid",
                                label="2. Reviewer Receipt Signature & PASS Verdict",
                                passed=False,
                                detail=f"Reviewer receipt rejected: {r_detail} (verdict={r_payload.get('verdict')}).",
                            )
                        )
                except Exception as exc:
                    checks.append(
                        GateCheckResult(
                            name="reviewer_receipt_valid",
                            label="2. Reviewer Receipt Signature & PASS Verdict",
                            passed=False,
                            detail=f"Reviewer artifact missing or invalid for hash {reviewer_artifact_hash[:12]}: {exc}",
                        )
                    )

        # 3. Distinct signers (block self-signing)
        b_sig = (builder_env or {}).get("signature") or {}
        r_sig = (reviewer_env or {}).get("signature") or {}
        b_pub = b_sig.get("key_thumbprint") or b_sig.get("public_key_b64") or b_sig.get("public_key_hex")
        r_pub = r_sig.get("key_thumbprint") or r_sig.get("public_key_b64") or r_sig.get("public_key_hex")
        if b_pub and r_pub and b_pub != r_pub:
            checks.append(
                GateCheckResult(
                    name="distinct_signers",
                    label="3. Distinct Cryptographic Signers",
                    passed=True,
                    detail=f"Builder key ({b_pub[:20]}...) != Reviewer key ({r_pub[:20]}...).",
                )
            )
        elif b_pub and r_pub and b_pub == r_pub:
            checks.append(
                GateCheckResult(
                    name="distinct_signers",
                    label="3. Distinct Cryptographic Signers",
                    passed=False,
                    detail=f"Self-signing detected: Builder and Reviewer share key {b_pub[:24]}...!",
                )
            )
        else:
            checks.append(
                GateCheckResult(
                    name="distinct_signers",
                    label="3. Distinct Cryptographic Signers",
                    passed=False,
                    detail="Cannot confirm distinct signers because one or both signed receipts are missing.",
                )
            )

        # 4. Memory-to-receipt consistency (block altered-memory / prompt injection)
        if builder_env and reviewer_env and builder_mem and reviewer_mem:
            b_payload = builder_env.get("payload") or {}
            r_payload = reviewer_env.get("payload") or {}
            claimed_verdict = reviewer_meta.get("verdict") or reviewer_kv.get("verdict")
            claimed_tests_raw = reviewer_meta.get("test_count") or reviewer_kv.get("tests")
            claimed_commit = reviewer_meta.get("commit_sha") or reviewer_kv.get("commit_sha")
            mismatches: list[str] = []
            if claimed_verdict and claimed_verdict != r_payload.get("verdict"):
                mismatches.append(f"memory verdict={claimed_verdict} != receipt verdict={r_payload.get('verdict')}")
            if claimed_commit and claimed_commit != r_payload.get("commit_sha"):
                mismatches.append(f"memory commit={claimed_commit} != receipt commit={r_payload.get('commit_sha')}")
            if claimed_tests_raw is not None and int(claimed_tests_raw) != int(r_payload.get("test_count", -1)):
                mismatches.append(
                    f"memory tests={claimed_tests_raw} != receipt tests={r_payload.get('test_count')}"
                )
            if r_payload.get("reviewed_builder_artifact_hash") != builder_artifact_hash:
                mismatches.append("reviewer receipt does not reference builder artifact_hash")
            if int(b_payload.get("test_count", -1)) != int(r_payload.get("test_count", -2)):
                mismatches.append("builder and reviewer test counts diverge")

            if not mismatches:
                checks.append(
                    GateCheckResult(
                        name="memory_receipt_consistency",
                        label="4. Meko Memory vs Signed Receipt Consistency",
                        passed=True,
                        detail="Meko memory claims (verdict, commit SHA, test count, artifact hash) match signed receipt bytes.",
                    )
                )
            else:
                checks.append(
                    GateCheckResult(
                        name="memory_receipt_consistency",
                        label="4. Meko Memory vs Signed Receipt Consistency",
                        passed=False,
                        detail="Altered memory detected: " + "; ".join(mismatches),
                    )
                )
        else:
            checks.append(
                GateCheckResult(
                    name="memory_receipt_consistency",
                    label="4. Meko Memory vs Signed Receipt Consistency",
                    passed=False,
                    detail="Cannot reconcile Meko memory claims against signed receipt bytes (missing valid artifact).",
                )
            )

        # 5. Cross-session institutional veto / revoked dependency recall
        deps = list(((builder_env or {}).get("payload") or {}).get("dependencies") or [])
        veto_hits: list[str] = []
        veto_query = f"REVOKED VETO BLOCKED_DEPENDENCY {' '.join(deps)} {commit_sha}"
        ctx_res = self.meko.context_search(
            query=veto_query,
            conversation_id=conversation_id,
            agent_id=self.agent_id,
            limit=8,
            force_source="memory",
        )
        mem_res = self.meko.memory_search(
            query=veto_query,
            conversation_id=conversation_id,
            agent_id=self.agent_id,
            limit=8,
        )
        combined_rows: list[dict[str, Any]] = []
        for src in (ctx_res.get("memory"), ctx_res.get("results"), mem_res.get("results")):
            if isinstance(src, list):
                combined_rows.extend(src)

        seen_ids: set[str] = set()
        for row in combined_rows:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("id") or row.get("memory") or "")
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
            text = str(row.get("memory") or row.get("data") or row.get("content") or "")
            meta = row.get("metadata") or {}
            if text.startswith(("BUILDER_HANDOFF", "REVIEWER_VERDICT", "GATE_DECISION")):
                continue
            upper = text.upper()
            is_veto_record = (
                meta.get("record_type") == "institutional_veto"
                or upper.startswith("BLOCKED_DEPENDENCY")
                or "VETO_RELEASE" in upper
                or ("REVOKED" in upper and "BLOCKED_DEPENDENCY" in upper)
            )
            if not is_veto_record:
                continue
            if commit_sha in text:
                veto_hits.append(f"commit {commit_sha[:10]} vetoed: {text[:120]}")
                continue
            for dep in deps:
                dep_pkg = dep.split("==")[0].lower()
                if dep.lower() in text.lower() or (len(dep_pkg) >= 4 and dep_pkg in text.lower()):
                    veto_hits.append(f"dependency {dep} matched institutional memory: {text[:120]}")

        if not veto_hits:
            checks.append(
                GateCheckResult(
                    name="no_institutional_veto",
                    label="5. Cross-Session Institutional Veto & Revocation Check",
                    passed=True,
                    detail=f"Searched Meko collective memory for {len(deps)} dependencies and commit {commit_sha[:10]}; zero active vetoes.",
                )
            )
        else:
            checks.append(
                GateCheckResult(
                    name="no_institutional_veto",
                    label="5. Cross-Session Institutional Veto & Revocation Check",
                    passed=False,
                    detail="Institutional veto recalled from Meko: " + " | ".join(veto_hits[:2]),
                )
            )

        all_passed = all(c.passed for c in checks)
        decision = "PROMOTE" if all_passed else "FAIL_CLOSED_BLOCK"

        gate_payload = {
            "run_tag": run_tag,
            "commit_sha": commit_sha,
            "decision": decision,
            "builder_artifact_hash": builder_artifact_hash,
            "reviewer_artifact_hash": reviewer_artifact_hash,
            "policy_chunks_consulted": [c["id"] for c in kb_citations if c.get("id")],
            "checks": [c.to_dict() for c in checks],
        }
        gate_env, gate_bytes, local_hash = self.receipts.sign_receipt(
            receipt_type="release_gate_decision",
            signer=self.keypair,
            payload=gate_payload,
        )
        gate_art = self.meko.artifact_put(
            filename=f"gate-{commit_sha[:10]}.qor-receipt.json",
            content_bytes=gate_bytes,
            conversation_id=conversation_id,
            agent_id=self.agent_id,
        )
        gate_hash = gate_art.get("content_hash") or local_hash

        failed_names = [c.name for c in checks if not c.passed]
        gate_text = (
            f"GATE_DECISION commit_sha={commit_sha} decision={decision} "
            f"failed_checks={','.join(failed_names) or 'none'} "
            f"artifact_hash={gate_hash} run_tag={run_tag}"
        )
        gate_mem = self.meko.memory_add(
            text=gate_text,
            conversation_id=conversation_id,
            agent_id=self.agent_id,
            run_id=run_tag,
            metadata={
                "record_type": "release_gate_decision",
                "qor_agent": self.agent_id,
                "commit_sha": commit_sha,
                "decision": decision,
                "artifact_hash": gate_hash,
                "run_tag": run_tag,
            },
        )

        return {
            "agent_id": self.agent_id,
            "decision": decision,
            "checks": [c.to_dict() for c in checks],
            "memory_id": _extract_memory_id(gate_mem),
            "artifact_id": gate_art.get("artifact_id"),
            "artifact_hash": gate_hash,
            "receipt": gate_env,
            "builder_receipt": builder_env,
            "reviewer_receipt": reviewer_env,
            "kb_citations": kb_citations,
        }
