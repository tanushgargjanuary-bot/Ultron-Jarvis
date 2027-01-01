"""Authenticated evidence provenance for the Reliability OS.

An atomic JSON write is not authentication, and a hash alone does not
prove the authenticity of its producer.  Evidence becomes trustworthy
only when a trusted runner signs a canonical payload with an Ed25519
key whose public half is in the local keyring — the same pattern
``custom_jarvis/update_releases.py`` already uses for signed release
manifests (canonical JSON bytes, ``key_id`` + base64 signature,
fail-closed validation).

Trust model, stated plainly:

- The signing key is the runner identity.  Anyone holding
  ``~/.jarvis/evidence_signing.key`` can mint valid receipts for the
  ``runner_id`` bound to that key; key custody is therefore a security
  boundary, and the file is created ``0600``.
- Verification needs trusted public keys from a separate local source
  (``load_trusted_keys``).  With no trusted keys configured, the
  guardian refuses everything — fail closed.
- ``producer_id`` is a signed claim inside the payload.  Independence
  (producer != implementer) is checked by the guardian against that
  claim; the signature proves the runner made the claim, not that the
  claim is true.  Separation of duties still depends on distinct keys
  being held by distinct parties.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import platform
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

DEFAULT_TTL_S = 7 * 24 * 3600
_KEY_ID = re.compile(r"^evidence-[0-9a-f]{16}$")


class ProvenanceError(ValueError):
    """A receipt cannot be canonicalized or fails verification."""


def canonical_payload(payload) -> bytes:
    """The exact UTF-8 bytes signing and verification must share."""
    try:
        return json.dumps(
            dict(payload), sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise ProvenanceError(
            "evidence payload cannot be canonicalized") from error


def key_id_for(public_bytes: bytes) -> str:
    return "evidence-" + hashlib.sha256(public_bytes).hexdigest()[:16]


def sha256_file(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def environment_fingerprint() -> dict:
    return {
        "os": os.name,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": ".".join(str(p) for p in sys.version_info[:3]),
    }


def load_trusted_keys(path) -> dict:
    """Load ``{key_id: public_bytes}`` from a local keyring JSON file.

    Any problem — missing file, malformed JSON, bad base64 — returns
    an empty mapping.  Empty means "trust nothing", and the guardian
    refuses every candidate rather than guessing.
    """
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        keys = raw.get("keys") if isinstance(raw, dict) else None
        if not isinstance(keys, dict):
            return {}
        trusted = {}
        for key_id, encoded in keys.items():
            if _KEY_ID.fullmatch(str(key_id)) and isinstance(encoded, str):
                trusted[key_id] = base64.b64decode(encoded, validate=True)
        return trusted
    except (OSError, ValueError, binascii.Error):
        return {}


def verify_receipt(payload, key_id, signature_text, trusted_keys) -> None:
    """Verify one receipt; raises ProvenanceError on any failure."""
    if not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id):
        raise ProvenanceError("evidence signing key id is malformed")
    public_bytes = (trusted_keys or {}).get(key_id)
    if not isinstance(public_bytes, (bytes, bytearray)):
        raise ProvenanceError("evidence signing key is not trusted")
    if not isinstance(signature_text, str):
        raise ProvenanceError("evidence signature is malformed")
    try:
        signature = base64.b64decode(signature_text, validate=True)
        Ed25519PublicKey.from_public_bytes(
            bytes(public_bytes)).verify(
                signature, canonical_payload(payload))
    except (binascii.Error, ValueError, InvalidSignature) as error:
        raise ProvenanceError("evidence signature verification failed"
                              ) from error


@dataclass
class EvidenceSigner:
    """A trusted runner's signing identity (private key custody!)."""

    private_key: Ed25519PrivateKey
    producer_id: str = ""
    runner_id: str = ""

    @classmethod
    def from_seed(cls, seed: bytes, *, producer_id: str = "",
                  runner_id: str = "") -> EvidenceSigner:
        if len(seed) != 32:
            raise ValueError("Ed25519 seed must be 32 bytes")
        signer = cls(Ed25519PrivateKey.from_private_bytes(seed),
                     producer_id=producer_id, runner_id=runner_id)
        if not signer.runner_id:
            signer.runner_id = f"runner-{signer.key_id}"
        return signer

    @classmethod
    def from_key_file(cls, path, *, producer_id: str = "",
                      runner_id: str = "") -> EvidenceSigner:
        """Load the runner key at *path*, creating it ``0600`` if absent."""
        key_path = Path(path)
        try:
            seed = base64.b64decode(
                key_path.read_text(encoding="utf-8").strip(), validate=True)
        except (OSError, ValueError, binascii.Error):
            seed = os.urandom(32)
            key_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                         0o600)
            try:
                os.write(fd, base64.b64encode(seed))
            finally:
                os.close(fd)
        return cls.from_seed(seed, producer_id=producer_id,
                             runner_id=runner_id)

    @property
    def public_bytes(self) -> bytes:
        return self.private_key.public_key().public_bytes_raw()

    @property
    def key_id(self) -> str:
        return key_id_for(self.public_bytes)

    def sign_payload(self, payload) -> tuple:
        signature = self.private_key.sign(canonical_payload(payload))
        return self.key_id, base64.b64encode(signature).decode("ascii")

    def sign_item(self, item, *, producer_id: str | None = None) -> None:
        """Bind this runner's identity to *item* and sign its payload."""
        if not item.recorded_at:
            item.recorded_at = time.time()
        item.runner_id = self.runner_id
        if producer_id is not None:
            item.producer_id = producer_id
        elif not item.producer_id:
            item.producer_id = self.producer_id
        item.key_id, item.signature = self.sign_payload(
            item.provenance_payload())
