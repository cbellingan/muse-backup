# Muse Backup: manifest format

Every snapshot folder contains `manifest.json` at its root and the backed-up
files under `files/`, mirroring paths relative to the Muse's home
directory. Example layout on the destination machine:

```text
<muse_id>/snapshots/20261219T210400Z-a1b2c3/
  manifest.json
  files/MEMORY.md
  files/memory/people/INDEX.md
  files/workspace/your_files/...
```

## 1. Schema (format_version 1)

```json
{
  "format_version": 1,
  "snapshot_id": "20261219T210400Z-a1b2c3",
  "created_at": "2026-12-19T21:04:00Z",
  "created_by": {"skill_version": "1.0.0", "trigger": "scheduled"},
  "muse": {
    "muse_id": "3f6b2c1e-0000-4000-8000-000000000000",
    "name": "Pip",
    "name_history": ["Puck", "Pip"],
    "owner_label": "Carl",
    "avatar_path": "files/workspace/avatars/active.png"
  },
  "tier": "mind-and-work",
  "lineage": {"sequence": 12, "previous_snapshot_id": "20261218T210311Z-9f8e7d"},
  "totals": {"files": 1843, "bytes": 412345678},
  "files": [
    {"path": "files/MEMORY.md", "source_path": "~/MEMORY.md",
     "size": 18234, "sha256": "<64 hex>", "mtime": "2026-12-19T20:58:11Z"}
  ],
  "runtime_state": {
    "captured_at": "2026-12-19T18:00:00Z",
    "schedules": [
      {"name": "frontier-pulse", "schedule": "daily 07:00 America/Los_Angeles",
       "enabled": true, "description": "Morning news digest"}
    ],
    "goals": [{"title": "FAA PPL", "status": "active"}],
    "tracking": [{"title": "Liebherr fridge case", "status": "open"}],
    "connections": [{"name": "Gromit", "kind": "muse-network"}],
    "connectors_to_reconnect": ["gmail", "google_calendar", "github"],
    "vault_login_sites": ["seattle.gov", "example-bank.com"],
    "voice": "warm British",
    "proactivity": {"summary": "alerts on time-sensitive items"},
    "feed_prompt": "<full text or null>",
    "artifacts": [{"slug": "sienna-s-college-list", "kind": "space"}]
  },
  "recreatable": [
    {"path": "~/workspace/research_notes/aopa/avall.mdb",
     "reason": "public dataset, re-downloadable",
     "size": 663000000,
     "recreate": "Download NTSB aviation accident database export; see report.md in same folder"}
  ],
  "excluded": [
    {"path": "~/.ssh/id_ed25519", "reason": "secret: private key"},
    {"path": "~/workspace/ts-spaces/*/node_modules", "reason": "dependency tree"}
  ],
  "reconnect_checklist": [
    "Reconnect connectors: gmail, google_calendar, github",
    "Re-enter Secure Vault logins for: seattle.gov, example-bank.com",
    "Re-pair devices and Muse-network connections: Gromit"
  ]
}
```

Field rules:

- `format_version`: integer, starts at 1.
- `trigger`: `scheduled`, `on-demand`, or `setup` (first backup).
- `tier`: `mind`, `mind-and-work`, or `everything` (machine values; the
  owner-facing names live in `tiers.md` and `skill.md`).
- `muse.name_history`: oldest first, current name last, never empty.
- `avatar_path`: snapshot-relative path or `null`.
- `lineage.sequence`: per-identity counter incremented each successful
  backup, starting at 1. `previous_snapshot_id`: last snapshot this Muse
  successfully committed, or `null`.
- `files[].path`: always under `files/`, forward slashes, no `..`.
  `source_path`: original location with `~/` prefix, for restore mapping
  and human inspection. Every file in the snapshot folder except
  `manifest.json` itself appears exactly once in `files`.
- `runtime_state`: best-effort snapshot of state that lives outside
  files. It is **not** captured at backup time: the scheduled backup
  is a zero-token script run that must not invoke the Muse (see
  `spec.md` rule 9), so the Muse caches this state to
  `runtime-state-cache.json` during setup and normal interactions,
  and the script copies the latest cache into the manifest.
  `runtime_state.captured_at` is the cache's as-of timestamp, or
  `null` with an explicitly empty section if no cache exists. Any
  subfield may be `null` or empty if the Muse could not read it;
  absence must be explicit, not silent omission of the whole section.
  **Never** contains secret values: vault sites by name only,
  connectors by name only, no tokens, no passwords.
- `recreatable`: items deliberately not copied at this tier, with enough
  information for a restored Muse to recreate or re-download them.
- `excluded`: categories and notable paths skipped, with reasons. Secret
  paths are listed by path and reason only, never content. This list is
  the audit trail that filtering happened deliberately.
- `reconnect_checklist`: plain-language lines the restoring Muse reads to
  the owner. Generated from `runtime_state`, stored so restore needs no
  inference.

## 2. Versioning rules

- Readers must accept any manifest whose `format_version` is less than or
  equal to the newest they know, ignoring unknown fields.
- A reader meeting a higher `format_version` must refuse restore with a
  clear message ("snapshot format v2, this skill understands v1, update
  the skill"), never partially restore.
- Within a version, fields may only be added, never renamed, removed, or
  given new meaning. Breaking changes increment `format_version`.
- Old snapshots stay restorable: the destination never rewrites stored
  manifests, and restore support for v1 is never dropped in v1.x skill
  releases.
- The destination validates structure and hashes (see `protocol.md`) but does
  not interpret `runtime_state`, `recreatable`, or `excluded`.

## 3. Integrity

SHA-256 per file, verified by the destination at upload and by the Muse at
restore. `totals` must equal the sum over `files`. A manifest whose totals
disagree with its file list is invalid (`422` at upload). There is no
manifest signature in v1; authenticity rests on pairing plus tailnet.
