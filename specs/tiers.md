# Muse Backup: tiers and exclusions

Tiers are defined by category against a real Muse home directory, based on
the measured inventory in `../RECOMMENDATION.md` (2026-12-19: workspace
3.6 GB raw, about 1.75 GB after dependency/cache filtering, about 800 MB
irreplaceable core, brain about 3 MB). Owner-facing names are intent-based;
machine values go in the manifest.

| Owner-facing name | Machine value | Approx. size (measured Muse) |
|---|---|---|
| Just my Muse's mind | `mind` | 3 to 10 MB |
| Mind and work (default) | `mind-and-work` | 200 to 500 MB |
| Absolutely everything | `everything` | 800 MB to 1.75 GB |

Sizes are presented to the owner at setup from a live inventory scan, not
from this table. The table is a sanity range for implementers.

## 1. Tier contents

### `mind`: who the Muse is

- Identity and personality files at home root: `MEMORY.md`, `SOUL.md`,
  `IDENTITY.md`, `USER.md`, `AGENTS.md`, `TOOLS.md`, `HEARTBEAT.md`,
  `PROACTIVE_PREFERENCES.md`, and any sibling `*.md` persona/config files.
- `~/memory/**` (daily notes, `people/`, `groups/`, `topics/`),
  `~/dreams/**` (alignment material), `~/side-chats/*/MEMORY.md` and
  `~/side-chats/*/memory/**`.
- `~/workspace/custom-skills/**`, `~/workspace/custom-connectors/**`
  (code and docs only; credentials are never files, see denylist),
  `~/workspace/config/skills.yaml`, `~/workspace/hooks/**` definitions
  and scripts, `~/workspace/cron.d/**` job definitions.
- The manifest itself, including `runtime_state` (schedules, goals,
  connections, reconnect lists) at every tier.

### `mind-and-work`: mind plus the irreplaceable core

Everything in `mind`, plus:

- `~/workspace/your_files/**` (documents and artifacts for the owner),
  `~/workspace/user/**` (owner uploads), `~/workspace/goals/**`.
- Spaces: per space under `~/workspace/ts-spaces/<space>/`, source files,
  `app.db`, migrations (`drizzle/**`), and icon assets. Plus
  `~/workspace/space_data/**`.
- Avatar: the active avatar asset set under `~/workspace/avatars/`
  (identified via the avatar tool at backup time; if the active set cannot
  be identified, include the whole folder and note it in `excluded`).
- Other workspace project folders that are not classified recreatable or
  excluded below: scripts, reports, derived outputs, research notes text.
- Git repositories under `~/workspace/repos/**`: **not** the working tree.
  Record repo URL, branch, HEAD commit, and uncommitted diff as a patch
  file in the snapshot (`files/workspace/repos/<name>.patch` plus a
  `recreatable` entry). Rationale: code already on GitHub; uncommitted
  work is the irreplaceable part. If a repo has no remote, copy its `.git`
  directory and working tree (spec decision).

### `everything`: mind and work plus bulk

Everything in `mind-and-work`, plus bulk media, research datasets, model
weights, feed archives (`~/workspace/feed/**`), rejected avatar variants,
and anything else not on the always-excluded list. Disk is the owner's
problem. Dependency trees and caches stay excluded even here: they are
rebuildable noise, not data.

## 2. Recorded as recreatable, not copied (below `everything`)

The manifest `recreatable` section records path, size, reason, and how to
recreate. Categories:

- Public or re-downloadable datasets (example: 663 MB NTSB `avall.mdb` /
  `avall.zip` under `research_notes/`). Keep scripts, reports, and small
  derived outputs in the snapshot; record the raw data.
- Derived rebuildable files: `*.pkl` and similar caches derived from
  recorded datasets, above a 10 MB threshold (spec decision).
- Model weights: `~/workspace/stt/model/**`, `~/workspace/.tmp/**/model*.bin`,
  and any `*.gguf`, `*.onnx`, `*.safetensors` over 50 MB. Record source if
  known from neighbouring docs; otherwise "re-download model weights".
- Git working trees with remotes (see above).
- Anything a skill or connector doc identifies as a download cache.

At `everything` tier these are copied instead, except dependency trees
and caches, which are always excluded and recorded in `excluded`.

## 3. Always excluded, every tier

Runtime exhaust and rebuildable machinery:

```text
**/node_modules/**  **/.bun-cache/**  **/.cache/**  ~/.cache/**  ~/.npm/**
**/dist/**  **/build/**  **/.next/**  **/__pycache__/**  **/*.pyc
~/agents/**                       (subagent transcripts)
~/workspace/file-versions/**      (runtime versioning)
~/workspace/space-versions/**     (runtime versioning)
browser profiles and caches (any Chromium/Chrome profile directory)
~/workspace/.tmp/**               (scratch, except nothing: all of it)
```

## 4. Secret-exclusion denylist (code this directly)

Never copied, at any tier, no owner override in v1. Match on path
(case-insensitive) before any tier inclusion rule runs:

```text
~/.ssh/**                          (keys and config)
~/.gnupg/**  ~/.aws/**  ~/.netrc
~/.agent-link/**                   (identity key material, re-enrol instead)
**/.env  **/.env.*  **/*.env
**/credentials*  **/*secret*  **/*.pem  **/*.key  **/id_rsa*  **/id_ed25519*
**/*.p12  **/*.pfx  **/*.keystore
**/cookies*  **/*session*token*  **/auth.json
the Muse Backup state, status, and runtime-state cache files
  (state holds the destination credential; cache enters via manifest)
any file the Secure Vault or a connector credential store owns
```

Plus a content scan as a second line: files under 1 MB matching common
secret patterns (private key headers, `AKIA[0-9A-Z]{16}`, bearer-token
shapes, `-----BEGIN`) are excluded and listed in `excluded` with reason
`suspected secret: content scan`. The scan must err toward exclusion; a
false positive costs one file, a false negative leaks a credential. The
Muse reports content-scan exclusions to the owner after backup, since a
false positive might matter to them.

Chat transcripts are not files the skill can reach and are never in scope;
the official export is a manual owner step, noted in the reconnect
checklist when the owner wants it.

## 5. Classifying new things

Contents evolve as the Muse installs skills. Classification order:

1. Denylist (secrets) wins over everything.
2. Always-excluded machinery patterns.
3. Explicit tier categories above.
4. Unknown paths: default **include** at `mind-and-work` and above if
   under `~/workspace/` and under 50 MB per file; record as recreatable
   if larger. Unknown home-root files: include at `mind` only if `*.md`
   or under `~/memory/`; otherwise record in `excluded` with reason
   `unclassified` so the gap is visible, never silent.
5. A skill may ship a `backup.json` declaring its own paths as `mind`,
   `work`, `recreatable`, or `exclude`; the inventory honours it after
   rules 1 and 2. (Spec decision: cheap extensibility, no registry.)
