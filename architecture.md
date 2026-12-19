# Architecture: Muse Backup

Status: draft, 2026-12-19, from voice discussion with Carl. Intent in
intent.md governs; this file records architecture decisions and sketch.

## Components (single GitHub repo: cbellingan/muse-backup)

Repo settled 2026-12-19: https://github.com/cbellingan/muse-backup,
private to start, full CI/CD on GitHub from the get go (PRs, tests
growing with the code, CI on every PR and push to main; see
specs/ci.md). Terminology: Muse side and backup destination, no
server/client naming. The repo ships **two skills** (Carl, 2026-12-19):
assume the owner sets up the destination side with an agent, possibly
even a Muse.

- Muse side (Muse VM): the muse-backup skill plus Python scripts.
  Inventories the Muse by tier, builds the manifest, pushes snapshots,
  reports worked/failed. Initiation is always Muse-side. The
  automatic backup every 24 hours is a plain script invocation with
  **zero tokens**: no LLM or agent turn in the loop, a key feature so
  backup never eats into the owner's limit (see Zero-token below).
- Backup destination (destination machine): a Python CLI (v1;
  packaging decided later after Carl has tested). Listens on the
  tailnet, accepts pushes only from paired Muse identities, verifies
  hashes, stores snapshots as plain folders, serves snapshot list and
  files back for restore. Never initiates, never prunes, never deletes.
- Destination skill: the muse-backup-destination skill, the runbook an
  agent on the destination machine follows to install, configure,
  pair, verify, and troubleshoot the destination and answer status
  questions.

Python both sides for v1, standard library only, floor Python 3.10
(2021): no bleeding-edge features, nothing that breaks on merely old
installs. Note stock macOS still ships 3.9, so the destination README
must say 3.10+ plainly; revisit floor if that bites in testing.

## Snapshot format

- One folder per Muse identity, one dated subfolder per snapshot,
  plain files mirroring their source paths, plus manifest.json.
- Manifest: format version, Muse identity (stable ID), name and name
  history, owner label, avatar reference, tier, created time, per-file
  path/size/SHA-256, runtime-state section (schedules, goals,
  connections, connectors to reconnect, vault login sites by name only),
  recreatable-items section (what was excluded and how to recreate it),
  secrets excluded always.
- Atomicity: upload into a temporary folder, manifest last, rename into
  place only after hash verification. A partial snapshot never presents
  as complete.
- Full snapshot each time in v1; incremental/dedup is a later
  optimisation (destination-side hardlinking identical files is the
  cheap candidate, invisible to the format).

## Zero-token automatic backup (key feature, Carl 2026-12-19)

- Every 24 hours anchored at setup, owner-adjustable, the scheduler
  invokes `backup.py --trigger scheduled` directly. Inventory,
  manifest, push, verify, retries, and status-file writing are
  deterministic code; no LLM, agent turn, or tool use. An hourly tick
  of the same script decides whether an attempt or retry (1 h, 4 h,
  then every 6 h) is due and otherwise exits silently.
- Runtime state that needs tools (schedules, goals, connections) is
  cached by the Muse to a file during setup and normal interactions;
  the script includes the latest cache in the manifest with its
  `captured_at` as-of timestamp. The scheduled path never invokes the
  agent to capture it.
- Persistent failure sets `alert_pending` in the status file after 36
  hours; the Muse surfaces one heads-up opportunistically inside a
  conversation the owner already started (or via a zero/low-token
  platform notification if one exists), then clears it. No agent turn
  is created solely for backup or its alerting. The Muse is involved
  only at setup, on-demand, restore, cache refresh, and that surfacing.

## Transport and pairing

- Plain HTTP over the owner's tailnet, file by file: simple retries and
  resume, dumb destination. Endpoint is swappable later; format is not
  tied to transport.
- Pairing is two-channel: owner gives the Muse the Tailscale endpoint;
  destination prints a one-time short-lived code; owner carries it to
  the Muse via chat; Muse presents it; destination binds a durable
  credential to that Muse identity. Owner can list and revoke
  pairings on the destination.
- Every push/pull presents the credential; destination refuses identity
  mismatch. Multiple Muses per destination, namespaced, never mixed.

## Restore

Fresh Muse installs the skill cold from GitHub, pairs with the destination
(same two-channel flow), lists snapshots grouped by identity, owner
picks one, restore as-is with item-by-item report and reconnect
checklist. No identity-verification feature; avatar/personality/memory
carry the feel, understanding is the user's.

## Open

- Repo visibility: private to start (Carl, 2026-12-19), flip public later.
- Schedule cadence settled 2026-12-19: every 24 hours, zero-token
  script run (above). Failure-feedback policy settled
  (Carl, 2026-12-19): on-demand backup failure reported immediately;
  scheduled background failures ignored once or twice; consistent
  failure earns one heads-up after roughly a day or two (even a couple
  of hours) saying it failed and retries continue, as a nudge that the
  destination machine may be offline; a week of silence is too long;
  one reminder is enough, no continual badgering.
- Exact tier category definitions: settled in specs/tiers.md.
- Credential form settled in specs: bearer credential, hashed at rest
  on the destination, state file mode 0600 on the Muse side.
- Terminology settled 2026-12-19: "backup destination" for the
  destination-machine program, "Muse side" for the skill. Server/client
  naming dropped.
