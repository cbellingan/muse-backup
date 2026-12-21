#!/usr/bin/env python3
"""Muse Backup destination: receives, verifies, stores, lists snapshots.

Python 3.10+, standard library only. See specs/destination.md and
specs/protocol.md. The destination never initiates, never prunes, and
never deletes a completed snapshot.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

VERSION = "1"
DEFAULT_PORT = 8741
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O/1/l/I
CODE_TTL_SECONDS = 600
MAX_CODE_ATTEMPTS = 5
# Restore-scope tokens are read-all (v1 single-owner assumption), so they
# are short-lived: 4 hours by default, overridable per destination via
# "restore_token_ttl_hours" in destination.json. Backup tokens do not expire.
RESTORE_TOKEN_TTL_HOURS = 4
CODE_RE = re.compile(rf"^[{CODE_ALPHABET}]{{4}}-[{CODE_ALPHABET}]{{4}}$")
TEMP_MAX_AGE_SECONDS = 7 * 24 * 3600
SNAPSHOT_ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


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


def atomic_write_json(path: Path, obj, mode=0o600) -> None:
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


class Destination:
    """Storage + protocol logic, independent of the HTTP layer."""

    def __init__(self, root: Path):
        self.root = Path(root).expanduser()
        self.config_path = self.root / "destination.json"
        self.log_path = self.root / "destination.log"
        self._lock = threading.Lock()

    # -- config ---------------------------------------------------------
    def load_config(self) -> dict:
        if not self.config_path.exists():
            raise FileNotFoundError(f"no destination config at {self.config_path}; run init first")
        return json.loads(self.config_path.read_text())

    def save_config(self, cfg: dict) -> None:
        atomic_write_json(self.config_path, cfg)

    def log(self, message: str) -> None:
        line = f"{iso(utcnow())} {message}"
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
        print(line, flush=True)

    # -- layout ---------------------------------------------------------
    def muse_dir(self, muse_id: str) -> Path:
        return self.root / "muses" / muse_id

    def snapshots_dir(self, muse_id: str) -> Path:
        return self.muse_dir(muse_id) / "snapshots"

    def uploads_dir(self, muse_id: str) -> Path:
        return self.muse_dir(muse_id) / ".uploads"

    def list_muse_ids(self):
        base = self.root / "muses"
        if not base.exists():
            return []
        return sorted(p.name for p in base.iterdir() if p.is_dir() and UUID_RE.match(p.name))

    def snapshot_ids(self, muse_id: str):
        """Newest first, by lineage sequence then creation time then ID.

        Snapshot IDs share a one-second timestamp granularity, so lexical
        order alone does not order same-second snapshots.
        """
        d = self.snapshots_dir(muse_id)
        if not d.exists():
            return []
        ids = [p.name for p in d.iterdir() if p.is_dir() and SNAPSHOT_ID_RE.match(p.name)]

        def sort_key(snapshot_id):
            manifest = self.read_manifest(muse_id, snapshot_id) or {}
            sequence = (manifest.get("lineage") or {}).get("sequence") or 0
            return (sequence, manifest.get("created_at") or "", snapshot_id)

        return sorted(ids, key=sort_key, reverse=True)

    def read_manifest(self, muse_id: str, snapshot_id: str):
        p = self.snapshots_dir(muse_id) / snapshot_id / "manifest.json"
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text())
        except (ValueError, OSError):
            return None

    # -- identity metadata ----------------------------------------------
    def rebuild_identity(self, muse_id: str) -> dict:
        snaps = self.snapshot_ids(muse_id)
        info = {
            "muse_id": muse_id,
            "name": None,
            "name_history": [],
            "owner_label": None,
            "avatar_path": None,
            "snapshot_count": len(snaps),
            "last_backup_at": None,
            "lineage_warnings": {},
        }
        seen_sequences = {}
        # oldest first for lineage computation
        for sid in reversed(snaps):
            man = self.read_manifest(muse_id, sid)
            if not man:
                continue
            lineage = man.get("lineage") or {}
            seq = lineage.get("sequence")
            prev = lineage.get("previous_snapshot_id")
            warning = False
            if prev is not None and prev not in snaps:
                warning = True
            if warning:
                info["lineage_warnings"][sid] = True
            if seq is not None:
                seen_sequences[seq] = sid
        if snaps:
            man = self.read_manifest(muse_id, snaps[0])
            if man:
                muse = man.get("muse") or {}
                info["name"] = muse.get("name")
                info["name_history"] = muse.get("name_history") or []
                info["owner_label"] = muse.get("owner_label")
                info["avatar_path"] = muse.get("avatar_path")
                info["last_backup_at"] = man.get("created_at")
        # Preserve warnings recorded at commit time (divergence vs latest).
        sidecar = self.muse_dir(muse_id) / "lineage-warnings.json"
        if sidecar.exists():
            try:
                for sid in json.loads(sidecar.read_text()):
                    info["lineage_warnings"][sid] = True
            except (ValueError, OSError):
                pass
        existing_path = self.muse_dir(muse_id) / "identity.json"
        if existing_path.exists():
            try:
                old = json.loads(existing_path.read_text())
                for sid, flag in (old.get("lineage_warnings") or {}).items():
                    if flag:
                        info["lineage_warnings"][sid] = True
            except (ValueError, OSError):
                pass
        return info

    def write_identity(self, muse_id: str, extra_warning=None) -> dict:
        info = self.rebuild_identity(muse_id)
        if extra_warning:
            info["lineage_warnings"][extra_warning] = True
        self.muse_dir(muse_id).mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.muse_dir(muse_id) / "identity.json", info, mode=0o644)
        return info

    def identity_info(self, muse_id: str) -> dict:
        p = self.muse_dir(muse_id) / "identity.json"
        if p.exists():
            try:
                info = json.loads(p.read_text())
                info["snapshot_count"] = len(self.snapshot_ids(muse_id))
                return info
            except (ValueError, OSError):
                pass
        return self.rebuild_identity(muse_id)

    # -- pairing ----------------------------------------------------------
    def issue_pairing_code(self, now=None) -> str:
        now = now or utcnow()
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        grouped = f"{code[:4]}-{code[4:]}"
        with self._lock:
            cfg = self.load_config()
            cfg["pairing_code"] = {
                "hash": sha256_bytes(grouped.encode()),
                "expires_at": iso(now + timedelta(seconds=CODE_TTL_SECONDS)),
                "attempts": 0,
                "status": "outstanding",
            }
            self.save_config(cfg)
        self.log("pairing code issued")
        return grouped

    def pair(self, body: dict, now=None):
        """Returns (status, payload)."""
        now = now or utcnow()
        code = body.get("code")
        scope = body.get("scope")
        muse_id = body.get("muse_id")
        if scope not in ("backup", "restore") or not isinstance(code, str):
            return 400, {"error": "bad_request", "message": "scope and code required"}
        if scope == "backup" and not (isinstance(muse_id, str) and UUID_RE.match(muse_id)):
            return 400, {"error": "bad_request", "message": "backup scope requires muse_id uuid"}
        if scope == "restore" and muse_id is not None:
            return 400, {"error": "bad_request", "message": "restore scope requires muse_id null"}
        # Malformed codes (including a missing hyphen) are a client error,
        # not a guessing attempt: 400, and the attempt counter is untouched.
        normalized_code = code.strip().upper()
        if not CODE_RE.match(normalized_code):
            return 400, {
                "error": "bad_request",
                "message": "malformed pairing code; expected XXXX-XXXX",
            }
        code_hash = sha256_bytes(normalized_code.encode())
        with self._lock:
            cfg = self.load_config()
            record = cfg.get("pairing_code") or {}
            if record.get("status") != "outstanding":
                if record.get("hash") == code_hash:
                    return 410, {"error": "code_expired", "message": "code expired or used"}
                return 403, {"error": "bad_code", "message": "wrong pairing code"}
            expires = parse_iso(record.get("expires_at"))
            if expires is None or now > expires:
                record["status"] = "expired"
                cfg["pairing_code"] = record
                self.save_config(cfg)
                if record.get("hash") == code_hash:
                    return 410, {"error": "code_expired", "message": "code expired or used"}
                return 403, {"error": "bad_code", "message": "wrong pairing code"}
            if not secrets.compare_digest(record.get("hash", ""), code_hash):
                record["attempts"] = int(record.get("attempts", 0)) + 1
                if record["attempts"] >= MAX_CODE_ATTEMPTS:
                    record["status"] = "invalidated"
                cfg["pairing_code"] = record
                self.save_config(cfg)
                self.log("pairing failed: bad code")
                return 403, {"error": "bad_code", "message": "wrong pairing code"}
            token = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
            pairing_id = str(uuid.uuid4())
            expires_at = None
            if scope == "restore":
                try:
                    ttl_hours = float(cfg.get("restore_token_ttl_hours", RESTORE_TOKEN_TTL_HOURS))
                except (TypeError, ValueError):
                    ttl_hours = RESTORE_TOKEN_TTL_HOURS
                expires_at = iso(now + timedelta(hours=ttl_hours))
            cfg.setdefault("pairings", []).append(
                {
                    "pairing_id": pairing_id,
                    "token_hash": sha256_bytes(token.encode()),
                    "muse_id": muse_id,
                    "scope": scope,
                    "name": body.get("name"),
                    "owner_label": body.get("owner_label"),
                    "created_at": iso(now),
                    "expires_at": expires_at,
                    "last_seen_at": None,
                    "revoked": False,
                }
            )
            record["status"] = "consumed"
            cfg["pairing_code"] = record
            self.save_config(cfg)
        self.log(f"pairing consumed scope={scope} muse_id={muse_id}")
        return 201, {
            "token": token,
            "pairing_id": pairing_id,
            "muse_id": muse_id,
            "expires_at": expires_at,
        }

    def authenticate(self, token, now=None):
        if not token:
            return None
        now = now or utcnow()
        token_hash = sha256_bytes(token.encode())
        cfg = self.load_config()
        for pairing in cfg.get("pairings", []):
            if pairing.get("revoked"):
                continue
            if not secrets.compare_digest(pairing.get("token_hash", ""), token_hash):
                continue
            expires_at = parse_iso(pairing.get("expires_at"))
            if expires_at is None and pairing.get("scope") == "restore":
                # Legacy restore pairing from before expiry existed:
                # bound it by created_at + TTL rather than forever.
                created_at = parse_iso(pairing.get("created_at"))
                if created_at is not None:
                    try:
                        ttl = float(cfg.get("restore_token_ttl_hours", RESTORE_TOKEN_TTL_HOURS))
                    except (TypeError, ValueError):
                        ttl = RESTORE_TOKEN_TTL_HOURS
                    expires_at = created_at + timedelta(hours=ttl)
            if expires_at is not None and now >= expires_at:
                return None  # expired (restore tokens are short-lived)
            return pairing
        return None

    def revoke_pairing(self, pairing: dict):
        """Self-revoke: a token may revoke exactly its own pairing."""
        pairing_id = pairing.get("pairing_id")
        with self._lock:
            cfg = self.load_config()
            for record in cfg.get("pairings", []):
                if record.get("pairing_id") == pairing_id:
                    record["revoked"] = True
                    self.save_config(cfg)
                    self.log(f"pairing self-revoked {pairing_id}")
                    return 200, {"revoked": True, "pairing_id": pairing_id}
        return 404, {"error": "not_found", "message": "no such pairing"}

    def touch_pairing(self, pairing_id: str) -> None:
        with self._lock:
            cfg = self.load_config()
            for pairing in cfg.get("pairings", []):
                if pairing.get("pairing_id") == pairing_id:
                    pairing["last_seen_at"] = iso(utcnow())
            self.save_config(cfg)

    # -- upload -----------------------------------------------------------
    def free_bytes(self) -> int:
        self.root.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(self.root).free

    def begin_snapshot(self, pairing: dict, body: dict):
        snapshot_id = body.get("snapshot_id")
        muse_id = body.get("muse_id")
        if pairing.get("scope") != "backup":
            return 403, {"error": "forbidden", "message": "restore scope is read-only"}
        if muse_id != pairing.get("muse_id"):
            return 403, {"error": "forbidden", "message": "identity mismatch"}
        if not (isinstance(snapshot_id, str) and SNAPSHOT_ID_RE.match(snapshot_id)):
            return 400, {"error": "bad_request", "message": "bad snapshot_id"}
        if (self.snapshots_dir(muse_id) / snapshot_id).exists():
            return 409, {"error": "conflict", "message": "snapshot already exists"}
        if self.free_bytes() <= 0:
            return 413, {"error": "insufficient_storage", "message": "no free disk"}
        temp = self.uploads_dir(muse_id) / snapshot_id
        temp.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(temp, 0o700)
        except OSError:
            pass
        meta_path = self.uploads_dir(muse_id) / f"{snapshot_id}.json"
        if meta_path.exists():
            meta = json.loads(meta_path.read_text())
        else:
            meta = {
                "upload_id": str(uuid.uuid4()),
                "snapshot_id": snapshot_id,
                "tier": body.get("tier"),
                "begun_at": iso(utcnow()),
                "manifest_verified": False,
            }
            atomic_write_json(meta_path, meta)
        self.log(f"snapshot begin muse_id={muse_id} snapshot={snapshot_id}")
        return 201, {"upload_id": meta["upload_id"]}

    @staticmethod
    def safe_rel_path(path: str):
        """Validate a snapshot-relative path; return Path or None."""
        if not path or "\x00" in path or "\\" in path:
            return None
        if path.startswith("/") or path.startswith("~"):
            return None
        parts = path.split("/")
        if any(p in ("", ".", "..") for p in parts):
            return None
        return Path(*parts)

    @staticmethod
    def normalize_files_tail(tail: str):
        """Normalise a files-endpoint path tail to a snapshot-relative path.

        The tail (everything after ``.../files/`` in the URL) is relative
        to the snapshot's ``files/`` folder on both upload and download.
        One optional leading ``files/`` segment is accepted and stripped,
        so ``MEMORY.md`` and ``files/MEMORY.md`` address the same stored
        file ``files/MEMORY.md`` -- never ``files/files/...``. Returns
        the snapshot-relative path, or None for a bad path: empty, empty
        or dot segments, ``..``, backslashes, NUL, a leading ``~`` (in
        the tail or after the optional prefix), or nothing after the
        optional prefix.
        """
        if not tail or "\x00" in tail or "\\" in tail or tail.startswith("/"):
            return None
        parts = tail.split("/")
        if any(p in ("", ".", "..") for p in parts):
            return None
        if parts[0] == "files":
            parts = parts[1:]
        if not parts or parts[0].startswith("~"):
            return None
        if Destination.safe_rel_path("/".join(parts)) is None:
            return None
        return "files/" + "/".join(parts)

    def temp_dir(self, muse_id: str, snapshot_id: str) -> Path:
        return self.uploads_dir(muse_id) / snapshot_id

    def put_file(self, pairing, snapshot_id, rel_path, data_iter, length, expected_sha):
        muse_id = pairing.get("muse_id")
        if pairing.get("scope") != "backup":
            return 403, {"error": "forbidden", "message": "restore scope is read-only"}
        # Storage-layer guard: only snapshot-relative paths under files/
        # may be written via the files endpoint. That refuses non-files/
        # paths, a leading ~, empty/dot segments, and manifest.json at
        # the snapshot root (the manifest has its own endpoint).
        rel = self.safe_rel_path(rel_path)
        if (
            rel is None
            or rel.parts[0] != "files"
            or len(rel.parts) < 2
            or rel.parts[1].startswith("~")
        ):
            return 400, {"error": "bad_path", "message": "bad file path"}
        if not SNAPSHOT_ID_RE.match(snapshot_id or ""):
            return 400, {"error": "bad_request", "message": "bad snapshot_id"}
        if (self.snapshots_dir(muse_id) / snapshot_id).exists():
            return 409, {"error": "conflict", "message": "snapshot already exists"}
        if length is not None and length > self.free_bytes():
            return 413, {"error": "insufficient_storage", "message": "file too large for free disk"}
        temp = self.temp_dir(muse_id, snapshot_id)
        if not temp.exists():
            return 404, {"error": "not_found", "message": "no upload in progress"}
        dest = temp / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        for parent in [temp, *dest.parents]:
            if parent == temp or temp in parent.parents:
                try:
                    os.chmod(parent, 0o700)
                except OSError:
                    pass
        part = dest.with_suffix(dest.suffix + f".part-{uuid.uuid4().hex[:8]}")
        h = hashlib.sha256()
        size = 0
        try:
            with open(part, "wb") as fh:
                for chunk in data_iter:
                    h.update(chunk)
                    size += len(chunk)
                    fh.write(chunk)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(part, 0o600)
        except OSError as exc:
            part.unlink(missing_ok=True)
            if exc.errno == 28:  # ENOSPC
                return 507, {"error": "insufficient_storage", "message": "disk full during write"}
            return 500, {"error": "destination_error", "message": str(exc)}
        if length is not None and size != length:
            part.unlink(missing_ok=True)
            return 422, {"error": "hash_mismatch", "message": "size mismatch"}
        if expected_sha and h.hexdigest() != expected_sha.lower():
            part.unlink(missing_ok=True)
            return 422, {"error": "hash_mismatch", "message": "sha256 mismatch"}
        os.replace(part, dest)
        return 200, {"path": rel_path, "size": size, "sha256": h.hexdigest()}

    def upload_status(self, pairing, snapshot_id):
        muse_id = pairing.get("muse_id")
        temp = self.temp_dir(muse_id, snapshot_id)
        if pairing.get("scope") != "backup" or not temp.exists():
            return 404, {"error": "not_found", "message": "no upload in progress"}
        received = []
        for p in sorted(temp.rglob("*")):
            if p.is_file() and p.relative_to(temp).as_posix() != "manifest.json":
                received.append(
                    {
                        "path": p.relative_to(temp).as_posix(),
                        "size": p.stat().st_size,
                        "sha256": sha256_file(p),
                    }
                )
        return 200, {"received": received}

    def verify_manifest(self, muse_id, snapshot_id, manifest):
        """Return list of detail strings; empty means valid."""
        details = []
        if not isinstance(manifest, dict):
            return ["manifest is not a JSON object"]
        if manifest.get("snapshot_id") != snapshot_id:
            details.append("snapshot_id mismatch")
        muse = manifest.get("muse") or {}
        if muse.get("muse_id") != muse_id:
            details.append("muse_id mismatch")
        files = manifest.get("files")
        if not isinstance(files, list):
            return details + ["files is not a list"]
        temp = self.temp_dir(muse_id, snapshot_id)
        listed = {}
        total_bytes = 0
        for entry in files:
            if not isinstance(entry, dict):
                details.append("file entry is not an object")
                continue
            path = entry.get("path")
            rel = self.safe_rel_path(path or "")
            if (
                rel is None
                or rel.parts[0] != "files"
                or len(rel.parts) < 2
                or rel.parts[1].startswith("~")
            ):
                details.append(f"bad path {path!r}")
                continue
            if path in listed:
                details.append(f"duplicate path {path}")
            listed[path] = entry
            total_bytes += int(entry.get("size") or 0)
            stored = temp / rel
            if not stored.exists():
                details.append(f"missing file {path}")
                continue
            if stored.stat().st_size != entry.get("size"):
                details.append(f"size mismatch {path}")
            elif sha256_file(stored) != entry.get("sha256"):
                details.append(f"hash mismatch {path}")
        totals = manifest.get("totals") or {}
        if totals.get("files") != len(files):
            details.append("totals.files mismatch")
        if totals.get("bytes") != total_bytes:
            details.append("totals.bytes mismatch")
        if temp.exists():
            for p in temp.rglob("*"):
                if p.is_file():
                    rel = p.relative_to(temp).as_posix()
                    if rel == "manifest.json":
                        continue
                    if rel not in listed:
                        details.append(f"unlisted file {rel}")
        return details

    def put_manifest(self, pairing, snapshot_id, raw: bytes):
        muse_id = pairing.get("muse_id")
        if pairing.get("scope") != "backup":
            return 403, {"error": "forbidden", "message": "restore scope is read-only"}
        temp = self.temp_dir(muse_id, snapshot_id)
        if not temp.exists():
            return 404, {"error": "not_found", "message": "no upload in progress"}
        try:
            manifest = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return 422, {
                "error": "manifest_invalid",
                "message": "manifest is not JSON",
                "details": ["not JSON"],
            }
        details = self.verify_manifest(muse_id, snapshot_id, manifest)
        if details:
            self.log(f"snapshot manifest rejected muse_id={muse_id} snapshot={snapshot_id}")
            return 422, {
                "error": "manifest_invalid",
                "message": "manifest verification failed",
                "details": details,
            }
        manifest_path = temp / "manifest.json"
        with open(manifest_path, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(manifest_path, 0o600)
        meta_path = self.uploads_dir(muse_id) / f"{snapshot_id}.json"
        if meta_path.exists():
            meta = json.loads(meta_path.read_text())
            meta["manifest_verified"] = True
            atomic_write_json(meta_path, meta)
        return 200, {"ok": True}

    def commit(self, pairing, snapshot_id):
        muse_id = pairing.get("muse_id")
        if pairing.get("scope") != "backup":
            return 403, {"error": "forbidden", "message": "restore scope is read-only"}
        final = self.snapshots_dir(muse_id) / snapshot_id
        if final.exists():
            man = self.read_manifest(muse_id, snapshot_id) or {}
            totals = man.get("totals") or {}
            info = self.identity_info(muse_id)
            return 200, {
                "snapshot_id": snapshot_id,
                "stored_at": f"muses/{muse_id}/snapshots/{snapshot_id}",
                "files": totals.get("files", 0),
                "bytes": totals.get("bytes", 0),
                "lineage_warning": bool((info.get("lineage_warnings") or {}).get(snapshot_id)),
            }
        temp = self.temp_dir(muse_id, snapshot_id)
        manifest_path = temp / "manifest.json"
        if not temp.exists() or not manifest_path.exists():
            return 422, {"error": "manifest_invalid", "message": "manifest not verified"}
        try:
            manifest = json.loads(manifest_path.read_text())
        except ValueError:
            return 422, {"error": "manifest_invalid", "message": "manifest is not JSON"}
        details = self.verify_manifest(muse_id, snapshot_id, manifest)
        if details:
            return 422, {
                "error": "manifest_invalid",
                "message": "manifest verification failed",
                "details": details,
            }
        # Lineage divergence vs current latest (never refuse the backup).
        warning = False
        existing = self.snapshot_ids(muse_id)
        lineage = manifest.get("lineage") or {}
        if existing:
            latest = self.read_manifest(muse_id, existing[0]) or {}
            latest_lineage = latest.get("lineage") or {}
            if lineage.get("sequence") is not None and latest_lineage.get("sequence") is not None:
                if lineage["sequence"] <= latest_lineage["sequence"]:
                    warning = True
            prev = lineage.get("previous_snapshot_id")
            if prev is not None and prev != existing[0]:
                warning = True
        final.parent.mkdir(parents=True, exist_ok=True)
        # Snapshot tree is private: 0700 dirs, 0600 files, fsynced
        # before the commit rename.
        for q in [temp, *temp.rglob("*")]:
            try:
                os.chmod(q, 0o700 if q.is_dir() else 0o600)
            except OSError:
                pass
        dir_fd = os.open(temp, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        os.replace(temp, final)  # atomic rename into place
        meta_path = self.uploads_dir(muse_id) / f"{snapshot_id}.json"
        meta_path.unlink(missing_ok=True)
        if warning:
            sidecar = self.muse_dir(muse_id) / "lineage-warnings.json"
            flagged = []
            if sidecar.exists():
                try:
                    flagged = json.loads(sidecar.read_text())
                except (ValueError, OSError):
                    flagged = []
            if snapshot_id not in flagged:
                flagged.append(snapshot_id)
            atomic_write_json(sidecar, flagged, mode=0o644)
        self.write_identity(muse_id, extra_warning=snapshot_id if warning else None)
        totals = manifest.get("totals") or {}
        self.log(
            f"snapshot commit muse_id={muse_id} snapshot={snapshot_id} "
            f"files={totals.get('files')} bytes={totals.get('bytes')} "
            f"lineage_warning={warning}"
        )
        return 201, {
            "snapshot_id": snapshot_id,
            "stored_at": f"muses/{muse_id}/snapshots/{snapshot_id}",
            "files": totals.get("files", 0),
            "bytes": totals.get("bytes", 0),
            "lineage_warning": warning,
        }

    # -- listing / download ---------------------------------------------
    def visible_muse_ids(self, pairing):
        if pairing.get("scope") == "restore":
            return self.list_muse_ids()
        own = pairing.get("muse_id")
        return [own] if own in self.list_muse_ids() else ([own] if own else [])

    def list_identities(self, pairing):
        out = []
        for muse_id in self.visible_muse_ids(pairing):
            info = self.identity_info(muse_id)
            out.append(
                {
                    "muse_id": muse_id,
                    "name": info.get("name"),
                    "name_history": info.get("name_history") or [],
                    "owner_label": info.get("owner_label"),
                    "avatar_path": info.get("avatar_path"),
                    "snapshot_count": len(self.snapshot_ids(muse_id)),
                    "last_backup_at": info.get("last_backup_at"),
                }
            )
        return 200, {"identities": out}

    def can_see(self, pairing, muse_id) -> bool:
        return pairing.get("scope") == "restore" or pairing.get("muse_id") == muse_id

    def list_snapshots(self, pairing, muse_id):
        if not (isinstance(muse_id, str) and UUID_RE.match(muse_id)):
            return 400, {"error": "bad_request", "message": "bad muse_id"}
        if not self.can_see(pairing, muse_id):
            return 404, {"error": "not_found", "message": "not found"}
        info = self.identity_info(muse_id)
        warnings = info.get("lineage_warnings") or {}
        out = []
        for sid in self.snapshot_ids(muse_id):
            man = self.read_manifest(muse_id, sid) or {}
            totals = man.get("totals") or {}
            out.append(
                {
                    "snapshot_id": sid,
                    "created_at": man.get("created_at"),
                    "tier": man.get("tier"),
                    "files": totals.get("files", 0),
                    "bytes": totals.get("bytes", 0),
                    "name": (man.get("muse") or {}).get("name"),
                    "lineage_warning": bool(warnings.get(sid)),
                }
            )
        return 200, {"snapshots": out}

    def status_payload(self):
        identities = self.list_muse_ids()
        snapshots = sum(len(self.snapshot_ids(m)) for m in identities)
        return {
            "version": VERSION,
            "free_bytes": self.free_bytes(),
            "identity_count": len(identities),
            "snapshot_count": snapshots,
        }

    def cleanup_old_temps(self, now=None) -> int:
        now_ts = (now or utcnow()).timestamp()
        removed = 0
        for muse_id in self.list_muse_ids():
            uploads = self.uploads_dir(muse_id)
            if not uploads.exists():
                continue
            for p in uploads.iterdir():
                if p.is_dir() and now_ts - p.stat().st_mtime > TEMP_MAX_AGE_SECONDS:
                    shutil.rmtree(p, ignore_errors=True)
                    (uploads / f"{p.name}.json").unlink(missing_ok=True)
                    removed += 1
        return removed


def make_handler(dest: Destination):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # quiet; dest.log is the record
            pass

        def send_json(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length) if length else b""

        def auth(self):
            header = self.headers.get("Authorization") or ""
            token = header[7:] if header.startswith("Bearer ") else None
            pairing = dest.authenticate(token)
            if pairing is None:
                self.send_json(401, {"error": "unauthorized", "message": "unauthorized"})
                return None
            return pairing

        def do_GET(self):
            path = urlparse(self.path).path
            parts = [unquote(p) for p in path.split("/") if p != ""]
            if parts == ["v1", "health"]:
                return self.send_json(
                    200, {"ok": True, "service": "muse-backup-destination", "version": VERSION}
                )
            pairing = self.auth()
            if pairing is None:
                return
            if parts == ["v1", "status"]:
                return self.send_json(200, dest.status_payload())
            if parts == ["v1", "identities"]:
                status, payload = dest.list_identities(pairing)
                return self.send_json(status, payload)
            if len(parts) == 4 and parts[:2] == ["v1", "identities"] and parts[3] == "snapshots":
                status, payload = dest.list_snapshots(pairing, parts[2])
                return self.send_json(status, payload)
            if len(parts) >= 6 and parts[:2] == ["v1", "identities"] and parts[3] == "snapshots":
                muse_id, snapshot_id = parts[2], parts[4]
                if not UUID_RE.match(muse_id) or not SNAPSHOT_ID_RE.match(snapshot_id):
                    return self.send_json(
                        400, {"error": "bad_request", "message": "bad muse_id or snapshot_id"}
                    )
                if not dest.can_see(pairing, muse_id):
                    return self.send_json(404, {"error": "not_found", "message": "not found"})
                snap_dir = dest.snapshots_dir(muse_id) / snapshot_id
                if parts[5] == "manifest" and len(parts) == 6:
                    manifest = snap_dir / "manifest.json"
                    if not manifest.exists():
                        return self.send_json(404, {"error": "not_found", "message": "not found"})
                    body = manifest.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parts[5] == "files" and len(parts) > 6:
                    # Raw segments (empties kept) so a//b is refused, not
                    # silently collapsed. Tail is relative to files/, with
                    # one optional leading files/ stripped.
                    tail = "/".join(unquote(p) for p in path.split("/")[7:])
                    rel_path = Destination.normalize_files_tail(tail)
                    if rel_path is None:
                        return self.send_json(400, {"error": "bad_path", "message": "bad path"})
                    stored = snap_dir / rel_path
                    if not stored.is_file():
                        return self.send_json(404, {"error": "not_found", "message": "not found"})
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(stored.stat().st_size))
                    self.send_header("X-Sha256", sha256_file(stored))
                    self.end_headers()
                    with open(stored, "rb") as fh:
                        shutil.copyfileobj(fh, self.wfile, 1024 * 256)
                    return
            if len(parts) == 4 and parts[:2] == ["v1", "snapshots"] and parts[3] == "upload-status":
                status, payload = dest.upload_status(pairing, parts[2])
                return self.send_json(status, payload)
            return self.send_json(404, {"error": "not_found", "message": "not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            parts = [unquote(p) for p in path.split("/") if p != ""]
            if parts == ["v1", "pair"]:
                try:
                    body = json.loads(self.read_body() or b"{}")
                except ValueError:
                    return self.send_json(400, {"error": "bad_request", "message": "bad JSON"})
                status, payload = dest.pair(body)
                return self.send_json(status, payload)
            pairing = self.auth()
            if pairing is None:
                self.read_body()
                return
            if parts == ["v1", "snapshots"]:
                try:
                    body = json.loads(self.read_body() or b"{}")
                except ValueError:
                    return self.send_json(400, {"error": "bad_request", "message": "bad JSON"})
                status, payload = dest.begin_snapshot(pairing, body)
                return self.send_json(status, payload)
            if len(parts) == 4 and parts[:2] == ["v1", "snapshots"] and parts[3] == "commit":
                self.read_body()
                status, payload = dest.commit(pairing, parts[2])
                return self.send_json(status, payload)
            if parts == ["v1", "revoke"]:
                self.read_body()
                status, payload = dest.revoke_pairing(pairing)
                return self.send_json(status, payload)
            self.read_body()
            return self.send_json(404, {"error": "not_found", "message": "not found"})

        def do_PUT(self):
            path = urlparse(self.path).path
            parts = [unquote(p) for p in path.split("/") if p != ""]
            pairing = self.auth()
            if pairing is None:
                self.read_body()
                return
            if len(parts) >= 5 and parts[:2] == ["v1", "snapshots"] and parts[3] == "files":
                snapshot_id = parts[2]
                # Raw segments (empties kept); tail relative to files/,
                # one optional leading files/ stripped, never files/files/.
                tail = "/".join(unquote(p) for p in path.split("/")[5:])
                rel_path = Destination.normalize_files_tail(tail)
                if rel_path is None:
                    self.read_body()
                    return self.send_json(400, {"error": "bad_path", "message": "bad path"})
                length = int(self.headers.get("Content-Length") or 0)
                expected = self.headers.get("X-Sha256")

                def chunks():
                    remaining = length
                    while remaining > 0:
                        chunk = self.rfile.read(min(1024 * 256, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        yield chunk

                status, payload = dest.put_file(
                    pairing, snapshot_id, rel_path, chunks(), length, expected
                )
                return self.send_json(status, payload)
            if len(parts) == 4 and parts[:2] == ["v1", "snapshots"] and parts[3] == "manifest":
                raw = self.read_body()
                status, payload = dest.put_manifest(pairing, parts[2], raw)
                return self.send_json(status, payload)
            self.read_body()
            return self.send_json(404, {"error": "not_found", "message": "not found"})

    return Handler


def serve(dest: Destination, host="0.0.0.0", port=None):
    cfg = dest.load_config()
    port = port or cfg.get("port", DEFAULT_PORT)
    dest.cleanup_old_temps()
    for muse_id in dest.list_muse_ids():
        if not (dest.muse_dir(muse_id) / "identity.json").exists():
            dest.write_identity(muse_id)
    lock_path = dest.root / ".serve.lock"
    if lock_path.exists():
        try:
            pid = int(lock_path.read_text().strip())
            os.kill(pid, 0)
            raise SystemExit(f"destination already serving (pid {pid}); stop it first")
        except (ValueError, ProcessLookupError, PermissionError):
            pass
    lock_path.write_text(str(os.getpid()))
    server = ThreadingHTTPServer((host, port), make_handler(dest))
    dest.log(f"serving on {host}:{port} root={dest.root}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        lock_path.unlink(missing_ok=True)
        server.server_close()


def default_root() -> Path:
    return Path.home() / "MuseBackups"


def cmd_init(args) -> int:
    root = Path(args.root).expanduser() if args.root else default_root()
    dest = Destination(root)
    if dest.config_path.exists() and not args.force:
        print(f"config already exists at {dest.config_path}; use --force to overwrite")
        return 1
    root.mkdir(parents=True, exist_ok=True)
    (root / "muses").mkdir(exist_ok=True)
    cfg = {"port": args.port, "pairings": [], "pairing_code": None}
    if dest.config_path.exists() and args.force:
        try:
            old = dest.load_config()
            cfg["pairings"] = old.get("pairings", [])
        except (ValueError, OSError):
            pass
    dest.save_config(cfg)
    hostname = socket.gethostname()
    print(f"Storage root: {root}")
    print(f"Endpoint to give your Muse: http://{hostname}:{args.port}")
    print("If Tailscale MagicDNS gives this machine another name, use that name instead.")
    print("Next: run `serve`, then `pair` when your Muse is ready.")
    return 0


def cmd_pair(args) -> int:
    dest = Destination(Path(args.root).expanduser() if args.root else default_root())
    code = dest.issue_pairing_code()
    print(f"Pairing code (valid 10 minutes, single use): {code}")
    cfg = dest.load_config()
    print(f"Endpoint: http://{socket.gethostname()}:{cfg.get('port', DEFAULT_PORT)}")
    print(
        "Give both to your Muse in chat. If `serve` is not running, pairing completes once it is."
    )
    return 0


def cmd_status(args) -> int:
    dest = Destination(Path(args.root).expanduser() if args.root else default_root())
    cfg = dest.load_config()
    print(f"Storage root: {dest.root}")
    print(f"Port: {cfg.get('port', DEFAULT_PORT)}")
    print(f"Free disk: {dest.free_bytes()} bytes")
    for muse_id in dest.list_muse_ids():
        info = dest.identity_info(muse_id)
        total = 0
        for sid in dest.snapshot_ids(muse_id):
            man = dest.read_manifest(muse_id, sid) or {}
            total += int((man.get("totals") or {}).get("bytes") or 0)
        print(
            f"- {info.get('name') or muse_id} ({muse_id}): "
            f"{len(dest.snapshot_ids(muse_id))} snapshots, "
            f"last backup {info.get('last_backup_at')}, {total} bytes"
        )
    return 0


def cmd_pairings(args) -> int:
    dest = Destination(Path(args.root).expanduser() if args.root else default_root())
    cfg = dest.load_config()
    for p in cfg.get("pairings", []):
        state = "revoked" if p.get("revoked") else "active"
        print(
            f"{p['pairing_id']} scope={p.get('scope')} muse_id={p.get('muse_id')} "
            f"name={p.get('name')} owner={p.get('owner_label')} "
            f"created={p.get('created_at')} expires={p.get('expires_at')} "
            f"last_seen={p.get('last_seen_at')} {state}"
        )
    return 0


def cmd_revoke(args) -> int:
    dest = Destination(Path(args.root).expanduser() if args.root else default_root())
    cfg = dest.load_config()
    found = False
    for p in cfg.get("pairings", []):
        if p.get("pairing_id") == args.pairing_id:
            p["revoked"] = True
            found = True
    if not found:
        print("no such pairing")
        return 1
    dest.save_config(cfg)
    dest.log(f"pairing revoked {args.pairing_id}")
    print("revoked; stored snapshots untouched")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="muse-backup-destination")
    parser.add_argument("--root", help="storage root (default ~/MuseBackups)")
    sub = parser.add_subparsers(dest="command", required=True)
    p_init = sub.add_parser("init")
    p_init.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_init.add_argument("--force", action="store_true")
    p_serve = sub.add_parser("serve")
    p_serve.add_argument("--host", default="0.0.0.0")
    p_serve.add_argument("--port", type=int)
    sub.add_parser("pair")
    sub.add_parser("status")
    sub.add_parser("pairings")
    p_revoke = sub.add_parser("revoke")
    p_revoke.add_argument("pairing_id")
    args = parser.parse_args(argv)
    if args.command == "init":
        return cmd_init(args)
    dest = Destination(Path(args.root).expanduser() if args.root else default_root())
    if args.command == "serve":
        serve(dest, host=args.host, port=args.port)
        return 0
    if args.command == "pair":
        return cmd_pair(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "pairings":
        return cmd_pairings(args)
    if args.command == "revoke":
        return cmd_revoke(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
