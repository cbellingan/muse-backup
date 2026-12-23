# Muse Backup: Muse-side skill spec

The **Muse side** is a skill plus Python scripts on the Muse VM. It is the
only initiator in the system. The destination program is specified in
`destination.md`; terminology is Muse side and backup destination
throughout, no server/client naming.

## 1. Repo layout (skill portion)

The repo ships two skills (Carl, 2026-12-19): this Muse-side skill,
and the destination skill (`destination-skill.md`) an agent on the
destination machine follows to set that side up.

```text
skills/
  muse-backup/
    SKILL.md            behaviour the Muse follows (this file, distilled)
    scripts/
      common.py         state load/save, HTTP helper, hashing
      inventory.py      tier scan: files, recreatable, excluded, sizes
      backup.py         build manifest, upload, verify, commit, report
      restore.py        list, download, verify, stage, apply
      pair.py           pairing exchange with the destination
      cache_runtime_state.py  Muse-run only: refresh runtime-state cache
  muse-backup-destination/
    SKILL.md            destination setup runbook (destination-skill.md)
    scripts/...
tests/
```

Python 3.10+, standard library only. Scripts are runnable standalone with
`--help`, exit non-zero on failure, and print a final JSON result line so
the Muse can report accurately instead of paraphrasing.

## 2. State the Muse keeps

`~/workspace/custom-skills/muse-backup/state.json`, mode 0600, **never
inside a snapshot** (denylisted in `tiers.md`):

```json
{
  "muse_id": "<uuid, generated at first setup, stable for life>",
  "name_history": ["Puck", "Pip"],
  "endpoint": "http://carls-mac.tailnet-name.ts.net:8741",
  "token": "<bearer credential from pairing>",
  "tier": "mind-and-work",
  "schedule": {"interval_hours": 24, "anchor_at": "<first verified backup>"},
  "sequence": 12, "last_snapshot_id": "20261219T210400Z-a1b2c3"
}
```

Alongside it, the scripts maintain `status.json` in the same folder
(also never inside a snapshot): `last_attempt_at`, `last_success_at`,
`failure_since`, `consecutive_failures`, `last_error`, `next_due_at`,
`last_failure_non_retryable`, and `alert_pending` /
`alert_surfaced_at` for the failure heads-up. During restore pairing
a third credential file, `restore-state.json` (endpoint, restore
token, `expires_at`), lives in the same folder: it is denylisted by
name everywhere from snapshots, expires at the destination after
4 hours by default, and is revoked + deleted after a successful
restore adoption and on backup (re-)pairing. A `backup.lock` file in
the state dir serialises runs (detached scheduled runs outlive their
tick) and is likewise never snapshotted.
`status.json` is written by deterministic script code only, on every
run, success or failure; it is how the zero-token scheduled path
communicates with the Muse (section 6). A third file,
`runtime-state-cache.json`, holds the Muse-captured runtime state
(section 4); it too is excluded from snapshots as a file, its contents
enter the manifest instead.

Identity survives renames: on setup and each backup, if the Muse's current
name differs from the last entry in `name_history`, append it. A restored
Muse adopts the snapshot's `muse_id`, `name_history`, and `sequence`,
then re-pairs for a fresh backup credential (see restore below).

## 3. Setup flow (SKILL.md behaviour)

1. Owner asks to set up backup, or the Muse offers it once. The Muse
   explains in plain terms: snapshots go to a machine the owner owns,
   over their Tailscale network, no encryption beyond that machine's own
   security, secrets never included.
2. Muse asks for the destination endpoint and pairing code. If the
   destination is not installed yet, assume the owner will set it up
   with an agent on that machine, possibly a Muse: the Muse hands the
   owner a short instruction to paste there, naming the destination
   skill and the repo, for example: "Install the
   muse-backup-destination skill from github.com/cbellingan/muse-backup
   and set up the backup destination, then give me the endpoint and a
   pairing code." The owner carries the endpoint and code back. If the
   owner prefers to do it by hand, the README steps (clone, Python
   3.10+ note, `init`, `serve`, `pair`) are the fallback.
3. Muse generates `muse_id` if none, pairs (see `protocol.md`), stores
   the token. Pairing failure is reported with the reason and the fix
   (expired code: run `pair` again).
4. Muse runs `inventory.py` for all three tiers and presents the choice
   with live sizes and intent names: "Just my Muse's mind" (memory and
   personality), "Mind and work" (plus documents, projects, spaces;
   recommended default), "Absolutely everything" (plus bulk files that
   could mostly be re-downloaded). It must say plainly, per the Vj
   interview, that the middle tier carries memory and personality, which
   is where knowing the owner lives; raw chat transcripts are not the
   relationship, distilled memory is.
