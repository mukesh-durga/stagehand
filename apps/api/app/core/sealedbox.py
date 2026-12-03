"""Sealed boxes for provider credentials (Phase 45a).

A user's provider API key is encrypted for the *workers*, not for the API:

* the API holds only ``CREDENTIAL_PUBLIC_KEY`` (X25519). It can seal a new
  key but can never open a stored one, so a compromised API process or a
  leaked database dump does not reveal credentials;
* workers hold ``CREDENTIAL_PRIVATE_KEY`` and open a credential only at the
  moment a step calls the provider.

Construction (ECIES): an ephemeral X25519 key pair per seal, a shared secret
with the recipient key, HKDF-SHA256 to a 256-bit key, AES-256-GCM. The
associated data binds the ciphertext to its owner, credential id and provider,
so a ciphertext copied to another row or tenant fails to open.

Layout: ``version(1) | ephemeral public key(32) | nonce(12) | ciphertext+tag``.

Identical copies live in apps/api/app/core/sealedbox.py and
apps/worker/worker/security/sealedbox.py; a test keeps them identical.
"""

from __future__ import annotations

import base64
import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

VERSION = 1
_INFO = b"stagehand-credential-v1"


class SealedBoxError(Exception):
    """A key is missing or malformed, or a ciphertext failed to open."""


def _raw(key: str) -> bytes:
    try:
        raw = base64.b64decode(key.strip(), validate=True)
    except (ValueError, TypeError) as exc:
        raise SealedBoxError("key is not base64") from exc
    if len(raw) != 32:
        raise SealedBoxError("key must be 32 bytes (base64)")
    return raw


def generate_keypair() -> tuple[str, str]:
    """(private, public), base64. For ``scripts/credential_keys.py``."""
    priv = X25519PrivateKey.generate()
    pub = priv.public_key()
    return (base64.b64encode(priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                                serialization.NoEncryption())).decode(),
            base64.b64encode(pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode())


def key_id(public_key: str) -> str:
    """Short fingerprint of a public key: which key sealed a row."""
    return hashlib.sha256(_raw(public_key)).hexdigest()[:16]


def public_from_private(private_key: str) -> str:
    priv = X25519PrivateKey.from_private_bytes(_raw(private_key))
    return base64.b64encode(priv.public_key().public_bytes(serialization.Encoding.Raw,
                                                           serialization.PublicFormat.Raw)).decode()


def _derive(shared: bytes, eph_pub: bytes, recipient_pub: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=eph_pub + recipient_pub, info=_INFO).derive(shared)


def seal(plaintext: str, public_key: str, aad: str) -> bytes:
    recipient = X25519PublicKey.from_public_bytes(_raw(public_key))
    eph = X25519PrivateKey.generate()
    eph_pub = eph.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    key = _derive(eph.exchange(recipient), eph_pub, _raw(public_key))
    nonce = os.urandom(12)
    return bytes([VERSION]) + eph_pub + nonce + AESGCM(key).encrypt(nonce, plaintext.encode(), aad.encode())


def open_sealed(blob: bytes, private_key: str, aad: str) -> str:
    if len(blob) < 1 + 32 + 12 + 16 or blob[0] != VERSION:
        raise SealedBoxError("unsupported or truncated ciphertext")
    priv = X25519PrivateKey.from_private_bytes(_raw(private_key))
    my_pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    eph_pub, nonce, ct = blob[1:33], blob[33:45], blob[45:]
    key = _derive(priv.exchange(X25519PublicKey.from_public_bytes(eph_pub)), eph_pub, my_pub)
    try:
        return AESGCM(key).decrypt(nonce, ct, aad.encode()).decode()
    except InvalidTag as exc:
        raise SealedBoxError("credential failed to open (wrong key or tampered data)") from exc


def aad_for(owner_id: object, credential_id: object, provider: str, base_url: str | None = None) -> str:
    """Associated data a credential is sealed under (v2).

    It binds the ciphertext to its owner, row, provider *and endpoint*, so a
    row copied to another tenant, or an endpoint changed in the database (by a
    compromised API, which cannot read keys but can write rows), no longer
    opens: the worker would otherwise send the key to the new endpoint
    (audit B-1)."""
    return f"stagehand/credential/v2|{owner_id}|{credential_id}|{provider}|{(base_url or '').rstrip('/')}"


def legacy_aad_for(owner_id: object, credential_id: object, provider: str) -> str:
    """v1 (Phase 45): no endpoint binding. Only for providers whose endpoint
    is fixed in code; never for OpenAI-compatible rows."""
    return f"stagehand/credential/v1|{owner_id}|{credential_id}|{provider}"
