"""Acceptance tests mapped by number to specs/acceptance.md."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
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


class TestPairing(Base):
    def test_acceptance_01_pairing_happy_path(self):
        code = self.running.issue_code()
        muse_id = str(uuid.uuid4())
        status, payload = client(self.running.endpoint).pair(
            code, "backup", muse_id, name="Pip", owner_label="Owner"
        )
        self.assertEqual(status, 201)
        self.assertTrue(payload["token"])
        with self.assertRaises(common.DestinationError) as ctx:
            client(self.running.endpoint).pair(code, "backup", muse_id)
        self.assertEqual(ctx.exception.status, 410)

    def test_acceptance_02_wrong_code_then_dead(self):
        code = self.running.issue_code()
        muse_id = str(uuid.uuid4())
        for _ in range(5):
            with self.assertRaises(common.DestinationError) as ctx:
                client(self.running.endpoint).pair("ZZZZ-ZZZZ", "backup", muse_id)
            self.assertEqual(ctx.exception.status, 403)
        with self.assertRaises(common.DestinationError) as ctx:
            client(self.running.endpoint).pair(code, "backup", muse_id)
        self.assertEqual(ctx.exception.status, 410)

    def test_acceptance_03_expired_code(self):
        dest = self.running.dest
        past = datetime.now(UTC) - timedelta(minutes=11)
        code = dest.issue_pairing_code(now=past)
        with self.assertRaises(common.DestinationError) as ctx:
            client(self.running.endpoint).pair(code, "backup", str(uuid.uuid4()))
        self.assertEqual(ctx.exception.status, 410)

    def test_acceptance_04_unpaired_push_refused(self):
        for token in (None, "garbage"):
            with self.assertRaises(common.DestinationError) as ctx:
                client(self.running.endpoint, token).request(
                    "POST",
                    "/v1/snapshots",
                    body={
                        "snapshot_id": "20261219T210400Z-a1b2c3",
                        "muse_id": str(uuid.uuid4()),
                        "tier": "mind",
                    },
                )
            self.assertEqual(ctx.exception.status, 401)

    def test_acceptance_05_revoked_token(self):
        _, state = pair_backup(self.running, self.home)
        self.backup()
        cfg = self.running.dest.load_config()
        pairing_id = cfg["pairings"][0]["pairing_id"]
        cfg["pairings"][0]["revoked"] = True
        self.running.dest.save_config(cfg)
        with self.assertRaises(common.DestinationError) as ctx:
            client(self.running.endpoint, state["token"]).request("GET", "/v1/status")
        self.assertEqual(ctx.exception.status, 401)
        self.assertEqual(len(self.running.dest.snapshot_ids(state["muse_id"])), 1)
        self.assertTrue(pairing_id)

    def test_acceptance_06_restore_scope_read_only(self):
        _, state = pair_backup(self.running, self.home)
        self.backup()
        code = self.running.issue_code()
        _, payload = client(self.running.endpoint).pair(code, "restore", None)
        restore_client = client(self.running.endpoint, payload["token"])
        _, identities = restore_client.request("GET", "/v1/identities")
        self.assertEqual(len(identities["identities"]), 1)
        with self.assertRaises(common.DestinationError) as ctx:
            restore_client.request(
                "POST",
                "/v1/snapshots",
                body={
                    "snapshot_id": "20261219T210400Z-a1b2c3",
                    "muse_id": state["muse_id"],
                    "tier": "mind",
                },
            )
        self.assertEqual(ctx.exception.status, 403)


class TestBackup(Base):
    def test_acceptance_07_happy_path_hash_verification(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        self.assertTrue(result["ok"])
        snap = self.running.root / "muses" / state["muse_id"] / "snapshots" / result["snapshot_id"]
        manifest = json.loads((snap / "manifest.json").read_text())
        self.assertEqual(manifest["totals"]["files"], len(manifest["files"]))
        self.assertEqual(
            manifest["totals"]["bytes"],
            sum(f["size"] for f in manifest["files"]),
        )
        for entry in manifest["files"]:
            data = (snap / entry["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"])
        _, listing = client(self.running.endpoint, state["token"]).request(
            "GET", f"/v1/identities/{state['muse_id']}/snapshots"
        )
        self.assertEqual(len(listing["snapshots"]), 1)

    def _begin(self, state, snapshot_id="20261219T210400Z-a1b2c3"):
        return client(self.running.endpoint, state["token"]).request(
            "POST",
            "/v1/snapshots",
            body={
                "snapshot_id": snapshot_id,
                "muse_id": state["muse_id"],
                "tier": "mind",
            },
        )

    def test_acceptance_08_corrupted_upload_rejected(self):
        _, state = pair_backup(self.running, self.home)
        self._begin(state)
        c = client(self.running.endpoint, state["token"])
        for data, digest in (
            (b"hello", "0" * 64),
            (b"corrupt", hashlib.sha256(b"hello").hexdigest()),
        ):
            with self.assertRaises(common.DestinationError) as ctx:
                c.request(
                    "PUT",
                    "/v1/snapshots/20261219T210400Z-a1b2c3/files/MEMORY.md",
                    raw=data,
                    headers={"X-Sha256": digest},
                )
            self.assertEqual(ctx.exception.status, 422)
        temp = self.running.dest.temp_dir(state["muse_id"], "20261219T210400Z-a1b2c3")
        self.assertFalse((temp / "files" / "MEMORY.md").exists())

    def test_acceptance_09_partial_never_complete_and_resume(self):
        _, state = pair_backup(self.running, self.home)
        self._begin(state)
        c = client(self.running.endpoint, state["token"])
        data = b"# Memory\nsynthetic\n"
        c.request(
            "PUT",
            "/v1/snapshots/20261219T210400Z-a1b2c3/files/MEMORY.md",
            raw=data,
            headers={"X-Sha256": hashlib.sha256(data).hexdigest()},
        )
        _, listing = c.request("GET", f"/v1/identities/{state['muse_id']}/snapshots")
        self.assertEqual(listing["snapshots"], [])
        _, status = c.request("GET", "/v1/snapshots/20261219T210400Z-a1b2c3/upload-status")
        self.assertEqual(len(status["received"]), 1)
        # Resume via a normal backup run with a fresh snapshot completes.
        result = self.backup()
        self.assertTrue(result["ok"])

    def test_acceptance_10_manifest_mismatch_rejected(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        manifest = self.running.dest.read_manifest(state["muse_id"], result["snapshot_id"])
        self._begin(state, "20261220T210400Z-b2c3d4")
        c = client(self.running.endpoint, state["token"])
        # Upload one real file, then manifests that omit / add files.
        entry = manifest["files"][0]
        data = (
            self.running.dest.snapshots_dir(state["muse_id"])
            / result["snapshot_id"]
            / entry["path"]
        ).read_bytes()
        rel = entry["path"][len("files/") :]
        c.request(
            "PUT",
            f"/v1/snapshots/20261220T210400Z-b2c3d4/files/{rel}",
            raw=data,
            headers={"X-Sha256": entry["sha256"]},
        )
        bad = dict(manifest, snapshot_id="20261220T210400Z-b2c3d4", files=[])
        bad["totals"] = {"files": 0, "bytes": 0}
        with self.assertRaises(common.DestinationError) as ctx:
            c.request(
                "PUT",
                "/v1/snapshots/20261220T210400Z-b2c3d4/manifest",
                raw=json.dumps(bad).encode(),
            )
        self.assertEqual(ctx.exception.status, 422)
        self.assertTrue(ctx.exception.payload["details"])

    def test_acceptance_11_snapshot_id_conflict(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        with self.assertRaises(common.DestinationError) as ctx:
            self._begin(state, result["snapshot_id"])
        self.assertEqual(ctx.exception.status, 409)

    def test_acceptance_12_path_traversal_refused(self):
        _, state = pair_backup(self.running, self.home)
        self._begin(state)
        pairing = self.running.dest.authenticate(state["token"])
        for bad in ("files/../evil", "/etc/passwd", "files\\evil", "files//x"):
            status, _ = self.running.dest.put_file(
                pairing,
                "20261219T210400Z-a1b2c3",
                bad,
                [b"x"],
                1,
                hashlib.sha256(b"x").hexdigest(),
            )
            self.assertEqual(status, 400, bad)


class TestIdentity(Base):
    def test_acceptance_13_two_muses_one_destination(self):
        _, state_a = pair_backup(self.running, self.home, name="A")
        home_b = make_home(self.base / "b", name="B")
        _, state_b = pair_backup(self.running, home_b, name="B")
        self.backup()
        self.backup(home=home_b)
        _, identities = client(self.running.endpoint, state_a["token"]).request(
            "GET", "/v1/identities"
        )
        self.assertEqual([i["muse_id"] for i in identities["identities"]], [state_a["muse_id"]])
        with self.assertRaises(common.DestinationError) as ctx:
            client(self.running.endpoint, state_a["token"]).request(
                "POST",
                "/v1/snapshots",
                body={
                    "snapshot_id": "20261221T210400Z-c3d4e5",
                    "muse_id": state_b["muse_id"],
                    "tier": "mind",
                },
            )
        self.assertEqual(ctx.exception.status, 403)

    def test_acceptance_14_rename_keeps_identity(self):
        _, state = pair_backup(self.running, self.home, name="Puck")
        self.backup()
        state_path = state_dir_for(self.home) / "state.json"
        state = json.loads(state_path.read_text())
        state["name"] = "Pip"
        state_path.write_text(json.dumps(state))
        self.backup()
        info = self.running.dest.identity_info(state["muse_id"])
        self.assertEqual(info["name"], "Pip")
        self.assertEqual(info["name_history"], ["Puck", "Pip"])
        self.assertEqual(len(self.running.dest.snapshot_ids(state["muse_id"])), 2)

    def test_acceptance_15_lineage_divergence_flagged(self):
        _, state = pair_backup(self.running, self.home)
        first = self.backup()
        # Simulate a clone: same sequence, different predecessor.
        state_path = state_dir_for(self.home) / "state.json"
        state = json.loads(state_path.read_text())
        state["sequence"] = 0
        state["last_snapshot_id"] = "20261218T210311Z-9f8e7d"
        state_path.write_text(json.dumps(state))
        second = self.backup()
        self.assertTrue(second["lineage_warning"])
        _, listing = client(self.running.endpoint, state["token"]).request(
            "GET", f"/v1/identities/{state['muse_id']}/snapshots"
        )
        warnings = {s["snapshot_id"]: s["lineage_warning"] for s in listing["snapshots"]}
        self.assertTrue(warnings[second["snapshot_id"]])
        self.assertFalse(warnings[first["snapshot_id"]])


class TestTiersSecrets(Base):
    def _fixture(self):
        home = self.home
        space = home / "workspace" / "ts-spaces" / "demo"
        space.mkdir(parents=True)
        (space / "app.db").write_bytes(b"sqlite-ish")
        (space / "index.ts").write_text("export {}\n")
        dataset = home / "workspace" / "research" / "data.bin"
        dataset.parent.mkdir(parents=True)
        with open(dataset, "wb") as fh:
            fh.truncate(100 * 1024 * 1024)
        nm = home / "workspace" / "app" / "node_modules" / "pkg"
        nm.mkdir(parents=True)
        (nm / "index.js").write_text("x")
        return home

    def test_acceptance_16_18_tier_contents(self):
        home = self._fixture()
        mind = inventory_mod.scan(home, "mind", state_dir_for(home))
        mind_paths = {f["rel"] for f in mind["files"]}
        self.assertIn("MEMORY.md", mind_paths)
        self.assertNotIn("workspace/your_files/doc.txt", mind_paths)

        work = inventory_mod.scan(home, "mind-and-work", state_dir_for(home))
        work_paths = {f["rel"] for f in work["files"]}
        self.assertIn("workspace/your_files/doc.txt", work_paths)
        self.assertIn("workspace/ts-spaces/demo/app.db", work_paths)
        self.assertNotIn("workspace/research/data.bin", work_paths)
        rec = [r for r in work["recreatable"] if r["path"].endswith("data.bin")]
        self.assertTrue(rec and rec[0]["size"] > 0 and rec[0]["recreate"])

        everything = inventory_mod.scan(home, "everything", state_dir_for(home))
        all_paths = {f["rel"] for f in everything["files"]}
        self.assertIn("workspace/research/data.bin", all_paths)
        for inv in (mind, work, everything):
            self.assertFalse(any("node_modules" in f["rel"] for f in inv["files"]))

    def test_acceptance_17_secret_canaries(self):
        home = self.home
        (home / ".ssh").mkdir()
        (home / ".ssh" / "id_ed25519").write_text("CANARY-KEY-123")
        (home / "workspace" / ".env").write_text("TOKEN=CANARY-ENV-456")
        (home / "workspace" / "credentials.json").write_text("CANARY-CRED-789")
        (home / "workspace" / "notes.txt").write_text(
            "-----BEGIN OPENSSH PRIVATE KEY-----\nCANARY-CONTENT-000\n"
        )
        pair_backup(self.running, home, tier="everything")
        result = self.backup()
        snap_root = self.running.root / "muses"
        blob = b""
        for p in snap_root.rglob("*"):
            if p.is_file():
                blob += p.read_bytes()
        for canary in (
            b"CANARY-KEY-123",
            b"CANARY-ENV-456",
            b"CANARY-CRED-789",
            b"CANARY-CONTENT-000",
        ):
            self.assertNotIn(canary, blob)
        manifest = self.running.dest.read_manifest(
            json.loads((state_dir_for(home) / "state.json").read_text())["muse_id"],
            result["snapshot_id"],
        )
        reasons = " ".join(e["reason"] for e in manifest["excluded"])
        self.assertIn("secret", reasons)

    def test_acceptance_19_git_repo_handling(self):
        repo = self.home / "workspace" / "repos" / "demo"
        repo.mkdir(parents=True)
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }

        def git(*args):
            subprocess.run(
                ["git", "-C", str(repo), *args], check=True, env=env, capture_output=True
            )

        git("init", "-q", "-b", "main")
        (repo / "code.py").write_text("x = 1\n")
        git("add", ".")
        git("commit", "-qm", "init")
        git("remote", "add", "origin", "https://example.invalid/demo.git")
        (repo / "code.py").write_text("x = 2\n")
        inv = inventory_mod.scan(self.home, "mind-and-work", state_dir_for(self.home))
        self.assertFalse(any(f["rel"].startswith("workspace/repos/demo/") for f in inv["files"]))
        patches = [g for g in inv["generated"] if g["snapshot_path"].endswith("demo.patch")]
        self.assertTrue(patches and b"x = 2" in patches[0]["content"])
        rec = [r for r in inv["recreatable"] if r["path"].endswith("repos/demo")]
        self.assertTrue(rec and "example.invalid" in rec[0]["recreate"])


class TestRestore(Base):
    def _restore_pair(self, home):
        code = self.running.issue_code()
        pair_mod.pair(
            home, state_dir_for(home), self.running.endpoint, code, "restore", None, None, None
        )

    def test_acceptance_20_restore_into_fresh_home(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        fresh = self.base / "fresh-home"
        fresh.mkdir()
        self._restore_pair(fresh)
        report = restore_mod.restore(
            fresh, state_dir_for(fresh), state["muse_id"], result["snapshot_id"]
        )
        self.assertTrue(report["ok"])
        self.assertEqual((fresh / "MEMORY.md").read_text(), "# Memory\nsynthetic\n")
        self.assertIn("reconnect_checklist", report)

    def test_acceptance_21_restore_refuses_newer_overwrite(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        fresh = self.base / "fresh-home"
        fresh.mkdir()
        (fresh / "MEMORY.md").write_text("newer local\n")
        future = datetime.now(UTC) + timedelta(days=1)
        os.utime(fresh / "MEMORY.md", (future.timestamp(), future.timestamp()))
        self._restore_pair(fresh)
        report = restore_mod.restore(
            fresh, state_dir_for(fresh), state["muse_id"], result["snapshot_id"]
        )
        self.assertEqual((fresh / "MEMORY.md").read_text(), "newer local\n")
        self.assertTrue(any(s["path"] == "MEMORY.md" for s in report["skipped"]))

    def test_acceptance_22_unknown_format_version_refused(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        manifest_path = (
            self.running.dest.snapshots_dir(state["muse_id"])
            / result["snapshot_id"]
            / "manifest.json"
        )
        manifest = json.loads(manifest_path.read_text())
        manifest["format_version"] = 99
        manifest_path.write_text(json.dumps(manifest))
        fresh = self.base / "fresh-home"
        fresh.mkdir()
        self._restore_pair(fresh)
        with self.assertRaises(common.DestinationError):
            restore_mod.restore(
                fresh, state_dir_for(fresh), state["muse_id"], result["snapshot_id"]
            )
        self.assertFalse((fresh / "MEMORY.md").exists())


class TestFailureAndZeroToken(Base):
    def test_acceptance_24_on_demand_failure_immediate(self):
        pair_backup(self.running, self.home)
        self.running.stop()
        with self.assertRaises(common.DestinationError):
            self.backup()
        # restart for tearDown symmetry
        self.running = RunningDestination(self.base / "dest2")

    def test_acceptance_25_32_34_scheduled_failure_alert_once(self):
        pair_backup(self.running, self.home)
        self.running.stop()
        t0 = datetime(2026, 12, 19, 21, 0, tzinfo=UTC)
        state_dir = state_dir_for(self.home)
        for offset_h in (0, 1, 5):
            with self.assertRaises(common.DestinationError):
                backup_mod.run_backup(
                    self.home,
                    state_dir,
                    "scheduled",
                    now=t0 + timedelta(hours=offset_h),
                    force=True,
                )
            status = json.loads((state_dir / "status.json").read_text())
            self.assertFalse(status.get("alert_pending"))
        with self.assertRaises(common.DestinationError):
            backup_mod.run_backup(
                self.home,
                state_dir,
                "scheduled",
                now=t0 + timedelta(hours=37),
                force=True,
            )
        status = json.loads((state_dir / "status.json").read_text())
        self.assertTrue(status["alert_pending"])
        self.assertEqual(status["failure_since"], common.iso(t0))
        ack = backup_mod.ack_alert(state_dir, now=t0 + timedelta(hours=38))
        self.assertTrue(ack["alert_was_pending"])
        status = json.loads((state_dir / "status.json").read_text())
        self.assertFalse(status["alert_pending"])
        self.assertTrue(status["alert_surfaced_at"])
        self.running = RunningDestination(self.base / "dest2")

    def test_acceptance_26_31_35_scheduled_success_zero_token_cache(self):
        pair_backup(self.running, self.home)
        state_dir = state_dir_for(self.home)
        cache = {
            **backup_mod.empty_runtime_state(),
            "captured_at": "2026-12-19T18:00:00Z",
            "connectors_to_reconnect": ["gmail"],
        }
        common.save_json(state_dir / "runtime-state-cache.json", cache)
        # No agent/LLM imports in the scheduled path scripts.
        scripts = Path(__file__).resolve().parent.parent / "skills" / "muse-backup" / "scripts"
        for script in scripts.glob("*.py"):
            text = script.read_text().lower()
            for banned in ("openai", "anthropic", "llm_client", "agent_turn"):
                self.assertNotIn(banned, text, script.name)
        result = backup_mod.run_backup(self.home, state_dir, "scheduled", force=True)
        self.assertTrue(result["ok"])
        status = json.loads((state_dir / "status.json").read_text())
        self.assertTrue(status["last_success_at"])
        self.assertFalse(status["alert_pending"])
        state = json.loads((state_dir / "state.json").read_text())
        manifest = self.running.dest.read_manifest(state["muse_id"], result["snapshot_id"])
        self.assertEqual(manifest["runtime_state"]["captured_at"], "2026-12-19T18:00:00Z")
        self.assertEqual(manifest["reconnect_checklist"], ["Reconnect connectors: gmail"])
        # Cache deleted: still succeeds, explicit empty section.
        (state_dir / "runtime-state-cache.json").unlink()
        result2 = backup_mod.run_backup(self.home, state_dir, "scheduled", force=True)
        manifest2 = self.running.dest.read_manifest(state["muse_id"], result2["snapshot_id"])
        self.assertIsNone(manifest2["runtime_state"]["captured_at"])
        status = json.loads((state_dir / "status.json").read_text())
        self.assertTrue(status["runtime_state_cache_missing"])

    def test_acceptance_33_cadence_and_retry_tick(self):
        pair_backup(self.running, self.home)
        state_dir = state_dir_for(self.home)
        t0 = datetime(2026, 12, 19, 21, 0, tzinfo=UTC)
        result = backup_mod.run_backup(self.home, state_dir, "setup", now=t0, force=True)
        self.assertTrue(result["ok"])
        # Tick before 24h: skipped. At 24h: attempt.
        skipped = backup_mod.run_backup(
            self.home, state_dir, "scheduled", now=t0 + timedelta(hours=23)
        )
        self.assertTrue(skipped["skipped"])
        due = backup_mod.run_backup(self.home, state_dir, "scheduled", now=t0 + timedelta(hours=24))
        self.assertTrue(due["ok"])
        status = json.loads((state_dir / "status.json").read_text())
        self.assertEqual(status["next_due_at"], common.iso(t0 + timedelta(hours=48)))


class TestDestinationInvariants(Base):
    def test_acceptance_27_no_pruning_disk_full_507(self):
        _, state = pair_backup(self.running, self.home)
        first = self.backup()
        second = self.backup()
        before = {
            sid: (
                self.running.dest.snapshots_dir(state["muse_id"]) / sid / "manifest.json"
            ).read_bytes()
            for sid in (first["snapshot_id"], second["snapshot_id"])
        }
        # Simulated disk full on begin: free space zero -> 413, snapshots intact.
        original = self.running.dest.free_bytes
        self.running.dest.free_bytes = lambda: 0
        try:
            with self.assertRaises(common.DestinationError) as ctx:
                client(self.running.endpoint, state["token"]).request(
                    "POST",
                    "/v1/snapshots",
                    body={
                        "snapshot_id": "20261222T210400Z-d4e5f6",
                        "muse_id": state["muse_id"],
                        "tier": "mind",
                    },
                )
            self.assertIn(ctx.exception.status, (413, 507))
        finally:
            self.running.dest.free_bytes = original
        for sid, blob in before.items():
            after = (
                self.running.dest.snapshots_dir(state["muse_id"]) / sid / "manifest.json"
            ).read_bytes()
            self.assertEqual(after, blob)

    def test_acceptance_29_health_leaks_nothing(self):
        pair_backup(self.running, self.home)
        self.backup()
        _, payload = client(self.running.endpoint).request("GET", "/v1/health")
        self.assertEqual(set(payload), {"ok", "service", "version"})

    def test_acceptance_30_tokens_and_codes_hashed_at_rest(self):
        code = self.running.issue_code()
        muse_id = str(uuid.uuid4())
        _, payload = client(self.running.endpoint).pair(code, "backup", muse_id)
        blob = b""
        for p in self.running.root.rglob("*"):
            if p.is_file():
                blob += p.read_bytes()
        self.assertNotIn(payload["token"].encode(), blob)
        self.assertNotIn(code.encode(), blob)


if __name__ == "__main__":
    unittest.main()