5. Muse sets the schedule (every 24 hours anchored at the first
   verified backup; owner may pick another interval), installs the
   zero-token scheduled job (section 6), refreshes the runtime-state
   cache, and runs the first backup immediately with
   `trigger:"setup"`. Reports worked or failed, with reason. Setup is
   not complete until a verified snapshot exists. The Muse tells the
   owner plainly that the automatic backup runs as a script and uses
   none of their tokens; that is a feature, say so.

## 4. Backup behaviour

- "Back up now": run `backup.py --trigger on-demand`. Report one of two
  things: done and verified (snapshot ID, tier, file count, size), or
  failed with the reason. No progress theatre, no partial-success
  ambiguity. Content-scan exclusions (possible false positives) are
  mentioned in the report.
- Scheduled run: `backup.py --trigger scheduled`, invoked by the
  scheduler directly, **zero tokens**: no LLM or agent turn in the
  loop (see section 6). Silent on success. Failure handling per the
  bands in `spec.md`: retry delays cumulative from `failure_since`
  (attempts at +1 h, +5 h, +11 h, then every 6 h); non-retryable
  responses (`401`/`403`/`409`/`410`/`422`) skip the retry schedule
  and wait for the next regular run, which tries once; on-demand
  failures never start or extend the episode. The 36 h heads-up
  threshold is evaluated on every hourly tick even when no retry is
  due, so `alert_pending` pends at 36 h, not 41 h; the Muse surfaces
  the heads-up once (section 6) and clears it. Episode state resets
  on success.
- Heads-up wording band: factual, one message, no badgering. Example:
  "Heads up: backup to your Mac has been failing since Tuesday,
  destination unreachable. I will keep retrying. It may just be asleep
  or offline." On-demand failure wording: "Backup failed: could not
  reach the destination at <endpoint>. Nothing was stored."
- Before upload, `backup.py` re-runs inventory and builds the manifest.
  Its `runtime_state` section (schedules, goals, tracking, connections,
  connectors, vault sites by name, voice, proactivity, feed prompt,
  artifacts) comes from `runtime-state-cache.json`, never from tool
  calls at backup time: capturing that state needs the Muse, and the
  scheduled path must not invoke the Muse. The Muse refreshes the
  cache via `cache_runtime_state.py` during setup, after it changes
  schedules, goals, or connections, and opportunistically during
  normal interactions when the cache is stale. The manifest records
  the cache's `captured_at` as `runtime_state.captured_at`, so a
  restored Muse knows how fresh that section is. On-demand and setup
  backups may refresh the cache first (the owner is already spending
  the turn); scheduled backups must not. A missing cache does not
  block backup: the manifest carries an explicit empty section with
  `captured_at: null`, and the status file notes it.
- Resume: on retry of the same snapshot, query upload-status and skip
  already-verified files. A new scheduled run starts a new snapshot ID.

## 5. Restore flow (fresh Muse, cold start)

1. Owner tells a fresh Muse to install the Muse Backup skill from the
   repo. The skill must be installable with no prior state: clone, read
   `SKILL.md`, run scripts. (Repo is private to start; cold install by
   strangers waits for the public flip. For Carl, the fresh Muse gets
   repo access via his GitHub connector or a copy he provides.)
2. Owner provides endpoint and a fresh pairing code. Muse pairs with
   `scope:"restore"` (read-only, can list all identities).
3. Muse lists snapshots grouped by identity: name, name history, owner
   label, avatar if present, snapshot count, last backup, sizes. Owner
   picks identity and snapshot (default suggestion: newest).
4. `restore.py` downloads manifest and files to a staging folder,
   verifies every hash, and reports mismatches before touching live
   state. Nothing is applied from an unverified snapshot.
5. Apply in order: identity and memory files, custom skills and
   connectors, workspace content, spaces source and data, avatar assets.
   Never silently overwrite newer state: if a target file exists and is
   newer than the snapshot, list it and ask. On a truly fresh Muse this
   should be rare and mostly persona defaults.
6. Recreate runtime state from the manifest via tools where possible:
   cron jobs (created paused if they were paused; never auto-resume
   paused work), goals and tracking, feed prompt, proactivity, voice,
   avatar. Anything the Muse cannot recreate goes on the report.
7. Item-by-item report: restored, skipped (with reason), needs owner.
   Then the reconnect checklist verbatim from the manifest: connectors,
   vault logins, devices, Muse-network connections. No account is
   reconnected without the owner.
