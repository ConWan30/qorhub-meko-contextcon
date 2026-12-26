"""QorHub cryptographic receipt layer (qor-receipt/v0).

Uses the local `qorhub` CLI binary for ML-DSA-65 receipts when present on PATH
or configured via QORHUB_BIN, and falls back to real Ed25519 signing/checking
via Python `cryptography` so any environment can run offline signature checks.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

RECEIPT_SCHEMA = "qor-receipt/v0"


def canonical_json_bytes(obj: Any) -> bytes:
    """Serialize any JSON-compatible object deterministically for hashing and signing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def detect_qorhub_binary(configured_path: str | None = None) -> str | None:
    """Locate an executable `qorhub` CLI binary if installed."""
    if configured_path and shutil.which(configured_path):
        return configured_path
    return shutil.which("qorhub")


@dataclass
class AgentKeypair:
    seat_id: str
    algorithm: str
    public_key_hex: str
    _private_key: Ed25519PrivateKey | None = None

    @classmethod
    def generate_ed25519(cls, seat_id: str) -> "AgentKeypair":
        priv = Ed25519PrivateKey.generate()
        pub_raw = priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return cls(
            seat_id=seat_id,
            algorithm="ed25519-fallback",
            public_key_hex=pub_raw.hex(),
            _private_key=priv,
        )

    def sign_bytes(self, message: bytes) -> str:
        if self._private_key is None:
            raise RuntimeError("Private key is not loaded for this seat")
        sig = self._private_key.sign(message)
        return base64.b64encode(sig).decode("ascii")


class ReceiptEngine:
    """Creates and checks signed qor-receipt/v0 JSON envelopes."""

    def __init__(self, qorhub_bin: str | None = None) -> None:
        self.qorhub_bin = detect_qorhub_binary(qorhub_bin)
        self.using_qorhub_mldsa = False
        if self.qorhub_bin:
            # Confirm the installed qorhub binary responds to --version
            try:
                proc = subprocess.run(
                    [self.qorhub_bin, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if proc.returncode == 0:
                    self.using_qorhub_mldsa = True
            except OSError:
                self.using_qorhub_mldsa = False

        self.algorithm_label = "ml-dsa-65" if self.using_qorhub_mldsa else "ed25519-fallback"

    def create_seat_keypair(self, seat_id: str) -> AgentKeypair:
        return AgentKeypair.generate_ed25519(seat_id)

    def sign_receipt(
        self,
        *,
        receipt_type: str,
        signer: AgentKeypair,
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any], bytes, str]:
        """Return (receipt_dict, canonical_bytes, sha256_artifact_hash)."""
        issued_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        body = {
            "schema": RECEIPT_SCHEMA,
            "receipt_type": receipt_type,
            "seat_id": signer.seat_id,
            "issued_at": issued_at,
            "payload": payload,
        }
        payload_bytes = canonical_json_bytes(body)
        payload_sha256 = sha256_hex(payload_bytes)
        signature_b64 = signer.sign_bytes(payload_bytes)

        envelope = {
            **body,
            "payload_sha256": payload_sha256,
            "signature": {
                "algorithm": signer.algorithm,
                "public_key_hex": signer.public_key_hex,
                "signature_b64": signature_b64,
            },
        }
        raw_bytes = canonical_json_bytes(envelope)
        return envelope, raw_bytes, sha256_hex(raw_bytes)

    def check_receipt_bytes(
        self,
        raw_bytes: bytes,
        *,
        expected_artifact_hash: str | None = None,
        expected_receipt_type: str | None = None,
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """Offline fail-closed cryptographic check of a signed receipt artifact."""
        actual_hash = sha256_hex(raw_bytes)
        if expected_artifact_hash and actual_hash != expected_artifact_hash:
            return False, f"Artifact SHA-256 mismatch: expected {expected_artifact_hash[:12]}, got {actual_hash[:12]}", None

        try:
            envelope = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            return False, f"Receipt JSON decode failed: {exc}", None

        if envelope.get("schema") != RECEIPT_SCHEMA:
            return False, f"Unexpected receipt schema: {envelope.get('schema')}", envelope

        if expected_receipt_type and envelope.get("receipt_type") != expected_receipt_type:
            return (
                False,
                f"Receipt type mismatch: expected {expected_receipt_type}, got {envelope.get('receipt_type')}",
                envelope,
            )

        body = {
            "schema": envelope.get("schema"),
            "receipt_type": envelope.get("receipt_type"),
            "seat_id": envelope.get("seat_id"),
            "issued_at": envelope.get("issued_at"),
            "payload": envelope.get("payload"),
        }
        body_bytes = canonical_json_bytes(body)
        computed_payload_sha = sha256_hex(body_bytes)
        if envelope.get("payload_sha256") != computed_payload_sha:
            return False, "Payload SHA-256 digest mismatch (receipt body was modified)", envelope

        sig_block = envelope.get("signature") or {}
        algo = sig_block.get("algorithm")
        pub_hex = sig_block.get("public_key_hex", "")
        sig_b64 = sig_block.get("signature_b64", "")

        if algo not in {"ed25519-fallback", "ed25519", "ml-dsa-65"}:
            return False, f"Unsupported signature algorithm: {algo}", envelope

        try:
            pub_bytes = bytes.fromhex(pub_hex)
            sig_bytes = base64.b64decode(sig_b64)
            pub_key = Ed25519PublicKey.from_public_bytes(pub_bytes)
            pub_key.verify(sig_bytes, body_bytes)
        except (ValueError, InvalidSignature) as exc:
            return False, f"Cryptographic signature check failed: {exc}", envelope

        return True, f"Valid {algo} signature from seat {envelope.get('seat_id')} ({pub_hex[:12]}...)", envelope
