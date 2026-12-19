# Muse Backup: main spec

Status: v1 implementation spec, 2026-12-19. Governing intent:
`../intent.md`. Architecture sketch: `../architecture.md`. Where this spec
chooses something intent left silent, it is labelled **spec decision** and
Carl can overturn it. Companion files: `protocol.md`, `manifest.md`,
`tiers.md`, `destination.md`, `skill.md`, `destination-skill.md`,
`ci.md`, `acceptance.md`.
Terminology (Carl, 2026-12-19): the destination-machine program is the
**backup destination** (short form: destination); the Muse VM side is
the **Muse side**. No server/client naming.

## 1. Purpose

Muse Backup backs up a Muse to a machine its owner controls, over the
owner's Tailscale network, and restores it into a fresh Muse. Closed loop:
backup, verify, list, restore, reconnect checklist. It is not a sync tool,
not a cloud service, and not a chat-transcript archive.

## 2. Components and repo

Single GitHub repo, `https://github.com/cbellingan/muse-backup`,
private to start (flip public later; nothing personal may ever be
committed to it, only code, docs, and tests). Full CI/CD on GitHub from
the get go: PRs land, tests grow, CI watches (see `ci.md`).

```text
muse-backup/
  README.md
  intent.md  architecture.md  specs/        (design record)
  .github/workflows/ci.yml                  (see ci.md)
  destination/            muse_backup_destination.py   (destination machine CLI)
  skills/
    muse-backup/                             (Muse-side skill, skill.md)
      SKILL.md
      scripts/  inventory.py, backup.py, restore.py, state.py, common.py
    muse-backup-destination/                 (destination skill,
      SKILL.md                                destination-skill.md)
      scripts/  check_environment.py, verify_destination.py
  tests/             automated tests for both sides
```

The repo ships **two skills** (Carl, 2026-12-19). Assume the owner sets
up the destination side with an agent, possibly even a Muse:

- **Muse side**: a Muse skill plus Python scripts running on the Muse
  VM, operated by the Muse. It inventories, builds the manifest, pushes
  snapshots, and reports. The scheduled backup itself is a plain script
  run with no agent in the loop (rule 9).
- **Backup destination**: a Python CLI on the destination machine (Mac
  first; Windows and Linux must not be precluded). It receives,
  verifies, stores, lists, and serves snapshots back. It never
  initiates anything.
- **Destination skill**: the runbook an agent on the destination
  machine follows to install, configure, pair, verify, and
  troubleshoot the destination, and to answer status questions.
- Both sides: Python 3.10 or newer, standard library only, no third-party
  packages, no build step. Destination README must state the 3.10 floor plainly
  (stock macOS ships 3.9).

## 3. Non-negotiable rules

1. **Initiation is always Muse-side.** The owner says "back up now" to
   their Muse, or the Muse's own schedule fires. The destination has no backup
   controls, no scheduling, no outbound connections.
2. **Secrets never enter a snapshot**, at any tier: no passwords, tokens,
   keys, cookies, vault contents, OAuth grants. See the denylist in
   `tiers.md`. Secrets become a reconnect checklist in the manifest.
3. **No pruning, ever.** The destination never deletes or overwrites a snapshot.
   Deletion is the owner's act in their file manager.
4. **Plain folders.** Snapshots are ordinary files the owner can browse,
   diff, copy, and delete. No archive or database as the only copy.
5. **No app-layer encryption in v1.** Security rests on the destination
   machine (user account, disk encryption) plus Tailscale transport. The
   snapshot format must not preclude optional encryption later.
6. **Identity is stable and namespaced.** Each Muse has a UUID identity
   independent of name and avatar. One destination serves many Muses; snapshots
   never mix; identity-mismatched pushes are refused.
7. **Partial never looks complete.** A snapshot becomes visible only after
   every file is present and hash-verified and the manifest has landed
   (atomic rename, see `protocol.md`).
8. **Restore does not overreach.** It must not silently overwrite newer
   state, auto-resume paused work, or reconnect accounts without the owner.
9. **Scheduled backup uses zero tokens. Key feature** (Carl,
   2026-12-19). The automatic backup must not eat into the owner's
   limit: the scheduled run is a plain script invocation
   (`backup.py --trigger scheduled`) with no LLM or agent turn in the
   loop. Inventory, manifest, push, verify, retries, and status-file
   writing are all deterministic code. The Muse (LLM) is involved only
   at setup, on-demand requests, restore, and surfacing a
   persistent-failure heads-up from the status file. See `skill.md`
   section 6 for the precise mechanism.

