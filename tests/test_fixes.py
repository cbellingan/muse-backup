"""Regression tests for the review fixes (protocol/tiers/spec amendments).

Each class maps to a numbered decision in the build report; acceptance
numbers for the new canaries live in specs/acceptance.md (40+).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import (  # noqa: E402
    RunningDestination,
    backup_mod,
    common,
    inventory_mod,
    make_home,
    pair_backup,
    pair_mod,
    restore_mod,
    state_dir_for,
)

UTC = timezone.utc
REPO = Path(__file__).resolve().parent.parent


def client(endpoint, token=None):
    return common.DestinationClient(endpoint, token)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.running = RunningDestination(self.base / "dest")
        self.home = make_home(self.base)

    def tearDown(self):
        self.running.stop()
        self.tmp.cleanup()

    def backup(self, home=None, trigger="on-demand", now=None, force=True):
        home = home or self.home
        return backup_mod.run_backup(home, state_dir_for(home), trigger, now=now, force=force)

    def begin(self, state, snapshot_id="20261219T210400Z-a1b2c3"):
        return client(self.running.endpoint, state["token"]).request(
            "POST",
            "/v1/snapshots",
            body={"snapshot_id": snapshot_id, "muse_id": state["muse_id"], "tier": "mind"},
        )


class TestFilesPathNormalization(Base):
    """Decision 1+2: tail relative to files/, one optional prefix."""

    def test_put_and_get_both_forms_no_files_files(self):
        _, state = pair_backup(self.running, self.home)
        self.begin(state)
        c = client(self.running.endpoint, state["token"])
        files = {"MEMORY.md": b"memory\n", "SOUL.md": b"soul\n"}
        # One upload with the bare tail, one with the files/ prefix.
        c.request(
            "PUT",
            "/v1/snapshots/20261219T210400Z-a1b2c3/files/MEMORY.md",
            raw=files["MEMORY.md"],
            headers={"X-Sha256": hashlib.sha256(files["MEMORY.md"]).hexdigest()},
        )
        _, payload = c.request(
            "PUT",
            "/v1/snapshots/20261219T210400Z-a1b2c3/files/files/SOUL.md",
            raw=files["SOUL.md"],
            headers={"X-Sha256": hashlib.sha256(files["SOUL.md"]).hexdigest()},
        )
        self.assertEqual(payload["path"], "files/SOUL.md")
        manifest = {
            "format_version": 1,
            "snapshot_id": "20261219T210400Z-a1b2c3",
            "created_at": "2026-12-19T21:04:00Z",
            "muse": {"muse_id": state["muse_id"], "name": "Pip"},
            "tier": "mind",
            "lineage": {"sequence": 1, "previous_snapshot_id": None},
            "totals": {"files": 2, "bytes": sum(len(v) for v in files.values())},
            "files": [
                {
                    "path": f"files/{name}",
                    "source_path": f"~/{name}",
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "mtime": "2026-12-19T21:04:00Z",
                }
                for name, data in sorted(files.items())
            ],
        }
        c.request(
            "PUT",
            "/v1/snapshots/20261219T210400Z-a1b2c3/manifest",
            raw=json.dumps(manifest).encode(),
        )
        c.request("POST", "/v1/snapshots/20261219T210400Z-a1b2c3/commit", body={})
        snap = self.running.dest.snapshots_dir(state["muse_id"]) / "20261219T210400Z-a1b2c3"
        self.assertEqual((snap / "files" / "MEMORY.md").read_bytes(), b"memory\n")
        self.assertEqual((snap / "files" / "SOUL.md").read_bytes(), b"soul\n")
        self.assertFalse((snap / "files" / "files").exists())
        base = f"/v1/identities/{state['muse_id']}/snapshots/20261219T210400Z-a1b2c3/files"
        for tail in ("MEMORY.md", "files/MEMORY.md"):
            _, data = c.request("GET", f"{base}/{tail}")
            self.assertEqual(data, b"memory\n", tail)

    def test_upload_refusals(self):
        _, state = pair_backup(self.running, self.home)
        self.begin(state)
        pairing = self.running.dest.authenticate(state["token"])
        digest = hashlib.sha256(b"x").hexdigest()
        for bad in (
            "manifest.json",  # snapshot-root manifest via files endpoint
            "other/x.txt",  # non-files/
            "~/x.txt",
            "files/~/x.txt",
            "files//x.txt",  # empty segment
            "files/./x.txt",  # dot segment
            "files/../evil",
            "files",
            "",
            "/etc/passwd",
            "files\\evil",
        ):
            status, _ = self.running.dest.put_file(
                pairing, "20261219T210400Z-a1b2c3", bad, [b"x"], 1, digest
            )
            self.assertEqual(status, 400, bad)
        # Same refusals over HTTP for tails that reach the handler.
        c = client(self.running.endpoint, state["token"])
        for tail in ("~/x.txt", "a//b.txt", "./a.txt", "a/./b.txt", "files/~/x.txt"):
            with self.assertRaises(common.DestinationError) as ctx:
                c.request(
                    "PUT",
                    f"/v1/snapshots/20261219T210400Z-a1b2c3/files/{tail}",
                    raw=b"x",
                    headers={"X-Sha256": digest},
                )
            self.assertEqual(ctx.exception.status, 400, tail)


class TestBackupDeclarations(Base):
    """Decision 3: backup.json exact paths, conflicts, malformed records."""

    def _declare(self, home, folder, paths):
        target = home / "workspace" / folder
        target.mkdir(parents=True, exist_ok=True)
        (target / "backup.json").write_text(json.dumps({"paths": paths}))

    def test_exact_paths_and_tier_meaning(self):
        home = self.home
        notes = home / "workspace" / "notes"
        notes.mkdir(parents=True)
        (notes / "keep.txt").write_text("keep\n")
        (notes / "other.txt").write_text("other\n")
        self._declare(
            home,
            "notes",
            {
                "~/workspace/notes/keep.txt": "mind",
                "workspace/notes": "mind",  # directory: exact only, no prefix
            },
        )
        mind = inventory_mod.scan(home, "mind", state_dir_for(home))
        rels = {f["rel"] for f in mind["files"]}
        self.assertIn("workspace/notes/keep.txt", rels)
        self.assertNotIn("workspace/notes/other.txt", rels)

    def test_conflicts_most_restrictive(self):
        home = self.home
        for name in ("a.txt", "b.txt", "c.txt"):
            (home / "workspace" / name).write_text(name)
        self._declare(
            home,
            "one",
            {
                "workspace/a.txt": "mind",
                "workspace/b.txt": "work",
                "workspace/c.txt": "mind",
            },
        )
        self._declare(
            home,
            "two",
            {
                "workspace/a.txt": "exclude",
                "workspace/b.txt": "recreatable",
                "workspace/c.txt": "work",
            },
        )
        mind = inventory_mod.scan(home, "mind", state_dir_for(home))
        mind_rels = {f["rel"] for f in mind["files"]}
        self.assertNotIn("workspace/a.txt", mind_rels)  # exclude wins
        self.assertNotIn("workspace/c.txt", mind_rels)  # work beats mind
        work = inventory_mod.scan(home, "mind-and-work", state_dir_for(home))
        work_rels = {f["rel"] for f in work["files"]}
        self.assertNotIn("workspace/a.txt", work_rels)
        self.assertNotIn("workspace/b.txt", work_rels)  # recreatable beats work
        self.assertIn("workspace/c.txt", work_rels)
        self.assertTrue(any(r["path"].endswith("b.txt") for r in work["recreatable"]))

    def test_denylist_and_machinery_win(self):
        home = self.home
        (home / "workspace" / ".env").write_text("CANARY\n")
        nm = home / "workspace" / "app" / "node_modules"
        nm.mkdir(parents=True)
        (nm / "index.js").write_text("x")
        self._declare(
            home,
            "decl",
            {
                "workspace/.env": "mind",
                "workspace/app/node_modules/index.js": "mind",
            },
        )
        inv = inventory_mod.scan(home, "everything", state_dir_for(home))
        rels = {f["rel"] for f in inv["files"]}
        self.assertNotIn("workspace/.env", rels)
        self.assertFalse(any("node_modules" in rel for rel in rels))
        reasons = {e["path"]: e["reason"] for e in inv["excluded"]}
        self.assertIn("secret", reasons["~/workspace/.env"])
        self.assertIn("machinery", reasons["~/workspace/app/node_modules/index.js"])

    def test_malformed_invalid_and_outside_home_recorded(self):
        home = self.home
        (home / "workspace" / "bad.txt").write_text("bad\n")
        broken = home / "workspace" / "broken"
        broken.mkdir(parents=True)
        (broken / "backup.json").write_text("{not json")
        self._declare(
            home,
            "decl",
            {
                "workspace/bad.txt": "banana",
                "../outside.txt": "mind",
                "/etc/passwd": "mind",
                "~/../escape.txt": "work",
                "workspace/*.txt": "mind",
            },
        )
        inv = inventory_mod.scan(home, "everything", state_dir_for(home))
        rels = {f["rel"] for f in inv["files"]}
        self.assertNotIn("workspace/bad.txt", rels)  # invalid tier: excluded
        by_path = {}
        for entry in inv["excluded"]:
            by_path.setdefault(entry["path"], []).append(entry["reason"])
        self.assertTrue(
            any("malformed backup.json" in r for r in by_path["~/workspace/broken/backup.json"])
        )
        self.assertTrue(
            any("invalid backup.json tier" in r for r in by_path["~/workspace/bad.txt"])
        )
        for outside in ("../outside.txt", "/etc/passwd", "~/../escape.txt"):
            self.assertTrue(any("outside home" in r for r in by_path[outside]), outside)
        self.assertTrue(any("globs" in r for r in by_path["~/workspace/*.txt"]))


class TestRestoreTokenLifecycle(Base):
    """Decisions 4+8: denylist canary, expiry, auto-revoke."""

    def _restore_pair(self, home):
        code = self.running.issue_code()
        return pair_mod.pair(
            home, state_dir_for(home), self.running.endpoint, code, "restore", None, None, None
        )

    def test_restore_state_canary_absent_from_snapshot(self):
        pair_backup(self.running, self.home)
        self._restore_pair(self.home)
        restore_state = json.loads((state_dir_for(self.home) / "restore-state.json").read_text())
        canary = restore_state["token"]
        # Copies elsewhere in the home are denylisted by name too.
        (self.home / "workspace" / "restore-state.json").write_text(canary)
        (self.home / "memory" / "restore-state.json").write_text("CANARY-COPY")
        result = self.backup()
        state = json.loads((state_dir_for(self.home) / "state.json").read_text())
        manifest = self.running.dest.read_manifest(state["muse_id"], result["snapshot_id"])
        self.assertFalse(any("restore-state" in f["path"] for f in manifest["files"]))
        self.assertTrue(
            any(
                e["path"].endswith("restore-state.json") and "secret" in e["reason"]
                for e in manifest["excluded"]
            )
        )
        snap = self.running.dest.snapshots_dir(state["muse_id"]) / result["snapshot_id"]
        blob = b""
        for path in snap.rglob("*"):
            self.assertNotEqual(path.name, "restore-state.json")
            if path.is_file():
                blob += path.read_bytes()
        self.assertNotIn(canary.encode(), blob)
        self.assertNotIn(b"CANARY-COPY", blob)

    def test_restore_token_expiry(self):
        result = self._restore_pair(self.home)
        self.assertTrue(result["expires_at"])
        restore_state = json.loads((state_dir_for(self.home) / "restore-state.json").read_text())
        pairing = self.running.dest.authenticate(restore_state["token"])
        self.assertEqual(pairing["scope"], "restore")
        created = common.parse_iso(pairing["created_at"])
        expires = common.parse_iso(pairing["expires_at"])
        self.assertEqual(expires - created, timedelta(hours=4))
        self.assertIsNotNone(
            self.running.dest.authenticate(restore_state["token"], now=created + timedelta(hours=1))
        )
        self.assertIsNone(
            self.running.dest.authenticate(restore_state["token"], now=created + timedelta(hours=5))
        )
        # Legacy restore pairing without expires_at is bounded by
        # created_at + TTL, not valid forever.
        cfg = self.running.dest.load_config()
        for record in cfg["pairings"]:
            if record["scope"] == "restore":
                record.pop("expires_at", None)
        self.running.dest.save_config(cfg)
        self.assertIsNone(
            self.running.dest.authenticate(restore_state["token"], now=created + timedelta(hours=5))
        )
        # Backup tokens do not expire.
        _, state = pair_backup(self.running, self.home)
        backup_pairing = self.running.dest.authenticate(
            state["token"], now=created + timedelta(days=365)
        )
        self.assertIsNotNone(backup_pairing)
        self.assertIsNone(backup_pairing.get("expires_at"))

    def test_revoke_endpoint_and_auto_revoke_on_adoption(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        fresh = self.base / "fresh-home"
        fresh.mkdir()
        self._restore_pair(fresh)
        restore_state = json.loads((state_dir_for(fresh) / "restore-state.json").read_text())
        report = restore_mod.restore(
            fresh,
            state_dir_for(fresh),
            state["muse_id"],
            result["snapshot_id"],
            adopt_identity=True,
        )
        self.assertTrue(report["ok"])
        self.assertTrue(report["restore_token_revoked"])
        self.assertTrue(report["restore_state_deleted"])
        self.assertFalse((state_dir_for(fresh) / "restore-state.json").exists())
        with self.assertRaises(common.DestinationError) as ctx:
            client(self.running.endpoint, restore_state["token"]).request("GET", "/v1/status")
        self.assertEqual(ctx.exception.status, 401)

    def test_backup_repairing_revokes_restore_token(self):
        self._restore_pair(self.home)
        restore_state = json.loads((state_dir_for(self.home) / "restore-state.json").read_text())
        code = self.running.issue_code()
        result = pair_mod.pair(
            self.home,
            state_dir_for(self.home),
            self.running.endpoint,
            code,
            "backup",
            "Pip",
            "Owner",
            "mind-and-work",
        )
        self.assertTrue(result["restore_token_revoked"])
        self.assertFalse((state_dir_for(self.home) / "restore-state.json").exists())
        with self.assertRaises(common.DestinationError) as ctx:
            client(self.running.endpoint, restore_state["token"]).request("GET", "/v1/status")
        self.assertEqual(ctx.exception.status, 401)


class TestRetryPolicy(Base):
    """Decisions 5+10: cumulative retries, non-retryable, 36h tick."""

    def test_cumulative_retry_schedule(self):
        state_dir = state_dir_for(self.home)
        state_dir.mkdir(parents=True, exist_ok=True)
        t0 = datetime(2026, 12, 19, 21, 0, tzinfo=UTC)
        status = {}
        error = common.DestinationError("unreachable", retryable=True)
        for offset, expected_due in ((0, 1), (1, 5), (5, 11), (11, 17), (17, 23)):
            backup_mod.record_failure(
                state_dir, status, t0 + timedelta(hours=offset), error, "scheduled"
            )
            self.assertEqual(status["failure_since"], common.iso(t0))
            self.assertEqual(status["next_due_at"], common.iso(t0 + timedelta(hours=expected_due)))

    def test_on_demand_failure_does_not_start_or_extend_episode(self):
        state_dir = state_dir_for(self.home)
        state_dir.mkdir(parents=True, exist_ok=True)
        t0 = datetime(2026, 12, 19, 21, 0, tzinfo=UTC)
        error = common.DestinationError("unreachable", retryable=True)
        status = {}
        backup_mod.record_failure(state_dir, status, t0, error, "on-demand")
        self.assertNotIn("failure_since", status)
        self.assertNotIn("next_due_at", status)
        # During an episode: failure_since/consecutive/next_due unchanged.
        backup_mod.record_failure(state_dir, status, t0, error, "scheduled")
        snapshot = dict(status)
        backup_mod.record_failure(state_dir, status, t0 + timedelta(hours=2), error, "on-demand")
        for key in ("failure_since", "consecutive_failures", "next_due_at"):
            self.assertEqual(status[key], snapshot[key], key)

    def test_non_retryable_waits_for_next_regular_run(self):
        state_dir = state_dir_for(self.home)
        state_dir.mkdir(parents=True, exist_ok=True)
        t0 = datetime(2026, 12, 19, 21, 0, tzinfo=UTC)
        state = {"schedule": {"interval_hours": 24, "anchor_at": common.iso(t0)}}
        for code in (401, 403, 409, 410, 422):
            with self.subTest(code=code):
                status = {"last_success_at": common.iso(t0)}
                error = common.DestinationError("nope", status=code)
                backup_mod.record_failure(
                    state_dir,
                    status,
                    t0 + timedelta(hours=24),
                    error,
                    "scheduled",
                    interval_hours=24,
                    state=state,
                )
                self.assertEqual(status["failure_since"], common.iso(t0 + timedelta(hours=24)))
                # Next regular run, not +1h retry.
                self.assertEqual(status["next_due_at"], common.iso(t0 + timedelta(hours=48)))
                self.assertTrue(status["last_failure_non_retryable"])

    def test_non_retryable_evaluates_heads_up(self):
        state_dir = state_dir_for(self.home)
        state_dir.mkdir(parents=True, exist_ok=True)
        t0 = datetime(2026, 12, 19, 21, 0, tzinfo=UTC)
        state = {"schedule": {"interval_hours": 24, "anchor_at": common.iso(t0)}}
        status = {"failure_since": common.iso(t0), "consecutive_failures": 6}
        backup_mod.record_failure(
            state_dir,
            status,
            t0 + timedelta(hours=37),
            common.DestinationError("revoked", status=401),
            "scheduled",
            interval_hours=24,
            state=state,
        )
        self.assertTrue(status["alert_pending"])

    def test_alert_pends_at_36h_tick_even_when_retry_not_due(self):
        pair_backup(self.running, self.home)
        state_dir = state_dir_for(self.home)
        t0 = datetime(2026, 12, 19, 21, 0, tzinfo=UTC)
        common.save_json(
            state_dir / "status.json",
            {
                "failure_since": common.iso(t0),
                "consecutive_failures": 7,
                "next_due_at": common.iso(t0 + timedelta(hours=41)),
                "alert_pending": False,
            },
        )
        early = backup_mod.run_backup(
            self.home, state_dir, "scheduled", now=t0 + timedelta(hours=35)
        )
        self.assertTrue(early["skipped"])
        self.assertFalse(early["alert_pending"])
        at36 = backup_mod.run_backup(
            self.home, state_dir, "scheduled", now=t0 + timedelta(hours=36)
        )
        self.assertTrue(at36["skipped"])  # retry due at +41h, not attempted
        self.assertTrue(at36["alert_pending"])
        status = json.loads((state_dir / "status.json").read_text())
        self.assertTrue(status["alert_pending"])
        # Acked: later ticks do not re-pend the same episode.
        backup_mod.ack_alert(state_dir, now=t0 + timedelta(hours=36, minutes=30))
        later = backup_mod.run_backup(
            self.home, state_dir, "scheduled", now=t0 + timedelta(hours=37)
        )
        self.assertFalse(later["alert_pending"])

    def test_backup_lock_blocks_overlap(self):
        pair_backup(self.running, self.home)
        state_dir = state_dir_for(self.home)
        (state_dir / "backup.lock").write_text("1 2026-12-19T21:00:00Z\n")  # pid 1 is alive
        result = backup_mod.run_backup(self.home, state_dir, "scheduled", force=True)
        self.assertTrue(result["skipped"])
        self.assertEqual(result["reason"], "backup already running")
        with self.assertRaises(common.DestinationError):
            backup_mod.run_backup(self.home, state_dir, "on-demand", force=True)
        (state_dir / "backup.lock").unlink()
        self.assertTrue(self.backup()["ok"])
        self.assertFalse((state_dir / "backup.lock").exists())


class TestPairingErrors(Base):
    """Decision 6: malformed 400/no attempt, dead 410, wrong 403."""

    def _pair(self, code):
        return client(self.running.endpoint).pair(code, "backup", str(uuid.uuid4()))

    def test_malformed_codes_400_and_no_attempt(self):
        code = self.running.issue_code()
        for bad in (
            "ABCDEFGH",
            "ABCD-EFG",
            "ABCD-EFGHJ",
            "ABC0-EFGH",
            "ABCO-EFGH",
            "",
            "abcd efgh",
        ):
            with self.assertRaises(common.DestinationError) as ctx:
                self._pair(bad)
            self.assertEqual(ctx.exception.status, 400, bad)
        record = self.running.dest.load_config()["pairing_code"]
        self.assertEqual(record["attempts"], 0)
        self.assertEqual(record["status"], "outstanding")
        status, _ = self._pair(code)  # real code still works
        self.assertEqual(status, 201)

    def test_superseded_code_403_new_code_works(self):
        old = self.running.issue_code()
        new = self.running.issue_code()
        if old != new:
            with self.assertRaises(common.DestinationError) as ctx:
                self._pair(old)
            self.assertEqual(ctx.exception.status, 403)
        status, _ = self._pair(new)
        self.assertEqual(status, 201)

    def test_wrong_after_expiry_403_correct_410(self):
        past = datetime.now(UTC) - timedelta(minutes=11)
        code = self.running.dest.issue_pairing_code(now=past)
        with self.assertRaises(common.DestinationError) as ctx:
            self._pair("ZZZZ-ZZZZ")
        self.assertEqual(ctx.exception.status, 403)
        with self.assertRaises(common.DestinationError) as ctx:
            self._pair(code)
        self.assertEqual(ctx.exception.status, 410)


class TestSqliteCapture(Base):
    """Decision 9: SQLite online backup, generated_from, frozen hash."""

    def _make_db(self, path, rows=("one",)):
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE items (name TEXT)")
        conn.executemany("INSERT INTO items VALUES (?)", [(r,) for r in rows])
        conn.commit()
        return conn

    def test_online_backup_capture_and_manifest(self):
        space = self.home / "workspace" / "ts-spaces" / "demo"
        conn = self._make_db(space / "app.db")
        self._make_db(space / "cache.db", rows=("cached",)).close()
        self._make_db(self.home / "workspace" / "elsewhere" / "app.db", rows=("else",)).close()
        inv = inventory_mod.scan(self.home, "mind-and-work", state_dir_for(self.home))
        by_rel = {f["rel"]: f for f in inv["files"]}
        for rel in (
            "workspace/ts-spaces/demo/app.db",
            "workspace/ts-spaces/demo/cache.db",
            "workspace/elsewhere/app.db",
        ):
            entry = by_rel[rel]
            self.assertEqual(entry["generated_from"], f"~/{rel}")
            self.assertEqual(entry["capture_method"], "sqlite-online-backup")
            self.assertEqual(hashlib.sha256(entry["content"]).hexdigest(), entry["sha256"])
            self.assertEqual(len(entry["content"]), entry["size"])
        # Captured bytes open as a database with the row present, even
        # though the source is mutated after the scan.
        conn.execute("INSERT INTO items VALUES ('two')")
        conn.commit()
        conn.close()
        captured = self.base / "captured.db"
        captured.write_bytes(by_rel["workspace/ts-spaces/demo/app.db"]["content"])
        check = sqlite3.connect(str(captured))
        rows = [r[0] for r in check.execute("SELECT name FROM items ORDER BY name")]
        check.close()
        self.assertEqual(rows, ["one"])
        manifest = backup_mod.build_manifest(
            {"muse_id": str(uuid.uuid4()), "name": "Pip"},
            inv,
            "20261219T210400Z-a1b2c3",
            "on-demand",
            datetime.now(UTC),
            backup_mod.empty_runtime_state(),
        )
        entry = next(f for f in manifest["files"] if f["path"].endswith("demo/app.db"))
        self.assertEqual(entry["generated_from"], "~/workspace/ts-spaces/demo/app.db")
        self.assertEqual(entry["capture_method"], "sqlite-online-backup")

    def test_backup_stores_valid_db_snapshot(self):
        space = self.home / "workspace" / "ts-spaces" / "demo"
        self._make_db(space / "app.db", rows=("stored",)).close()
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        stored = (
            self.running.dest.snapshots_dir(state["muse_id"])
            / result["snapshot_id"]
            / "files"
            / "workspace"
            / "ts-spaces"
            / "demo"
            / "app.db"
        )
        conn = sqlite3.connect(str(stored))
        rows = [r[0] for r in conn.execute("SELECT name FROM items")]
        conn.close()
        self.assertEqual(rows, ["stored"])
        manifest = self.running.dest.read_manifest(state["muse_id"], result["snapshot_id"])
        entry = next(f for f in manifest["files"] if f["path"].endswith("app.db"))
        self.assertEqual(entry["generated_from"], "~/workspace/ts-spaces/demo/app.db")
        self.assertEqual(hashlib.sha256(stored.read_bytes()).hexdigest(), entry["sha256"])

    def test_non_sqlite_app_db_raw_fallback(self):
        space = self.home / "workspace" / "ts-spaces" / "demo"
        space.mkdir(parents=True)
        (space / "app.db").write_bytes(b"sqlite-ish")
        inv = inventory_mod.scan(self.home, "mind-and-work", state_dir_for(self.home))
        entry = next(f for f in inv["files"] if f["rel"].endswith("app.db"))
        self.assertEqual(entry["capture_method"], "raw-fallback")
        self.assertEqual(entry["content"], b"sqlite-ish")


class TestSchedulerDocs(unittest.TestCase):
    """Decision 7 + transport note: documented, proof checklist present."""

    def test_skill_hooks_primary(self):
        skill = (REPO / "skills" / "muse-backup" / "SKILL.md").read_text()
        for needle in (
            "hooks",
            "600",
            "systemd",
            "crontab",
            "detached",
            "alert_pending",
            "proof checklist",
            "connector credentials",
        ):
            self.assertIn(needle.lower(), skill.lower(), needle)

    def test_transport_independence_documented(self):
        for rel in ("architecture.md", "specs/spec.md", "specs/protocol.md"):
            text = (REPO / rel).read_text().lower()
            self.assertIn("transport-independent", text, rel)
            self.assertIn("paired", text, rel)


if __name__ == "__main__":
    unittest.main()
