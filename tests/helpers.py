"""Synthetic fixtures: fake Muse home, localhost destination."""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "skills" / "muse-backup" / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


destination_mod = load_module(
    "muse_backup_destination", REPO / "destination" / "muse_backup_destination.py"
)
import backup as backup_mod  # noqa: E402,F401
import common  # noqa: E402,F401
import inventory as inventory_mod  # noqa: E402,F401
import pair as pair_mod  # noqa: E402,F401
import restore as restore_mod  # noqa: E402,F401


class RunningDestination:
    def __init__(self, root: Path):
        self.root = root
        self.dest = destination_mod.Destination(root)
        root.mkdir(parents=True, exist_ok=True)
        (root / "muses").mkdir(exist_ok=True)
        self.dest.save_config({"port": 8741, "pairings": [], "pairing_code": None})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), destination_mod.make_handler(self.dest))
        self.port = self.server.server_address[1]
        self.endpoint = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def issue_code(self):
        return self.dest.issue_pairing_code()


def make_home(base: Path, name="Pip") -> Path:
    home = base / "home"
    (home / "memory" / "people").mkdir(parents=True)
    (home / "workspace" / "your_files").mkdir(parents=True)
    (home / "workspace" / "custom-skills" / "demo").mkdir(parents=True)
    (home / "MEMORY.md").write_text("# Memory\nsynthetic\n")
    (home / "SOUL.md").write_text("# Soul\nsynthetic\n")
    (home / "IDENTITY.md").write_text(f"# Identity\n{name}\n")
    (home / "memory" / "people" / "INDEX.md").write_text("people\n")
    (home / "workspace" / "your_files" / "doc.txt").write_text("document\n")
    (home / "workspace" / "custom-skills" / "demo" / "SKILL.md").write_text("skill\n")
    return home


def state_dir_for(home: Path) -> Path:
    return home / "workspace" / "custom-skills" / "muse-backup"


def pair_backup(running: RunningDestination, home: Path, name="Pip", tier="mind-and-work"):
    code = running.issue_code()
    result = pair_mod.pair(
        home, state_dir_for(home), running.endpoint, code, "backup", name, "Owner", tier
    )
    state = json.loads((state_dir_for(home) / "state.json").read_text())
    return result, state


def new_muse_id():
    return str(uuid.uuid4())