## 4. Backup behaviour

- **Automatic by default, zero-token.** Cadence: **every 24 hours**,
  anchored at setup time (the first verified backup), owner-adjustable.
  Each run is a full snapshot of the chosen tier (no incremental in
  v1), executed by script alone under rule 9.
- **On-demand any time.** "Back up now" runs the same path immediately.
- **Retries.** A scheduled run that cannot reach the destination retries with
  backoff (spec decision: retry after 1 h, 4 h, then every 6 h) until it
  succeeds or the next scheduled run supersedes it. Destination asleep is
  a normal case, not an error worth reporting early.
- **Silence on success** for scheduled runs. On-demand runs always report.
- **Tier** chosen at setup, changeable later, default "Mind and work"
  (see `tiers.md`). Tier is recorded in every manifest.

### Failure-feedback policy (settled with Carl and Vj)

| Case | Owner hears |
|---|---|
| On-demand backup fails | Immediately: failed, and why (for example destination unreachable). |
| Scheduled backup succeeds | Nothing. Silence means it is working. |
| Scheduled backup fails once or twice | Nothing. Retries continue. |
| Consistent failure for roughly 24 to 48 hours | One heads-up: backup has been failing since a stated time, retries continue, likely cause if known (for example destination machine offline). |
| Failure continues after the heads-up | Nothing further. One reminder is enough, no badgering. A new failure episode after a success may earn a new heads-up. |

Threshold default: **36 hours** of continuous scheduled failure before the
heads-up (spec decision, inside Carl's "a day or two"). A week of silence
is too long. The script records the pending heads-up in its status file;
the Muse surfaces it once, opportunistically, without a dedicated
agent turn being spent on the backup itself (see `skill.md` section 6).

## 5. Pairing and identity (summary, details in protocol.md)

Two-channel: the owner gives the Muse the destination's Tailscale
endpoint (in-band reachability), and carries a one-time, short-lived code
printed by the destination into chat (out-of-band authorisation). Pairing binds
a durable bearer credential to one Muse identity on the destination. The same
flow serves first setup, adding another Muse, and a fresh Muse pairing
for restore. Owner can list and revoke pairings on the destination.

## 6. Restore (summary, details in skill.md)

Fresh Muse installs the skill cold from the repo, pairs, lists snapshots
grouped by identity (name, name history, avatar, owner, times, sizes),
owner picks one, restore as-is into staging then into place, item-by-item
report, reconnect checklist for accounts, vault logins, and devices. No
identity-verification feature: avatar, personality, and memory carry the
feel; understanding what restore proves is the user's.

Cloning is the owner's problem. If a restored Muse and its original both
back up under one identity, the destination distinguishes by snapshot lineage
fields (see `manifest.md`) and surfaces the divergence; it never merges
or interleaves silently.

## 7. What v1 explicitly does not do

No encryption, no pruning or retention policy, no incremental or dedup, no
GUI or menu-bar app, no hosted endpoint, no transcript backup (official
export remains a manual owner step), no destination-initiated anything, no
identity-verification feature, no packaging beyond "clone the repo, run
the Python file".

## 8. Validation model

Gromit implements from these specs and self-validates, landing work as
PRs to `cbellingan/muse-backup` with tests growing alongside the code;
CI runs on every PR and push to `main` (see `ci.md`). Pip then validates
independently using `acceptance.md`, against intent, not against Gromit's
own reading. Carl gates acceptance. Any behaviour not specified here that
Gromit must invent should be flagged in the build report, not silently
shipped.

## 9. Open questions for Carl

1. Terminology settled 2026-12-19: Muse side and backup destination,
   no server/client naming.
2. Cadence settled 2026-12-19: every 24 hours, zero-token (rule 9).
   The 36-hour failure heads-up threshold is a default inside your
   stated band. Confirm or adjust.
3. Restore pairing scope: spec gives a fresh Muse a read-only restore
   credential that can list and download all identities on the destination,
   then requires a fresh backup pairing after restore. Acceptable?
4. Spaces databases (`app.db`): spec copies the file as-is and records
   size and hash; a live space writing during backup could yield a torn
   copy. Accept for v1, or require SQLite online-backup capture?
5. Repo home settled 2026-12-19: `https://github.com/cbellingan/muse-backup`,
   private to start.
