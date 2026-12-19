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
- **Retries.** A scheduled run that cannot reach the destination retries
  with backoff. The delays are **cumulative from the start of the
  failure episode** (`failure_since`): attempts at +1 h, +5 h, +11 h,
  then every 6 h (+17 h, +23 h, ...), until success. Destination
  asleep is a normal case, not an error worth reporting early.
  **Non-retryable** destination responses (`401`, `403`, `409`, `410`,
  `422`) do **not** enter the 1 h / 4 h / 6 h schedule: the failure
  episode is recorded (`failure_since`, heads-up evaluation runs) and
  the **next regular scheduled run tries once**. A revoked credential
  will not heal in an hour; hammering it helps no one.
- **On-demand failures** report immediately and never start or extend
  a scheduled failure episode (`failure_since`, consecutive count, and
  next-due are untouched by on-demand/setup failures).
- **Silence on success** for scheduled runs. On-demand runs always report.
- **Tier** chosen at setup, changeable later, default "Mind and work"
  (see `tiers.md`). Tier is recorded in every manifest.

### Scheduler mechanism (zero-token, hooks primary)

The primary scheduler is a **platform hook**: a Bash polling hook that
runs on a configurable poll interval (default hourly) with **no agent
turn** and therefore zero tokens. Each poll runs
`backup.py --trigger scheduled` (the script decides due / retry /
nothing, evaluates the 36 h threshold, and writes `status.json`) and
**wakes the agent only when `alert_pending`** -- a persistent failure
needing its one heads-up. Success, retries, and not-due ticks wake
nobody.

- **600 s hook timeout:** a full snapshot upload may exceed a 600 s
  hook budget, so the hook must not run the backup inline and hope.
  Either launch the backup **detached and monitored** (the hook starts
  it, records pid/log in the state dir, returns immediately; later
  polls check completion via `status.json`; `backup.py`'s state-dir
  lock makes overlapping ticks safe), or make the run
  **chunked/resumable** across polls (upload-status resume exists for
  this). Which one the platform actually supports is a proof item,
  below -- flag it, never assume it.
- **Credentials:** the hook needs no connector credentials. The local
  pairing-token file in the state dir is the backup credential, and
  the script reads it directly. The state dir must be writable by the
  hook's Bash context.
- **Fallback:** a **systemd** user timer/service on the VM running the
  same script. **No crontab.** A platform cron that runs an agent turn
  spends tokens on every tick: never use it silently; if it is the
  only option, surface the token cost to the owner and get explicit
  agreement, or do not schedule.
- **Proof checklist** (verify on the real platform before declaring
  setup complete; record results in the build report):
  1. Hook Bash runs with no agent turn / zero tokens (usage shows no
     spend for a poll).
  2. Poll interval is configurable; default hourly tick observed.
  3. Wake happens only on `alert_pending`, exactly once per episode,
     and the ack clears it.
  4. A backup longer than 600 s completes via the detached-monitored
     or chunked/resumable path; the hook itself never times out.
  5. Detached process survives hook exit (or chunking resumes after
     a killed poll) and the lock prevents double-runs.
  6. Hook context can read the pairing-token file and write the state
     dir, and needs no connector credentials.
  7. systemd fallback unit, if used, runs the identical command.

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
is too long. The threshold is evaluated on **every hourly tick, even
when no retry is due**, so the heads-up pends at 36 h, not at the next
retry attempt (which the cumulative schedule would otherwise push to
41 h). The script records the pending heads-up in its status file;
the Muse surfaces it once, opportunistically, without a dedicated
agent turn being spent on the backup itself (see `skill.md` section 6).

## 5. Pairing and identity (summary, details in protocol.md)

Two-channel: the owner gives the Muse the destination's Tailscale
endpoint (in-band reachability), and carries a one-time, short-lived code
printed by the destination into chat (out-of-band authorisation). Pairing binds
a durable bearer credential to one Muse identity on the destination. The same
flow serves first setup, adding another Muse, and a fresh Muse pairing
for restore. Owner can list and revoke pairings on the destination.
Pairing-code errors are codified in `protocol.md` section 3
(malformed `400` with no attempt counted, wrong/superseded `403`,
correct-but-dead `410`, 5th wrong `403` + invalidate). The restore
credential is read-all only under the v1 **single-owner destination**
assumption, expires after **4 hours** by default, and is auto-revoked
(single-restore) after a successful restore adoption and on backup
re-pairing; multi-owner destinations require identity-scoped restore
tokens and/or metadata binding before they may ship (protocol
section 2).

## 6. Restore (summary, details in skill.md)

Fresh Muse installs the skill cold from the repo, pairs, lists snapshots
grouped by identity (name, name history, avatar, owner, times, sizes),
owner picks one, restore as-is into staging then into place, item-by-item
report, reconnect checklist for accounts, vault logins, and devices. No
identity-verification feature: avatar, personality, and memory carry the
feel; understanding what restore proves is the user's. A successful
restore adoption auto-revokes the restore token at the destination and
deletes `restore-state.json` locally (that file is denylisted by name
from every snapshot, so a backup taken while it exists cannot leak
it); backup re-pairing does the same for any restore token still
outstanding.

Cloning is the owner's problem. If a restored Muse and its original both
back up under one identity, the destination distinguishes by snapshot lineage
fields (see `manifest.md`) and surfaces the divergence; it never merges
or interleaves silently.

## 7. What v1 explicitly does not do

No encryption, no pruning or retention policy, no incremental or dedup, no
GUI or menu-bar app, no hosted endpoint, no transcript backup (official
export remains a manual owner step), no destination-initiated anything, no
identity-verification feature, no packaging beyond "clone the repo, run
the Python file". No paired-device transport in v1 either: the snapshot
format, manifest, and tiers stay **transport-independent** so a paired
transport (for example a paired Mac) can be added later if the
platform gains VM-to-device file copy -- today that channel moves
files device-to-VM (up to 50 MB) and writes text to the device, with
no binary VM-to-device copy and no device shell, so zero-token backup
through it is not possible today.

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
3. Restore pairing scope settled for v1: read-all restore credential
   under the single-owner destination assumption, 4-hour expiry,
   single-restore auto-revoke on adoption / backup re-pairing;
   identity-scoped tokens and/or metadata binding are mandatory
   before any multi-owner destination.
4. Spaces databases settled: SQLite online-backup capture (stdlib)
   for `app.db` / `*.db` under `ts-spaces`, manifest records
   `generated_from`; raw fallback only for non-SQLite files.
5. Repo home settled 2026-12-19: `https://github.com/cbellingan/muse-backup`,
   private to start.
