"""Offline checks for a Memory Unit and the ledger's lineage.get@v1 result."""

from __future__ import annotations

import base64
import json
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PublicKey

from .client import IntegrityError, content_hash

_EVENT = ("id", "memory_id", "event_type", "content_hash", "actor_id",
          "source_refs", "parent_memory_ids", "metadata", "created_at")
_GENESIS = "sha256:" + "0" * 64


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise IntegrityError(0, message)


def _decode(value: str, *, url: bool = False) -> bytes:
    if url:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        encoded = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    else:
        raw = base64.b64decode(value, validate=True)
        encoded = base64.b64encode(raw).decode()
    _require(encoded == value, "non-canonical receipt encoding")
    return raw


def verify_lineage(unit: dict[str, Any], lineage: dict[str, Any], *, memory_id: str,
                   trusted_keys: Mapping[str, str], retained_root: str | None = None) -> str:
    """Return a verified head root or raise IntegrityError. No network access.

    Supply a trusted Ed25519 → ML-DSA-65 public key mapping from outside the
    response. A retained root for this memory must still occur in the chain.
    Only hybrid ledger receipts are accepted.
    """
    try:
        _require(bool(memory_id) and unit["id"] == lineage["memory_id"] == memory_id,
                 "unexpected memory id")
        _require(isinstance(unit["content"], str) and content_hash(unit["content"]) == unit["content_hash"],
                 "memory content hash mismatch")
        anchor = unit["provenance"]
        _require(anchor["status"] == "attested", "memory is not attested")
        receipts = lineage["receipts"]
        _require(isinstance(receipts, list) and bool(receipts), "expected a non-empty lineage")
        previous = _GENESIS
        created = anchored = False
        retained = retained_root is None
        seen = set()
        for row in receipts:
            _require(row["memory_id"] == memory_id and row["previous_root"] == previous,
                     "wrong memory or broken receipt link")
            _require(isinstance(row["id"], str) and bool(row["id"]) and row["id"] not in seen,
                     "missing or repeated receipt id")
            seen.add(row["id"])
            event = json.dumps({k: row[k] for k in _EVENT}, sort_keys=True, ensure_ascii=False,
                               separators=(",", ":"), allow_nan=False)
            digest = content_hash(event)
            root = content_hash(previous + ":" + digest)
            _require(row["event_hash"] == digest and row["chain_root"] == root,
                     "receipt hash mismatch")
            ed, pq = row["public_key"], row["pq_public_key"]
            _require(row["pq_algorithm"] == "ml-dsa-65" and bool(pq)
                     and ed in trusted_keys and trusted_keys[ed] == pq, "untrusted ledger key pair")
            message = root.encode("ascii")
            Ed25519PublicKey.from_public_bytes(_decode(ed, url=True)).verify(
                _decode(row["signature"], url=True), message)
            MLDSA65PublicKey.from_public_bytes(_decode(pq)).verify(_decode(row["pq_signature"]), message)
            if row["event_type"] == "created" and row["actor_id"] == unit["owner_id"]:
                created |= row["content_hash"] == unit["content_hash"]
            anchored |= row["id"] == anchor["receipt_id"] and root == anchor["lineage_root"]
            retained |= root == retained_root
            previous = root
        _require(created, "no signed creation for this owner and content")
        _require(anchored, "market receipt missing from lineage")
        _require(retained, "previously retained head missing from lineage")
        _require(previous == lineage["chain_root"], "lineage head mismatch")
        return previous
    except (InvalidSignature, UnsupportedAlgorithm, ValueError, TypeError, KeyError,
            AttributeError, RecursionError) as error:
        raise IntegrityError(0, "invalid or unsupported signed lineage") from error
