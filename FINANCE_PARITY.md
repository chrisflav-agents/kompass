# Finance parity for Heidelberg: v2.0.1 → `main` → PR #361

*Analysis only. No project code was changed. Written 2026-12-06.*

- **Compared:** tag `v2.0.1` (`96ebb2b3`, what Heidelberg runs), `release/2.0` head (`e146b8ff` = v2.0.3 + #422), `main` (`249fe38b`), and PR #361 head (`bb5ef099`, merge base `839fe2b5`).
- **#361 is not rebased:** `main` is 60 commits ahead of its merge base.
- **Heidelberg's config:** the stock defaults in `jdav_web/jdav_web/settings/local.py`:
  - `allowance_per_day=22`, `max_night_cost=11`, `aid_per_km_train=0.15`, `aid_per_km_car=0.10`, `org_fee=10`, `LJP contribution_per_day=25`
  - **`LJP tax=0`**

## 0. Verdict

**What does not change.** For new and draft statements under the default config, every payout figure stays the same to the cent: allowance, subsidies, org fee, LJP, totals, transaction recipients and reference texts. One exception, **S1** below, is a 1 ct LJP rounding change. The workflow is unchanged too: there are no new mandatory steps, and the single default "Freigabe" signature is recorded when the treasurer clicks confirm. v2.0.2 and v2.0.3 contain **no finance changes**. The `release/2.0` head adds only LaTeX escaping (#422), which changes no numbers.

**What does change.** The list is **not empty**. There are four semantic changes that affect Heidelberg, plus two more in #361:

| # | Where | Change | Affects Heidelberg? | Size |
|---|---|---|---|---|
| S1 | main | LJP contribution capped at "90 % of costs" with `LJP_TAX=0`: exact half cents now round **down** (Decimal `ROUND_HALF_DOWN`). v2.0.1 rounded the float representation, which usually came out **up**. | yes (default tax 0) | −0.01 € on about 6 % of LJP claims where the 90 % cap applies |
| S2 | main | Statements **paid before the upgrade** are stored by migration 0016 as `legacy` obligations without a category. `total_allowance`, `total_subsidies`, `total_org_fee`, `paid_ljp_contributions`, `total_staff` and `total_theoretic` then read **0.00**. This shows up in re-rendered summary PDFs, the LJP proof, the seminar report and the Excel export. | yes (all historic paid statements) | display/report only; stored transactions untouched |
| S3 | main | **Submitted** statements are now frozen at submit. v2.0.1 recalculated them live until payout, so excursion edits or participant ages changed the result; main does not. | yes, only if data is edited after submit | behaviour |
| S4 | main | The rates bind when a statement is **created** (existing statements: at migration 0016). v2.0.1 bound them at submit. Also: a draft that v2.0.1 *rejected* keeps its stale `settings_snapshot`, and 0016 pins it to those numbers. | only if Heidelberg changes a rate | behaviour |
| S5 | main | If no `Member` holds `finance.process_statementsubmitted` (e.g. the treasurers are superusers without a linked Member), the Freigabe step has no eligible signer and **confirm fails**. v2.0.1 confirmed fine. | only with that permission setup | blocker |
| S6 | #361 | Stale or invalid answers now make the evaluation **error out and settle nothing**, instead of paying anyway. Example: `allowance_to` lists more leaders than `approved_staff_count` admits; v2.0.1 and main compute 330.00, #361 computes 0.00 with an error. The same applies to a `subsidy_to` who is no longer a leader. v2.0.1 also refused to *confirm* the over-limit case (invalid allowance), so the money outcome is the same. What changes is the displayed total and that signing is blocked. | yes, edge case | behaviour |
| S7 | #361 | Users holding `process_statementsubmitted` now see every submitted statement in the list and detail views. | only custom permission setups | visibility |

**Migration safety:**
- **No migration v2.0.1 → main → #361 rewrites a stored amount.** Transactions, bills, `night_cost` and `settings_snapshot` keep their values; see Appendix C.
- **Confirmed/paid statements** keep their transactions exactly and are never re-evaluated. Their *derived display figures* are wrong, though (S2).
- **Submitted statements** are re-evaluated under the engine using their own snapshot. They differ from v2.0.1 only through S1, in which case their already generated transactions show a mismatch and must be regenerated. The difference is visible, not silent.

## 1. How each claim was checked

- **Diffs:** `git diff v2.0.1 upstream/main -- jdav_web/finance …` (107 files, +21.7k lines) and `git diff 839fe2b5 bb5ef099` (#361's own changes). File:line references are given in the appendices.
- **Ran on main:** `finance.tests.parity` and `finance.api.tests_parity` → **16 tests, OK**.
- **Ran on #361:** `parity`, `quantities`, `payout`, `refreeze`, `override`, `api.tests_parity` and the proposed scenarios below → 103 tests. All existing tests pass; the only 2 failures are the proposed scenarios exposing S1 and S6.
- **Setup:** SQLite with `.agent/config`, Python 3.13 via `uv sync`.

## 2. The existing parity suite (`finance/tests/parity.py`)

**What it proves.** The `legacy` class reproduces `Statement` properties at `35cbf87`. I checked it against v2.0.1: `git diff 35cbf87 v2.0.1 -- finance/models.py` differs only in a `help_text`. `members/models` and `cvt_to_decimal` are unchanged as well, so **`legacy` is a faithful copy of v2.0.1's arithmetic.** Over 16 scenarios it pins five aggregates (allowance, subsidies, org fee, LJP, total), the `transaction_issues` targets and the generated transactions. It also checks that a submitted statement is settled against its own snapshot, under:
- `HEIDELBERG_PARAMETERS`: no differences allowed
- `AWKWARD_PARAMETERS`: the documented 1 ct and float-tail differences

**What it misses:**
1. **`HEIDELBERG_PARAMETERS` is not the stock config.** It sets `LJP_TAX = 0.2`, while the default is `0` (`settings/local.py:35`, both versions). With tax 0.2 the factor is 0.72, and `0.72·c` cents can never be a half cent. With tax 0 the factor 0.9 lands on a half cent whenever the base ends in 5 ct. **This is exactly why S1 went unnoticed.**
2. **Migrated data is not covered.** There is no scenario for statements paid before the upgrade, whose derived totals read 0 (S2). The suite builds every statement fresh on the engine.
3. **Time-related behaviour is not covered:**
   - a rate change between create and submit (S4)
   - excursion edits after submit (S3)
   - a draft carrying a stale snapshot from a v2.0.1 reject
4. **Some inputs are not covered:**
   - `allowance_to` beyond `approved_staff_count` (S6)
   - members without a birth date
   - trips starting or ending near midnight (both versions read UTC day/hour)
5. **Display figures are not pinned.** `allowance_per_yl`, `nights_per_yl`, `transportation_per_yl` and `theoretical_total_staff` are not compared, although they still compute live and feed the PDFs.
6. **The proposed scenarios below were run on both sides:**
   - main: LJP at 90 % with tax 0 → **72.05 → 72.04** (S1)
   - #361: the same, plus "more leaders claim than the ratio admits" → **330.00 → 0.00** (S6)
   - snapshot of a submitted statement under changed settings: unchanged on both

### Proposed additional scenarios (run, but not committed)

```python
# finance/tests/parity_extra.py — reuses the helpers of finance/tests/parity.py
from decimal import Decimal
from django.test import TestCase, override_settings
from finance.tests.parity import (HEIDELBERG_PARAMETERS, SCENARIOS, Scenario, Trip,
                                  build, legacy, with_parameters)
from members.models import FAHRGEMEINSCHAFT_ANREISE, LJPProposal

#: What a deployment without an [LJP] tax entry runs with (settings.LJP_TAX defaults to 0).
STOCK_PARAMETERS = {**HEIDELBERG_PARAMETERS, "LJP_TAX": 0}

EXTRA_SCENARIOS = (
    # S1: 0.9 × 80.05 = 72.045 → v2.0.1 72.05, main 72.04
    Scenario(name="LJP at 90 % of costs ending in five cents, no tax",
             trip=Trip(nights=3, kilometers=120, leaders=2,
                       participant_ages=(14, 15, 16, 17, 18, 19, 20, 21, 22),
                       ljp_goal=LJPProposal.LJP_PARTICIPATION, interventions=(6.0, 6.0, 6.0)),
             bills=(("Material", "80.05", False, True),), ljp=True),
    Scenario(name="LJP at 90 % of staff + costs, odd kilometres by car",
             trip=Trip(nights=2, kilometers=333, approach=FAHRGEMEINSCHAFT_ANREISE, leaders=2,
                       participant_ages=(14, 15, 16, 17, 18, 19, 20, 21, 22),
                       ljp_goal=LJPProposal.LJP_ENVIRONMENT, interventions=(6.0, 6.0, 6.0)),
             bills=(("Hütte", "101.15", False, True),), night_cost="10.45",
             subsidy=True, allowance_to=1, ljp=True),
    # S6 on #361: 330.00 → 0.00 with an evaluation error
    Scenario(name="more leaders claim than the ratio admits",
             trip=Trip(nights=2, kilometers=95, leaders=5, participant_ages=(14, 15, 16)),
             night_cost="11.00", allowance_to=5, subsidy=True),
    Scenario(name="uncovered bill without payer and a covered bill",
             trip=Trip(nights=1, leaders=1, participant_ages=(14, 15, 16, 17, 18)),
             bills=(("Bus", "12.35", True, True), ("Snack", "3.33", False, False)), allowance_to=1),
)

class ExtraParityTestCase(TestCase):
    def _moved(self, parameters, scenarios):
        moved = []
        with override_settings(**parameters):
            with_parameters(parameters)
            for scenario in scenarios:
                s = build(scenario)
                r = s.rule_result
                for name, before, after in (
                    ("allowance", legacy.total_allowance(s), r.total_of("allowance")),
                    ("subsidy", legacy.total_subsidies(s), r.total_of("subsidy")),
                    ("org_fee", legacy.total_org_fee(s), r.total_of("org_fee")),
                    ("ljp", legacy.paid_ljp_contributions(s), r.total_of("ljp")),
                    ("total", legacy.total(s), s.total),
                ):
                    if Decimal(str(before)) != Decimal(str(after)):
                        moved.append((scenario.name, name, str(before), str(after)))
                old = {m.pk: Decimal(str(a)) for m, a in legacy.targets(s).items() if a != 0}
                new = {i.member.pk: Decimal(str(i.target)) for i in s.transaction_issues}
                if old != new:
                    moved.append((scenario.name, "targets", old, new))
        return moved

    def test_the_stock_numbers_really_stock(self):          # fails on main: S1
        self.assertEqual(self._moved(STOCK_PARAMETERS, SCENARIOS + EXTRA_SCENARIOS), [])

    def test_extra_scenarios_under_the_suite_parameters(self):  # passes on main, fails on #361: S6
        self.assertEqual(self._moved(HEIDELBERG_PARAMETERS, EXTRA_SCENARIOS), [])

    def test_a_v201_snapshot_survives_a_settings_change(self):  # passes on both
        with override_settings(**STOCK_PARAMETERS):
            with_parameters(STOCK_PARAMETERS)
            s = build(EXTRA_SCENARIOS[1])
            s.submit(submitter=s.excursion.jugendleiter.first())
            before = legacy.total(s)
        with override_settings(**{**STOCK_PARAMETERS, "ALLOWANCE_PER_DAY": 30, "LJP_TAX": 0.5}):
            s.refresh_from_db()
            self.assertEqual(Decimal(str(before)), s.total)
```

Two more tests are worth writing; they are sketched only:
- **Migration parity for S2.** In `finance/tests/migrations.py`, migrate to `0013` and create a paid statement with allowance, subsidy and org fee and its transactions. Then migrate to the leaf and assert that `total_allowance`, `total_subsidies`, `total_org_fee`, `total_staff` and `total` equal the v2.0.1 values. **This currently fails** (S2).
- **S4.** Create a draft, change `ALLOWANCE_PER_DAY`, then submit, and assert which rate is used. This documents the new binding-at-creation rule explicitly.

## 3. Migration path (v2.0.1 DB → main → #361)

- **0014:** help text only.
- **0015, 0017–0020, 0023–0025:** schema only.
- **0016:** imports the bundled Heidelberg ruleset with parameters taken from *settings at migration time*, then binds **every** statement to it. Snapshot keys win over settings. Paid statements get frozen `legacy` obligations, copied cent-exact from their transactions.
- **0021/0022:** move `night_cost`, `allowance_to`, `subsidy_to` and `ljp_to` into `inputs` without loss.
- **#361's 0026 and 0027:** add an empty `settlement_group` and `payout="self"`. They rewrite nothing and have no numbering conflict.

**Answers to the questions:**
- (a) Confirmed/paid statements: **amounts and transactions kept, never recomputed**. Derived display totals read 0 (S2).
- (b) Submitted statements: re-evaluated with their own snapshot. The same as v2.0.1 except the S1 cent.
- (c) Drafts: evaluated with the settings at migration time. Later `settings.toml` changes don't reach them (S4).
- (d) Reversing the migrations is only lossless directly after the upgrade.

## 4. #361 relative to main

- **Money is the same for Heidelberg.** `parity.py` is unchanged and green. Ludwigsburg lives in `deploy/ludwigsburg/rules` and is active only if `[finance] ruleset` points to it, so it cannot activate by accident.
- **Behaviour changes:** S6, S7, plus some smaller ones:
  - bulk bill deletes now recompute the statement
  - the validity message can change
  - the SPA route `/finance/statements/:id/approval` is removed
  - the API gains extra read-only fields
  - the changed Heidelberg source produces a new ruleset version on the next import; existing statements keep theirs
- **Merge conflicts with main (7 files).** Three would silently undo security work if resolved by taking #361's side:
  - `create_statement` in `api/router.py` (drops #410's `_bindable_excursion`)
  - `Statement.send_summary` in `models.py` (drops #419's `discard_render`)
  - `filter_statements_by_permissions` in `members/models/member.py` (drops main's deduplicating subquery)

  Details are in Appendix D.

## 5. Conclusion

**(a) Semantic changes affecting Heidelberg, with proposed fixes:**
- **S1 (LJP −1 ct).** Make the LJP rule round `ROUND_HALF_UP`, or compute the 90 % cap so it reproduces the old result. Alternatively accept it and document it in the changelog. The parity suite must use `LJP_TAX=0` as "stock".
- **S2 (legacy paid statements show 0).** In migration 0016, split legacy obligations into categories (allowance/subsidy/org_fee/ljp/bills) recomputed with the v2.0.1 formula against the snapshot and reconciled with the stored transactions. Alternatively, have the derived properties fall back to the v2.0.1 formula for statements that only have `legacy` rows.
- **S3/S4 (freeze points).** Document them. Optionally re-bind a draft to the current version on submit, and clear the stale snapshot on a v2.0.1 reject during 0016 (filter 0016's snapshot preference by status ≥ submitted, as its own docstring says).
- **S5.** Before upgrading, check that at least one *Member* holds `process_statementsubmitted`. Better: add an admin override, or fall back to staff users.
- **S6/S7 (#361).** Show a clear error in the UI; review the visibility widening.

**(b) Risks:**
- Historic LJP proofs and seminar reports regenerated after the upgrade show 0 € (S2).
- Submitted statements with an S1 half cent need their transactions regenerated.
- A wrong merge resolution of #361 would drop security fixes.
- Reversing migration 0016 deletes everything created after the upgrade.
- The analysis of the documents and the workflow is from reading code, not from rendered PDFs.

**(c) Follow-up PRs:**
1. `test(finance)`: stock-config parity (`LJP_TAX=0`) plus the extra scenarios above, and fix the `HEIDELBERG_PARAMETERS` comment.
2. `fix(finance)`: LJP rounding parity (S1).
3. `fix(finance/migrations)`: categorised legacy obligations, with a migration parity test (S2).
4. `fix(finance/migrations)`: 0016 honours the snapshot only for submitted/paid statements (S4 stale reject).
5. A migration guard (pre-upgrade management command) that, for every non-draft statement:
   - prints v2.0.1 totals against engine totals and aborts on mismatch
   - checks that an eligible Freigabe signer exists (S5)
6. Rebase #361 onto main, keeping #410, #419 and the deduplicating subquery, and add tests for 0026/0027.

---
The appendices below are the detailed working notes. They contain file:line references for v2.0.1, main and #361, plus examples. A few places say tests could not be run; the test runs in §1 and §2 settle those points.


# Appendix A: calculations

## A — Money calculations: v2.0.1 vs main (249fe38b)

Scope: everything that produces an amount of money for a statement. On the v2.0.1 side that is
`Statement` properties and methods (`v2.0.1:jdav_web/finance/models.py:186-765`) plus the
excursion helpers (`v2.0.1:jdav_web/members/models/excursion.py:182-360`). On the main side it is
the reference ruleset (`main:jdav_web/finance/rulesets/heidelberg/__init__.py`), the engine
(`main:jdav_web/finance/engine/{context,evaluation,statements}.py`), the readout properties that are
left (`main:jdav_web/finance/models.py:1030-1275`) and the migrations `0014`, `0016` and `0021`.

Method: I read both sides line by line. I re-implemented the v2.0.1 arithmetic exactly, float
round-trips included, and ran it against the real `HeidelbergRules.transfers()` from main, with no
DB (scripts in `/tmp/calc/cmp.py` and `/tmp/calc/scan*.py`, outside the repo). Results are quoted
below.

Default config (what Heidelberg runs): `main:jdav_web/jdav_web/settings/local.py:34-35,86-92`,
identical to `v2.0.1:…/local.py:34-35,83-89`. The values are `ALLOWANCE_PER_DAY=22`,
`MAX_NIGHT_COST=11`, `EXCURSION_ORG_FEE=10`, `AID_PER_KM_TRAIN=0.15`, `AID_PER_KM_CAR=0.10`,
`LJP_CONTRIBUTION_PER_DAY=25`, **`LJP_TAX=0`**. `deploy/config/settings.toml:34-37` sets the same
four finance values.

---

### 0. Where the numbers come from (parameters)

| | v2.0.1 | main |
|---|---|---|
| Draft | live `settings.X` via `float(getattr(settings,key,0))` (`v2.0.1:finance/models.py:196-199`) | `statement.ruleset_snapshot["params"]`, bound **at creation** (`main:finance/engine/statements.py:200-212`, `bind` at :270-284, called from `Statement.save` `main:finance/models.py:359-372`) |
| Submitted/confirmed | `settings_snapshot`, captured with `force=True` at `submit()` (`v2.0.1:…:234-239`), floats | same `ruleset_snapshot.params` (bound at creation). `settings_snapshot` is still written at submit (`main:finance/models.py:384`) but is **no longer read** for any statement that has `ruleset_snapshot.params`, which after `0016` is every statement |
| Type | float (`float(...)` twice) | `Decimal(str(value))` (`main:finance/engine/context.py:78-80`, `versions.py:145-166`) |
| Source of a version's params | – | `parameters_from_settings()` = `str(getattr(settings,key,0))` (`main:finance/engine/versions.py:105-120`). A new version is imported at container start, from the admin, or by an optional poll (`main:finance/tasks.py:1-50`). There are no hard-coded defaults in the ruleset; the defaults are the `settings/local.py` ones above |
| Migration of existing rows | `0013` backfilled the snapshot for status 1/2 | `0016` (`main:finance/migrations/0016_import_reference_ruleset.py`) binds **every** statement. Drafts get the settings as they are at migration time. Submitted/confirmed statements get their `settings_snapshot` values via `str(float)`, so 0.15 becomes "0.15" and nothing moves |

**Semantic change, affects Heidelberg only when it changes a setting.**
- A draft created before a settings change keeps the old numbers. In v2.0.1 it followed the live
  settings until submit and then froze the *submit-time* settings.
- Example: a draft is opened with 22 €/day, the operator sets `allowance_per_day=25` and restarts,
  then the draft is submitted for 2 leaders × 3 days. v2.0.1 pays 2×75.00 = 150.00. main pays
  2×66.00 = 132.00.
- The same holds for a statement that is re-opened (`main:finance/admin.py:352`,
  `api/router.py:536`). v2.0.1 went back to the live settings; main keeps the bound params.
- With the default, unchanged config, nothing differs.

`0014_alter_statement_night_cost` only changes `help_text`. It drops the
`%(max_cost)s` interpolation of `settings.MAX_NIGHT_COST` (`v2.0.1:finance/models.py:124-127`). It
has no effect on calculations. `night_cost` stays `DecimalField(5,2)` until `0021` moves it into
`inputs["night_cost"]` as text quantised to cents and `0022` drops the column.

### 1. Bills (total_bills, not covered, payer)

- v2.0.1 (`:509-530`): `total_bills` = Σ amount of `costs_covered` bills. `total_bills_not_covered`
  = Σ all − covered. `refunded` is never read.
- main: the same readouts are kept (`main:finance/models.py:1030-1051`). The rule emits one transfer
  SECTION→payer per covered bill (`rulesets/heidelberg/__init__.py:142-172`).
  - A covered bill with `paid_by=None` becomes a transfer SECTION→PARTICIPANTS plus an error string,
    so it still counts in `total`.
  - `refunded` is still not used, and `context._bills` does not copy it
    (`engine/context.py:134-152`).
- **Behaviour-preserving** for the amounts. The differences are in the error path:
  - v2.0.1 `generate_transactions` returned `False` *after* it had already saved the transactions
    of earlier bills (`:413-417`, a partial write). main refuses before writing anything
    (`main:finance/models.py:969-995`).
  - main also reports `UNRESOLVED` validity (`:652`), but only after `INVALID_TOTAL`, which fires
    first in both versions because the total includes the bill while no transaction exists.
  - main makes the submitted statement non-freezable while the error persists
    (`models.py:374-391`).

### 2. Allowance (Aufwandsentschädigung)

- v2.0.1: `allowance_per_yl = cvt_to_decimal(duration * float(ALLOWANCE_PER_DAY))` (`:552-557`).
  `total_allowance = allowance_per_yl * allowance_to.count()` (`:563-565`).
- main: `per_leader = cents(Decimal(duration) * params.ALLOWANCE_PER_DAY)`, with one transfer per
  member in `allowance_to` (`heidelberg/__init__.py:187-200`). `total_allowance` =
  `rule_result.total_of("allowance")` (`main:finance/models.py:1085-1088`).
- Neither side caps the amount by `real_staff_count`. All listed leaders are paid; over-claiming is
  only a validity/check failure (`allowance_to_valid`, v2.0.1 `:314-325` / main `:585-600`, plus
  the rule `Check` at `heidelberg/__init__.py:304-317`). Both sides allow at most
  `approved_staff_count` in the form (v2.0.1 `members/admin.py:1534`, main `Input(max=approved)`).
- Rounding: there is a float/Decimal difference only when `duration × rate` lands on an exact half
  cent. With 22 €/day there is no case. With e.g. 22.35 €/day there are 83 of 200 durations
  (0.5 d: old 11.18, new 11.17). With 12.345 €/day there are 40. These are non-default configs only.
- **Behaviour-preserving** for Heidelberg defaults; a 1 ct downward change for awkward rates.

### 3. Subsidies (Zuschuss: travel + nights)

- v2.0.1 (`:532-550, 571-584, 628-637`):
  - `euro_per_km` is TRAIN for Muskelkraft/ÖPNV and CAR otherwise.
  - `transportation_per_yl = cvt(km*float(rate))`.
  - `real_night_cost = min(night_cost, Decimal(float(MAX_NIGHT_COST)))`.
  - `nights_per_yl = night_count*real_night_cost`.
  - `total_subsidies = (transport+nights)*real_staff_count` if `subsidy_to`, else 0.
  - The product is **not rounded** at the end.
- main (`heidelberg/__init__.py:202-228`): `travel = cents(km*per_km)` and
  `per_night = min(night_cost, MAX_NIGHT_COST)`. The amount is
  `cents((travel + nights*per_night)*refinanced)`, with `refinanced = min(staff_count,
  approved_staff_count)` (`:185`). The approach map is in `engine/context.py:64-68`, and an unknown
  approach falls back to "car", matching the v2.0.1 `else`.
- Results:
  - Default (0.15/0.10/11): identical. 0.15×km and 0.10×km never produce a third decimal, and
    `Decimal(11.0)` is exact.
  - **Bug fix (non-default):** when `MAX_NIGHT_COST` is not representable as a float, the v2.0.1
    subsidy had about 28 digits. Example: max 12.3, night 20, 3 nights, 2 leaders. v2.0.1 gives
    `113.8000000000000042632564146`, which is stored as 113.80 in `Transaction`. The comparisons
    then use the long value, so `total_valid` and `transaction_issues` can never match. main gives
    113.80. This is also the case `rulesets/heidelberg/cases/07_*`.
  - **Rounding (non-default):** a rate with three decimals rounds per leader the same way in both
    versions, but the half-cent ties flip. With 0.155 €/km, 1090 of 5000 km values differ
    (5 km: old 0.78, new 0.77).
- Negative `night_cost` (possible in v2.0.1 because the field had no validator): main refuses new
  negatives (`main:finance/inputs.py:300-303`). A migrated negative value is still used as is:
  -5 €/night gives a subsidy of (20 − 15)×2 = 10.00 in both versions. Negative transfers are not
  rejected by `evaluation._validate`, so the old behaviour is preserved.
- `subsidy_to` set on a statement without an excursion gives 0 in both versions.

### 4. Number of funded youth leaders

- `approved_staff_count`:
  - 0 for fewer than 4 participants, 2 for 4–7, and `2+ceil((p-7)/7)` above that, plus
    `approved_extra_youth_leader_count`.
  - Unchanged code: `members/models/excursion.py` has no diff in this function between the two
    versions.
  - main passes it through `context._excursion` (`engine/context.py:187-201`).
  - `staff_count` = number of leaders (main uses `len(leader_ids)`, same value).
- `participants` = member list minus leaders. In both versions a leader on the list is not a
  participant. The `.distinct()`→`.all()` change in members is deduplicated by `set()`, so it is
  equivalent.
- With 0 participants, refinanced is 0: the subsidy is 0.00, but listed allowances are still paid
  (scenario C below). This is the same in both versions.

### 5. Organisation fee (Organisationsbeitrag)

- v2.0.1 (`:597-626`):
  - `cvt(float(ORG_FEE)*duration*old_participant_count)`.
  - Charged only if `subsidy_to` is set or allowances are paid.
  - Zero if the `ljpproposal.goal == LJP_QUALIFICATION`.
  - Payer = `subsidy_to`, else `allowance_to.all()[0]`.
  - `old_participant_count` counts participants with `m.age() >= 27`, which is the age **today**,
    not at the excursion. A missing birth date gives `relativedelta(today, None).years == 0`
    (verified), so the person is not counted.
- main (`heidelberg/__init__.py:230-256`):
  - Same conditions.
  - Counts `participant.age` (the age today, `engine/context.py:179`). `None` is excluded, which
    gives the same result.
  - `fee = cents(Decimal(fee)*duration*older)`.
  - `payant = first_of(subsidy_to, *allowance_to)`, where `allowance_to` is **sorted by pk**
    (`engine/answers.py:66-72`).
- Differences:
  - The first allowance recipient: v2.0.1 used an M2M `.all()[0]` without `ordering` on `Member`,
    so the DB order was undefined (usually the through-row order). main uses the lowest pk. This
    only matters when `subsidy_to` is empty. It is probably preserving in practice, but **not
    guaranteed**.
  - Rounding ties: none with fee 10. With fee 2.55 there are 14 grid hits, with 10.005 there are
    many.
  - **Timing (semantic, affects Heidelberg):** v2.0.1 recomputed the fee on every read until
    confirmation, so a participant turning 27 between submission and payout changed the fee and
    the payout. main freezes the obligation rows at `submit()` (`main:finance/models.py:391`) and
    re-freezes only on a Bill save or delete (`:1407-1433`).

### 6. LJP contribution

- v2.0.1 (`:677-699`): only if the excursion has an `ljpproposal` and `ljp_to` is set; 0 if
  `theoretic_ljp_participant_count < 5`. The amount is `cvt(min(A, B, C))` in **float**, where:
  - A = `(1-tax)*25*ljp_participant_count*ljp_duration`
  - B = `(1-tax)*0.9*(not_covered+total_staff)`
  - C = `not_covered`
  - `total_staff = total_allowance + total_subsidies`, before the org fee.
- main (`heidelberg/__init__.py:258-294`): the same min of three, all in Decimal with
  `LJP_SHARE=Decimal("0.9")`. `staff` = Σ allowance and subsidy transfers. The participant count
  and duration come from the unchanged excursion properties (`engine/context.py:155-164`).
- **Semantic change that affects the default config (LJP_TAX=0):**
  - With tax 0, branch B is `0.9 × X`, which has a third decimal of 5 whenever X's cent digit
    is 5.
  - The float `0.9*X` sits just *above* the half, so v2.0.1 rounded **up**. The Decimal
    computation is exactly on the half, so `ROUND_HALF_DOWN` rounds **down**.
  - B wins whenever staff < not_covered/9 and A is large, for example an LJP claim with no
    allowance or subsidy.
  - Example: a 3-night trip, 10 participants plus 2 leaders, LJP 12 participants × 3 seminar days,
    one uncovered bill of 100.05 €, no allowance or subsidy, `ljp_to` set. v2.0.1 LJP = **90.05**,
    total 90.05. main LJP = **90.04**, total 90.04.
  - Also 80.05 gives 72.05 vs 72.04, and 0.15 gives 0.14 vs 0.13.
  - A scan over X = 0.01…5000.00 found 31 636 of 500 000 cent values (6.3 %) that differ by
    −1 ct.
  - With tax 0.2 (which `finance/tests/parity.py` uses as "stock") there are **zero** ties, which
    is why the committed parity suite does not see this. With tax 0.1 there are 4 575 ties, with
    0.19 there are 500, and branch A has ties only for tax 0.19 at 22.5 €/day.
  - This is the proposed scenario in §2. It was run and fails as predicted: 72.05 → 72.04.
- Edge cases, all **preserved**:
  - No proposal but `ljp_to` set: v2.0.1 created a `Transaction` of `0` (int). main creates a
    transfer and transaction of `0.00`.
  - Below the cutoff: 0 in both.
- `members/models/excursion.py` `seminar_time_per_day`: the DB `Cast(date_start AS date)` +
  `Sum` became a Python grouping by `date_start.astimezone(UTC).date()`, with a `None` duration
  counted as 0. Both versions group by the UTC day, so this is preserving.
  `total_intervention_hours` no longer crashes on a `None` duration.

### 7. Totals

- v2.0.1 `total = total_bills + (total_staff − total_org_fee) + paid_ljp` (`:701-703`).
- main `total = rule_result.net_out(SECTION)` (`main:finance/models.py:1195-1204`,
  `engine/evaluation.py:128-134`). That is the money leaving the section minus the money returning
  (the org fee), excluding the balancing transfer. For every live case this is algebraically
  identical; the scenarios A–L below agree except E and G.
- `total_theoretic = total_bills_theoretic + total_allowance`, `subsidies_paid`, `total_staff`,
  `total_staff_paid`: same formulas, now on `total_of(...)`.
- `real_per_yl` divides by `staff_count` on both sides (a ZeroDivision risk for 0 leaders; display
  only).
- New: a balancing transfer PARTICIPANTS→SECTION of `net_out(SECTION)` ("participant
  contribution"). It touches no member, so it has no effect on transactions.

#### 7a. Frozen and legacy records — the biggest semantic change for Heidelberg

- **Submitted statements:**
  - v2.0.1 recomputed everything live (with the snapshot numbers) until confirmation. Edits to the
    excursion after submission (participants, leaders, dates, km, LJP interventions, birthdays
    crossing 27) moved the payout and the validity.
  - main reads the frozen `Obligation` rows (`main:finance/models.py:393-415`). Those change only
    on a Bill save/delete.
  - Several *display* readouts are still computed live: `allowance_per_yl`,
    `transportation_per_yl`, `nights_per_yl`, `real_staff_count`, `theoretical_total_staff`,
    `total_org_fee_theoretical`, `allowance_to_valid`. They can therefore disagree with the frozen
    totals on `overview_submitted_statement.html`.
- **Statements confirmed before the upgrade:**
  - `0016` turns their transactions into rows with category `"legacy"`
    (`0016_import_reference_ruleset.py:150-190`).
  - `result_from_rows` serves those rows (`engine/statements.py:1019-1030`). As a result,
    `total_allowance`, `total_subsidies`, `total_org_fee`, `paid_ljp_contributions` and
    `total_staff` all become **0.00** for every pre-upgrade paid statement. `org_fee_payant`
    becomes `None`. `total` becomes Σ transactions, which is usually equal.
  - Example: a paid v2.0.1 statement with 2×88 € allowance and 300 € of bills. v2.0.1
    `total_allowance` = 176.00 and `total_theoretic` = 476.00. main gives 0.00 and 300.00.
  - Consumers that print wrong figures:
    - `members/admin.py:2121-2122` and `members/api/documents.py:247-248` (the LJP
      Verwendungsnachweis `finance/ljp_statement.tex` loses its allowance section).
    - `members/templates/members/seminar_report.tex:46-53`.
    - `members/excel.py:143` (Q19).
    - `members/models/excursion.py:362-381, 547-552` (potential/payable LJP,
      `total_relative_costs`, LJP form Textfeld 62).
  - **Semantic change, affects Heidelberg** whenever it regenerates documents for old trips.
- Members deleted after submission:
  - v2.0.1: SET_NULL/cascade removed them from the computation.
  - main: the frozen row keeps `destination_member_id=NULL`, and `_party_of` maps it to SECTION
    (`engine/statements.py:1055-1060`). The transfer becomes SECTION→SECTION, which nets out of
    `total`, so the amount silently disappears in a similar way.
  - Drafts are handled by `finance/signals.py` (prunes the ids from `inputs`).

### 8. Transactions / payouts

- Order and references:
  - v2.0.1 order (`:411-474`): bills, allowances (M2M order), subsidy, org fee (negative, to the
    payant), LJP.
  - main (`main:finance/models.py:969-995`): one transaction per member end of each transfer in
    rule order. Allowances are in pk order. `sign*amount` makes the org fee negative.
  - References (`:440-461`) use the same i18n strings and the same bill text
    `"{statement}: {short_description}"`.
  - Zero-amount transactions are created in the same cases: an allowance of 0, a subsidy of 0, an
    LJP of 0. The org fee only when it is non-zero.
- `transaction_issues`:
  - main builds its targets from `result.amount_for(member)` (`:528-574`), which is the same set
    as v2.0.1's `needed_paiments`.
  - Members that no longer exist are dropped (`if party.id in members`).
- `reduce_transactions` is byte-identical.
- `Transaction.amount` is `DecimalField(6,2)` on both sides. Obligations store integer cents
  (`engine/statements.py:304-306`), exact for 2-dp amounts.
- `confirm()` is now `approve()` → `_pay_out()` with a constraint quorum. For Heidelberg that is
  one signature with `finance.process_statementsubmitted`, which is preserving
  (`heidelberg/__init__.py:323-344`). main additionally refuses to pay out when
  `rule_result.errors` is non-empty.

### 9. Rounding

- `cvt_to_decimal` = `Decimal(f).quantize(.01, ROUND_HALF_DOWN)` (`v2.0.1:jdav_web/utils.py:66-67`).
  main `cents()` uses the same mode (`heidelberg/__init__.py:73-81`) and applies it at the same
  points: per-leader allowance, per-leader travel, org fee, LJP, plus the subsidy total, which
  v2.0.1 never rounded.
- Every difference comes from v2.0.1 feeding a *binary float* into `Decimal(...)`. An exact .xx5
  in Decimal rounds down; the float is usually …0000000002 above or below, so it rounds either
  way. main always rounds an exact half cent **down**.
- For the defaults this only bites in LJP branch B with tax 0 (§6).
- Display: v2.0.1 `total` could be an `int` 0 or a `Decimal` with arbitrary digits. main is always
  a 2-dp `Decimal`.

---

### Table of differences

| # | Quantity | v2.0.1 | main | Example (old → new) | Class | Heidelberg default affected? |
|---|---|---|---|---|---|---|
| 1 | Param source for drafts | live settings until submit, then submit-time snapshot (`finance/models.py:196-239`) | numbers bound at creation (`engine/statements.py:200-212,270-284`; `0016`) | settings 22→25 €/day between create and submit, 2 YL × 3 d: 150.00 → 132.00 | semantic (intended) | only on a settings change |
| 2 | Submitted statement figures | recomputed live until confirm | frozen rows at submit; re-frozen only on bill save/delete (`models.py:391,1426-1433`) | participant added or turns 27 after submit: old fee/payout moves, new does not | semantic (intended) | yes |
| 3 | Pre-upgrade **confirmed** statements' category totals | computed live | `legacy` rows → `total_allowance`/`total_subsidies`/`total_org_fee`/`paid_ljp`=0 (`0016:150-190`, `engine/statements.py:1019`) | 2×88 € allowance: `total_allowance` 176.00 → 0.00; `total_theoretic` 476.00 → 300.00 (LJP proof, seminar report, Excel Q19, LJP form) | **semantic regression** | **yes** |
| 4 | LJP branch "90 %" rounding | float `0.9*X`, often above the half | exact Decimal, half → down | 100.05 € uncovered, tax 0: 90.05 → 90.04 (6.3 % of cent values) | semantic (rounding fix, −1 ct) | **yes** (LJP_TAX default 0) |
| 5 | Subsidy total rounding | unrounded product (`:628-637`) | `cents(...)` | MAX 12.3, night 20: 113.8000…0426 → 113.80 | bug fix | no (MAX 11 is exact) |
| 6 | Half-cent rates (allowance/km/fee/LJP A) | float tie → either way | half → down | 0.155 €/km × 5 km: 0.78 → 0.77; 22.35 × 0.5 d: 11.18 → 11.17 | semantic (−1 ct) | no |
| 7 | Org fee payant without subsidy_to | `allowance_to.all()[0]`, unordered M2M | lowest pk (`engine/answers.py:66-72`) | allowance_to={7 (added first), 3}: maybe 7 → 3 | possibly semantic (old was nondeterministic) | rarely |
| 8 | Covered bill without payer | partial transactions written, then `False` | nothing written, `False`; validity `UNRESOLVED` after `INVALID_TOTAL` | – | bug fix | yes (edge) |
| 9 | Negative night_cost | accepted, used | new answers refused; migrated values used | -5 €: subsidy 10.00 both | preserved (+ input hardening) | no |
| 10 | Member deleted after submit | dropped from computation (cascade/SET_NULL) | frozen row → SECTION→SECTION, nets out of total | – | ~preserved, different mechanism | edge |
| 11 | Live display figures vs frozen totals | all live, consistent | per-YL readouts live, totals frozen | – | new inconsistency risk | after a post-submit excursion edit |
| 12 | seminar days | DB Cast/Sum | Python, UTC day, None→0 | – | preserving (+ None fix) | no |
| 13 | Everything else (allowance per YL, refinanced count, org fee conditions/qualification exemption, LJP cutoff, total formula, transaction references/order, zero-amount rows, `reduce_transactions`) | – | – | scenario A below | preserving | – |

Computed scenarios (defaults unless noted; old = v2.0.1 formulas re-implemented with floats,
new = `HeidelbergRules.transfers`):
- **A.** 3 nights (duration 4.0), 10 participants (one aged 30), 2 YL, car 200 km, night 15 €,
  bill 120 € covered, allowance to both, subsidy to YL1.
  - allowance 176.00, subsidy 106.00, org fee 40.00, total 362.00. Identical in both.
- **B.** No excursion: total = covered bills. Identical.
- **C.** 0 participants: refinanced 0, subsidy 0.00, allowance 176.00 still paid (invalid). Identical.
- **D.** Qualification: org fee 0. Identical.
- **E.** LJP 100.05 € uncovered, tax 0: 90.05 → 90.04.
- **F.** Below the LJP cutoff: 0. Identical.
- **G.** MAX 12.3: unrounded → 113.80.
- **H.** 0.155 €/km × 3: identical (0.46).
- **I.** 22.35 €/day × 2.5 d: identical (111.74), but other durations differ.
- **J.** Night cost −5: identical (10.00).
- **K.** 4 YL claim, 2 approved: identical (352.00 allowance, invalid).
- **L.** Allowance only, the fee goes to the first YL: identical.

### Uncovered edge cases worth a parity test

1. **LJP 90 % branch with LJP_TAX=0 and X ending in 5 ct** (e.g. 80.05 or 100.05 € uncovered, no
   staff). The committed parity suite uses `LJP_TAX=0.2` as "stock", which can never produce a
   tie, so the real default (tax 0) is untested. The difference exists; decide and document
   whether −1 ct is accepted.
2. **Pre-upgrade confirmed statement** → `total_allowance`/`total_subsidies`/`paid_ljp`/
   `total_theoretic` and the documents built from them (LJP statement, seminar report, Excel,
   LJP form) after migration `0016`.
3. **Draft created before a settings change, submitted after it** (the param source moves from
   submit-time to creation-time). The same for a statement re-opened via
   `admin.py:352`/`router.py:536`.
4. **Excursion edited after submit** (participant added or removed, leader removed, km/dates
   changed, interventions changed): frozen totals vs the live per-YL readouts and
   `allowance_to_valid`. Also check whether `total_valid` and `transaction_issues` still agree.
5. **Participant turns 27 between submit and confirm** (age is "today" in both versions; main
   freezes it at submit). Also the age at the excursion date vs today for a draft settled long
   after the trip.
6. **Org fee payant with `subsidy_to=None` and several allowance recipients** whose pk order
   differs from the insertion order.
7. **Excursion start/end near midnight local time**: `date.date()`/`.hour` are UTC with
   `USE_TZ=True`, `TIME_ZONE=Europe/Berlin` in both versions. Pin night_count/duration (e.g. a
   start at 00:30 CEST is 22:30 UTC the day before, and duration uses `hour <= 12` in UTC). Also
   test an excursion over a month boundary.
8. **Same-day trips** with exactly 6 h and with <6 h (1.0 vs 0.5 d), and start hour 12/13 vs end
   hour 11/12 (the 0.5/1.0 half-day thresholds).
9. **Member without birth date** among participants (org fee: not counted; LJP:
   `age_at → 0`, so counted as "wrong age").
10. **Payerless covered bill**: total, validity order (`INVALID_TOTAL` before `UNRESOLVED`), and no
    partial transactions. Also a statement submitted with this state (not frozen) and later fixed.
11. **Negative migrated `night_cost`** large enough to make the subsidy negative (a negative
    transfer passes `_validate`).
12. **`ljp_to` set without an LJP proposal** (a 0.00 transaction) and with a proposal below 5
    theoretic participants.
13. **Zero leaders on an excursion** with `subsidy_to` set (division in `real_per_yl` on the
    summary).
14. **Statement without an excursion but with answers** (`allowance_to`/`subsidy_to` in inputs):
    `allowances_paid > 0` makes it invalid in both versions; confirm that the transfers are empty.
15. **Member deleted after submit** who was an allowance or subsidy recipient: frozen row →
    SECTION→SECTION, plus `transaction_issues` and `total_valid`.
16. **Bill amount 0 / negative bills**, and a covered bill whose payer is also the org-fee payant
    (netting into one target).

# Appendix B: workflow_docs_settings

## B — Statement workflow, generated documents, settings (v2.0.1 → main, plus 2.0.x)

Worktrees: v2.0.1 = `/task/wt-v201`, main = `/task/wt-main`, release/2.0 head = `/task/wt-v203`.
Paths below are relative to `jdav_web/`. This is from reading the code only. No tests were run, because the suite only runs in docker.

### TL;DR
* **Approvals:** the default (reference = Heidelberg) ruleset asks for exactly one step, `Freigabe`. It needs one signature from anybody who holds `finance.process_statementsubmitted` and it has no forbids. So in the normal setup a Heidelberg treasurer is **not** newly blocked, and may still confirm their own statement. There is **one corner case that does regress**: if *no Member record* holds the permission (for example the only finance accounts are superusers or staff users with no linked `Member`), the eligible set is empty. Confirming then fails ("Nobody may sign"). In the admin there is no override, and the API override endpoint is the only way out.
* **Documents:** the statement summary PDF has a **new structure** for the payout part. It also has **different numbers for statements paid out before the upgrade**: those are read from "legacy" obligation rows, so allowance, subsidy, org fee and LJP figures read 0.00, and bill refunds are listed twice. The same zeroing hits the LJP proof (`ljp_statement.tex`) and the excursion LJP/SJR figures for trips paid out before the upgrade. Everything else in the templates is escaping only, which is also on release/2.0 via #422.
* **Settings:** no finance key was removed or renamed and no default changed. New: `[finance] ruleset`, `ruleset_poll_minutes`, `verify_hours`. Also `[misc] youth_leader_group` (used by the members app, not finance) and an optional `KOMPASS_SECRETS_FILE`. **None is required for Heidelberg.** The semantic change is how the numbers apply: a statement now freezes the finance numbers when it is **created**, not when it is submitted.
* **v2.0.2 / v2.0.3:** no change to finance behaviour or documents. **release/2.0 head (#422):** LaTeX escaping only. This changes PDF output only for values that contain TeX special characters.

---

### 1. Statement workflow

#### 1.1 Who may do what (permissions)
| Action | v2.0.1 | main | Class |
|---|---|---|---|
| submit (admin `submit_view`, excursion `finance_overview` "apply", API `POST /submit`) | `change_obj_statement` (creator / excursion leader while draft, or `change_global_statement`) — v2.0.1:finance/api/router.py:323-349, v2.0.1:members/admin.py:~1900 | identical guards (allowance_to_valid; LJP ⇒ every bill needs a proof) — main:finance/api/router.py:458-483, main:members/admin.py:2238-2267 | preserving |
| confirm (admin overview "transaction_execution_confirm", API `POST /confirm`) | `process_statementsubmitted`, then `Statement.confirm` = submitted && validity==VALID — v2.0.1:finance/models.py:392-409, v2.0.1:finance/admin.py:212 | same gate, then `confirm()` → `approve()` → records an `Approval` row and pays out only when `fully_approved` — main:finance/models.py:955-967, 751-804, 934-953; admin main:finance/admin.py:220 passes `user=request.user` | semantic (see 1.3); default config: preserving except the corner case |
| approve (new) | – | API `POST /statements/{id}/approve` needs `finance.approve_obj_statement` = `has_global_perm(process_statementsubmitted) & may_approve` (main:finance/models.py:212, main:finance/rules.py:44-59) | new |
| override-approval (new) | – | API only, `process_statementsubmitted` + reason; refused if the step does not apply, cannot be resolved, or a forbid excludes the caller (main:finance/api/router.py:789-817, models.py:878-912). No admin UI. The SPA has one (frontend StatementApproval.tsx) | new |
| reject | `process_statementsubmitted`, status→UNSUBMITTED (v2.0.1:finance/admin.py:~326, api/router.py:395-408) | identical. **But** `Approval` rows are not deleted. `save()` on a draft re-materialises the obligation rows (main:finance/models.py:359-372) | preserving (audit-trail detail: an old signature survives reject/unconfirm and is reused by `_has_signed` if the same person confirms again) |
| unconfirm | `may_manage_confirmed_statements` (admin `unconfirm_view`, API) | identical (main:finance/api/router.py:543-553). Frozen obligations and approvals stay in place | preserving |
| generate transactions | `process_statementsubmitted`; returns False on a covered bill with no payer **after having already written the earlier bill transactions** (v2.0.1:finance/models.py:411-425) | built from rule transfers; refuses up front when `rule_result.errors` and writes nothing (main:finance/models.py:969-995). Same order (bills, allowances, subsidy, org fee, LJP) and same reference strings (`_transfer_reference`, main:440-461) | preserving (fixes the partial write) |
| "reset" | no such action in either version (only reject/unconfirm) | – | – |
| edit bills of a submitted statement | admin: only `costs_covered` (inline). API: any field with `change_obj_billonstatementproxy` (v2.0.1:finance/api/router.py:93-109) | admin unchanged. API (#410/#421): submitted ⇒ only `costs_covered`/`refunded` may change, confirmed ⇒ nothing may change, no new bills or proofs; on drafts, `costs_covered` only with `process_statementsubmitted` (main:finance/api/router.py:112-205, 574-575, 615-631) | semantic, API/SPA only (tightening). The admin is unaffected |
| change costs_covered on a submitted bill | just saves | `Bill.save()` re-freezes the statement's obligations and approval constraints (main:finance/models.py:1407-1433) | semantic internally; same outcome for the user |
| statement PATCH payload | `night_cost`, `allowance_to_ids`, `subsidy_to_id`, `ljp_to_id` (v2.0.1:finance/api/schemas.py:255-280) | replaced by `inputs: {night_cost, allowance_to, subsidy_to, ljp_to}` validated against the ruleset declarations, plus new `GET /form` and `GET /preflight` (main:finance/api/schemas.py:328-351, router.py:719-760) | **API break** for any external client that uses the old fields. The bundled SPA is updated |

#### 1.2 Validations before confirming
v2.0.1:finance/models.py:340-363 → main:finance/models.py:615-654. The order and checks are unchanged: NON_MATCHING_TRANSACTIONS, MISSING_LEDGER, INVALID_ALLOWANCE_TO, INVALID_TOTAL. Main adds **UNRESOLVED** (main:651-652): `rule_result.errors` is non-empty. For Heidelberg the only such error is "covered bill without payer" (main:finance/rulesets/heidelberg/__init__.py:~150), or a stored answer that no longer fits its declared type. In v2.0.1 the same statement could not get transactions generated either, so in practice it was already stuck. The new admin branch shows the message instead of a silent redirect (main:finance/admin.py:315-328). Classification: semantic but harmless for Heidelberg.
* The target amounts for `transaction_issues` now come from rule transfers (main:529-575) instead of the hand-coded list (v2.0.1:242-304). This is meant to be equivalent: same members, same signs, org fee charged to subsidy_to or the first allowance recipient.
* `total` = `net_out(SECTION)` over the rule transfers (main:1196-1205) instead of `total_bills + total_staff_paid + paid_ljp_contributions` (v2.0.1:702-704). For Heidelberg they are equal by construction. The arithmetic is now Decimal instead of float for allowance/LJP (heidelberg ruleset `cents()` = ROUND_HALF_DOWN, same as `cvt_to_decimal`). LJP `min(…, 0.9*…)` was float math in v2.0.1 (v2.0.1:678-700), so a ±1 ct difference on half-cent boundaries is theoretically possible. The calculation scope covers the details.
* IBAN validity: shown in the overview tables in both versions and **not** a confirm gate in either.
* The excursion submit guards (allowance_to_valid; LJP ⇒ proofs) are unchanged. The ruleset's `checks()` (heidelberg/__init__.py:296-320) duplicate them but are only shown by `GET /preflight`. They do not block `submit`.

#### 1.3 Does the default ruleset add a new approval step? (the key question)
`HeidelbergRules.approval()` (main:finance/rulesets/heidelberg/__init__.py:323-345) returns one constraint, `Freigabe`, with required=1 and `eligible=ctx.permission_holders("finance.process_statementsubmitted")`, and **no forbids**. `permission_holders` (main:finance/engine/context.py:109-131) is every **Member** whose user holds the perm directly, through a group, or as a superuser.
* Treasurer with a linked Member and the perm (normal Heidelberg setup, Finance group from members/migrations/0010): they are in eligible. One `confirm` writes the Approval, the quorum of 1 is met, and the statement is paid out **in the same click**. **No new step.** Confirming one's own statement is still allowed, because there is no forbid.
* Confirming account without a Member (`get_member` → None, utils.py:84-88): the signature counts as one "uncredited" signer (`approval.states`, main:finance/engine/approval.py:243-254) **only if eligible is non-empty**. So it works as long as at least one Member somewhere holds the perm.
* **Regression corner case:** nobody with a Member record holds the perm, so eligible is empty and the step reads "Nobody may sign" (engine/approval.py:243, "empty eligible set means nobody"). `confirm()` returns False. The admin shows the generic "An error occured while trying to confirm" (main:finance/admin.py:221-235, a branch commented "should NOT happen"), and the API answers 422 "not ready". v2.0.1 would have confirmed. The only way out is `POST /override-approval` (API/SPA) or linking a Member to the account.
* Statements already **submitted at upgrade time**: migration 0016 does not freeze rows for them (main:finance/migrations/0016_import_reference_ruleset.py:21-24, 137). With no constraint rows, `current_constraint_rows` returns [] (main:finance/engine/statements.py:865), so `fully_approved` is True and confirm behaves exactly as before. If a bill is touched after the upgrade, the rows freeze and the Freigabe step applies (same analysis as above).
* A treasurer appointed *after* a statement was submitted is still eligible: eligibility is re-resolved live under the same rule version (statements.py:825-904).
* Admin overview page (overview_submitted_statement.html): there is a new "Signatures" table (`_statement_signatures.html`) listing the step, its state, who signed, and **every Member holding the perm** under "May sign". A new read-only "Resolved payout" inline (`ObligationInline`, main:finance/admin_rulesets.py:53) appears on the change page of a submitted statement (main:finance/admin.py:136-143). These are display additions.

### 2. Generated documents

#### 2.1 `finance/templates/finance/statement_summary.tex` (Zuschussbeleg; sent by `send_summary` on confirm, downloaded via admin `statement_summary_view` and `api/documents.py`, **confirmed statements only**)
Context: v2.0.1 `template_context` (v2.0.1:finance/models.py:721-765) passes `allowance_to`, `subsidy_to`, `ljp_to`. Main (main:1222-1275) **drops those three** and adds `payout` (= `payout_lines()`, main:463-502, every rule transfer except bills, signed from the recipient's view) and `payout_total`. Figures like total_allowance, total_subsidies, total_org_fee, paid_ljp_contributions and total are now **read from the rule result**. For a submitted or confirmed statement that means the materialised `Obligation` rows (`rule_result`, main:394-415), not live properties.

Template differences (v2.0.1:statement_summary.tex vs main:statement_summary.tex):
1. "wie folgt abgerufen" list. v2.0.1:53-70 had 2 fixed items: "Eine Aufwandsentschädigung von X € pro JL wird überwiesen an: A, B" or "Keine*r …", and "Der Zuschuss … in Höhe von Y € wird überwiesen an: S" or "… nicht in Anspruch genommen". Main:56-62 has **one item per payout line**: "Aufwandsentschädigung in Höhe von 66.00 € an A (3 Tage × 22 €)", one per leader, then the subsidy with its formula, then "abzüglich Organisationsbeitrag in Höhe von 30.00 € von S (…)", then "LJP-Beitrag in Höhe von … an L". If there are none, a single sentence is used. **Semantic (wording and layout); affects every new PDF.**
2. The separate "LJP-Zuschüsse" paragraph (v2.0.1:77-84, including "aus Landesmitteln gewährt … gesondert aufgeführt") and the "Organisationsbeitrag" paragraph explaining participants aged 27+ (v2.0.1:86-90) are **removed**. Their content is now only the payout items. Semantic.
3. Ausgabenübersicht. In v2.0.1:115-139, the staff block (allowance rows, subsidy row, "-org fee" row) had the subtotal "Summe Zuschüsse und Aufwandsentschädigung Jugendleitende" = `total_staff_paid`, the LJP row came separately after it, and "Gesamtsumme" was shown only `if ljp_to or (bills_covered and approved_staff_count>0)`. Main:91-104: all payout lines **including LJP** sit in one block with the subtotal "Summe Zuschüsse und Entschädigungen" = `payout_total` (= old total_staff_paid **+ LJP**, so the **subtotal number changes whenever LJP is claimed**). "Gesamtsumme" is shown `if payout or bills_covered`. Example: a trip with allowances, no covered bills and no LJP had no Gesamtsumme row in v2.0.1 and now has one. Another example: covered bills, `approved_staff_count == 0` and no LJP is a similar change. Semantic.
4. **Statements paid out before the upgrade** (status 2 at migration): migration 0016 turned their *transactions* into Obligation rows with `category="legacy"` (main:finance/migrations/0016…:137-188). So `total_of("allowance"/"subsidy"/"org_fee"/"ljp")` = **0.00**, and `payout` lists **every transaction**, including the bill refunds (category "legacy" ≠ "bill"). Their label is the transaction reference and there is no explanation. A re-downloaded old receipt therefore lists the covered bills twice (bill table plus payout lines), shows the subtotal as the sum of all transactions, and has an itemize built from the reference strings. Reduced transactions show up merged. Gesamtsumme (= transaction sum) is still correct. **Semantic; affects Heidelberg for every summary re-download of a statement paid under v2.0.1.**
5. Cosmetic number formatting: rates now come from Decimal params instead of floats. For new statements, `allowance_per_day` renders "22,00 € / Tag" instead of v2.0.1's "22.0,00 € / Tag". Statements migrated by 0016 keep "22.0" because their snapshot was taken from float strings. `ljp_tax` renders "0" instead of "0.0". Behaviour-preserving apart from looks.
6. Escaping: `|esc_all` was removed. The new `tex` engine (main:jdav_web/settings/components/base.py:132-140, contrib/tex.py) escapes every `{{ }}`. v2.0.1 escaped only `_ & %` and only in some fields: `bill.short_description`/`explanation` (v2.0.1:110), the allowance names (v2.0.1:58) and `subsidy_to.name` (v2.0.1:65) were **not escaped at all**. Example: a bill explanation "50% Anzahlung" commented out the rest of the row in v2.0.1 (broken table or compile error) and now prints literally. A user who typed LaTeX on purpose now sees it literally. This is in both main and the release/2.0 head.

#### 2.2 `finance/templates/finance/ljp_statement.tex` (LJP-Nachweis; members/admin.py `download_ljp_proofs`, members/api/documents.py:232-257)
* Template: the only change is that `|esc_all` was removed (escaping, same as 2.1 point 6).
* Context: `allowance_to` is now the list from `statement.allowance_to` (the inputs JSON) instead of a queryset. This preserves behaviour. **But** `total_allowance` and `total_theoretic` (= bills + total_allowance) now come from rule rows. For a trip paid out before the upgrade, "Insgesamt werden 0.00 € ausbezahlt" and "Gesamtsumme Aufwandsentschädigungen 0.00" are printed under per-person rows that still show `allowance_per_yl`, and `total_theoretic` is too low by the allowance. Semantic, and it affects Heidelberg when LJP proofs are produced after payout for trips paid out before the upgrade.
* The same zeroing reaches `members/models/excursion.py` (unchanged code, main:349-381, 547-552): `payable_ljp_contributions`, `total_relative_costs`, and the V32 form "Textfeld 62" (`total_theoretic`) for trips whose statement was paid out pre-upgrade.

#### 2.3 Admin HTML
* `finance/templates/admin/overview_submitted_statement.html`: invalid `<th><td>` header rows were fixed to `<tr><th>` (cosmetic). `statement.allowance_to.all` became `statement.allowance_to`. The **Signatures** table was added (main:264). The numbers come from `template_context`. For submitted, not-yet-paid statements they equal v2.0.1, because rows are only frozen by `submit`/bill edits from the same rules.
* `members/templates/admin/freizeit_finance_overview.html`: only `allowance_to.all` became `allowance_to` (line 74). The figures are the same as for drafts and submitted statements. For trips paid out pre-upgrade, the allowance, subsidy, org fee and LJP figures read 0 (see 2.1 point 4).

### 3. Settings / config keys

Loader (`jdav_web/settings/__init__.py`): v2.0.1 reads `KOMPASS_CONFIG_DIR_PATH/settings.toml` (+ texts.toml via `get_text`). Main adds an optional `KOMPASS_SECRETS_FILE` TOML that is deep-merged over settings.toml. **It is a hard error if the variable is set but the file is missing** (main:settings/__init__.py:21-63). It also adds `as_bool()` and `_project_version()`. `get_var(section, key, default)` is unchanged.

Finance-relevant keys in v2.0.1 (`settings/local.py`), **unchanged on main (same names, same defaults)**:
| key (toml) | setting | default |
|---|---|---|
| finance.allowance_per_day | ALLOWANCE_PER_DAY | 22 |
| finance.max_night_cost | MAX_NIGHT_COST | 11 |
| finance.org_fee | EXCURSION_ORG_FEE | 10 |
| finance.aid_per_km_train | AID_PER_KM_TRAIN | 0.15 |
| finance.aid_per_km_car | AID_PER_KM_CAR | 0.10 |
| LJP.contribution_per_day | LJP_CONTRIBUTION_PER_DAY | 25 |
| LJP.tax | LJP_TAX | 0 |
| LJP.v32_head_organisation | V32_HEAD_ORGANISATION | "not configured" |
| section.finance_mail | SEKTION_FINANCE_MAIL | = contact_mail |
| section.iban / account_holder | SEKTION_IBAN / SEKTION_ACCOUNT_HOLDER | "Foo 123" / "Foo" |
| texts: send_statement_summary | SEND_STATEMENT_SUMMARY | unchanged text |
| (mail) DEFAULT_SENDING_MAIL | – | unchanged |

New on main (main:settings/local.py:55-121):
| key | default | finance impact | Heidelberg must set? |
|---|---|---|---|
| finance.ruleset | "" (= reference/Heidelberg ruleset shipped in the image) | which rules settle statements | **No** — default is Heidelberg's policy |
| finance.ruleset_poll_minutes | 0 (off) | periodic re-import | No |
| finance.verify_hours | 24 | daily `verify_rulesets` beat task (registered by `importruleset`, needs celery beat, which is already used) | No (set 0 to disable) |
| misc.youth_leader_group | "Jugendleiter" | members app (protected group). Not finance | Only if their group is named differently |
| database.engine/conn_max_age/conn_health_checks/options, django.cache_backend, mail.authserv_id | various | none for finance (`mail.authserv_id` empty ⇒ restricted mailing lists refuse all senders, per #426) | not finance |
| env KOMPASS_VERSION / KOMPASS_SECRETS_FILE | – | version stamped into the ruleset import | No |

Changed default: `django.default_static_path` changed from `/app/jdav_web/static` to `BASE_DIR/static` (main:base.py:157-168). Inside the image it is identical, so behaviour is preserved. It is used for the PDF logo.

**Semantic change in how the finance numbers apply** (no key change). In v2.0.1, a draft read live settings and the snapshot was taken at `submit()` (v2.0.1:finance/models.py:196-215, 234-240). On main, each statement is bound at **creation** to the active RuleSet version, whose `params` are the settings at import time (main:finance/models.py:309-324 → engine/statements.py:200-212). Migration 0016 bound all existing statements, drafts included, with the settings values current at migration. `importruleset` runs at master container start (docker/production/entrypoint-master.sh:37), so a changed `allowance_per_day` plus a restart creates a new version **for new statements only**. **Existing drafts keep the old rate**, whereas in v2.0.1 they picked up the new one. `settings_snapshot` is still written at submit but is now only a fallback.
UI: jet menu gains "ruleset" and "roleassignment" (main:settings/components/jet.py:61-62). The perms are not granted to any default group, so only superusers see them.

### 4. v2.0.2 / v2.0.3 / release/2.0 head
* `git log v2.0.1..v2.0.3`: ae38d887 (security: rights escalation / account takeover, #389/#391), 18968d61 (member access-list editing needs member rights), 97c6779e (CI). `git diff v2.0.1..v2.0.3 -- jdav_web/finance jdav_web/jdav_web/settings` is **empty**. The changes are in logindata/members (rights.py, login key expiry migration members 0050). **No change to finance behaviour or documents.** Indirect effect: who may grant groups and permissions (and so who can become a finance approver) is restricted.
* `v2.0.3..upstream/release/2.0`: one commit, e146b8ff (#422, backport of #419). It adds the `tex` template engine (settings base.py +9) and contrib/tex.py, drops `|esc_all` in `statement_summary.tex` and `ljp_statement.tex` (identical to main's escaping hunks), and escapes the members PDFs. **Escaping only. No new rows and no number changes.** Output differs only for values with `\ { } # $ % & _ ^ ~ [ ] < > |` or line breaks: they used to break the PDF or be interpreted as TeX, and are now printed literally. The behaviour of the release/2.0 head equals v2.0.1 apart from that.

### Classification summary
| # | Change | Kind | Affects default-config Heidelberg? |
|---|---|---|---|
| W1 | confirm → approve/quorum (Freigabe, 1 signature, perm holders, no forbids) | semantic mechanism, behaviour-preserving result | No, except W2 |
| W2 | empty eligible set (no Member holds the perm) blocks confirm | semantic regression | Only if no finance account has a linked Member |
| W3 | new validity UNRESOLVED | semantic (stricter) | Rarely (covered bill without payer, already stuck before) |
| W4 | generate_transactions with no partial write | fix | Yes, benign |
| W5 | API stage locks (#410/#421), new `inputs` PATCH payload, /form /preflight /approve /override-approval | semantic, API only | SPA and API users; external API clients break |
| W6 | Approval rows survive reject/unconfirm | audit detail | Benign |
| D1 | summary PDF payout section rewritten (itemize per transfer, LJP/org-fee paragraphs removed, subtotal now includes LJP, Gesamtsumme condition) | semantic (content) | Yes, every new summary |
| D2 | pre-upgrade paid statements: legacy rows ⇒ 0.00 allowance/subsidy/LJP/org fee, bills listed twice in the summary, LJP proof total_allowance 0, excursion LJP figures 0 | semantic (wrong-looking numbers) | **Yes**, for any re-render of a pre-upgrade-paid statement or trip |
| D3 | LaTeX escaping (#419/#422) | behaviour-preserving except with special characters | Yes (also on release/2.0) |
| D4 | number formatting (22,00 instead of 22.0,00) | cosmetic | Yes |
| D5 | admin overview Signatures table + Resolved payout inline | display addition | Yes |
| S1 | new keys finance.ruleset/ruleset_poll_minutes/verify_hours, misc.youth_leader_group, KOMPASS_SECRETS_FILE | additive, safe defaults | Nothing to set |
| S2 | finance numbers frozen at statement creation (ruleset version), not at submit | semantic | Yes, when Heidelberg changes rates: existing drafts keep the old rates |

# Appendix C: migrations

## C — Upgrade path v2.0.1 -> main -> #361 (finance migrations)

Static analysis only (no Django in this sandbox, nothing executed against a DB).
Prefixes: `v2.0.1:` = /task/wt-v201, `main:` = /task/wt-main, `#361:` = /task/wt-361.
Paths are relative to `jdav_web/`.

### TL;DR

| Statement state at upgrade | Stored amounts / transactions | Figures after upgrade |
|---|---|---|
| CONFIRMED (status 2) | Untouched. 0016 copies its transactions 1:1 into frozen `Obligation` rows (`category="legacy"`) + a balance row | `total`, transfers and payout match the transactions exactly. **Breakdown figures (`total_allowance`, `total_subsidies`, `total_org_fee`, `paid_ljp_contributions`, and `total_theoretic`) read 0**, because legacy rows have no category. A paid statement with *no* transactions gets no rows and is re-evaluated live on every read. |
| SUBMITTED (status 1) | Untouched (no rows written, transactions kept). Pinned to its `settings_snapshot` values via `ruleset_snapshot.params` | Recomputed by the new engine (Decimal). Matches v2.0.1 **except for half-cent cases**: with default config the LJP 90 % branch moves by -1 ct (e.g. 412.35 -> v2.0.1 371.12, main 371.11). Already generated transactions then fail `transaction_issues` (NON_MATCHING), so this surfaces and is not silent. |
| DRAFT (status 0) | Nothing stored to rewrite | Pinned to **settings at migration time** (same as v2.0.1 at that moment). **Two behaviour changes:** (1) drafts no longer follow later `settings.toml` changes (bound once, at creation or by 0016); (2) a draft that was *rejected* in v2.0.1 still has its old `settings_snapshot`, and 0016 pins it to **those stale numbers**, where v2.0.1 used the live settings. |

No migration rewrites `Transaction.amount`, `Bill.amount`, `night_cost` (it is only moved, losslessly) or `settings_snapshot`.

### Per-migration

#### 0014_alter_statement_night_cost (main:finance/migrations/0014...py:16-27)
AlterField that changes only help_text (it no longer embeds `settings.MAX_NIGHT_COST`). No SQL effect, no data change. Reversible.

#### 0015_ruleset_store (main:.../0015...py)
Schema only. Adds `Statement.ruleset_hash` ("" default), `ruleset_snapshot` ({}), and `ruleset` FK (`PROTECT`, :398-408). Creates `RuleSet`, `Obligation` (amount in **integer cents** `amount_cents` BigInteger :151; member FKs SET_NULL with name copies), `ApprovalConstraint`, and `RoleAssignment`. Depends on `members.0049` (already present in v2.0.1). Reverse = drop tables.

#### 0016_import_reference_ruleset (main:.../0016...py) — the important one
- **Source** (:79, :82-86): `finance/rulesets/heidelberg/**/*.py` **as it exists on disk when the migration runs**, not as it was when the migration was written. Only `*.py`, so `cases/*.json` are excluded. This matches `engine/loader.py:136-145 read_sources`. So v2.0.1->main hashes main's reference ruleset, and v2.0.1->#361 in one jump hashes #361's.
- **Parameters** (:69-77, :109-110): `{key: str(getattr(settings, key, 0))}` for the 7 keys, taken from **settings at migration time**. Nothing is hard-coded. Default Heidelberg config (`main:jdav_web/settings/local.py:34-35, 86-92`; the same defaults as `v2.0.1:...local.py:34-35, 83-89`) gives `ALLOWANCE_PER_DAY="22"`, `MAX_NIGHT_COST="11"`, `AID_PER_KM_TRAIN="0.15"`, `AID_PER_KM_CAR="0.1"`, `EXCURSION_ORG_FEE="10"`, `LJP_CONTRIBUTION_PER_DAY="25"`, `LJP_TAX="0"`. The hash is the same algorithm as `engine/versions.py:105-142`, so the container-start `importruleset` (`main:docker/production/entrypoint-master.sh:18` migrate, then `:37` importruleset) finds the same hash and creates no second version (`versions.py:340-345`), as long as settings and sources are unchanged.
- **Binding** (:151-163): **every** statement, whatever its status, gets `ruleset`, `ruleset_hash` and a full `ruleset_snapshot` (sources and params). `params = _snapshot_params(statement, settings_params)` (:113-120) overlays **any** key in `settings_snapshot` that is present. There is **no status filter**, despite the docstring saying "a submitted or paid statement keeps…" (:40-44).
  - v2.0.1 floats become strings: `22.0 -> "22.0"`, `0.15 -> "0.15"` (`str(float)` gives the shortest repr, so `Decimal(str)` is exact). Missing keys fall back to migration-time settings, which is the same thing `v2.0.1:finance/models.py:196-199 _get_setting` did at that moment.
  - **Stale-snapshot drafts:** v2.0.1 reject paths set `status=UNSUBMITTED` without clearing `settings_snapshot` (`v2.0.1:finance/admin.py:328-330`, `v2.0.1:finance/api/router.py:402`). v2.0.1 ignored that snapshot for drafts (`_get_setting` requires `self.submitted`). After 0016 such drafts are pinned to it. On main `submit()` still rewrites `settings_snapshot` (`main:finance/models.py:384`), but nothing reads it any more, because `statement_params` (`main:finance/engine/statements.py:200-212`) prefers `ruleset_snapshot.params`. Re-submitting does **not** refresh the numbers. This only matters if settings changed between the original submission and the upgrade.
- **Confirmed (status 2) -> frozen Obligation rows** (:165-215): one row per Transaction, in pk order. Cents are `int((amount*100).to_integral_value())`, which is exact for `max_digits=6, dp=2`. The sign gives the direction (negative means member -> section). `category="legacy"`, `rule_id="legacy"`, `label=reference[:200]` (only the obligation copy is truncated), `frozen_at=confirmed_date or now`. Then a balancing row `participant_contribution`/`balance` with `abs(net)`. A confirmed statement with no transactions gets no rows.
- **Submitted (status 1): deliberately no rows** (:49-52, :165). They "materialise on next touch". In practice `Statement.save()` does not materialise submitted statements (`main:finance/models.py:361-372`). Only `submit()` (:391) and `Bill.save/delete -> _refresh_statement` (`main:finance/models.py:1426-1433`) freeze them. The approve/_pay_out path (`main:models.py:933-952, 750-804`) does **not** freeze. With no constraint rows, `current_constraint_rows` returns `[]` (`engine/statements.py:863-866`). So a pre-upgrade submitted statement can be paid out on main and stay **row-less forever**. It is then evaluated live on every read (`models.py:412-416`) and skipped by `verify` (`engine/statements.py:1103-1104`, `not rows`).
- Reverse `unbind` (:218-225): **deletes ALL Obligation rows and ALL RuleSet rows**, including frozen payouts and versions created *after* the upgrade, and clears bindings. Lossy if run after the system has been used. Settings snapshots survive, so v2.0.1-style recompute is possible, but approval/override records go with 0017/0020 anyway. Unverified: `RuleSet.supersedes` is `PROTECT` (0015:385), so deleting a chain of several versions in one queryset may raise `ProtectedError` depending on how Django's collector orders the deletes.

#### 0017_approvals, 0020_approval_signers
Schema only: approval tables and fields, plus unique constraints on new empty tables. No existing row is touched. Reverse drops signatures and overrides (lossy after use).

#### 0018_statement_inputs
Adds `Statement.inputs` JSON `{}`. No data.

#### 0019_obligation_superseded
Adds `Obligation.superseded_at` NULL, plus a help_text AlterField. Existing legacy rows become live (NULL). **Reverse is semantically lossy:** superseded rows become indistinguishable from live ones, so an older reader would sum several generations.

#### 0021_statement_answers_from_columns (main:.../0021...py:56-72)
For **every** statement it copies columns into `inputs`, and the columns win over any stale `inputs` value:
- `night_cost` (DecimalField(5,2), NOT NULL, default 0) -> `str(Decimal(x or 0).quantize(0.01))`, e.g. `"27.00"`, `"0.00"`. Lossless: the column already had 2 dp and no NULL existed. `or 0` maps 0 to `"0.00"`.
- `allowance_to` M2M -> sorted list of member pks (`[]` if none).
- `subsidy_to`, `ljp_to` FK (SET_NULL) -> int pk or JSON `null`. No null/False confusion: these were nullable FKs, never booleans.
- Other keys already in `inputs` are kept (:62).
- Reverse `columns_from_answers` (:75-96) works, but: a member deleted in the meantime comes back as NULL or is dropped from the M2M; M2M order is irrelevant; a `night_cost` > 999.99 entered after the upgrade **fails** to reverse (the column is max_digits=5); stale pre-0021 `inputs` values for the 4 keys are not restored.

#### 0022_remove_statement_heidelberg_columns
Drops `allowance_to` (with its M2M through table), `ljp_to`, `night_cost` and `subsidy_to`. Reverse re-creates them **empty**, so the data only comes back if 0021 is reversed too (documented :1-8). Main reads them through properties over `inputs` (`main:finance/models.py:285-306`; `night_cost` uses `cvt_to_decimal`).

#### 0023_approval_constraint_superseded, 0025_approval_constraint_override_withdrawn
AddField nullable `superseded_at`, and `override_withdrawn` with default "". No data change. Reverse drops them, with the same "superseded rows look live again" problem as 0019.

#### 0024_ruleset_retired_at
AddField and a RunPython backfill from successor `imported_at` for retired rows only. After a fresh v2.0.1 upgrade there is exactly one active row, so it is a no-op. Reverse is noop + drop column (loses the record).

#### Other apps v2.0.1 -> main (none touch finance amounts)
members 0050 (login key expiry), 0051 (`Intervention.duration` nullable; LJP proposal data, schema only, no rewrite), 0052 (`invitationtogroup.confirmed_at`), 0053 (RunPython: creates group `settings.YOUTH_LEADER_GROUP` if missing), logindata 0003-0005 (tokens, 2FA), mailer 0008-0011, feedback 0002-0003, new app equipment 0001-0005. `mailer/0009` was edited after v2.0.1 (only a comment). No migration outside finance reads or writes statements, transactions or bills.

### Runtime: when are values (re)computed on main?
- Binding happens **once, at creation** (`main:finance/models.py:361-369`, `bind_ruleset` only if `_state.adding`). No code re-binds existing statements on ruleset publish or settings change (grep: `bind_ruleset` is only called from models.py:369). A settings.toml change, plus a container restart (`importruleset`) or the beat poll (`finance/tasks.py:36-50`), creates a **new** version (new hash, `versions.py:328-387`). Only statements created later bind to it. **Drafts opened before the change keep the old numbers**, whereas in v2.0.1 drafts were live.
- Drafts: `materialise()` on every save (non-frozen rows, deleted and rewritten, `engine/statements.py:319-379, 382-393`).
- Submitted: frozen at `submit()` (`models.py:374-391`). Re-frozen (old rows superseded, not deleted) only on a Bill save or delete while submitted (`models.py:1426-1433`). Confirmed: never touched again (`_refresh_statement` returns early).
- `rule_result` (`models.py:394-416`): if submitted and rows exist, read the rows; otherwise evaluate live using `statement_params` (`engine/statements.py:200-212`). The fallback to `parameters()` (`engine/context.py:90-105`, which reproduces v2.0.1 `settings_snapshot` semantics) is effectively dead for migrated data, because 0016 gave every statement `params`.
- `verify` (`engine/statements.py:1076-1156`, daily beat) skips `legacy` rows (:1108-1112) and statements without rows.

### (a)-(f)
**(a) CONFIRMED:** transactions are byte-identical; the obligation rows mirror them to the cent; `total` (net_out SECTION over non-balance transfers, `models.py:1196-1204`) equals the sum of the transactions. **Caveat:** per-category figures read from legacy rows are 0 (`models.py:1086-1088, 1132-1134, 1145-1150, 1191-1193`, all via `rule_result.total_of(category)`). So summaries, PDFs and `total_theoretic` re-rendered for an old paid statement show 0 € allowance, subsidy, org fee and LJP. Display figures that still compute themselves (`allowance_per_yl`, `nights_per_yl`, etc.) use the snapshot params.

**(b) SUBMITTED:** nothing stored changes. The figures are recomputed by the ported Decimal rules with the statement's own snapshot params. Parity with v2.0.1 is pinned by `finance/tests/parity.py` only for its scenario set (`DIFFERENCES` contains only "awkward" entries, :592ff). Under default params it is cent-equal for allowance, travel, nights and org fee (integer km, 2-dp rates). **The LJP 90 % branch is not:** v2.0.1 `float(1-LJP_TAX)*0.9*float(x)` with `ROUND_HALF_DOWN` (`v2.0.1:finance/models.py:678-699`, `utils.py:66-67`) vs `Decimal("0.9")*x` with `cents()` HALF_DOWN (`main:finance/rulesets/heidelberg/__init__.py:61, 73-81, 273-291`). Brute force over 0.01..1999.99 with LJP_TAX=0: **12 708 of 199 999 sums differ by 1 ct**, always 1 ct **lower** on main (e.g. 100.05 -> 90.05 vs 90.04; 412.35 -> 371.12 vs 371.11). If v2.0.1 already generated transactions, `transaction_issues` reports a mismatch and the officer must regenerate. Approval: no constraint rows exist, so one signature pays out, as before. See also the "row-less forever" point under 0016.

**(c) DRAFT:** at the upgrade moment they compute with exactly the settings in force (0016 reads settings at migration time), so a non-default `ALLOWANCE_PER_DAY` etc. **is honoured**, because it is captured into the version params. Differences: (1) the stale-snapshot rejected drafts (above); (2) later settings changes no longer apply to them; (3) float -> Decimal half-cent cases (LJP, or any non-default rate with 3 dp such as 0.155 €/km; see `tests/parity.py` DIFFERENCES).

**(d) settings_snapshot:** in v2.0.1 it was captured as floats at `submit()` (forced, `models.py:234-235`) and at `confirm()` if missing (:399), and backfilled by 0013 for status 1/2 from settings at migration time (`v2.0.1:.../0013...py:21-28`; note the backfill means pre-0013 statements got *then-current* settings, not their real historic ones). It was read only when status ∈ {1,2} and the key is present (`models.py:196-199`). Main honours it **once**, by converting it into `ruleset_snapshot.params` in 0016. After that it is written but never read for computation.

**(e) Reversibility:** every finance migration has a reverse, but data-preserving reversal holds only right after the upgrade. Lossy: 0016 (deletes all rulesets and obligations, including post-upgrade frozen payouts), 0017/0020 (signatures and overrides), 0019/0023 (superseded vs live distinction), 0021 (fails on night_cost > 999.99; deleted members become NULL), 0022 alone (columns come back empty), 0024 (retired_at), 0013 reverse (noop data, drops the snapshot column). 0026/0027 drop the settlement groups and payout mode.

**(f) #361:**
- `#361:finance/migrations/0026_settlement_group.py`: AddField `settlement_group` VARCHAR(50) default "" on Obligation **and** Transaction. No row is read or rewritten. "" bundles as before (`models.py` reduce key `(member, ledger, settlement_group)`), so existing statements and bookings are unchanged.
- `0027_ruleset_payout_mode.py`: AddField `RuleSet.payout` default "self" on all rows. The docstring says it is "copied onto every statement's snapshot", but **no RunPython writes it into existing `ruleset_snapshot`s**. Statements read `snapshot.get("payout") or SELF_PAYMENT` (`#361:finance/models.py:383-385`), so existing ones read "self", which is correct for Heidelberg.
- #361 edits `finance/rulesets/heidelberg/__init__.py` (+`payout = SELF_PAYMENT`) and `kompass/rules.py`, so the source hash changes. The first `importruleset` after deploying #361 creates and activates a **new version**, and the 0016 version is retired. Existing statements stay bound to the old snapshot. Params are the same, so amounts are the same.
- **Graph:** #361's base 839fe2b5 already has finance 0001-0025, and main changed **no** finance migration after that base (`git log 839fe2b5..main -- '*/migrations/*'` shows only members/logindata/feedback/equipment). #361 adds migrations only in finance (0026 depends on 0025, 0027 on 0026). After merging there is one linear leaf per app: **no numbering or leaf conflict, and no `makemigrations --merge` needed.** `git merge-tree` main vs #361 shows **text conflicts** in `finance/models.py`, `finance/api/router.py`, `finance/tests/models.py`, `finance/locale/de/.../django.po`, `members/models/member.py`, and 2 frontend files, but **none in migration files**. Not verified (no Django here): whether the merged models need an extra migration (`makemigrations --check`).

### What the migration tests prove (main:finance/tests/migrations.py)
- `StatusMigrationTestCase` (:25-91): 0009->0010 status mapping.
- `StatementSettingsSnapshotMigrationTestCase` (:94-137): 0013 backfills status 1/2 with settings (floats + captured_at) and leaves drafts `{}`.
- `RulesetStoreMigrationTestCase` (:140-256), 0015->0016:
  - one version is created, named heidelberg, active, with `params` == settings and `hash == version_hash(...)` (:196-204);
  - every statement is bound; the draft gets the settings value; submitted/paid get the snapshot value as `"17.0"`/`"19.0"`; `captured_at` is not copied (:206-219);
  - a paid statement's transactions 42.00/-12.00 become rows 4200 section->member, 1200 member->section, and balance 3000 participants->section, frozen, `category="legacy"`; draft/submitted/empty-paid get no rows (:221-245);
  - reversal clears rows and bindings (:247-256).
- `AnswersFromColumnsMigrationTestCase` (:259-395), 0020->0022: values and format (`"27.00"`, sorted ids, null), columns win over stale `inputs`, foreign keys preserved, columns dropped, round trip, deleted member -> NULL.
- `RetiredAtMigrationTestCase` (:398-459): the 0024 backfill.
- **Not covered:** a draft with a stale `settings_snapshot` (the fixture draft has none); any end-to-end check that a migrated SUBMITTED/CONFIRMED statement's `total` and per-category figures equal v2.0.1's (the legacy-category zeros and the LJP half cent would show up there); the full chain 0013->0025 on one dataset; 0014/0017-0020/0023/0025; non-default settings at migration time beyond the defaults.
- `#361:finance/tests/migrations.py` is main's file minus the `MigrationTestCase` tearDown base class (main added it later for PostgreSQL; it auto-merges). It has **no tests for 0026/0027** (grep finds none).
- Related: `main:finance/tests/parity.py:759-781` proves that a statement submitted *on main* is settled against its snapshot (22.0) after the settings change. It does not exercise a migrated statement.

# Appendix D: pr361

## D — PR #361 (configurable section rules) vs. a default Heidelberg deployment

Refs: base `839fe2b5`, #361 head `bb5ef099` (`upstream/feat/finance-configurable-rules`), main `249fe38b`.
`#361:` = /task/wt-361, `main:` = /task/wt-main, `base:` = /task/wt-361base. Analysis only, no repo files changed.

### TL;DR
* **Money parity for Heidelberg is preserved.** Same transfers, amounts, recipients, bundling, summary PDF and payout
  flow. Heidelberg declares no `rows`, `decimal`, `choice`, `source`/derived, seed, settlement group or `relevant_inputs`
  override, and `payout = SELF_PAYMENT` / default `override` reproduce the old behaviour exactly.
  `tests/parity.py` is **unchanged** by #361 (empty diff), so the old cent-exact parity suite still holds.
* **Semantic changes that do reach Heidelberg** (all small, most of them bug fixes):
  1. A stored answer that is no longer among the offered options (or exceeds `max`) is now an **engine error that
     blocks the statement**. Before, it was read and paid out (subsidy/LJP) or only flagged through `allowance_to_valid`.
  2. **Wider visibility.** Anyone holding `process_statementsubmitted` (Heidelberg's "Freigabe" eligible set) now gets
     `view_obj` and sees every *submitted* statement in the list, even without `view_global_statement`.
  3. `validity` now checks `INVALID_ALLOWANCE_TO` first, so the message shown can change.
  4. Bill deletion through a queryset (admin bulk delete) now re-resolves the statement.
  5. The object predicates return False on `None` instead of raising `AssertionError`.
  6. The override needs the overrider to be in the step's eligible set. For Heidelberg that is effectively the same set.
  7. API/UI additions: `/form` serves `null` for no-longer-offered answers, plus new response fields. The SPA route
     `/finance/statements/:id/approval` is removed.
  8. The Heidelberg source hash changes, so the **next import creates a new RuleSet version**.
* **Ludwigsburg cannot become active by accident.** It lives in `deploy/ludwigsburg/rules`, outside the app package.
  It is active only when `[finance] ruleset` (`settings.FINANCE_RULESET`) names a directory under `CONFIG_DIR_PATH`
  that contains it. Unset falls back to `finance/rulesets/heidelberg`.
* **Merge conflicts with main (7 files).** Two are dangerous if resolved naively:
  * `create_statement`: taking #361's side **drops #410's `_bindable_excursion` guard**.
  * `send_summary`: taking #361's side **drops #419's `discard_render` cleanup**.

  The `members/models/member.py` conflict must keep main's subquery dedupe **and** #361's signer clause.
  TeX escaping is fine after the merge: the new rows use `esc_all`, and main's TeX engine escapes everything anyway.

---

### 1. Ruleset selection / Ludwigsburg
* #361:jdav_web/finance/engine/versions.py:86-106 is unchanged by #361. `ruleset_directory()` reads
  `settings.FINANCE_RULESET`. If it is empty, `configured_directory()` uses `reference_directory()`, which is
  `finance/rulesets/heidelberg`.
* Ludwigsburg lives at `deploy/ludwigsburg/rules/` (`__init__.py`, `rates.py`, 29 case files). The production Dockerfile
  does `COPY . /app`, so the files ship in the image (#361 `.dockerignore` only adds `.claude/`). They are inert unless
  `CONFIG_DIR_PATH/<FINANCE_RULESET>` points at them. Nothing in `jdav_web/` imports them; the tests read them through
  `check_directory`, e.g. #361:tests/override.py:434-441.
* Activation happens through import: container start, admin "Import from configuration", the optional celery poll
  (#361:finance/tasks.py:38-50), or `manage.py importruleset`. There is no DB toggle that would select Ludwigsburg
  without its directory being configured.
* `deploy/config-template/rules/__init__.py` only changes comments (it documents choice/source/options_source/step).
  Behaviour-preserving.

### 2. Heidelberg ruleset itself
* #361:finance/rulesets/heidelberg/__init__.py:55,94-101 adds `payout = SELF_PAYMENT`, which is the default anyway.
  Behaviour is preserved, **but** the version hash covers the sources (#361:engine/versions.py:140-146). The next
  import therefore stores **a new RuleSet version**, with `valid_from` = now since Heidelberg declares none.
  * Statements created afterwards bind to the new version (#361:engine/statements.py:275-289); older ones keep theirs.
  * Old snapshots lack `"payout"`. `Statement.payout_mode` falls back to `"self"` (#361:models.py:359-367) and
    `override_policy` falls back to the class default `OVERRIDE_BY_SIGNERS`, so the old versions behave the same.
* Heidelberg's `approval()` (#361:heidelberg/__init__.py:332-353, unchanged) is one step "Freigabe", `applicable=True`,
  `required=1`, `eligible = permission_holders("finance.process_statementsubmitted")`. Superusers are included
  (#361:engine/context.py:109-131). This matters for the visibility and override points below.

### 3. Engine
| Area | #361 change | Class | Heidelberg? |
|---|---|---|---|
| `engine/context.py` build_context | `asking(ruleset, ctx, form=False)` replaces `ruleset.inputs()`; adds `supplied` (derived) answers | preserving: no `source` declarations, so `supplied == {}` | no |
| `engine/evaluation.py` evaluate (#361:368) | also calls `relevant_inputs` (the form). Base: only `inputs` (base:evaluation.py:292) | preserving: Heidelberg uses the default `relevant_inputs = inputs` | no |
| `engine/evaluation.py` `_answered` (#361:283-349, problems at 382-395) | an answer outside its declared domain (member not in `options`, set over `max`, withdrawn choice) is **dropped and reported as an error** ("the answer to 'subsidy_to' is not one these rules offer any more…"). Base (base:evaluation.py:277; base:answers.py coerce_input) read the stored value with no domain check | **semantic** | **yes**, see example A |
| `EMPTY["choice"]` | `None` becomes `""`; new `decimal`/`rows` types | preserving | no (no choice inputs) |
| `_validate` | settlement group has to be a str of at most 50 chars | preserving (default `""`) | no |
| `engine/statements.py` materialise (#361:350,393) | retire + write in one `transaction.atomic()`; constraints computed before anything is retired | preserving (only the failure mode differs: the old generation survives) | only on failure |
| `override_policy` / `forbid_against` (#361:784-826) | new | Heidelberg: default `Override(allowed=True)` | see §5 |
| `verify` (#361:1201-1219) | also compares `settlement_group` | preserving: old rows `""` and Heidelberg transfers `""` | no |
| `engine/versions.py` (#361:246-330, 409-436) | `declared_payout`/`payout_problems`/`declared_override`/`override_problems`; `payout` stored on RuleSet | preserving for Heidelberg (valid values) | new version row only |
| `engine/cases.py` | optional 5th column (settlement group) | preserving: Heidelberg's 4-col cases are compared on 4 columns | no |
| `engine/approval.py` | `_first_forbid` renamed to `first_forbid` | rename only | no |

**Example A (semantic).** Heidelberg trip, leader L answered as `subsidy_to` (or `ljp_to`). L is later removed from the
trip's Jugendleiter, or `approved_staff_count` drops below `len(allowance_to)`.
* base: the evaluation reads `subsidy_to = L` and pays L.
  `allowance_to_valid` only flags `allowance_to` against `real_staff_count` and the leader set (main:models.py:571-585),
  not subsidy/LJP and not `approved_staff_count`.
* #361: the answer is dropped, `rule_result.errors` is non-empty, and nothing is materialised. A submitted statement's
  rows and constraint rows are retired, so nobody can sign until the answer is re-given. `/form` serves `null` for that
  key (#361:inputs.py:384-395).

This is arguably the right fix, but it changes behaviour for Heidelberg.

### 4. inputs.py
* `declarations()` is now `asked(statement)[0].form`; base used `relevant_inputs` under `no_queries`. Same for Heidelberg.
* `answerable()` filters out derived questions; this is a no-op for Heidelberg.
* `seeded()` returns `{}` without `rows` + seeds, so create/update/admin-inline seeding is a no-op for Heidelberg.
* `clean()` refuses derived keys; no-op for Heidelberg.
* The refusal message for an unoffered person now depends on `about_an_excursion`. On a Heidelberg statement **without
  an excursion** it changes from "Only youth leaders of this excursion may receive contributions." to "This person is
  not one of the people these rules offer." (#361:inputs.py `_not_offered`; base:inputs.py:239,271). Text change only.
* `/form` payload (#361:inputs.py `form()`; router #361:622-639; base router `rendered_inputs` main:734):
  * new keys `steps`, plus per-declaration `choices`/`fields`/`step`/`derived` (additive);
  * **answers no longer offered are served as `null`**, where base served the stored value. Semantic, small.
* `signals.forget_member` handles rows; for Heidelberg it is the same set of party keys. Preserving.

### 5. Models / permissions
* **view_obj widened** (#361:models.py:208-219 vs main:models.py:200-202): `| is_named_signer | may_sign_now`.
  * `names_as_signer` (#361:843-879) is true for any submitted statement whose applicable step lists the member as
    eligible. Under Heidelberg that is everyone with `process_statementsubmitted`, including superusers.
  * The list follows suit: `Member.filter_statements_by_permissions` gets `| Statement.naming_signer_q(self)`
    (#361:members/models/member.py:541-547; #361:models.py:882-896; `ApprovalConstraint.objects.naming` in
    #361:store.py). It costs one extra bulk query per list request and reads every applicable constraint row.
  * Effect: the default Finance group (members/migrations/0045) already has `view_global_statement`, so there is no
    change there. A custom group/user with `process_statementsubmitted` but **without** `view_global_statement` now
    sees all submitted/confirmed statements in list and detail. **Semantic: wider access.**
* `approve_obj` is now `may_sign_now`, the same expression as before (main:212). Preserving.
* finance/rules.py predicates: `assert statement is not None` (main:rules.py:12,19,31,54) becomes `return False`. A
  global `has_perm("finance.view_obj_statement")` without an object used to raise `AssertionError` and now returns False.
  Semantic, a bug fix, affects all deployments.
* **Override scope** (#361:models.py:1111-1170): a new `policy.allowed` gate (true for Heidelberg), plus "only a step you
  could sign" (`member.pk in state.eligible`, or, for an account without a member, a non-empty set), plus the role
  restriction (none for Heidelberg). Heidelberg's eligible set is exactly the holders of the permission the endpoint
  already demands (#361:router override: `authorize(process_statementsubmitted)`), so this is **effectively
  preserving**. Edge cases:
  * a member listed in a forbid: Heidelberg has no forbids, so none;
  * an inactive user with the permission is still in the holder set either way.
* **validity order** (#361:models.py:749 vs main:models.py:644-648): `INVALID_ALLOWANCE_TO` now comes before
  `NON_MATCHING_TRANSACTIONS`/`MISSING_LEDGER`. `is_valid` is unchanged; only the reported reason (`validity`, the
  admin/API message) can differ when several problems are present. Semantic (display), affects Heidelberg.
* **Payout mode**: `payout_handoff` is False for Heidelberg, so `_pay_out` does not mail (#361:1228). `confirm_statement`
  `if send and not handoff` gives the same behaviour (#361:router:402-429). The admin confirm still mails when `send` is
  requested (#361:admin.py:235-246). `template_context` gives `handoff=False, orders=[]`, so the PDF is byte-identical
  (the `{% if statement.handoff %}` block at #361:statement_summary.tex:115). Preserving. Test:
  #361:tests/payout.py:480-505,657-694.
* confirm refusal wording (#361:router:403-428): "Statement is not ready…" is replaced by "still waiting for
  approvals…" only when `submitted and not fully_approved`. With Heidelberg's `required=1`, one signature completes the
  approval, so this is reachable only when the confirmer is not eligible (e.g. account without member record and empty
  holder set). Practically preserving.
* **settlement_group** (migrations 0026, 0027 additive with default `""`; `reduce_transactions` key at
  #361:models.py:1290-1346 vs main:997-1005): Heidelberg emits `""` everywhere, so bundling is identical. Preserving.
* **Bill deletion**: `Bill.delete` override removed (main:models.py:1419) and replaced by a `post_delete` signal for
  Bill/BillOnExcursionProxy/BillOnStatementProxy (#361:signals.py:233-281), only when `origin` is a Bill or a Bill
  queryset.
  * Single-instance delete: same as before.
  * **Queryset/bulk delete now also refreshes**, which base skipped. Semantic bug fix that affects Heidelberg.
  * A statement-cascade delete still does not refresh.
* `send_summary` now returns the mail status. All callers ignore it except `hand_over`. Preserving.
* New API fields: `StatementOut.payout_mode` ("self"), `transfers[].settlement_group` (""),
  `approval.completes_approval`, and `constraints[].may_override`. Additive; the request schemas gain no required field.

### 6. TeX
* #361:statement_summary.tex:109-151 adds the "Überweisungsaufträge" block. It is guarded by `statement.handoff`, so it
  is never rendered for Heidelberg.
* Every user-controlled value in the block uses `|esc_all` (recipient, iban, reference, settlement_group). `amount` and
  `orders_total` are Decimals.
* After the merge with #419, main's `TexEngine` escapes every `{{ }}` (main:contrib/tex.py:83-91), and `esc_all` returns
  `TexSafe` (main:members/templatetags/tex_extras.py:19-26), so there is no double escaping and no gap. The template
  auto-merges cleanly.

### 7. Conflicts with main (`git merge-tree --write-tree upstream/main upstream/feat/finance-configurable-rules`)
Conflicting: `frontend/src/components/ui.tsx`, `frontend/src/features/finance/StatementReview.tsx` (2 hunks),
`jdav_web/finance/api/router.py`, `jdav_web/finance/locale/de/LC_MESSAGES/django.po`, `jdav_web/finance/models.py`,
`jdav_web/finance/tests/models.py` (2 hunks), `jdav_web/members/models/member.py`. No migration-number clash: main
stops at 0025, #361 adds 0026/0027.

1. **router.py `create_statement`** (merged tree ~l.315).
   * main (#410): `excursion = _bindable_excursion(request, payload.excursion_id)`, which checks
     `add_obj_statementonexcursionproxy` (you lead the trip) and uniqueness; main:router.py:308.
   * #361: the old `get_object_or_404` + uniqueness check, plus `Statement(...)` unsaved, then
     `statement.inputs = seeded_rows(statement)` and `save()`.
   * **Taking #361's side silently removes the stage/binding lock from #410.** Correct resolution:
     `excursion = _bindable_excursion(...)`, then `statement = Statement(...)`, seed, save.
2. **router.py `update_statement`** auto-merges correctly: main's `_guard_excursion_release`/`_bindable_excursion`
   stays, and #361's re-seed sits inside `if excursion_changed`. The submitted guard is kept. #361 adds **no new
   endpoints**: rows/derived answers travel through the existing `PATCH /statements/{id}` `inputs`, which keeps the
   `statement.submitted` refusal. Bills keep main's `_guard_bill_fields`/`_guard_statement_draft`. So the #410 stage
   locks are not bypassed, provided item 1 is resolved correctly.
3. **models.py `send_summary`** (merged ~l.1670).
   * main (#419): `try: send_mail(...) finally: discard_render(filename)`.
   * #361: `return send_mail(...)`.
   * Taking #361's side **leaves rendered PDFs on disk / in the sandbox dir**, and the `discard_render` import becomes
     unused. Correct resolution: `try: return send_mail(...) finally: discard_render(filename)`.
   * Also check that main's `pin_rule_result` (#376) does not cache a stale result across `_pay_out` and `hand_over`.
     Both read `rule_result` on a fresh instance in the API, so this is probably fine.
4. **members/models/member.py `filter_statements_by_permissions`** (~l.569).
   * main (#376/#417): `mine = queryset.filter(created_by | jugendleiter)`, then `queryset.filter(pk__in=mine.values("pk"))`,
     which deduplicates the join.
   * #361: adds `| queryset.model.naming_signer_q(self)` to the un-subqueried filter.
   * Resolution: add the third clause inside `mine`. Taking #361's side brings back the duplicate rows main fixed.
5. **finance/models.py, other hunks**: `rules_permissions`, `reduce_transactions`, `validity`, `Bill.delete` and the
   `Transaction` field all auto-merge. main did not touch `Bill.delete`, so #361's removal applies cleanly.
   * Note: main #421 keeps `refunded` editable "until paid out (confirmed)". In handoff mode, "confirmed" means *handed
     over*. That is irrelevant for Heidelberg (self mode).
6. `django.po` and the frontend files are textual conflicts. #361 deletes `StatementApproval.tsx` and the
   `/finance/statements/:id/approval` route (#361:frontend/src/features/finance/routes.tsx). This is a UI change for
   Heidelberg users: bookmarks break and the record becomes a tab of `/:id`.
7. `tests/models.py`: test-only conflict.

Not conflicting, but worth checking after the merge:
* main #414 (is_staff for the API) and #417 (no IBAN/contact data in the API): #361 adds IBANs only to the TeX
  `payment_orders` (handoff mode), not to any API schema. OK.
* main #403 (Postgres): `ApprovalConstraint.objects.naming` deliberately avoids JSON `contains`, so it works on both
  databases. OK.

### 8. Parity and new tests: what they assert for Heidelberg
* `tests/parity.py`: **no diff in #361**. It still pins Heidelberg against the legacy float arithmetic: five aggregates
  (`total_allowance`, `total_subsidies`, `total_org_fee`, `paid_ljp_contributions`, `total`), per-member
  `transaction_issues` targets, generated transactions, a submitted statement settled against its own snapshot, the
  no-trip branch, and the section netting to zero (parity.py:655-800).
* `tests/payout.py` (Heidelberg-relevant):
  * the reference import records `payout == "self"`, also in the snapshot (225-230);
  * a ruleset that declares nothing gets "self" (152);
  * a statement bound to nothing reads "self" (335);
  * `SelfPaymentIsUntouchedTestCase`: confirming a Heidelberg statement sends **no mail by itself** (480-505);
  * `SelfPaymentPaperIsUntouchedTestCase`: the summary has no "Überweisungsaufträge" and no IBAN; `handoff=False`,
    `orders=[]` (657-694);
  * the legacy admin confirm still mails on request in self mode (898);
  * the template config pays "self" (295).
* `tests/override.py`:
  * Heidelberg's `override == OVERRIDE_BY_SIGNERS`, and `declared_override` gives `Override(allowed=True, roles=())`
    (429-432);
  * the template keeps the default (443);
  * the scope limits are tested on a synthetic two-step ruleset, not on Heidelberg.
* `tests/quantities.py`: tests the `decimal` type and Ludwigsburg's duration. Nothing Heidelberg-specific; it implies
  the money type is untouched (`test_the_cent_is_money_s_rule_and_not_this_one_s`).
* `tests/refreeze.py`: synthetic `TwoStepsThatCanBreak` ruleset. Bill deletion by queryset, instance, statement or proxy
  re-creates the approval record once; a statement delete writes none; a rules failure mid-resolution retires nothing;
  write failures roll back the whole generation. These are generic engine guarantees, and Heidelberg benefits from them.
* No new test pins Example A (domain-dropped answer leads to an error) **for Heidelberg specifically**. It is covered
  generically in tests/engine.py.
