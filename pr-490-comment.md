Finished for the 3.0 merge (head `d003620c`):

- **The imported admin history is never pruned.** `prune_audit_log` leaves `write` entries of the client `admin` alone. With `retention_days = 365`, the first night would otherwise have deleted all but the last year of it. New test: `test_imported_admin_history_is_kept`. `audit.rst` and the CHANGELOG say so.
- The import is now `audit.0002_import_admin_log`, after #488's squashed `0001_initial`.
- Full backend suite on this head: **3162 tests OK, coverage 100 %** (SQLite, `--parallel 6`). `pre-commit`, `makemigrations --check` and `makemessages` are clean.
- v2.2.0 isn't tagged yet, so the CHANGELOG stays under *Unreleased*.
- The description is rewritten: keyset paging, `view_history` and field hiding, and the import. The proxy refuses `PATCH pulls/490`, so it couldn't be posted.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
