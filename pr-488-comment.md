Finished for the 3.0 merge (head `a752b643`):

- `delivery.suspended` stores only `{"reason": …}`. The bounce status is gone, and the test asserts that `5.1.1` is in no column.
- `audit` migrations 0001–0004 are squashed into one `0001_initial` (table in its final shape, plus the prune schedule). 0003/0004 only cleaned up data no released install had. #490's import is now `0002_import_admin_log`.
- CI's `check-translations` was already green (the stale `"Object"` msgid was dropped last round). `makemessages` is clean on all three heads.
- v2.2.0 isn't tagged yet (the latest tag is v2.1.0), so the CHANGELOG "Audit trail" entries stay under *Unreleased*.
- The description is rewritten. The proxy refuses `PATCH pulls/488`, so it couldn't be posted.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
