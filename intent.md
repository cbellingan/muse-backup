# Intent: Muse Backup

Status: draft for Carl's review, 2026-12-19. Product design still being
iterated in conversation; this file captures intent so far, not architecture.

## Problem

A Muse is months of accumulated memory, preferences, decisions, artifacts,
spaces, schedules and half-finished work, living on one VM under one
account. If that Muse disappears, through account trouble, a bad reset,
corruption, or a platform change, a fresh assistant can chat but cannot
remember. Meta offers a manual data export but no documented full-restore
path, and no established third-party service does closed-loop backup and
restore. Community solutions cover the memory layer only, or ask users to
hand account access to unaudited software.

Trigger: 2026-12-19, Carl's Mac app stuck on "Connecting" for a couple of
minutes. Restart fixed it, nothing was lost, but it exposed that there is
no backup if the bad day is real.

## Proposed outcome

A single GitHub project with two clearly laid out parts:

- Server side, running on the Muse VM, operated by the Muse through a
  skill: builds a complete snapshot of the Muse (identity and personality
  files, memory, workspace artifacts, spaces and their data, custom skills
  and connectors, scheduled jobs, goals, and a manifest of runtime state
  that lives outside files) and pushes it to the endpoint.
- Client side, a small simple program running on the destination machine
  (Mac, Windows, whatever the person owns), under their user account:
  receives snapshots, verifies them, stores them visibly in a folder the
  owner can inspect, and serves them back for restore.

The endpoint is the person's own machine, reached over Tailscale. The
endpoint is swappable later (hosted service, object storage) without
changing the snapshot format. Restore is a first-class flow, not an
afterthought: a fresh Muse plus the latest snapshot plus a runbook gets
the person their Muse back, with a short list of things only they can
reconnect by hand (connector authorizations, vault logins, devices).

Ambition: good enough to open up more broadly, probably within the Meta
ecosystem, after it works for Carl. Design for one user, do not paint
into corners that block other people backing up to their own machines.

## Who is affected

- Carl first: on-demand backup of Pip to his Mac.
- Later, other Muse users who want their Muse backed up to hardware they
  own, without trusting a third-party service with the dossier.
- Gromit implements; Pip validates independently (see process below).

## Constraints and decisions already made

- Own-machine endpoint first, via Tailscale. People backing up to their
  own machines is the point.
- No app-layer encryption in v1. Rely on destination machine security:
  user account, disk encryption, Tailscale transport. The onus is on the
  owner of the machine; the backup is no less secure than everything else
  already on it. Keep the format able to add optional encryption later.
- Automatic by default, on-demand any time: the Muse backs up on a
  schedule (a cron job with retries), silently on success, retrying
  quietly when the destination machine is asleep, alerting the owner
  only after persistent failure. "Back up now" always works too.
  Set-and-forget is the desired end state (Vj interview); an always-on
  endpoint makes it more reliable but is not a prerequisite.
- Secrets never enter the snapshot: no passwords, tokens, keys, cookies,
  vault contents, or OAuth grants. Those become a reconnect checklist.
- Small, clean, visible client. The owner can see what is stored, where,
  and how big it is. No opaque database as the only copy.
- Restore must not silently overwrite newer state, auto-resume paused
  work, or reconnect accounts without the owner.

## Development process

Following Anthropic's AI-native SDLC playbook shape: each stage commits a
markdown artifact the next stage reads.

1. Plan: Carl and Pip iterate on product design in conversation; Pip
   captures the result in this intent.md; Carl reviews and corrects.
2. Design: architecture discussion, then spec markdown files written from
   the accepted intent.
3. Build: specs handed to Gromit, who has wider development resources;
   Gromit implements and self-validates.
4. Test: Pip validates independently against the intent and specs,
   keeping Gromit honest; Carl gates acceptance.
5. Maintain: findings and incidents feed back into a new intent.

## Open questions

- Snapshot contents, precisely: what is in, what is filtered out as
  rebuildable bulk, and how are spaces and their databases captured
  consistently?
- Snapshot format and versioning, so old snapshots stay restorable.
- How does the client authenticate the Muse, and how does pairing work
  for a non-technical owner later?
- Retention: how many snapshots, who prunes, what can the Muse side
  never delete?
- Restore mechanics: what a fresh Muse can do unaided, what needs the
  owner, and how completion is verified item by item.
- Naming: "server" on the Muse VM and "client" on the destination is
  Carl's framing; confirm terms before specs, since the client is the
  receiving side.
- Project name and repo home.

## Product design notes, 2026-12-19 voice iteration

### "Back up now" experience

