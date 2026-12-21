#!/usr/bin/env python3
"""Tier inventory for Muse Backup (specs/tiers.md).

Classifies every file under the Muse home as included, recreatable, or
excluded for a tier. Secret denylist runs first, always.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import pathname2url

sys.path.insert(0, str(Path(__file__).resolve().parent))
from datetime import datetime, timezone  # noqa: E402

from common import iso, print_result, sha256_bytes, sha256_file  # noqa: E402

TIERS = ("mind", "mind-and-work", "everything")

SECRET_DIR_PREFIXES = (
    ".ssh/",
    ".gnupg/",
    ".aws/",
    ".agent-link/",
)
SECRET_NAME_PATTERNS = (
    ".env",
    ".env.*",
    "*.env",
    "credentials*",
    "*secret*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "id_ed25519*",
    "*.p12",
    "*.pfx",
    "*.keystore",
    "cookies*",
    "*session*token*",
    "auth.json",
    ".netrc",
)
STATE_FILENAMES = {
    "state.json",
    "status.json",
    "runtime-state-cache.json",
    "restore-state.json",
    "backup.lock",
    "in-progress.json",
}

ALWAYS_EXCLUDED_DIRS = {
    "node_modules",
    ".bun-cache",
    ".cache",
    ".npm",
    "dist",
    "build",
    ".next",
    "__pycache__",
}
ALWAYS_EXCLUDED_PREFIXES = (
    "agents/",
    "workspace/file-versions/",
    "workspace/space-versions/",
    "workspace/.tmp/",
    ".cache/",
    ".npm/",
)
BROWSER_PROFILE_MARKERS = (
    "chromium",
    "google-chrome",
    "chrome-profile",
    "browser-profile",
)

SECRET_CONTENT_PATTERNS = (
    re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(rb"-----BEGIN"),
    re.compile(rb"AKIA[0-9A-Z]{16}"),
    re.compile(rb"(?i)bearer\s+[A-Za-z0-9_\-\.]{20,}"),
)

MODEL_SUFFIXES = (".gguf", ".onnx", ".safetensors")


def is_secret_path(rel: str) -> str | None:
    low = rel.lower()
    for prefix in SECRET_DIR_PREFIXES:
        if low.startswith(prefix):
            return f"secret: {prefix.rstrip('/')} directory"
    name = low.rsplit("/", 1)[-1]
    # The restore credential file is denylisted by name everywhere, not
    # just in the state dir: a copy anywhere in the home must not leak
    # the read-all restore token into a snapshot.
    if name == "restore-state.json":
        return "secret: muse-backup restore state (restore credential)"
    for pattern in SECRET_NAME_PATTERNS:
        if fnmatch.fnmatch(name, pattern):
            return f"secret: matches {pattern}"
    if "/custom-skills/muse-backup/" in f"/{low}" and name in STATE_FILENAMES:
        return "secret: muse-backup state"
    if "custom-skills/muse-backup/restore-staging/" in low:
        return "secret: muse-backup restore staging"
    return None


def is_db_sidecar(rel: str) -> bool:
    """WAL/SHM sidecars of a captured database (B5): the online-backup
    capture already includes WAL contents, so the raw sidecars are
    redundant and could be torn."""
    low = rel.lower()
    for suffix in ("-wal", "-shm"):
        if low.endswith(suffix) and is_sqlite_capture(rel[: -len(suffix)]):
            return True
    return False


def is_always_excluded(rel: str) -> str | None:
    low = rel.lower()
    parts = low.split("/")
    for part in parts[:-1]:
        if part in ALWAYS_EXCLUDED_DIRS:
            return f"rebuildable machinery: {part}"
    if low.endswith(".pyc"):
        return "rebuildable machinery: bytecode"
    for prefix in ALWAYS_EXCLUDED_PREFIXES:
        if low.startswith(prefix):
            return "runtime exhaust / scratch"
    if any(marker in low for marker in BROWSER_PROFILE_MARKERS):
        return "browser profile"
    return None


def content_scan(path: Path, size: int) -> bool:
    if size >= 1024 * 1024:
        return False
    try:
        data = path.read_bytes()
    except OSError:
        return False
    return any(p.search(data) for p in SECRET_CONTENT_PATTERNS)


def mind_included(rel: str) -> bool:
    low = rel.lower()
    if "/" not in rel and low.endswith(".md"):
        return True
    if low.startswith(("memory/", "dreams/")):
        return True
    if re.match(r"side-chats/[^/]+/memory\.md$", low):
        return True
    if re.match(r"side-chats/[^/]+/memory/", low):
        return True
    if low.startswith(
        (
            "workspace/custom-skills/",
            "workspace/custom-connectors/",
            "workspace/hooks/",
            "workspace/cron.d/",
        )
    ):
        return True
    if low == "workspace/config/skills.yaml":
        return True
    return False


def recreatable_reason(rel: str, size: int, avatar_active_known: bool = True) -> str | None:
    low = rel.lower()
    if low.startswith("workspace/feed/"):
        return "feed archive, everything tier only"
    if low.startswith("workspace/avatars/") and "active" not in low and avatar_active_known:
        return "rejected avatar variant, everything tier only"
    if low.startswith("workspace/stt/model/") or (
        "/model" in low and low.endswith(".bin") and size > 50 * 1024 * 1024
    ):
        return "model weights, re-downloadable"
    if low.endswith(MODEL_SUFFIXES) and size > 50 * 1024 * 1024:
        return "model weights, re-downloadable"
    if low.endswith(".pkl") and size > 10 * 1024 * 1024:
        return "derived cache, rebuildable"
    if low.startswith("workspace/") and size > 50 * 1024 * 1024:
        return "large file, recorded not copied below everything tier"
    return None


# Most-restrictive-wins order for conflicting backup.json declarations.
DECLARATION_RESTRICTIVENESS = {"mind": 0, "work": 1, "recreatable": 2, "exclude": 3}


def load_backup_declarations(home: Path):
    """Skill-shipped backup.json declarations (specs/tiers.md section 5).

    Format: {"paths": {"<home-relative exact path>": "mind|work|recreatable|exclude"}}
    A leading "~/" is accepted and stripped. Paths are exact files, never
    globs and never directory prefixes. Returns (declarations, excluded):
    declarations maps home-relative path to kind with conflicts resolved
    most-restrictive-first (exclude > recreatable > work > mind);
    excluded is a manifest-ready list recording every malformed file,
    invalid tier, and outside-home declaration, none of which is silently
    ignored. An invalid tier excludes that exact path (fail-safe). The
    secret denylist and machinery exclusions still win over any
    declaration: scan() applies them before consulting this map.
    """
    declarations = {}
    excluded = []

    def record(path, reason):
        entry = {"path": path, "reason": reason}
        if entry not in excluded:
            excluded.append(entry)

    def merge(rel, kind):
        current = declarations.get(rel)
        if current is None or (
            DECLARATION_RESTRICTIVENESS[kind] > DECLARATION_RESTRICTIVENESS[current]
        ):
            declarations[rel] = kind

    for decl in sorted(home.glob("workspace/**/backup.json")):
        decl_rel = decl.relative_to(home).as_posix()
        try:
            data = json.loads(decl.read_text())
        except (ValueError, OSError):
            record(
                f"~/{decl_rel}",
                "malformed backup.json: not valid JSON, declarations ignored",
            )
            continue
        if not isinstance(data, dict) or not isinstance(data.get("paths"), dict):
            record(
                f"~/{decl_rel}",
                'malformed backup.json: expected {"paths": {...}}, declarations ignored',
            )
            continue
        for raw_path, kind in data["paths"].items():
            if not isinstance(raw_path, str) or not raw_path:
                record(
                    f"~/{decl_rel}",
                    "malformed backup.json declaration: path is not a non-empty string",
                )
                continue
            if raw_path.startswith("~/"):
                rel = raw_path[2:]
            elif (
                raw_path.startswith("~")
                or raw_path.startswith("/")
                or "\\" in raw_path
                or re.match(r"^[A-Za-z]:", raw_path)
            ):
                record(
                    raw_path,
                    "backup.json declaration outside home, recorded and ignored",
                )
                continue
            else:
                rel = raw_path
            parts = rel.split("/")
            if ".." in parts:
                record(
                    raw_path,
                    "backup.json declaration outside home, recorded and ignored",
                )
                continue
            if not rel or any(part in ("", ".") for part in parts):
                record(
                    raw_path,
                    "malformed backup.json declaration: not a home-relative exact path",
                )
                continue
            if any(char in rel for char in "*?["):
                record(
                    f"~/{rel}",
                    "malformed backup.json declaration: globs not allowed, exact paths only",
                )
                continue
            if kind not in DECLARATION_RESTRICTIVENESS:
                record(
                    f"~/{rel}",
                    f"invalid backup.json tier {kind!r} in ~/{decl_rel}; path excluded",
                )
                merge(rel, "exclude")
                continue
            merge(rel, kind)
    return declarations, excluded


def is_sqlite_capture(rel: str) -> bool:
    """Spaces databases: any app.db, plus any *.db under a ts-spaces tree."""
    low = rel.lower()
    name = low.rsplit("/", 1)[-1]
    return name == "app.db" or (low.endswith(".db") and "ts-spaces" in low.split("/"))


SQLITE_HEADER = b"SQLite format 3\x00"


def capture_sqlite(path: Path):
    """Capture a database via the SQLite online-backup API (stdlib).

    Returns (content_bytes, capture_method). A live database (WAL or
    otherwise) yields a consistent snapshot instead of a torn raw copy;
    the bytes are frozen at scan time so the manifest hash and the
    uploaded bytes always agree. A file that is not really SQLite (or
    cannot be opened) falls back to a raw copy, recorded as such.
    """
    try:
        with open(path, "rb") as fh:
            if fh.read(len(SQLITE_HEADER)) != SQLITE_HEADER:
                raise ValueError("not a SQLite database")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "capture.db"
            source = sqlite3.connect(f"file:{pathname2url(str(path))}?mode=ro", uri=True)
            try:
                dest = sqlite3.connect(str(target))
                try:
                    source.backup(dest)
                finally:
                    dest.close()
            finally:
                source.close()
            content = target.read_bytes()
        if not content.startswith(SQLITE_HEADER):
            raise ValueError("online backup produced a non-SQLite file")
        return content, "sqlite-online-backup"
    except (OSError, ValueError, sqlite3.Error):
        return path.read_bytes(), "raw-fallback"


def git_repos(home: Path):
    repos_dir = home / "workspace" / "repos"
    if not repos_dir.is_dir():
        return []
    return [p for p in sorted(repos_dir.iterdir()) if (p / ".git").exists()]


def git_info(repo: Path) -> dict:
    def run(*args):
        try:
            out = subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return out.stdout.strip() if out.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""

    untracked_raw = run("ls-files", "--others", "--exclude-standard")
    return {
        "untracked": [line for line in untracked_raw.splitlines() if line],
        "remote": run("remote", "get-url", "origin"),
        "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
        "head": run("rev-parse", "HEAD"),
        # Denylisted names never enter the patch either.
        "patch": run(
            "diff",
            "HEAD",
            "--binary",
            "--",
            ".",
            ":(exclude)**/restore-state.json",
            ":(exclude)**/.env",
            ":(exclude)**/.env.*",
            ":(exclude)**/credentials*",
            ":(exclude)**/*secret*",
            ":(exclude)**/*.pem",
            ":(exclude)**/*.key",
        ),
    }


def scan(home: Path, tier: str, state_dir: Path | None = None) -> dict:
    home = Path(home).expanduser()
    declarations, declaration_excluded = load_backup_declarations(home)
    files = []  # {abs, rel, snapshot_path, size, sha256, mtime[, content, generated_from]}
    generated = []  # {snapshot_path, source_path, content(bytes), mtime}
    recreatable = []
    excluded = []
    excluded_seen = set()

    def exclude(rel, reason):
        key = (f"~/{rel}", reason)
        if key not in excluded_seen:
            excluded_seen.add(key)
            excluded.append({"path": f"~/{rel}", "reason": reason})

    for entry in declaration_excluded:
        key = (entry["path"], entry["reason"])
        if key not in excluded_seen:
            excluded_seen.add(key)
            excluded.append(entry)

    def add_file(path, rel, size):
        """Append an included file; SQLite captures freeze their bytes here."""
        entry = {
            "abs": str(path),
            "rel": rel,
            "snapshot_path": f"files/{rel}",
            "source_path": f"~/{rel}",
            "size": size,
            "sha256": sha256_file(path),
            "mtime": iso(datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)),
        }
        if is_sqlite_capture(rel):
            content, method = capture_sqlite(path)
            if any(pattern.search(content) for pattern in SECRET_CONTENT_PATTERNS):
                exclude(rel, "suspected secret: content scan")
                return
            entry.update(
                {
                    "content": content,
                    "size": len(content),
                    "sha256": sha256_bytes(content),
                    "generated_from": f"~/{rel}",
                    "capture_method": method,
                }
            )
        files.append(entry)

    avatar_dir = home / "workspace" / "avatars"
    avatar_active_known = avatar_dir.is_dir() and any(
        "active" in q.name.lower() for q in avatar_dir.rglob("*") if q.is_file()
    )
    if avatar_dir.is_dir() and not avatar_active_known and tier != "mind":
        exclude(
            "workspace/avatars",
            "active avatar set not identified; whole folder included (tiers.md)",
        )
    repos = {r.name: r for r in git_repos(home)} if tier != "mind" else {}
    repo_prefixes = tuple(f"workspace/repos/{name}/" for name in repos)

    for path in sorted(home.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(home).as_posix()
        # The whole state dir tree, wherever it lives (B2): state,
        # status, restore staging, in-progress marker, anything else
        # the skill drops there. None of it enters a snapshot.
        if state_dir is not None:
            try:
                path.resolve().relative_to(Path(state_dir).resolve())
                exclude(rel, "secret: muse-backup state")
                continue
            except ValueError:
                pass
        secret = is_secret_path(rel)
        if secret:
            exclude(rel, secret)
            continue
        always = is_always_excluded(rel)
        if always:
            exclude(rel, always)
            continue
        if is_db_sidecar(rel):
            exclude(rel, "sqlite sidecar of captured database")
            continue
        if repo_prefixes and rel.startswith(repo_prefixes):
            continue  # handled per-repo below
        size = path.stat().st_size
        declared = declarations.get(rel)
        if declared == "exclude":
            # Invalid-tier declarations already recorded their own reason.
            if not any(
                e["path"] == f"~/{rel}" and "invalid backup.json tier" in e["reason"]
                for e in excluded
            ):
                exclude(rel, "excluded by skill backup.json")
            continue
        # SQLite captures are content-scanned on the captured bytes in
        # add_file (the live file plus WAL is not the whole database).
        if not is_sqlite_capture(rel) and content_scan(path, size):
            exclude(rel, "suspected secret: content scan")
            continue

        in_mind = mind_included(rel) or declared == "mind"
        rec_reason = recreatable_reason(rel, size, avatar_active_known)
        if declared == "recreatable":
            rec_reason = rec_reason or "declared recreatable by skill backup.json"

        # A declaration decides its exact path (after denylist/machinery
        # above); undeclared paths fall through to the tier categories.
        include = False
        if declared == "mind":
            include = True
        elif declared == "work":
            include = tier != "mind"
        elif declared == "recreatable":
            include = tier == "everything"
        elif tier == "mind":
            include = in_mind
        elif tier == "mind-and-work":
            if in_mind:
                include = True
            elif rel.startswith("workspace/"):
                include = rec_reason is None
        else:  # everything
            include = True

        if include:
            add_file(path, rel, size)
        elif rec_reason and (tier != "mind" or declared == "recreatable"):
            recreatable.append(
                {
                    "path": f"~/{rel}",
                    "reason": rec_reason,
                    "size": size,
                    "recreate": (
                        "Re-download or rebuild; see neighbouring docs/scripts in the snapshot."
                    ),
                }
            )
        elif tier == "mind":
            pass  # simply not in this tier; not noise for the manifest
        elif not rel.startswith("workspace/"):
            exclude(rel, "unclassified")

    # Git repos: patch + recreatable entry when a remote exists.
    def add_repo_file(path, rel):
        """Include one repo file (untracked or no-remote tree), applying
        denylist, machinery, sidecar, declaration, and content-scan
        rules; never silently drop it (B4)."""
        if is_secret_path(rel) or is_always_excluded(rel):
            exclude(rel, is_secret_path(rel) or is_always_excluded(rel))
            return
        if is_db_sidecar(rel):
            exclude(rel, "sqlite sidecar of captured database")
            return
        if declarations.get(rel) == "exclude":
            exclude(rel, "excluded by skill backup.json")
            return
        size = path.stat().st_size
        if not is_sqlite_capture(rel) and content_scan(path, size):
            exclude(rel, "suspected secret: content scan")
            return
        rec = recreatable_reason(rel, size, avatar_active_known)
        if declarations.get(rel) == "recreatable":
            rec = rec or "declared recreatable by skill backup.json"
        if rec and tier != "everything":
            recreatable.append(
                {
                    "path": f"~/{rel}",
                    "reason": rec,
                    "size": size,
                    "recreate": "Re-download or rebuild; see neighbouring docs.",
                }
            )
            return
        add_file(path, rel, size)

    for name, repo in repos.items():
        info = git_info(repo)
        if info["remote"]:
            patch = info["patch"].encode()
            # B4: the generated patch is content-scanned like any file;
            # a secret in a tracked-file diff must not ride into the
            # snapshot just because the filename was clean.
            patch_secret = any(p.search(patch) for p in SECRET_CONTENT_PATTERNS)
            if patch_secret:
                exclude(
                    f"workspace/repos/{name}.patch",
                    "suspected secret: content scan (git patch excluded)",
                )
            else:
                generated.append(
                    {
                        "snapshot_path": f"files/workspace/repos/{name}.patch",
                        "source_path": f"~/workspace/repos/{name} (uncommitted diff)",
                        "generated_from": f"~/workspace/repos/{name}",
                        "capture_method": "git-diff",
                        "content": patch,
                        "size": len(patch),
                        "mtime": iso(datetime.now(timezone.utc)),
                    }
                )
            recreatable.append(
                {
                    "path": f"~/workspace/repos/{name}",
                    "reason": "git working tree with remote; patch in snapshot"
                    if not patch_secret
                    else "git working tree with remote; patch excluded (secret scan)",
                    "size": 0,
                    "recreate": (
                        f"git clone {info['remote']} && git checkout "
                        f"{info['branch'] or 'HEAD'} at {info['head']}"
                        + (
                            f"; apply files/workspace/repos/{name}.patch"
                            if not patch_secret
                            else "; uncommitted diff withheld, see excluded"
                        )
                    ),
                }
            )
            # B4: untracked files are not in the diff and not on the
            # remote; include them (denylist etc. still applies).
            for untracked in info.get("untracked", []):
                path = repo / untracked
                if path.is_symlink() or not path.is_file():
                    continue
                add_repo_file(path, path.relative_to(home).as_posix())
        else:
            for path in sorted(repo.rglob("*")):
                if path.is_symlink() or not path.is_file():
                    continue
                add_repo_file(path, path.relative_to(home).as_posix())

    total = sum(f["size"] for f in files) + sum(g["size"] for g in generated)
    return {
        "tier": tier,
        "files": files,
        "generated": generated,
        "recreatable": recreatable,
        "excluded": excluded,
        "totals": {"files": len(files) + len(generated), "bytes": total},
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", default=str(Path.home()))
    parser.add_argument("--tier", choices=TIERS)
    parser.add_argument("--state-dir")
    parser.add_argument("--all-tiers", action="store_true")
    args = parser.parse_args(argv)
    home = Path(args.home).expanduser()
    state_dir = Path(args.state_dir).expanduser() if args.state_dir else None
    if args.all_tiers:
        result = {}
        for tier in TIERS:
            inv = scan(home, tier, state_dir)
            result[tier] = {
                "totals": inv["totals"],
                "recreatable": len(inv["recreatable"]),
                "excluded": len(inv["excluded"]),
            }
        print_result({"ok": True, "tiers": result})
        return 0
    if not args.tier:
        parser.error("--tier or --all-tiers required")
    inv = scan(home, args.tier, state_dir)
    print_result(
        {
            "ok": True,
            "tier": args.tier,
            "totals": inv["totals"],
            "recreatable": inv["recreatable"],
            "excluded": inv["excluded"],
        }
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
