"""PR1 fix round B1-B6 + cheap extras (Pip validation)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from helpers import (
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


def rels(inv):
    return {f["rel"] for f in inv["files"]}


class FixRoundBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.running = RunningDestination(self.tmp / "dest")
        self.home = make_home(self.tmp)

    def tearDown(self):
        self.running.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def backup(self, home=None, **kw):
        home = home or self.home
        return backup_mod.run_backup(home, state_dir_for(home), "on-demand", force=True, **kw)


class TestB2StateTree(FixRoundBase):
    def test_whole_state_dir_tree_excluded(self):
        sd = state_dir_for(self.home)
        (sd / "restore-staging" / "snap").mkdir(parents=True)
        (sd / "restore-staging" / "snap" / "MEMORY.md").write_text("staged\n")
        (sd / "random.txt").write_text("state\n")
        (sd / "in-progress.json").write_text("{}\n")
        for tier in ("mind", "mind-and-work", "everything"):
            inv = inventory_mod.scan(self.home, tier, sd)
            self.assertFalse(any("muse-backup/" in r for r in rels(inv)), tier)
            self.assertTrue(any("restore-staging" in e["path"] for e in inv["excluded"]), tier)


class TestB5Sidecars(FixRoundBase):
    def test_db_sidecars_excluded_recorded(self):
        space = self.home / "workspace" / "ts-spaces" / "demo"
        space.mkdir(parents=True)
        (space / "app.db").write_bytes(b"SQLite format 3\x00" + b"x" * 100)
        (space / "app.db-wal").write_bytes(b"wal")
        (space / "app.db-shm").write_bytes(b"shm")
        inv = inventory_mod.scan(self.home, "everything", state_dir_for(self.home))
        self.assertIn("workspace/ts-spaces/demo/app.db", rels(inv))
        self.assertNotIn("workspace/ts-spaces/demo/app.db-wal", rels(inv))
        self.assertNotIn("workspace/ts-spaces/demo/app.db-shm", rels(inv))
        excluded = {e["path"] for e in inv["excluded"]}
        self.assertIn("~/workspace/ts-spaces/demo/app.db-wal", excluded)
        self.assertIn("~/workspace/ts-spaces/demo/app.db-shm", excluded)


class TestFeedAvatarTiers(FixRoundBase):
    def test_feed_and_avatar_variants_everything_only(self):
        (self.home / "workspace" / "feed").mkdir()
        (self.home / "workspace" / "feed" / "archive.md").write_text("feed\n")
        av = self.home / "workspace" / "avatars"
        av.mkdir()
        (av / "active.png").write_bytes(b"png")
        (av / "rejected.png").write_bytes(b"png")
        work = inventory_mod.scan(self.home, "mind-and-work", state_dir_for(self.home))
        self.assertNotIn("workspace/feed/archive.md", rels(work))
        self.assertIn("workspace/avatars/active.png", rels(work))
        self.assertNotIn("workspace/avatars/rejected.png", rels(work))
        self.assertTrue(any("feed" in r["path"] for r in work["recreatable"]))
        every = inventory_mod.scan(self.home, "everything", state_dir_for(self.home))
        self.assertIn("workspace/feed/archive.md", rels(every))
        self.assertIn("workspace/avatars/rejected.png", rels(every))


class TestB4Git(FixRoundBase):
    def make_repo(self, patch_text, untracked=None):
        repo = self.home / "workspace" / "repos" / "demo"
        repo.mkdir(parents=True)

        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

        git("init", "-q")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "T")
        (repo / "code.py").write_text("x = 1\n")
        git("add", ".")
        git("commit", "-qm", "init")
        git("remote", "add", "origin", "https://example.com/demo.git")
        (repo / "code.py").write_text(patch_text)
        for name, text in (untracked or {}).items():
            (repo / name).write_text(text)
        return repo

    def test_secret_patch_excluded_and_untracked_included(self):
        self.make_repo(
            "key = 'AKIA1234567890ABCDEF'\n",
            {"notes.txt": "untracked work\n", ".env": "SECRET=1\n"},
        )
        inv = inventory_mod.scan(self.home, "mind-and-work", state_dir_for(self.home))
        self.assertFalse(any(g["snapshot_path"].endswith(".patch") for g in inv["generated"]))
        self.assertTrue(any("patch" in e["path"] for e in inv["excluded"]))
        self.assertIn("workspace/repos/demo/notes.txt", rels(inv))
        self.assertNotIn("workspace/repos/demo/.env", rels(inv))
        self.assertTrue(any(e["path"].endswith("repos/demo/.env") for e in inv["excluded"]))

    def test_clean_patch_still_included(self):
        self.make_repo("x = 2\n", {"new.py": "y = 3\n"})
        inv = inventory_mod.scan(self.home, "mind-and-work", state_dir_for(self.home))
        self.assertTrue(any(g["snapshot_path"].endswith(".patch") for g in inv["generated"]))
        self.assertIn("workspace/repos/demo/new.py", rels(inv))


class TestB6Destination(FixRoundBase):
    def test_nested_manifest_is_unlisted(self):
        _, state = pair_backup(self.running, self.home)
        dest = self.running.dest
        pairing = {"scope": "backup", "muse_id": state["muse_id"]}
        sid = "20261221T120000Z-abc123"
        dest.begin_snapshot(pairing, {"snapshot_id": sid, "muse_id": state["muse_id"]})
        temp = dest.temp_dir(state["muse_id"], sid)
        (temp / "files" / "sub").mkdir(parents=True)
        (temp / "files" / "sub" / "manifest.json").write_text("{}")
        manifest = {
            "snapshot_id": sid,
            "muse": {"muse_id": state["muse_id"]},
            "files": [],
            "totals": {"files": 0, "bytes": 0},
        }
        details = dest.verify_manifest(state["muse_id"], sid, manifest)
        self.assertTrue(any("unlisted" in d for d in details), details)
        status, payload = dest.upload_status(pairing, sid)
        self.assertEqual(status, 200)
        self.assertIn("files/sub/manifest.json", {r["path"] for r in payload["received"]})

    def test_invalid_ids_on_list_and_download(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        client = common.DestinationClient(self.running.endpoint, state["token"])
        for path in (
            "/v1/identities/not-a-uuid/snapshots",
            f"/v1/identities/{state['muse_id']}/snapshots/bad-id/manifest",
            f"/v1/identities/{state['muse_id']}/snapshots/bad-id/files/MEMORY.md",
            f"/v1/identities/not-a-uuid/snapshots/{result['snapshot_id']}/manifest",
        ):
            with self.assertRaises(common.DestinationError) as ctx:
                client.request("GET", path)
            self.assertEqual(ctx.exception.status, 400, path)


class TestB3RestoreConflicts(FixRoundBase):
    def restore_pair(self, fresh):
        code = self.running.issue_code()
        pair_mod.pair(
            fresh, state_dir_for(fresh), self.running.endpoint, code, "restore", None, None, None
        )

    def test_conflicts_pending_no_adopt_no_revoke(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        fresh = make_home(self.tmp / "freshbase", name="Fresh")
        # Target newer than snapshot.
        future = datetime.now(timezone.utc) + timedelta(days=1)
        os.utime(fresh / "MEMORY.md", (future.timestamp(), future.timestamp()))
        self.restore_pair(fresh)
        out = restore_mod.restore(
            fresh,
            state_dir_for(fresh),
            state["muse_id"],
            result["snapshot_id"],
            adopt_identity=True,
        )
        self.assertFalse(out["ok"])
        self.assertEqual(out.get("status"), "conflicts-pending")
        self.assertTrue(out["skipped"])
        self.assertNotIn("identity_adopted", out)
        self.assertTrue((state_dir_for(fresh) / "restore-state.json").exists())
        self.assertFalse((state_dir_for(fresh) / "state.json").exists())

    def test_successful_restore_deletes_staging(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        fresh = make_home(self.tmp / "fresh2", name="Fresh")
        self.restore_pair(fresh)
        out = restore_mod.restore(
            fresh,
            state_dir_for(fresh),
            state["muse_id"],
            result["snapshot_id"],
            adopt_identity=True,
            confirm_overwrite_newer=True,
        )
        self.assertTrue(out["ok"], out)
        self.assertFalse(
            (state_dir_for(fresh) / "restore-staging" / result["snapshot_id"]).exists()
        )


class TestB1StreamingResume(FixRoundBase):
    def test_in_progress_snapshot_id_reused_and_cleared(self):
        pair_backup(self.running, self.home)
        sd = state_dir_for(self.home)
        sid = "20261221T130000Z-def456"
        common.save_json(
            sd / "in-progress.json",
            {"snapshot_id": sid, "tier": "mind-and-work"},
        )
        result = self.backup()
        self.assertEqual(result["snapshot_id"], sid)
        self.assertFalse((sd / "in-progress.json").exists())

    def test_transfer_timeout_longer_than_control(self):
        self.assertGreater(common.TRANSFER_TIMEOUT_SECONDS, common.CONTROL_TIMEOUT_SECONDS)

    def test_download_to_streams_and_hashes(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        client = common.DestinationClient(self.running.endpoint, state["token"])
        dest = self.tmp / "dl" / "MEMORY.md"
        dest.parent.mkdir()
        status, size, digest = client.download_to(
            f"/v1/identities/{state['muse_id']}/snapshots/{result['snapshot_id']}/files/MEMORY.md",
            dest,
        )
        self.assertEqual(status, 200)
        self.assertEqual(size, dest.stat().st_size)
        self.assertEqual(digest, common.sha256_file(dest))


class TestExtras(FixRoundBase):
    def test_cache_scrub_substring_case_insensitive(self):
        import cache_runtime_state

        scrubbed = cache_runtime_state.scrub(
            {
                "Access_Token": "x",
                "client_secret": "y",
                "api-key": "z",
                "nested": [{"refreshToken": "a", "keep": 1}],
                "keep": 2,
            }
        )
        self.assertEqual(scrubbed, {"nested": [{"keep": 1}], "keep": 2})

    def test_ack_with_nothing_pending_does_not_suppress(self):
        sd = state_dir_for(self.home)
        sd.mkdir(parents=True, exist_ok=True)
        t0 = datetime(2026, 12, 21, tzinfo=timezone.utc)
        backup_mod.ack_alert(sd, now=t0)
        status = {"failure_since": common.iso(t0), "alert_pending": False}
        self.assertTrue(backup_mod.evaluate_alert(status, t0 + timedelta(hours=37)))
        # And a real ack still suppresses re-pending in the episode.
        common.save_json(sd / "status.json", {"alert_pending": True})
        backup_mod.ack_alert(sd, now=t0 + timedelta(hours=38))
        saved = json.loads((sd / "status.json").read_text())
        status2 = {
            "failure_since": common.iso(t0),
            "alert_pending": False,
            "alert_surfaced_at": saved["alert_surfaced_at"],
        }
        self.assertFalse(backup_mod.evaluate_alert(status2, t0 + timedelta(hours=40)))

    def test_snapshot_permissions(self):
        _, state = pair_backup(self.running, self.home)
        result = self.backup()
        snap = self.running.root / "muses" / state["muse_id"] / "snapshots" / result["snapshot_id"]
        self.assertEqual(stat.S_IMODE(snap.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((snap / "manifest.json").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((snap / "files" / "MEMORY.md").stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
