VERDICT: APPROVE

Independent review of chrisflav/kompass#421 "fix(finance): refunded stays editable until the statement is paid out" at head 6891aa958bf31f0e1314403fedcf011929eec2f3.

## Blocking findings

None.

## What I checked

- **Backend** (`jdav_web/finance/api/router.py:116` and `:151-180`): `SUBMITTED_BILL_FIELDS = {"costs_covered", "refunded"}`. `refunded` is removed from the `current` map, so it is the only field newly allowed on a submitted statement.
  - Authorization is unchanged. `_authorize_bill_change` (`:106-109`) still requires `change_obj_statement`, plus `process_statementsubmitted` once the statement is submitted. That is the same set of callers who may set `costs_covered`, so it matches the maintainer's decision.
  - Confirmed statements: the `statement.confirmed` check returns 422 before any field check, so `refunded` is refused there.
  - Draft behaviour is unchanged (the early return).
  - Nothing else was loosened:
    - `short_description`, `explanation`, `amount` and `paid_by` are still refused on submitted statements.
    - Bill create and proof upload are still refused by `_guard_statement_draft`.
    - The per-bill authorization still goes through the bill's own statement.
    - `refunded: null` is dropped by `_normalized_bill_data`, so it cannot write NULL.
    - `refunded` has no model or business-logic side effects. It is not used in totals, transactions or `is_valid`.
- **Tests** (`jdav_web/finance/api/tests.py`):
  - allowed: the finance officer gets 200 on a submitted statement;
  - refused on confirmed: 422, and the value is unchanged;
  - non-finance refused: the author, and a `change_global_statement` user without `process_statementsubmitted`, both get 403;
  - the existing frozen-fields test still covers the other four fields.
  These cases are meaningful.
- **SPA**:
  - `Bills.tsx`: on a submitted statement only the changed `costs_covered`/`refunded` are sent. The `refunded` row is editable when `!submitted || mayCover`. `mayEdit` already hides "Bearbeiten" on confirmed statements.
  - `StatementReview.tsx`: a per-bill "Ausgezahlt" checkbox sends `{refunded}` only. It is hidden when `statement.confirmed`. The optimistic update merges `vars.change`, and errors trigger a refetch.
  - The tests cover "sends only refunded", "sends only costs_covered", and "no toggle on confirmed".
- **Runs**: CI is green (pre-commit, check-frontend, check-translations, check-source, docs, build). Locally:
  - `manage.py test finance --parallel 6`: 552 tests, OK;
  - `vitest run src/features/finance`: 193 tests, OK;
  - `npm run typecheck`: clean.

## Non-blocking

1. **The admin and the API now diverge.** `BillOnSubmittedStatementInline` (finance/admin.py) still makes `refunded` read-only on submitted statements, while the API now allows it. This is intended per the maintainer decision, but the code no longer matches the "admin is the reference" convention. Either mirror it in the inline's readonly fields or note the deliberate exception. The `_guard_bill_fields` docstring partly does that already.
2. **`Bills.tsx:389-394` can send an empty PATCH.** Saving on a submitted statement without changing anything sends `{}`. It is harmless (200, no-op), but the save could be skipped client-side.
3. **Wording.** The per-bill checkbox "Ausgezahlt" (translation of `Refunded`) sits next to the statement stage "Auszahlen", whose readout shows "ausgezahlt". Bill-level "ausgezahlt" and statement-level "ausgezahlt" may confuse reviewers. "Erstattet" might be clearer, but that would change the existing msgstr, so it is out of scope.
4. **Possible extra test.** A PATCH with `refunded` changed together with a frozen field on a submitted statement should give 422 and change neither field. The current code already behaves this way, since the guard runs before any write.
