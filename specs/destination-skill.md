# Muse Backup: destination skill spec

The repo ships **two skills** (Carl, 2026-12-19):

- the Muse-side skill (`skill.md`), installed on the Muse VM;
- the **destination skill** (this file), installed wherever an agent runs
  on, or can operate, the destination machine.

Assume the owner sets up the destination side with an agent, possibly
even a Muse. The destination skill is the runbook that agent follows to
install, configure, pair, verify, and troubleshoot the backup
destination (the program specified in `destination.md`), and to answer
status questions afterwards. The owner should never need to read the
CLI help themselves, though the CLI remains fully usable by hand.

## 1. Repo layout (destination skill portion)

```text
skills/
  muse-backup/                 Muse-side skill (see skill.md)
    SKILL.md
    scripts/...
  muse-backup-destination/     destination skill (this spec)
    SKILL.md                   behaviour the destination agent follows
    scripts/
      check_environment.py     Python version, port, disk, tailnet hints
      verify_destination.py    health, status, log tail, first-backup check
```

Python 3.10+, standard library only, same floor as everything else.
Scripts print a final JSON result line, exit non-zero on failure, and
never print tokens or pairing codes except the pairing code the owner
explicitly asked the agent to produce for them (see section 3).

## 2. Setup flow (SKILL.md behaviour)

1. **Explain before touching anything.** In plain terms: this machine
   will receive and store snapshots of the owner's Muse in a folder the
   owner can inspect; it never initiates anything, never deletes
   snapshots, and is reachable only over the owner's Tailscale network.
   Confirm the storage root (default `~/MuseBackups`) and that the
   owner understands the folder is the dossier: disk encryption and
   account security on this machine are the protection.
2. **Check the environment** with `check_environment.py`: Python 3.10+
   present (stock macOS ships 3.9, say so plainly and offer Homebrew or
   python.org paths, do not silently install anything), port 8741 free
   or chosen alternative, free disk at the root, Tailscale installed
   and running if detectable, MagicDNS name if detectable.
3. **Install**: clone or update `https://github.com/cbellingan/muse-backup`
   (private to start; use the owner's GitHub access, never embed
   credentials), then run destination `init` with the agreed root and
   port. Refuse to overwrite an existing config without owner
   confirmation; an existing root with snapshots is adopted, never
   wiped.
4. **Run it durably.** Start `serve`, verify `GET /v1/health`, then set
   up restart-on-boot/login appropriate to the platform (launchd on
   macOS, systemd user unit on Linux, Task Scheduler on Windows) with
   owner approval for each persistent change. If the owner declines,
   state plainly that backups will fail while `serve` is not running
   and that the Muse side will retry and eventually send one heads-up.
5. **Pair.** Only when the owner is present and asks: run `pair`, give
   the owner the endpoint and the one-time code to carry to their Muse
   (the two-channel flow in `protocol.md`). The agent must not send the
   code anywhere itself, store it in notes or memory files, or reuse
   it. A code the owner does not use within 10 minutes is dead; issue
   a fresh one rather than debugging the old one.
6. **Verify the first backup.** After the Muse side reports its first
   verified snapshot, confirm from this side with
   `verify_destination.py` and `status`: identity present with the
   expected name, snapshot count at least 1, last backup time fresh,
   bytes plausible. Report what was observed, not what was hoped.
   Setup is not complete until both sides agree a snapshot landed.

## 3. Day-two behaviour

- **Status questions** ("is Pip backed up?", "when was the last
  backup?", "how much space is it using?") are answered from `status`,
  `pairings`, and the log tail, read-only. Report per identity: name,
  snapshot count, last backup, total bytes, free disk.
- **Troubleshooting** follows the failure the Muse side reported:
  destination unreachable (is `serve` running, is Tailscale up, is the
  endpoint name right, firewall), pairing failures (expired or consumed
  code, issue a fresh one), disk full (`507` is an error, never a
  cleanup trigger; the owner decides what to delete, by hand, in their
  file manager), port conflicts, Python version, lock file from a
  second `serve`.
- **Adding another Muse**: same pairing flow, owner present, new code.
  Identities stay namespaced; the agent confirms the new identity
  appears separately in `status` after its first backup.
- **Revocation**: only on explicit owner instruction, naming the
  pairing. Confirm identity and consequence (that Muse can no longer
  back up or restore; stored snapshots untouched) before running
  `revoke`.

## 4. Hard limits for the destination agent

- Never initiate a backup, and never claim it can: initiation is
  Muse-side only, always (see `spec.md` rule 1). If the owner asks
  this agent to "back up now", explain that they ask their Muse, and
  offer to verify the destination is ready to receive.
- Never delete, prune, move, or edit snapshots, manifests, or
  `destination.json` by hand. Deletion is the owner's act in their
  file manager. Disk pressure changes nothing.
- Never read snapshot contents (memory files, documents) unless the
  owner asks for something specific, and then only that. Status and
  verification use metadata: counts, times, sizes, hashes.
- Never expose the destination beyond the tailnet: no port forwarding,
  no public bind advice, no tunnel products. If Tailscale is absent,
  stop and tell the owner that is a prerequisite, do not improvise a
  transport.
- Never handle the Muse-side token. It is issued to the Muse at
  pairing and lives on the Muse VM; this side stores only hashes.

## 5. Handoff from the Muse side

During Muse-side setup, if the destination is not yet installed, the
Muse gives the owner a short instruction they can paste to an agent on
the destination machine, naming this skill and the repo, for example:
"Install the muse-backup-destination skill from
github.com/cbellingan/muse-backup and set up the backup destination,
then give me the endpoint and a pairing code." The owner carries the
endpoint and code back to the Muse. Neither skill talks to the other
directly; the owner is the channel, by design.
