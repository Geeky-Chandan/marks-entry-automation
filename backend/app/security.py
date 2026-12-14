"""Password hashing and signed, expiring bearer tokens (stdlib only).

Passwords are stored as PBKDF2-HMAC-SHA256 with a random per-user salt:

    pbkdf2_sha256$<iterations>$<salt hex>$<hash hex>

Hashes written by earlier builds (unsalted SHA-256) still verify, and
`needs_rehash` tells the login route to upgrade them on the next sign-in.

Two kinds of token are signed with SECRET_KEY, each under its own purpose so
one can never stand in for the other:

* access tokens (`create_token`): the 12-hour session bearer token;
* run stream tokens (`create_stream_token`): a two-minute ticket that lets an
  EventSource open one run's event stream. EventSource cannot send headers,
  so this short-lived, single-run ticket is what travels in the query string,
  never the session token.
"""
import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Optional

from .config import SECRET_KEY, TOKEN_TTL_SECONDS

# Settings whose values are secrets: never sent back to a browser and never
# written to the audit log (which every signed-in user can read).
SECRET_SETTING_KEYS = frozenset({"portal_password"})
MASKED_SECRET = "********"
# What the audit log shows for a secret that was changed (never the value).
CHANGED_SECRET = f"{MASKED_SECRET} (changed)"

_ALGORITHM = "pbkdf2_sha256"
_ITERATIONS = 240_000
_LEGACY_SALT = "sih-marks-salt"

MIN_PASSWORD_LENGTH = 8


def mask_secrets(values: dict, marker: str = MASKED_SECRET) -> dict:
    """A copy of `values` with every non-empty secret setting replaced by `marker`."""
    masked = dict(values)
    for key in SECRET_SETTING_KEYS:
        if masked.get(key):
            masked[key] = marker
    return masked


def hash_password(raw: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", raw.encode("utf-8"), salt, _ITERATIONS)
    return f"{_ALGORITHM}${_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(raw: str, hashed: str) -> bool:
    if not hashed:
        return False
    if hashed.startswith(_ALGORITHM + "$"):
        try:
            _, iterations, salt_hex, digest_hex = hashed.split("$", 3)
            digest = hashlib.pbkdf2_hmac(
                "sha256", raw.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations),
            )
        except (ValueError, TypeError):
            return False
        return hmac.compare_digest(digest.hex(), digest_hex)
    legacy = hashlib.sha256((_LEGACY_SALT + raw).encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy, hashed)


def needs_rehash(hashed: str) -> bool:
    if not hashed.startswith(_ALGORITHM + "$"):
        return True
    try:
        return int(hashed.split("$")[1]) < _ITERATIONS
    except (IndexError, ValueError):
        return True


def password_problem(raw: str) -> Optional[str]:
    """Return a human-readable reason the password is too weak, or None."""
    if len(raw or "") < MIN_PASSWORD_LENGTH:
        return f"Use at least {MIN_PASSWORD_LENGTH} characters."
    if raw.isdigit() or raw.isalpha():
        return "Mix letters with digits or symbols."
    return None


def generate_password(length: int = 12) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
    body = "".join(secrets.choice(alphabet) for _ in range(length - 2))
    return body + secrets.choice("23456789") + secrets.choice("@#%+")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("utf-8").rstrip("=")


def _unb64(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


# Lifetime of a run stream token. It only has to survive until the
# EventSource connects; the open stream re-checks the account by itself.
STREAM_TOKEN_TTL_SECONDS = 120
_STREAM_PURPOSE = "run-stream"


def _signature(body: str, purpose: str = "") -> str:
    """HMAC-SHA256 of the token body. Access tokens sign the bare body (the
    format every issued token already uses); any other purpose is mixed into
    the signed message, so a token of one kind never verifies as another."""
    message = f"{purpose}.{body}" if purpose else body
    return hmac.new(SECRET_KEY.encode("utf-8"), message.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _sign(payload: dict, purpose: str = "") -> str:
    body = _b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    return f"{body}.{_signature(body, purpose)}"


def _verify(token: str, purpose: str = "") -> Optional[dict]:
    """The payload of a well-signed, unexpired token, else None."""
    if not token or not isinstance(token, str) or "." not in token:
        return None
    body, signature = token.rsplit(".", 1)
    if not hmac.compare_digest(signature, _signature(body, purpose)):
        return None
    try:
        payload = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
    except (TypeError, ValueError):
        return None
    return payload


def create_token(user_id: int, token_version: int = 0) -> str:
    return _sign({"sub": user_id, "ver": token_version,
                  "exp": int(time.time()) + TOKEN_TTL_SECONDS})


def decode_token_payload(token: str) -> Optional[dict]:
    payload = _verify(token)
    if payload is None or "sub" not in payload:
        return None
    return payload


def create_stream_token(run_id: int, user_id: int, token_version: int = 0,
                        ttl_seconds: int = STREAM_TOKEN_TTL_SECONDS) -> str:
    """A short-lived ticket to open the event stream of one run.

    Payload: {typ, run_id, user_id, token_version, exp}. token_version ties it
    to the account's current password, exactly like an access token.
    """
    return _sign({"typ": _STREAM_PURPOSE, "run_id": int(run_id), "user_id": int(user_id),
                  "token_version": int(token_version or 0),
                  "exp": int(time.time()) + int(ttl_seconds)},
                 purpose=_STREAM_PURPOSE)


def decode_stream_token(token: str) -> Optional[dict]:
    """The payload of a valid, unexpired run stream token, else None."""
    payload = _verify(token, purpose=_STREAM_PURPOSE)
    if payload is None or payload.get("typ") != _STREAM_PURPOSE:
        return None
    try:
        payload["run_id"] = int(payload["run_id"])
        payload["user_id"] = int(payload["user_id"])
        payload["token_version"] = int(payload.get("token_version", 0))
    except (KeyError, TypeError, ValueError):
        return None
    return payload


def decode_token(token: str) -> Optional[int]:
    payload = decode_token_payload(token)
    return payload.get("sub") if payload else None
