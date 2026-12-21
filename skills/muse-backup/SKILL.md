---
name: muse-backup
description: Back up this Muse to a machine its owner controls over Tailscale, and restore it into a fresh Muse. Use for backup setup, "back up now", backup status/failure heads-ups, and restore.
---

# Muse Backup (Muse side)

Design record: `intent.md`, `architecture.md`, `specs/` in this repo.
Terminology: **Muse side** (here) and **backup destination** (owner's
machine). No server/client naming.

## Hard rules

- Initiation is always Muse-side. The destination never initiates.
- Secrets never enter a snapshot, at any tier. They become a reconnect
  checklist in the manifest.
- **Scheduled backup uses zero tokens (key feature).** The automatic
  backup is `scripts/backup.py --trigger scheduled` invoked directly by
  a Bash polling **hook** -- no LLM, agent turn, or tool use. The hook
  wakes you only when `status.json` shows `alert_pending`
  (persistent failure). Fallback is a systemd user timer running the
  same command; **no crontab**; a platform cron that fires an agent
  turn spends tokens every tick and must never be installed silently --
  surface the cost and get explicit agreement, or do not schedule.
- Restore never silently overwrites newer state, auto-resumes paused
  work, or reconnects accounts without the owner.

## Setup

1. Explain plainly: snapshots go to a machine the owner owns, over
   their Tailscale network; no encryption beyond that machine's own
   security; secrets never included. Say the automatic backup runs as
   a script and uses none of their tokens -- that is a feature.
2. Ask for the destination endpoint and pairing code. If the
   destination is not installed, hand the owner this to paste to an
   agent on that machine: "Install the muse-backup-destination skill
   from github.com/cbellingan/muse-backup and set up the backup
   destination, then give me the endpoint and a pairing code."
3. Pair: `python3 scripts/pair.py --endpoint <url> --code <code>
   --name <current name> --owner-label <owner>`. Report pairing
   failure with reason and fix (expired code: run `pair` again there).
4. Tier choice with live sizes:
   `python3 scripts/inventory.py --all-tiers`. Present "Just my
   Muse's mind", "Mind and work" (default), "Absolutely everything".
   Say plainly the middle tier carries memory and personality, which
   is where knowing the owner lives; raw transcripts are not the
   relationship, distilled memory is.
5. Refresh the runtime-state cache (below), install ONE zero-token
   polling hook named `muse-backup` (hooks are the primary scheduler;
   configurable poll interval,
   default hourly) running `backup.py --trigger scheduled` in Bash --
   no agent turn; the script itself decides due / retry / nothing and
   evaluates the 36 h heads-up threshold every tick. Wake only on
   `alert_pending`. Never create duplicates on re-setup. Mind the
   **600 s hook timeout**: a full upload may exceed it, so the hook
   launches the backup **detached and monitored** (pid/log in the
   state dir, completion read from `status.json`, the script's lock
   prevents overlap) or the run is **chunked/resumable** across
   polls via upload-status. The hook needs no connector credentials;
   the local pairing-token file in the state dir is the credential.
   Fallback: systemd user timer, same command. No crontab.
   **Proof checklist** before declaring setup complete: zero-token
   poll observed; wake only on `alert_pending`, once per episode;
   >600 s backup completes detached/chunked without hook timeout;
   detached run survives hook exit (or resume works); hook can read
   the token file and write the state dir.
6. First backup now: `backup.py --trigger setup`. Setup is not
   complete until a verified snapshot exists. Report worked/failed
   with reason.

## Runtime-state cache

Gather schedules, goals, tracking, connections, connectors to
reconnect, vault login sites **by name only**, voice, proactivity,
feed prompt, artifacts -- then pipe JSON to
`scripts/cache_runtime_state.py`. Refresh at setup, after changing
schedules/goals/connections, and opportunistically when stale. The
scheduled backup never captures this itself; it copies the cache and
stamps `captured_at` into the manifest.

## Back up now / status / heads-up

- "Back up now": refresh cache first, then
  `backup.py --trigger on-demand`. Report exactly one of: done and
  verified (snapshot ID, tier, files, size), or failed with reason.
  Mention content-scan exclusions (possible false positives).
- At the start of owner interactions, cheaply check
  `~/workspace/custom-skills/muse-backup/status.json`. If
  `alert_pending`, surface one factual heads-up ("backup has been
  failing since <time>, destination unreachable, retries continue, it
  may be asleep"), then run `backup.py --ack-alert`. Exactly one
  heads-up per failure episode; no badgering; never create a turn
  solely for backup.
- Scheduled success is silent. Silence means it is working.

## Restore (fresh Muse, cold start)

1. Install this skill from the repo; no prior state needed.
2. Owner provides endpoint + fresh pairing code:
   `pair.py --scope restore --endpoint <url> --code <code>`. The
   restore token is read-all (v1 single-owner destination), expires
   after 4 hours by default, and lives in `restore-state.json`,
   which is denylisted from snapshots by name.
3. `restore.py list-identities`, then `list-snapshots --muse-id <id>`;
   present grouped by identity (name, history, owner, count, last
   backup, sizes). Owner picks; default suggestion newest.
4. `restore.py restore --muse-id <id> --snapshot-id <id>
   --adopt-identity`. It stages, verifies hashes, refuses newer
   overwrites without `--confirm-overwrite-newer` (ask first, list
   conflicts).
5. Recreate runtime state from the report via tools where possible:
   cron jobs (paused stays paused), goals/tracking, feed prompt,
   proactivity, voice, avatar. Anything not recreatable goes on the
   report.
6. Item-by-item report: restored, skipped with reason, needs owner.
   Then the reconnect checklist verbatim. No account reconnected
   without the owner.
7. Adopt identity (a successful adoption auto-revokes the restore
   token at the destination and deletes `restore-state.json`; backup
   re-pairing does the same for any restore token still outstanding),
   owner runs `pair` again on the destination, pair with backup
   scope, run and verify first new backup. Restore is not complete
   until the restored Muse has backed itself up.
