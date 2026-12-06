VERDICT: APPROVE

Review of chrisflav/kompass#424 at 20dded5f (base release/2.0, backport of #399). Independent reviewer.

## What was verified
- **No pwn request is left on release/2.0.** `build-fork.yml` (pull_request_target, write token, `secrets: inherit`, checked out the fork's head) is deleted, and `build-docs.yml` moves from `pull_request_target` to `pull_request`. No workflow on the PR head uses `pull_request_target` or `workflow_run`. The only hit in `build-internal.yml` is a comment. Because `pull_request_target` runs the *base* branch's workflow file, this backport is what actually closes the hole for PRs into release/2.0. #399 on main did not cover them.
- **The fork path is read-only and gets no secrets.** `build-internal.yml:66-78`: `build-fork` sets `permissions: contents: read` and has no `secrets: inherit`. The shared job dropped its own `permissions` block, so it takes the caller's permissions. Every step that writes is gated on `inputs.publish`: GHCR login, the PR comment, the app tag/push, `push:` for nginx and spa, and the awaiting-deployment dispatch. I checked the log of the real run of this PR (job 146125488094, a fork PR from chrisflav-agents): `GITHUB_TOKEN Permissions: Contents: read, Metadata: read` and `Secret source: None`. Login, comment and push steps were skipped.
- **Fork PRs get the full backend suite.** That same run built the image and ran `make test-only`: 1461 tests on MySQL. The 100% coverage gate also applies. Before this PR, fork PRs into release/2.0 got no backend run at all (#422's head 3334d3fd shows `build: skipped` and no fork build).
- **Docs deploy is internal-only.** The `deploy` job needs `docs` and is limited to `push || head.repo == repository`. It only downloads the HTML artifact and never checks out PR code.
- **Publishing is unchanged.** The triggers (`push: branches [main], tags ['v*']`) are untouched. A `v2.0.x` tag still runs `build` with `publish` defaulting to true, gets the tag-named image, and `latest=false`. Pushes to release/2.0 did not build or publish before this PR and still don't. That gap is pre-existing, not a regression, but the task brief assumes otherwise (see N2).
- **Required check names are preserved.** The fork job is named `build`, which produces the check `build / build`, and the skipped internal job shows as `build`. Both appear on this PR's check runs.
- **Injection and cache.** Values interpolated into shell (`head.repo.full_name`, `event_name`) are GitHub-restricted names. `head_ref` and `pr_number` only reach steps that are skipped when `publish=false`. GHA cache writes from a fork run are scoped to `refs/pull/N/merge`, so they can't poison main or release/2.0.
- `actionlint` v1.7.7 reports no issues in `.github/workflows/*.yml`. The diff against main is only the intentionally unported #400 (buildcache), #401 (version stamping) and `test:coverage` changes. `ci.rst` is accurate for 2.0.

## The failed check: `build / build` — pre-existing, not caused by this PR
`ERROR: test_group_checklist (members.tests.tex_injection.DocumentInjectionApiTestCase)` fails with `MySQLdb.DataError: (1406, "Data too long for column 'ticket_no'")` at `jdav_web/members/tests/tex_injection.py:258-259`. The cause: the test sets `ticket_no` (`CharField(max_length=20)`) to `\immediate\write18{touch <marker path>}`, which is far longer than 20 characters. The test came from #422, which was only run locally on sqlite. sqlite doesn't enforce varchar length, and the fork PR #422 never got a CI backend run.

This PR changes no Python (`git diff e146b8ff..20dded5f -- jdav_web` is empty). It is the first run of the backend suite on release/2.0 since #422, so it *surfaces* the bug; it does not cause it. Everything else passed: 1460 ok, 2 skipped.

## Blocking
None.

## Non-blocking
- **N1: release/2.0 will be red after merge until the test is fixed.** Follow-up PR: give `ticket_no` a payload of ≤20 characters in `test_group_checklist`, for example `r"\input{/etc/pas}"`. Note that `Member.ticket_no` TeX output keeps digits only (`member.py:218`), so a short payload still exercises the path. A plain fork push re-runs this check, so it could also be folded in here.
- **N2: the same hole is still open on other branches (outside this PR's scope).** `rest-api`, `cm-finance-refactor`, `feat/finance-*` (4 branches), `feat/ludwigsburg-ruleset` and `fix/finance-flow-draft` still carry `build-fork.yml`, and most also have `build-docs.yml` on `pull_request_target`. A fork PR *targeting* any of them runs fork code with write access and secrets. Delete or rebase those workflows, or set "Require approval for all outside collaborators".
- **N3: pushes to release/2.0 don't build or publish.** This is pre-existing. If branch images are wanted, add `release/**` to `push.branches`; the metadata `type=ref,event=branch` would tag them `release-2.0`.
- **N4: `check-deployment.yml` (pre-existing).** On a fork PR labelled `awaiting-deployment` it gets a read-only token and its dispatch fails. That is harmless, but it is noise.
