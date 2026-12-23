"""Shared helpers for the Muse Backup Muse-side scripts.

Standard library only. Nothing here imports an LLM client or talks to
anything except the backup destination endpoint (zero-token rule).
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

SKILL_VERSION = "1.0.0"
# Socket timeouts are inactivity timeouts, not total-transfer deadlines:
# control calls are small (60s), file transfers over a tailnet get a
# longer stall window so a slow-but-moving large file is not cut off.
CONTROL_TIMEOUT_SECONDS = 60
TRANSFER_TIMEOUT_SECONDS = 300
CHUNK_BYTES = 1024 * 256
FORMAT_VERSION = 1


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def default_state_dir(home: Path) -> Path:
    return home / "workspace" / "custom-skills" / "muse-backup"


def load_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text())


def save_json(path: Path, obj, mode=0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp-{uuid.uuid4().hex[:8]}")
    with open(tmp, "w") as fh:
        fh.write(json.dumps(obj, indent=2, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    os.replace(tmp, path)


class DestinationError(Exception):
    def __init__(self, message, status=None, payload=None, retryable=False):
        super().__init__(message)
        self.status = status
        self.payload = payload or {}
        self.retryable = retryable


class DestinationClient:
    def __init__(self, endpoint: str, token: str | None = None):
        self.endpoint = endpoint.rstrip("/")
        self.token = token

    def request(self, method, path, body=None, raw=None, headers=None, timeout=None):
        url = self.endpoint + path
        data = raw
        hdrs = dict(headers or {})
        if body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        if self.token:
            hdrs["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or CONTROL_TIMEOUT_SECONDS) as resp:
                payload = resp.read()
                if resp.headers.get_content_type() == "application/json":
                    return resp.status, json.loads(payload or b"{}")
                return resp.status, payload
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            try:
                parsed = json.loads(payload or b"{}")
            except ValueError:
                parsed = {"error": "http_error", "message": payload.decode(errors="replace")}
            retryable = exc.code in (500, 507)
            raise DestinationError(
                parsed.get("message") or parsed.get("error") or f"HTTP {exc.code}",
                status=exc.code,
                payload=parsed,
                retryable=retryable,
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise DestinationError(
                f"destination unreachable at {self.endpoint}: {exc}",
                retryable=True,
            ) from exc

    def health(self):
        return self.request("GET", "/v1/health")

    def pair(self, code, scope, muse_id, name=None, owner_label=None):
        return self.request(
            "POST",
            "/v1/pair",
            body={
                "code": code,
                "scope": scope,
                "muse_id": muse_id,
                "name": name,
                "owner_label": owner_label,
            },
        )

    def revoke(self):
        """Revoke this client's own pairing at the destination."""
        return self.request("POST", "/v1/revoke", body={})

    def download_to(self, path, dest: Path):
        """Stream a file download to disk; returns (status, size, sha256).

        Never holds the whole file in memory (B1).
        """
        req = urllib.request.Request(self.endpoint + path, method="GET")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=TRANSFER_TIMEOUT_SECONDS) as resp:
                h = hashlib.sha256()
                size = 0
                with open(dest, "wb") as fh:
                    for chunk in iter(lambda: resp.read(CHUNK_BYTES), b""):
                        h.update(chunk)
                        size += len(chunk)
                        fh.write(chunk)
                return resp.status, size, h.hexdigest()
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            try:
                parsed = json.loads(payload or b"{}")
            except ValueError:
                parsed = {"error": "http_error"}
            raise DestinationError(
                parsed.get("message") or parsed.get("error") or f"HTTP {exc.code}",
                status=exc.code,
                payload=parsed,
                retryable=exc.code in (500, 507),
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise DestinationError(
                f"destination unreachable at {self.endpoint}: {exc}", retryable=True
            ) from exc


def revoke_restore_state(state_dir: Path) -> dict:
    """Revoke the restore token at the destination and delete its file.

    The local file is deleted even if the destination is unreachable (the
    token is short-lived and expires on its own); the result says whether
    the destination confirmed revocation so callers can surface it.
    """
    path = Path(state_dir) / "restore-state.json"
    if not path.exists():
        return {"restore_token_revoked": False, "restore_state_deleted": False}
    revoked = False
    error = None
    try:
        restore_state = load_json(path, {}) or {}
        endpoint = restore_state.get("endpoint")
        credential = restore_state.get("token")
        if endpoint and credential:
            DestinationClient(endpoint, credential).revoke()
            revoked = True
        else:
            error = "restore-state.json has no endpoint/token"
    except (DestinationError, ValueError, OSError) as exc:
        error = str(exc)
    try:
        path.unlink()
        deleted = True
    except OSError as exc:
        deleted = False
        error = error or str(exc)
    result = {"restore_token_revoked": revoked, "restore_state_deleted": deleted}
    if error:
        result["restore_revoke_error"] = error
    return result


def new_snapshot_id(now: datetime) -> str:
    suffix = uuid.uuid4().hex[:6]
    return now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + f"-{suffix}"


def print_result(obj) -> None:
    print(json.dumps(obj, sort_keys=True))