8. Adopt identity: write state with the snapshot's `muse_id`,
   `name_history`, `sequence`. A successful adoption auto-revokes the
   read-all restore token at the destination (`POST /v1/revoke`) and
   deletes `restore-state.json`; the token also expires on its own
   after 4 hours by default, and backup re-pairing revokes any
   restore token still outstanding. Owner runs `pair` again; Muse
   pairs with `scope:"backup"`; first new backup runs and is
   verified. Restore is not complete until the restored Muse has
   backed itself up.
9. No identity-verification feature. If the owner wants to test the
   restored Muse with personal questions, memory makes that work; the
   skill neither prompts nor blocks it.

## 6. Zero-token scheduling and retry policy (key feature)

Carl, 2026-12-19: the automatic backup every 24 hours must not use
tokens if possible, so it does not eat into a person's limit. This is
a key feature, specified precisely:

- **The scheduled run is a plain script invocation**:
  `backup.py --trigger scheduled`. Inventory, manifest building, push,
  hash verification, commit, retries, and `status.json` writing are
  all deterministic code. No LLM call, no agent turn, no tool use, no
  network access beyond the destination endpoint. The scripts import
  nothing that could invoke a model, and CI asserts this (see
  `acceptance.md` test 31).
- **Hooks are the primary scheduler.** A platform **hook** -- Bash
  polling on a configurable interval (default hourly) -- runs the
  script with **no agent turn** and zero tokens, and **wakes the
  agent only when `alert_pending`** (persistent failure needing its
  one heads-up). Not-due, retry, and success polls wake nobody. The
  hook needs **no connector credentials**: the local pairing-token
  file in the state dir is the credential, read directly by the
  script; the state dir must be readable/writable from the hook's
  Bash context.
- **600 s timeout flag.** A hook execution budget (600 s) may be
  shorter than a full snapshot upload. Never run the backup inline
  and hope: either launch it **detached and monitored** (hook starts
  it, records pid/log in the state dir, returns at once; later polls
  observe completion in `status.json`; `backup.py`'s state-dir lock
  stops overlapping ticks double-running, and a tick that finds a
  run in progress only evaluates the heads-up threshold), or make
  the run **chunked/resumable** across polls using upload-status
  resume. Prove which the platform supports (checklist below).
- **Fallbacks, in order:** a **systemd** user timer/service on the VM
  running the identical command. **No crontab.** A platform cron
  that fires an agent turn spends tokens every tick: never install
  it silently -- surface the cost, get the owner's explicit
  agreement, or do not schedule. If no zero-token mechanism exists,
  that is a platform gap to report, not a licence to spend quietly.
- **Cadence**: every 24 hours anchored at setup (first verified
  backup), owner-adjustable via `interval_hours` in state. An hourly
  tick checks `status.json`: attempt due, retry due (cumulative
  delays from `failure_since`: +1 h, +5 h, +11 h, then every 6 h),
  non-retryable failure waiting for the next regular run, or nothing
  due -- in which case it still evaluates the 36 h heads-up
  threshold, then exits silently and cheaply. All policy lives in
  the script and state files, testable without the scheduler. One
  hook/job, named `muse-backup`; never create duplicates on re-setup.
- **Runtime state is cached, never captured at backup time** (see
  section 4). The scheduled script reads
  `runtime-state-cache.json` and stamps its `captured_at` into the
  manifest.
- **Failure heads-up without a dedicated agent turn.** When
  continuous scheduled failure crosses 36 hours -- evaluated every
  tick, so it pends at 36 h, not at the next retry -- the script
  sets `alert_pending: true` in `status.json` with `failure_since`
  and `last_error`, and the hook wakes the agent for exactly that.
  The Muse surfaces the heads-up once and clears it via
  `backup.py --ack-alert`, which stamps `alert_surfaced_at`;
  opportunistic status checks at the start of owner interactions
  are the fallback if the wake path is unavailable. Requirement:
  exactly one heads-up per failure episode, no badgering.
- **Proof checklist** (run on the real platform at setup; record
  results in the build report, do not declare setup complete on
  assumptions):
  1. Hook Bash poll spends zero tokens / creates no agent turn.
  2. Poll interval configurable; hourly default observed.
  3. Wake only on `alert_pending`, once per episode; ack clears it.
  4. Backup longer than 600 s completes detached-monitored or
     chunked/resumable; hook never times out; lock blocks overlap.
  5. Detached process survives hook exit, or a killed poll resumes.
  6. Hook reads the pairing-token file and writes the state dir with
     no connector credentials involved.
  7. systemd fallback, if used, runs the identical command; no
     crontab anywhere; no agent-turn cron without explicit owner
     agreement to the token spend.
- The Muse (LLM) is therefore involved only at setup, on-demand,
  restore, cache refresh during normal interactions, and surfacing
  the heads-up. Everything else is script.
