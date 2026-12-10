First of three stacked PRs for the project-wide audit trail (taxis #676): **#488 core** → #489 reads → #490 API, SPA and admin log import. This one adds the table, the capture of every write, the domain events and retention. It is planned for 3.0, after v2.2.0 is tagged.

The trail stores **no data values**. An entry says who did it, when, to which object (model + id), what happened (an action or a named event), and the *names* of the fields that changed.

## What an entry holds

There is one append-only table, `audit_auditentry`. Each row has:

- `kind` (`write`, `read` or `event`) and `action`.
- The object as `model` (`app_label.model_name`) and `object_id`. This is always the concrete model, also for proxies: `LoginDatum` is stored as `auth.user`, `StatementSubmitted` as `finance.statement`, and the proxy's name goes into `data.proxy`.
  - No column names the object. `str(instance)` can be a member's name, an e-mail address, a token's or second factor's name, or a registration password, so there is no `object_repr`.
- The actor: a user (`actor` plus `actor_label`, the user name at the time), or `task:<name>`, `command:<name>` or `system`. `actor` has no database constraint, so deleting an account leaves its history unchanged.
- `client`: `session`, `oauth:<client id>` or `token:<id>`. For a Celery task started from a request, it is the task.
- The client IP (`contrib.ratelimit.client_ip`, behind `NUM_PROXIES` trusted proxies), the user agent, and the endpoint (method + path; #489 replaces secret path parameters with `***`).
- A `request_id` shared by all entries of one request, task run or command run. It is also sent as the `X-Request-ID` response header.
- `data` (JSON): field names, ids, counts and reasons. Never values.

### What each kind stores in `data`

- **`write`** (`create`, `update`, `delete`, `bulk_update`):
  - `update`: `{"fields": ["email", "prename"]}`. Saving without a change records nothing.
  - `create` and `delete`: nothing.
  - m2m changes: an `update` with `{"relations": {"field": "groups", "added": [3, 7]}}` (or `removed`). m2m changes that are events of their own, such as group membership and permissions, are recorded as those events, with the same `field` / `added` / `removed` keys.
  - `QuerySet.update()` above 10 000 rows: one `bulk_update` with the field names and `rows`.
- **`event`**: a named domain event (below), with ids, counts and a `reason` where there is one.
- **`read`**: added in #489.

## Writes

Every create, update and delete of every model is recorded: through the API, the remaining Django views, the admin, Celery tasks, management commands and signal handlers.

- **Updates.** `post_init` keeps a copy of the loaded row (`dict.copy`, no query). `post_save` compares the saved row with that copy.
- **`QuerySet.update()`** selects the affected primary keys first (one query per call) and records one `update` per object, `SET_NULL` cascades included. `bulk_update` and `bulk_create` are recorded per object.
- **Left out:** sessions, content types, permissions, beat schedule rows, OAuth tokens and grants, `DeliveryAttempt`, a change to `last_login` alone, and the second-factor counters. More models can be left out with `[audit] excluded_models`.

## Domain events

The registry is `audit/events.py` (42 events, German labels). An unknown event name raises an error. The events cover:

- echo; registration and its confirmation; unsubscribing;
- account invitation and password reset;
- the waiting list and invitations;
- sign-in, sign-out and failed sign-in (password, second factor, passkey);
- password set and changed; second factor added, removed and reset;
- personal access tokens; OAuth authorisations and tokens;
- group and permission changes, also from the group side;
- message sent; delivery suspended and reactivated;
- statement submitted, signed, paid out, rejected and reopened.

Personal values are never stored. In particular:

- `auth.login_failed` keeps no user name. The name that was tried may be an e-mail address, or a password typed into the wrong field. A failed second factor does name the account, because the account is known at that point.
- **`delivery.suspended` stores only the reason**: `{"reason": "bounces"}` or `{"reason": "manual"}`. The bounce's SMTP status is no longer stored. It said something about the recipient's mailbox, and `MailDeliveryState.last_bounce_status` already keeps it where the mailer needs it.

## How entries are written

- Entries are collected per scope (a request, a Celery task run, a management command run) and written with **one bulk insert** when the scope ends. A long command writes every 1000 entries. A request that recorded nothing writes nothing.
- Writes are collected through `transaction.on_commit`, so a write that was rolled back leaves no entry. Failed attempts, such as a refused sign-in, are kept anyway.
- A failing insert is logged and never breaks the request.
- A Celery task queued from a request carries that request's user and request id.

## Retention and access

- Entries are kept for `[audit] retention_days` (365). Reads (#489) are kept for `read_retention_days` (90). 0 keeps them for good.
- The nightly beat task `audit.tasks.prune_audit_log` (4:15) deletes old entries in batches of 5000. The migration creates the schedule.
- The only permission is `audit.view_auditentry`, and no default group has it. `AuditEntry.save()` on an existing row and `delete()` raise an error.

## Migration

There is a single migration, **`audit.0001_initial`**. It creates the table in its final shape (no `object_repr`, the index on `(actor, timestamp)` instead of one on `actor`) and the nightly prune schedule.

The four migrations this branch had before were squashed into it. Two of them, `0003_field_names_only` and `0004_no_object_repr`, only cleaned up rows written by earlier versions of this branch, which no released install ever had. Their tests went with them. #490's admin log import is now `0002_import_admin_log`.

## Tests

- `audit/tests` covers capture, scopes, every event, retention and the schedule migration.
- `AuditTestMixin.assertNotStored(entry, *values)` checks that a value appears in no column of the stored entry. It is used for:
  - deletes of a registration password, a group registration password, a `MailDeliveryState`, an `OIDCAccount` and a member;
  - `auth.two_factor_added` (the factor's name) and `auth.token_created` (the token's name);
  - `delivery.suspended` (the address, and now also the bounce status `5.1.1`);
  - the failed sign-in with `eva@example.org`;
  - a deleted group's name.
- The full suite ran on the top of the stack (#490's head, which contains this branch): **3162 tests OK, coverage 100 %**, SQLite `--parallel 6`. `pre-commit run --all-files`, `makemigrations --check` and `makemessages` are clean.
- Current main (`20d9ae74`, up to #491) is merged in with normal merges.

**Performance.** Write routes do one or two more queries per call, never per row: an `m2m_changed` receiver makes `set()`/`add()` select first, and audited deletes are not fast deletes. With #489 on top, reads are measured there.

**Analysis report.** Nothing in it concerns this change.

**CHANGELOG.** The "Audit trail" entries stay under *Unreleased*. They move to a 3.0 section once v2.2.0 is tagged, which it isn't yet (the latest tag is v2.1.0).

🤖 Generated with [Claude Code](https://claude.com/claude-code)
