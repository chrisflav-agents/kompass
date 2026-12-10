Third of three stacked PRs for the audit trail (taxis #676): #488 core → #489 reads → **#490 API, SPA and admin log import**. It contains the commits of both. It adds the read-only API, the *Protokoll* page, the *Verlauf* tabs, and the import of the Django admin's history. It is planned for 3.0, after v2.2.0 is tagged.

The trail stores no data values (see #488 for what each entry kind stores). The API and the import follow the same rule.

## API

- **`GET /api/audit/entries`** returns the whole trail, newest first, to **auditors only** (403 otherwise). Auditors are superusers and holders of `audit.view_auditentry`, which no default group has.
  - Filters: `model`, `object_id`, `actor`, `action`, `kind`, `request_id`, `since`, `until`.
- **`GET /api/audit/history/{model}/{object_id}`** returns the *Verlauf* of one member (registrations included), excursion, statement or message. Who may see it is decided in one place, `audit/permissions.py` (`may_view_history`):
  - auditors see everything, reads included;
  - whoever may change the object sees its changes and events. This reuses the edit endpoints' guards. For statements it also counts the processing stages, and for messages it still counts after sending;
  - everyone else gets 403, and an unknown object 404.
- **`GET /api/audit/actions`** returns the German labels of actions and events.
- No route changes or deletes an entry. A test checks this.

### `view_history` and what a non-auditor sees

- **`view_history`.** The member, excursion, statement and message details carry a `permissions.view_history` flag, computed by the same `may_view_history`. `MeOut.capabilities.view_audit` says whether the user is an auditor. The SPA shows the tab and the page by these flags only.
- **Not for editors:** reads, IPs, user agents, clients, paths and request ids. These are blanked for a viewer who is not an auditor.
- **Allowlisted `data` keys.** Only `fields`, `relations`, `inlines`, `rows`, `proxy`, `field`, `added`, `removed`, `reason` and `count` are returned (`audit.api.HISTORY_KEYS`). Any other key, today or added later, reaches auditors only.
- **Field hiding.** `contrib/api/field_permissions.py` is the one table both for hiding fields in the API's schemas and for filtering the Verlauf.
  - The name of a field the viewer may not see is removed from `fields`.
  - An entry that changed only hidden fields is left out, and so is an m2m event or relation on a hidden field.
- `field_labels` give the changed fields' `verbose_name`s in the request's language. Objects are named by `model` + `object_id`.

### Paging (keyset)

- A page is `limit` entries (at most 200), ordered by `-id`. There is a `more` flag and no count, because a count would scan the table.
- The next page is asked for with **`before_id`**. Each page returns **`next_before_id`**: the last row the server *looked at*. That can be older than the last entry shown, because entries the viewer may not see were left out.
- So a Verlauf page can come back **empty with `more: true`** when every entry on it was hidden. The next request still moves past those rows.
- `offset` remains for the first 1000 entries only (`MAX_OFFSET`). A larger or negative offset is refused with 422.

## The admin log import (`audit.0002_import_admin_log`)

Every `django_admin_log` row becomes a `write` entry with **`client = "admin"`**, filed under its concrete model, so an object's history reaches back before the trail and survives the admin's removal.

- It runs once: rows of the client `admin` already present mean it has run. It runs in one transaction (MySQL runs migrations without one). If the admin's models are gone, there is nothing to import. The reverse migration removes the imported rows.
- Each row keeps who, when, which object, and the names of the changed fields:
  - **Changed fields.** The admin's `change_message` (`[{"changed": {"fields": ["E-Mail", "Vorname"]}}]`) names fields by their labels. These are mapped back to field names (`{"fields": ["email", "prename"]}`) through the model's `verbose_name`s, in German and English. A label that is no model field (a form-only field) is dropped.
  - **Inline objects** added, changed or deleted keep only the related model: `{"inlines": [{"action": "added", "model": "members.emergencycontact"}]}`.
  - **Not kept:** the admin's `object_repr`, an inline's name or description, and a `change_message` that is not this JSON (a custom text).
- **Never pruned.** `prune_audit_log` leaves `write` entries of the client `admin` alone, whatever their age. With `retention_days = 365`, the first nightly prune would otherwise have deleted everything but the last year of the imported history. That history is all there is of an object's past before the trail. No live entry has the client `admin`: live clients are `session`, `token:…`, `oauth:…` or a task name.
- The import was `0005`. After #488's migrations were squashed into `0001_initial`, it is `0002`.

## SPA

- **Protokoll page** at `/kompass/protokoll`, shown by `view_audit`. It has a table, filters, request-id links that filter by that request, and "Ältere laden".
- **Verlauf tab** on member, excursion, statement and message pages, shown by `view_history`. A 403 shows a short message inside the tab.
- "Ältere laden" pages by the server's `next_before_id`, not by the oldest entry shown. A page that is empty with `more: true` offers "Ältere laden", not "Keine Einträge.".

## Tests

- `audit/tests/browsing.py`:
  - filters and paging: `offset=1000` answers 200, and `1001`, `10**9` and `-1` answer 422;
  - the auditor / editor / outsider split, unknown objects, and the statement and message guards;
  - only the allowlisted keys reach an editor;
  - a page of hidden entries comes back empty with `more: true` and `next_before_id`, and the next page shows the older visible entry.
- `ImportAdminLogTestCase`:
  - a German `change_message` with changed field labels (one form-only), and an emergency contact added, deleted and changed with personal names. It asserts exactly `{"fields": ["prename", "email"], "inlines": [...]}`, and `assertNotStored` checks that no name is in any column;
  - non-JSON messages, the proxy model, a model that is gone, running twice, the reverse migration, and running without the admin.
- `audit/tests/pruning.py`, new `test_imported_admin_history_is_kept`: a write of the client `admin` from 4000 days ago survives the prune, and a `session` write of the same age is deleted.
- SPA: the Protokoll and Verlauf paging tests check that the second request uses the server's cursor. The Verlauf tab offers older entries for `{items: [], more: true}`.

## Checks run

- **Backend, full suite on this head** (contains #488 and #489): **3162 tests OK, coverage 100 %**, SQLite `--parallel 6`.
- `pre-commit run --all-files`, `makemigrations --check`, `makemessages` and the OpenAPI export are clean.
- Frontend: unchanged since the last full run (`tsc --noEmit` clean, `vitest run` 1853 tests OK). This round touched no frontend file.
- Current main (`20d9ae74`, up to #491) is merged in through #488 and #489, with normal merges.

**CHANGELOG.** The entry notes that the imported history is never pruned. The "Audit trail" entries stay under *Unreleased*. They move to a 3.0 section once v2.2.0 is tagged, which it isn't yet (the latest tag is v2.1.0).

🤖 Generated with [Claude Code](https://claude.com/claude-code)