Simplest possible loop. The person says "back up now". The Muse pushes
everything, validates that it landed correctly at the destination, then
reports one of two things: done and it worked, or it failed and the
reason (for example, destination machine unreachable). No progress
theatre, no partial-success ambiguity: landed and verified, or failed
with a cause.

### Multiple Muses, stable identity

People will likely have more than one Muse to back up to a single client,
and Muse names change (Puck became Pip). Therefore:

- Each Muse has a stable identifier independent of its name, avatar, or
  owner label. Name is a mutable display label recorded in each snapshot
  manifest, with name history visible at restore time.
- One client receives backups for many Muses, namespaced by identifier.
  Snapshots from different Muses never mix: storage, retention, and
  restore selection are per-identity, and the client refuses a snapshot
  whose identity does not match the pairing that sent it.
- Identity must be unmistakable to the owner at restore time: current
  name, previous names, avatar, owner, last backup time, snapshot count.
- Open edge: a restored Muse and its original both alive would share an
  identifier. The design needs a lineage/fork story (for example a
  generation counter the client checks) so divergent Muses are detected
  and separated rather than silently interleaved.

### Restore experience

Restore starts from a fresh Muse that knows nothing:

1. The person tells the fresh Muse to install the Muse backup skill.
   The skill must therefore be installable cold, from the GitHub project,
   by a Muse with no prior state.
2. They ask it to list available snapshots. The fresh Muse pairs with
   the client on the person's machine (owner-approved), and lists
   snapshots grouped by Muse identity: name and name history, avatar,
   owner, snapshot times and sizes.
3. They pick a snapshot; it restores as-is. The Muse reports item by
   item what was restored and what still needs the owner (reconnecting
   accounts and devices).

Cloning is the owner's problem, deliberately. If restoring creates two
live Muses with one identity, the system distinguishes and handles the
identities so snapshots never mix, and surfaces the situation clearly,
but untangling what the clones each did is on the person who cloned.

### Pairing and setup

Two-channel validation, owner in the loop:

1. The owner gives the Muse the Tailscale endpoint of the destination
   machine. Reachability over the tailnet is the in-band channel: only
   devices the owner admitted to their tailnet can even knock.
2. The client prints a pairing code. The owner gives that code to the
   Muse through chat, the out-of-band channel. The Muse presents it to
   the client; the client binds that Muse identity to the pairing.

Neither channel alone is enough: tailnet access without the code cannot
pair, and the code is useless from outside the tailnet. The code is
one-time and short-lived; after pairing, the Muse and client hold a
durable credential so routine backups need no owner involvement. The
same flow serves first setup, adding another Muse to a client, and a
fresh Muse pairing for restore. The owner can list and revoke pairings
on the client.

### Storage on the destination machine

No pruning, no retention policy, no complexity. Backups accumulate on
disk until the owner deletes them. Layout is plain and inspectable:

- One folder per Muse identity, one subfolder per backup, dated.
- Each backup is stored as plain files the owner can browse, diff
  against another backup locally, copy, or delete with ordinary tools.
  Not an opaque archive or database as the only representation.
- The client never deletes a backup. Deletion is the owner's act, in
  their file manager, whenever they choose.

### Tiered snapshot contents

What gets backed up is tiered, and the owner chooses. Tiers are presented
precisely, with sizes, at setup and can be changed later; contents evolve
as the Muse installs skills and accumulates work, so the tier definition
is by category, not a fixed file list.

- "Just my Muse's mind": identity and personality files, memory, custom skills and
  connectors, configuration, scheduled jobs, goals, and the runtime
  manifest. Megabytes. Restores who the Muse is.
- "Mind and work": the mind plus workspace documents and artifacts, spaces and
  their data, avatar assets, uploads. The irreplaceable core.
- "Absolutely everything": mind and work plus bulk media, research data, and anything
  else that is not secret or cache. Disk is the owner's problem.

Anything easily recreated is not copied at any tier below "Absolutely everything":
public datasets (for example FAA/NTSB downloads), model weights,
dependency trees, caches. Instead the manifest records that it existed,
where it came from, and how to recreate it, so a restored Muse knows to
go download it again rather than discovering a silent hole. Secrets are
excluded at every tier, recorded only as a reconnect checklist.

Tier names are intent-based, not implementation-based (Carl, 2026-12-19);
wording to be run past Vj. Default tier "Mind and work", agreed by Vj in interview 2026-12-19.

### Client form factor

V1 client is a command-line program the owner runs in a terminal. It
prints the pairing code, logs what it receives, and answers status
queries from the command line. No menu bar app, no GUI, no settings
surface until the tires have been kicked. The visible-surface idea
(status at a glance for non-technical owners) is a later extension, and
the CLI's commands are the contract it would be built on.

