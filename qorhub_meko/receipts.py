"""QorHub cryptographic receipt layer (qor-receipt/v0).

Uses the native `qorhub` CLI binary for real FIPS 204 ML-DSA-65 signing and
checking when present on PATH, configured via QORHUB_BIN, or installed in
/usr/local/bin/qorhub or ~/.local/bin/qorhub. Falls back to real Ed25519 via
Python `cryptography` when the native binary is absent.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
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
    """Locate an executable `qorhub` ML-DSA-65 CLI binary if installed."""
    candidates: list[str] = []
    if configured_path:
        candidates.append(configured_path)
    env_bin = os.getenv("QORHUB_BIN")
    if env_bin:
        candidates.append(env_bin)
    found_on_path = shutil.which("qorhub")
    if found_on_path:
        candidates.append(found_on_path)
    candidates.extend([
        "/usr/local/bin/qorhub",
        "/root/.local/bin/qorhub",
        str(Path.home() / ".local" / "bin" / "qorhub"),
    ])
    for cand in candidates:
        p = Path(cand)
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


@dataclass
class AgentKeypair:
    seat_id: str
    algorithm: str
    key_thumbprint: str
    public_key_b64: str | None = None
    public_key_hex: str | None = None
    _private_key_b64: str | None = None
    _ed25519_private: Ed25519PrivateKey | None = None
    _qorhub_bin: str | None = None

    @classmethod
    def generate_mldsa65(cls, seat_id: str, qorhub_bin: str) -> "AgentKeypair":
        proc = subprocess.run(
            [qorhub_bin, "keygen"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        data = json.loads(proc.stdout)
        return cls(
            seat_id=seat_id,
            algorithm="ml-dsa-65",
            key_thumbprint=data["key_thumbprint"],
            public_key_b64=data["public_key_b64"],
            _private_key_b64=data["private_key_b64"],
            _qorhub_bin=qorhub_bin,
        )

    @classmethod
    def generate_ed25519(cls, seat_id: str) -> "AgentKeypair":
        priv = Ed25519PrivateKey.generate()
        pub_raw = priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        thumb = f"qorkey:sha256:{sha256_hex(pub_raw)}"
        return cls(
            seat_id=seat_id,
            algorithm="ed25519-fallback",
            key_thumbprint=thumb,
            public_key_hex=pub_raw.hex(),
            _ed25519_private=priv,
        )

    def sign_bytes(self, message: bytes) -> str:
        if self.algorithm == "ml-dsa-65":
            if not self._qorhub_bin or not self._private_key_b64:
                raise RuntimeError("ML-DSA-65 private key or qorhub binary not loaded")
            proc = subprocess.run(
                [self._qorhub_bin, "sign", "--sk-b64", self._private_key_b64],
                input=message,
                capture_output=True,
                timeout=15,
                check=True,
            )
            data = json.loads(proc.stdout.decode("utf-8"))
            return data["signature_b64"]
        if self._ed25519_private is None:
            raise RuntimeError("Private key is not loaded for this seat")
        sig = self._ed25519_private.sign(message)
        return base64.b64encode(sig).decode("ascii")


class ReceiptEngine:
    """Creates and checks signed qor-receipt/v0 JSON envelopes."""

    def __init__(self, qorhub_bin: str | None = None) -> None:
        self.qorhub_bin = detect_qorhub_binary(qorhub_bin)
        self.using_qorhub_mldsa = False
        if self.qorhub_bin:
            try:
                proc = subprocess.run(
                    [self.qorhub_bin, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if proc.returncode == 0 and "ML-DSA-65" in proc.stdout:
                    self.using_qorhub_mldsa = True
            except OSError:
                self.using_qorhub_mldsa = False

        self.algorithm_label = (
            "ML-DSA-65 (FIPS 204 via qorhub)" if self.using_qorhub_mldsa else "ed25519-fallback"
        )

    def create_seat_keypair(self, seat_id: str) -> AgentKeypair:
        if self.using_qorhub_mldsa and self.qorhub_bin:
            return AgentKeypair.generate_mldsa65(seat_id, self.qorhub_bin)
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

        sig_obj: dict[str, Any] = {
            "algorithm": signer.algorithm,
            "key_thumbprint": signer.key_thumbprint,
            "signature_b64": signature_b64,
        }
        if signer.algorithm == "ml-dsa-65" and signer.public_key_b64:
            sig_obj["public_key_b64"] = signer.public_key_b64
            sig_obj["public_key_bytes"] = len(base64.b64decode(signer.public_key_b64))
            sig_obj["signature_bytes"] = len(base64.b64decode(signature_b64))
        elif signer.public_key_hex:
            sig_obj["public_key_hex"] = signer.public_key_hex

        envelope = {
            **body,
            "payload_sha256": payload_sha256,
            "signature": sig_obj,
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
            return (
                False,
                f"Artifact SHA-256 mismatch: expected {expected_artifact_hash[:12]}, got {actual_hash[:12]}",
                None,
            )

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
        sig_b64 = sig_block.get("signature_b64", "")
        thumb = sig_block.get("key_thumbprint", "")

        if algo == "ml-dsa-65":
            if not self.using_qorhub_mldsa or not self.qorhub_bin:
                return False, "qorhub ML-DSA-65 binary is not available to check ml-dsa-65 receipt", envelope
            pk_b64 = sig_block.get("public_key_b64", "")
            if not pk_b64 or not sig_b64:
                return False, "Missing ML-DSA-65 public_key_b64 or signature_b64", envelope
            proc = subprocess.run(
                [self.qorhub_bin, "check", "--pk-b64", pk_b64, "--sig-b64", sig_b64],
                input=body_bytes,
                capture_output=True,
                timeout=15,
                check=False,
            )
            if proc.returncode != 0:
                return False, "FIPS 204 ML-DSA-65 cryptographic signature check failed", envelope
            return (
                True,
                f"Valid FIPS 204 ML-DSA-65 signature from seat {envelope.get('seat_id')} ({thumb[:24]}...)",
                envelope,
            )

        if algo in {"ed25519-fallback", "ed25519"}:
            pub_hex = sig_block.get("public_key_hex", "")
            try:
                pub_bytes = bytes.fromhex(pub_hex)
                sig_bytes = base64.b64decode(sig_b64)
                pub_key = Ed25519PublicKey.from_public_bytes(pub_bytes)
                pub_key.verify(sig_bytes, body_bytes)
            except (ValueError, InvalidSignature) as exc:
                return False, f"Cryptographic signature check failed: {exc}", envelope
            return (
                True,
                f"Valid {algo} signature from seat {envelope.get('seat_id')} ({pub_hex[:12]}...)",
                envelope,
            )

        return False, f"Unsupported signature algorithm: {algo}", envelope
