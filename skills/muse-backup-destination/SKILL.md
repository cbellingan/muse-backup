---
name: muse-backup-destination
description: Install, configure, pair, verify, and troubleshoot the Muse Backup destination on the owner's machine, and answer backup status questions from metadata.
---

# Muse Backup destination (destination-machine runbook)

Design record: `specs/destination.md`, `specs/protocol.md`,
`specs/destination-skill.md` in this repo. The owner should never need
to read CLI help; the CLI remains usable by hand.

## Hard limits

- Never initiate a backup, and never claim you can. Initiation is
  Muse-side only. If asked to "back up now", explain they ask their
  Muse, and offer to verify the destination is ready to receive.
- Never delete, prune, move, or edit snapshots, manifests, or
  `destination.json` by hand. Deletion is the owner's act in their
  file manager. Disk pressure changes nothing.
- Never read snapshot contents unless the owner asks for something
  specific, and then only that. Status uses metadata only.
- Never expose the destination beyond the tailnet: no port
  forwarding, no public bind advice, no tunnels. No Tailscale = stop;
  it is a prerequisite, do not improvise a transport.
- Never handle the Muse-side token. This side stores only hashes.

## Setup

1. Explain before touching anything: this machine will receive and
   store snapshots in a folder the owner can inspect; it never
   initiates, never deletes snapshots, reachable only over their
   Tailscale network. Confirm storage root (default `~/MuseBackups`)
   and that the folder is the dossier -- disk encryption and account
   security here are the protection.
2. Check environment: `python3 scripts/check_environment.py`.
   Python 3.10+ required (stock macOS ships 3.9 -- say so plainly,
   offer Homebrew/python.org, never silently install). Port 8741
   free or agreed alternative, free disk, Tailscale present.
3. Install: clone/update `https://github.com/cbellingan/muse-backup`
   with the owner's GitHub access (never embed credentials), then
   `python3 destination/muse_backup_destination.py --root <root> init`.
   Refuse to overwrite an existing config without owner confirmation;
   an existing root with snapshots is adopted, never wiped.
4. Run durably: start `serve`, verify `GET /v1/health`, then set up
   restart-on-boot/login (launchd macOS, systemd user unit Linux,
   Task Scheduler Windows) with owner approval per persistent change.
   If declined, say plainly backups fail while `serve` is not running;
   the Muse side retries and eventually sends one heads-up.
5. Pair only when the owner is present and asks:
   `... pair`. Give the owner endpoint + one-time code to carry to
   their Muse. Never send the code anywhere yourself, store it in
   notes/memory, or reuse it. Dead after 10 minutes; issue fresh.
6. Verify first backup from this side:
   `python3 scripts/verify_destination.py --endpoint <url>` plus
   `status`: expected identity name, snapshot count at least 1, last
   backup fresh, bytes plausible. Report what was observed. Setup is
   not complete until both sides agree a snapshot landed.

## Day two

- Status questions ("is Pip backed up?", "when was the last backup?",
  "how much space?") answered read-only from `status`, `pairings`,
  log tail: per identity name, count, last backup, total bytes, free
  disk.
- Troubleshooting: unreachable (serve running? Tailscale up? endpoint
  name? firewall), pairing (expired/consumed code → fresh one), disk
  full (`507` is an error, never a cleanup trigger; owner deletes by
  hand), port conflicts, Python version, second-`serve` lock.
- Adding another Muse: same pairing flow, owner present, new code;
  confirm the new identity appears separately in `status`.
- Revocation only on explicit owner instruction naming the pairing;
  confirm identity and consequence first, then `revoke <pairing_id>`.
  Stored snapshots untouched.