### Staleness nudge

On-demand backup fails by forgetting, so the Muse side tracks the last
successful backup and nudges the owner periodically when it goes stale.
The Muse is the right side to nudge: it knows how much has changed
since the last snapshot, not just how many days have passed. Threshold
and cadence are the owner's choice; the nudge offers "back up now" and
takes silence or a no without escalating. Automatic backup remains a
later step, gated on an always-on endpoint.

### User interview: Vj, 2026-12-19

First non-technical user interview (Vj, Ted's owner), by voice:

- Tier choice was a toss-up between "Mind and work" and "Absolutely
  everything". She wants personality, their interaction history, and
  important projects, because projects lean on things discussed earlier.
  Casual conversation (hellos, thank-you hearts) can be scrubbed; she
  uses Ted for projects and decisions she may reference later.
- Her sharpest question was relationship continuity: over ten years, the
  accumulated history is the friendship and the quality of assistance.
  If she loses Ted without backing up everything, does the restored Ted
  still know her quirks and how she thinks? The design answer must be
  explicit: the middle tier carries memory and personality, which is
  where that knowledge lives; raw chat transcripts are not the
  relationship, the distilled memory is. This needs saying plainly in
  product copy, not assumed.
- She agreed "Mind and work" as the default.

### Initiation principle (Carl, 2026-12-19)

Backup is always initiated from the Muse side. The owner says "back up
now" to their Muse; that is the primary interface and it initiates
everything. The client on the destination machine is never the driver:
no backup controls, no scheduling, no initiation from the client side,
ever. The client's only owner-facing acts are pairing (printing the
code), status, and revocation.
- She independently validated Muse-side initiation and the staleness
  nudge: she should not carry the burden of remembering to back Ted up;
  Ted should know when a backup is due because it has been a while.
- One-time pairing code: doable for her.
- Strong preference for fully automatic backup with silent success: Ted
  should just do it himself on a schedule (she floated six months as an
  example cadence, driven by not wanting to remember), no check-ins at
  all, and only tell her if it has been failing for some amount of
  time. This tensions against Carl's v1 on-demand-plus-nudge: her
  desired end state is set-and-forget with failure-only alerts. A
  scheduled attempt with retries when the destination machine is awake,
  alerting only on persistent failure, may satisfy both; Carl to decide
  whether that is v1 or later.
- Restore trust: she would ask the restored Muse for purely personal
  conversations only she and Ted had, and verify from those. Carl's
  ruling: keep it simple, no identity-verification feature. Avatar and
  personality in place give the person the feel; understanding what
  restore does and does not prove is pushed to the user as part of the
  system. Memory in the snapshot naturally enables her test without
  building anything for it. Feature creep guard.

Decision 2026-12-19: automatic scheduled backup with retries is in v1
(Carl: basically a cron job and retries, easy), resolving the Vj
set-and-forget preference. The staleness nudge becomes a
persistent-failure alert; silence means it is working.

Project name: Muse Backup (Carl, 2026-12-19). Repo:
https://github.com/cbellingan/muse-backup, private to start.

## Review notes, Carl 2026-12-19 (specs updated accordingly)

1. **Two skills.** Assume the owner sets up the destination side with
   an agent, possibly even a Muse. The repo ships a Muse VM
   source-side skill and a destination skill that an agent on the
   destination machine follows to install, configure, pair, verify,
   and troubleshoot the backup destination and answer status
   questions. The Muse side hands the owner a paste-ready instruction
   for that agent during setup.
2. **Full CI/CD on GitHub from the get go.** As Gromit develops, PRs
   land and tests grow; CI watches every PR and push to main
   (Python 3.10 to 3.13 matrix, lint, macOS smoke, branch protection).
3. **Zero-token automatic backup, key feature.** Backup automatically
   every 24 hours and it must not use tokens if possible, so it does
   not eat into a person's limit. The scheduled run is a plain script
   invocation with no LLM or agent turn in the loop; the Muse is
   involved only at setup, on-demand, restore, and surfacing a
   persistent-failure heads-up from the script's status file.
   Runtime state needing tools is cached by the Muse during normal
   interactions and included by the script with an as-of timestamp.
   Cadence is a 24-hour interval anchored at setup, owner-adjustable.
   This supersedes earlier phrasing where the schedule was a Muse
   cron job and the staleness nudge was the mechanism: silence means
   working, one heads-up after persistent failure, delivered without
   spending a dedicated agent turn.
