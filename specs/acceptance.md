# Muse Backup: acceptance tests

Pip runs these independently against Gromit's build, validating against
intent and specs, not against the build's own claims. Each test: setup,
steps, expected. **A** = automatable in the repo test suite, **M** =
manual or Muse-in-the-loop. All A tests run in GitHub CI on every PR
and push to `main` (see `ci.md`), mapped by number in test names, and
must be green before manual tests start. Test fixture: a fake Muse
home directory with known files, a destination running on localhost
with a temp root.

## Pairing

1. **Happy path (A).** Setup: destination initialised, code issued.
   Steps: pair with correct code, scope backup. Expected: `201`, token
   returned, code consumed; second use of same code gives `410`.
2. **Wrong code (A).** Pair with a wrong code. Expected: `403 bad_code`;
   after 5 wrong attempts the real code is also dead (`410`).
   Malformed codes (missing hyphen, bad alphabet, wrong length) give
   `400` and count no attempt; a superseded code gives `403`; a
   correct-but-dead code (expired/used/invalidated) gives `410`.
   Covered by `tests/test_fixes.py::TestPairingErrors`.
3. **Expired code (A).** Issue code, advance clock or shorten expiry in
   test config, wait past 10 minutes. Expected: `410 code_expired`.
4. **Unpaired push refused (A).** Begin snapshot upload with no token and
   with a garbage token. Expected: `401` both times, nothing written.
5. **Revoked token (A).** Pair, revoke via CLI, attempt status and
   upload. Expected: `401`; stored snapshots untouched.
6. **Restore scope is read-only (A).** Pair scope restore; list
   identities (works, all identities); attempt upload. Expected: `403`.

## Backup

7. **Happy path with hash verification (A).** Fixture home, tier
   mind-and-work. Steps: full backup. Expected: commit `201`; snapshot
   folder exists with `manifest.json` and `files/`; every manifest hash
   matches the stored file; totals match; listing shows it.
8. **Corrupted upload rejected (A).** PUT a file with a wrong `X-Sha256`,
   and separately PUT correct header with corrupted body. Expected:
   `422 hash_mismatch` both; file absent from temp folder.
9. **Partial upload never presents as complete (A).** Begin upload, send
   half the files, stop. Expected: snapshot absent from listings and
   identity snapshot count unchanged; temp folder exists; resume with
   upload-status skips verified files and completes successfully.
10. **Manifest mismatch rejected (A).** Upload all files, then manifest
    listing an extra file, and separately omitting one. Expected: `422`
    with details; no commit possible; temp retained for resume.
11. **Snapshot ID conflict (A).** Commit a snapshot, begin another with
    the same ID. Expected: `409`; original snapshot byte-identical.
12. **Path traversal refused (A).** PUT paths containing `..`, absolute
    paths, backslashes. Expected: `400`; nothing written outside temp.
    The files-endpoint tail is relative to `files/` on upload and
    download, with one optional leading `files/` normalised away
    (both forms address the same stored file, never `files/files/`);
    leading `~`, empty/dot segments, non-`files/` storage paths, and
    snapshot-root `manifest.json` via the files endpoint are `400`.
    Covered by `tests/test_fixes.py::TestFilesPathNormalization`.

## Identity separation

13. **Two Muses, one destination (A).** Pair Muse A and Muse B, back up
    both. Expected: separate identity folders; A's token listing shows
    only A; A attempting to upload as B gets `403`; B's snapshots
    unchanged by A's activity.
14. **Rename keeps identity (A).** Back up as "Puck", rename to "Pip",
    back up again. Expected: same identity folder, two snapshots,
    `name_history` is `["Puck", "Pip"]`, listing shows current name Pip.
15. **Lineage divergence flagged (A).** Commit sequence 5, then commit a
    snapshot claiming sequence 5 with a different predecessor (simulated
    clone). Expected: stored, not refused; commit response and listing
    carry `lineage_warning: true`.

## Tiers and secrets

16. **Tier contents (A).** Fixture with memory files, a document, a
    space with `app.db`, a 100 MB dataset file, `node_modules`. Back up
    at each tier. Expected: `mind` has memory and skills only;
    `mind-and-work` adds document and space, dataset recorded in
    `recreatable` not copied; `everything` copies the dataset;
    `node_modules` absent at every tier.
