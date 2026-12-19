# Muse Backup: CI/CD spec

Full CI/CD on GitHub from the get go (Carl, 2026-12-19). As Gromit
develops, work lands as pull requests, tests grow with the code, and CI
watches every change. Repo: `https://github.com/cbellingan/muse-backup`,
private to start.

## 1. Workflow

`.github/workflows/ci.yml`, triggered on every pull request and every
push to `main`. No path filters in v1: docs-only changes run CI too, it
is cheap and it keeps the habit honest.

Jobs:

- **test**: matrix over Python 3.10, 3.11, 3.12, 3.13 on
  `ubuntu-latest`. Steps: checkout, setup-python, `python -m compileall`
  over the repo, then the full test suite with the standard library
  runner (`python -m unittest discover -s tests -v`) unless the suite
  has adopted pytest, in which case pytest is a CI-only dependency,
  installed in the workflow, never a runtime dependency.
- **lint**: `ruff check` and `ruff format --check` on one Python
  version. Ruff is CI-only tooling: pinned in the workflow, not in any
  runtime requirement, and the shipped code stays standard-library
  only. If ruff proves unavailable or noisy, `compileall` plus the
  test suite is the floor, and dropping ruff is a spec change Carl
  approves, not a silent deletion.
- **macos-smoke**: Python 3.12 on `macos-latest`, test suite only. The
  destination's first platform is macOS; path handling and the 3.10
  floor note get exercised where they will actually run. Windows joins
  the matrix when Windows support is claimed, not before.

All jobs must pass. A red job on `main` is a stop-the-line event: the
next PR fixes it or reverts the cause, features wait.

## 2. What CI runs

- Every acceptance test in `acceptance.md` marked **A** (automatable)
  is implemented as a named test in `tests/`, mapped by number in the
  test name or docstring (for example `test_acceptance_17_secret_canaries`),
  so Pip's independent validation can read coverage off the suite
  instead of trusting claims. Manual (**M**) tests are listed in the
  PR template checklist, not faked in CI.
- The zero-token tests (acceptance 31 to 34) run in CI like everything
  else: scheduled backup against a fixture home and a localhost
  destination, with agent invocation mocked or asserted absent by
  design (no agent process, no LLM client imports in the scripts).
- Test fixtures are synthetic: fake Muse home, canary secrets with fake
  values, temp storage roots. Nothing personal, no real tokens, no
  real snapshot data, ever, in the repo or in CI artifacts. CI needs
  no secrets and no tailnet: destination under test binds localhost.

## 3. Pull request discipline

- All changes land by PR, including Gromit's and Pip's. No direct
  pushes to `main` once branch protection is on.
- Branch protection on `main` (owner enables in GitHub settings; the
  spec states the expectation): PR required, CI status checks required
  and green to merge, branch up to date before merge, force pushes and
  deletions blocked. One approving review where the platform allows it
  without deadlocking a two-agent workflow: Carl approves, or Pip
  approves Gromit's PRs against the specs. Gromit never merges his own
  unreviewed work once protection is on.
- Every PR that adds or changes behaviour adds or updates tests in the
  same PR. "Tests later" is how the suite rots; the acceptance mapping
  above makes gaps visible in review.
- PR description states: what changed, which spec section it
  implements, which acceptance tests cover it, and anything invented
  beyond the specs (per `spec.md` section 8).

## 4. CD, such as it is in v1

There is no deployment target: the destination runs on the owner's
machine and the skill on the Muse VM, both from a repo clone. So CD in
v1 means release hygiene, not servers:

- Version tags (`v0.1.0`, semver) on `main` when a milestone is proven
  end to end, with a short changelog entry. The skill and destination
  report their version; manifests record `skill_version`.
- Later, when packaging is decided (Carl parked it until v1 is tested),
  a release workflow may attach built artifacts to tags. Until then,
  "deploy" is `git pull` on each side, and the destination skill
  (see `destination-skill.md`) is how an agent performs it safely.
- Flipping the repo public is a deliberate Carl decision, preceded by
  a history scrub check: no personal data, no tokens, no snapshot
  fragments in any commit.