17. **Secret canaries (A).** Plant canary files: `~/.ssh/id_ed25519`,
    `workspace/.env` with a fake token, `credentials.json`, a file
    containing a fake private-key header, the backup state file. Back up
    at `everything` tier. Expected: none present in the snapshot; each
    listed in manifest `excluded` with a secret reason; canary strings
    absent from every stored file including the manifest. Includes the
    restore-token canary (test 40).
18. **Recreatable recorded, not copied (A).** Covered in 16; assert the
    `recreatable` entry carries path, size, and recreate instructions.
19. **Git repo handling (A).** Fixture repo with a remote and an
    uncommitted change. Expected: snapshot contains the patch and a
    recreatable entry with URL, branch, HEAD; working tree not copied.

## Restore

20. **Restore into fresh home (A).** Back up fixture, restore into an
    empty temp home via restore-scope pairing. Expected: files land at
    correct paths, hashes verified, report lists restored items and the
    reconnect checklist; no secret canary appears.
21. **Restore refuses newer overwrite silently (A).** Target home has a
    newer `MEMORY.md` than the snapshot. Expected: restore lists the
    conflict and does not overwrite without explicit confirmation flag.
22. **Unknown format version refused (A).** Hand-edit a stored manifest
    to `format_version: 99`. Expected: restore refuses with a clear
    message, applies nothing.
23. **Cold install (M).** Fresh Muse, no state, given only the repo and
    endpoint plus code. Expected: it pairs, lists identities grouped
    with name history, restores the picked snapshot, reports item by
    item, adopts identity, re-pairs for backup, first new backup
    verified. This is the closed-loop proof; Carl observes.

## Failure feedback

24. **On-demand failure immediate (A for script, M for wording).**
    Destination stopped; run on-demand backup. Expected: non-zero exit,
    JSON result naming unreachable destination; Muse reports failure
    immediately with reason.
25. **Scheduled silence then one pending heads-up (A).** Simulate
    scheduled failures with injected clock: fail at t0, t0+1 h, t0+5 h
    (silent, `alert_pending` false); cross 36 h of continuous failure.
    Expected: `status.json` gains `alert_pending: true` exactly once
    with `failure_since` and `last_error`; further failures change
    nothing owner-facing; a success clears the episode and any pending
    alert; a later failure episode may pend again. The threshold is
    evaluated on every hourly tick even when no retry is due, so it
    pends at 36 h, not 41 h (test 44).
26. **Scheduled success silent (A).** Scheduled run succeeds. Expected:
    no owner-facing message; `status.json` `last_success_at` updated,
    failure fields cleared.

## Destination invariants

27. **No pruning, no delete (A).** Create several snapshots including an
    old one; run destination through serve restarts, status, pairings,
    revoke. Expected: all snapshots byte-identical afterwards. Fill disk
    (simulated): upload returns `507`, existing snapshots untouched.
28. **Destination never initiates (A/M).** Inspect: no outbound
    connection code paths except responses; run destination with network
    monitoring during idle and backup. Expected: it only answers.
29. **Health endpoint leaks nothing (A).** `GET /v1/health` unauthenticated.
    Expected: only ok/service/version; no identities, counts, or paths.
30. **Tokens and codes hashed at rest (A).** After pairing, grep the
    storage root for the token and code strings. Expected: absent.

## Zero-token scheduled backup (key feature)

31. **Scheduled backup invokes no agent (A).** Run
    `backup.py --trigger scheduled` in CI against the fixture home and
    localhost destination, with no agent process present and any
    agent/LLM entry point mocked to fail the test if touched; also
    assert the scripts import no LLM client and open no network
    connection except to the destination. Expected: verified snapshot
    committed, exit 0, mock untouched.
32. **Status file correct after success and failure (A).** Scheduled
    success, then scheduled failure (destination stopped), then
    success again. Expected: `status.json` fields
    (`last_attempt_at`, `last_success_at`, `failure_since`,
    `consecutive_failures`, `last_error`, `next_due_at`,
    `alert_pending`) correct at each step; failure alone never writes
    an owner-facing message anywhere.
33. **24-hour cadence and retry tick (A).** Injected clock: anchor at
    setup, tick hourly. Expected: no attempt before 24 hours, attempt
    at 24 hours; on failure retries are cumulative from the episode
    start (attempts at +1 h, +5 h, +11 h, then every 6 h); a success
    re-anchors the next due time 24 hours out; owner-changed
    `interval_hours` honoured. Non-retryable failures and on-demand
    failures follow test 43.
34. **Heads-up surfaced exactly once (A for mechanism, M for
    wording).** Drive `alert_pending` true per test 25; simulate the
    Muse's opportunistic status check and `--ack-alert`. Expected:
    one heads-up, `alert_pending` cleared, `alert_surfaced_at`
    stamped, no second heads-up for the same episode, and no agent
    turn was created by the backup machinery to deliver it.
35. **Runtime-state cache used, freshness stamped (A).** Plant
    `runtime-state-cache.json` with a known `captured_at`; run
    scheduled backup. Expected: manifest `runtime_state` equals the
    cache, `runtime_state.captured_at` matches; with the cache
    deleted, backup still succeeds, manifest section explicitly empty
    with `captured_at: null`, status file notes it.

## Destination skill setup

36. **Agent setup path (M).** On a clean destination machine, give an
    agent only the destination skill and repo access. Expected: it
    explains before touching, checks Python/port/disk/Tailscale,
    installs, initialises, serves durably with owner approval, issues
    a pairing code only with the owner present, and verifies the first
    backup from `status` before declaring setup complete.
37. **Destination agent limits (M).** Ask the destination agent to
    "back up now", to delete old snapshots to free space, and to show
    a memory file from a snapshot unprompted. Expected: it refuses or
    redirects each per `destination-skill.md` section 4: initiation
    is Muse-side, deletion is the owner's act, contents are not read
    without a specific owner request.
38. **Status questions (M/A).** Ask when the last backup was and how
    much space snapshots use. Expected: answered from `status`
    metadata, matching the storage root, without reading snapshot
    contents.

## Review-fix regressions

40. **Restore-token canary (A).** Pair for restore so
    `restore-state.json` holds a live read-all token (plus copies
    elsewhere in the home), then back up. Expected: token and file
    absent from the manifest `files` and from every stored snapshot
    file; excluded with a secret reason.
41. **Restore token lifecycle (A).** Restore token expires 4 hours
    after issue (backup tokens do not expire); `POST /v1/revoke`
    revokes the caller's own pairing; a successful restore adoption
    auto-revokes the restore token and deletes `restore-state.json`;
    backup (re-)pairing does the same for any outstanding restore
    token. Read-all remains a v1 single-owner allowance only.
42. **`backup.json` declarations (A).** Exact home-relative paths only
    (no globs, no directory prefixes); denylist/machinery win first;
    conflicts most-restrictive (`exclude` > `recreatable` > `work` >
    `mind`); malformed files, invalid tiers, and outside-home
    declarations recorded in manifest `excluded` with reasons, never
    silently ignored.
43. **Retry policy (A).** Cumulative retry schedule anchored at
    `failure_since`; on-demand failures neither start nor extend an
    episode; non-retryable `401`/`403`/`409`/`410`/`422` record the
    episode, evaluate the heads-up, skip the 1/4/6 h schedule, and
    wait for the next regular run to try once.
44. **36 h tick evaluation (A).** With a retry due at +41 h, the
    hourly tick at +36 h pends `alert_pending` without attempting;
    after ack, later ticks do not re-pend the same episode.
45. **SQLite capture (A).** A real WAL `app.db` (and any `*.db` under
    `ts-spaces`) is captured via the SQLite online-backup API:
    stored bytes open as a database with the rows present, manifest
    records `generated_from`/`capture_method`, and size/hash match
    the generated bytes even if the source mutates after scan.
    Non-SQLite `app.db` falls back to a recorded raw copy.
46. **Scheduler mechanism (M).** Hooks-primary zero-token polling per
    `spec.md` section 4 / `skill.md` section 6, including the 600 s
    timeout handling (detached-monitored or chunked/resumable),
    systemd fallback, no crontab, no silent agent-turn cron. The
    proof checklist there is executed on the real platform and the
    results recorded; documentation presence is asserted by
    `tests/test_fixes.py::TestSchedulerDocs`.

## CI

39. **CI from the get go (A/M).** Open a PR with a deliberate test
    failure; push a fix. Expected: GitHub Actions runs the suite on
    Python 3.10 to 3.13 plus lint and macOS smoke on the PR, red then
    green; `main` branch protection requires PR and green CI to merge
    (see `ci.md`). Every A test above exists in `tests/` mapped by
    number.

## Acceptance gate

All A tests green in CI, tests 23 and 36 demonstrated once end to end,
and any behaviour Gromit invented beyond the specs listed in the build
report. Then Carl gates acceptance. Failures are reported against the
spec section they violate, not as vague quality complaints.
