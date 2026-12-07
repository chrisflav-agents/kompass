[319] Admin-removal gap analysis: report.md (main @ 54afcd39, 2026-12-05)
    # Kompass: gap analysis for removing the Django admin (main @ 54afcd39)
    
    Read-only analysis of /tmp/kmain/chrisflav-kompass-54afcd3. Paths are relative to `jdav_web/` unless prefixed.
    Detailed per-area notes (file:line tables): members.md, finance_mailer.md, small_apps.md, deps.md, deploy.md (same dir).
    Nothing was executed; "probable" items need a test to confirm.
    
    ## 0. TL;DR
    * Functional coverage of the SPA/API is high (members, excursions, groups, finance flow, mailer, CMS, events, users/groups, 2FA, tokens are there).
    * **It is not safe to remove the admin today.** The API is *looser* than the admin in several places (section 2a); fix those first — they are live now, since the SPA/API is already deployed on the pilot domain.
    * About 12 admin features have no API/SPA equivalent (section 2b), including operational ones (finance RoleAssignment/RuleSet, mail-bounce reactivation, deleting transactions to regenerate them, celery-beat tasks, legacy `material` data).
    * There are hard blockers in code: a migration depends on `admin` (`mailer/migrations/0011_message_created_at.py:17,41`), `reverse("admin:...")` in two mails to youth leaders, `MarkdownxField` in startpage models, and ~200 admin references in tests under a 100% coverage gate.
    * The cutover is a **breaking operator change** (proxy target, settings.toml, OAuth client registration). `deploy/docker-compose.yaml` pins `:latest` and there is no release/semver policy yet (issue #232 is open), so making the SPA the default must wait for a release decision.
    
    ## 1+2. Inventory and coverage matrix
    
    ### 2a. Permission regressions (API looser than admin) — highest priority
    | # | Sev | Where | Admin behaviour | API behaviour |
    |---|---|---|---|---|
    | S1 | HIGH | `contrib/api/auth.py`, `/o/authorize`, `frontend/src/components/Layout.tsx:10` | Only `is_staff` users can enter the admin. OIDC users outside `OIDC_GROUP_STAFF` (`logindata/oidc.py:63`) and users created with `is_staff=False` are locked out | Nothing checks `is_staff`. Any active account with a token gets the SPA/API with all its rules permissions. (`media_access` still checks `is_staff`, `jdav_web/views.py:97`, which is inconsistent.) Needs an explicit decision: enforce `is_staff` in `OAuth2Bearer`, or document the change |
    | S2 | HIGH | `members/api/schemas.py:135-231` (MemberOut), `:382` (ExcursionOut) | `field_view_permissions` (`members/admin.py:392,948,1965`) hide `user`, `good_conduct_certificate_presented_date`, `has_key`, `has_free_ticket_gym` without `may_set_auth_user`/`may_change_organizationals`, and `approved`/`approval_comments` without `view_approval_excursion` | Always serialised to anyone with `view_obj_*`; the SPA renders them (`features/members/routes.tsx:1296`, `activities/Excursions.tsx:725`) |
    | S3 | HIGH | `PATCH /api/members/trainings/{id}`, `members/api/router.py:497-521` | `participated`/`passed` need `members.manage_success_trainings` (`members/admin.py:186-187`) | Only `change_obj_membertraining` on the owner, so a member can mark their own training as passed. `member_id` can also be reassigned to any member without a check. `manage_success_trainings` is used nowhere in the API |
    | S4 | HIGH | `_apply_message`, `mailer/api/router.py:133-146` | `to_members`/`reply_to` choices limited to members the user may list (`members/admin.py:122-157`) | Any member ids are accepted, so a youth leader can mail any member via the API (the SPA only offers the scoped list). Same for EmailAddress `to_members` (low risk: needs a global perm) |
    | S5 | MED | `finance/api/router.py:184-188,300-304` | Statement `excursion` is read-only in the admin (`finance/admin.py:127`) | Any excursion id can be attached on create/edit. That exposes the excursion's finance overview (participants, IBAN validity) and allows submitting for it. The uniqueness check is skipped (500 on a duplicate) |
    | S6 | MED | `_authorize_bill_change` `finance/api/router.py:92-108,480`; proof upload/bill create `:452,503` | After submit only `costs_covered` is editable (`finance/admin.py:524`); after confirm nothing is (`:71`) | Global bill/statement change perms allow changing amounts, payer, `refunded` and proofs on submitted/confirmed (paid-out) statements |
    | S7 | MED | `DELETE /api/members/registrations/{id}` `members/api/router.py:400`, `/unconfirm`, demote-to-waiter | `AccountGuardAdminMixin` login-refusal check | Check skipped: unconfirm a privileged member, then delete them as a registration (account-takeover guard bypass). Demote has the same gap in the admin |
    | S8 | MED | excursion participants `members/api/inlines_excursion.py:61`, note-list members `schemas.py:918`, excursion leaders `schemas.py:400` | Inlines show names only | The full member summary (email, phone, birth date, comments) is embedded, including members the caller may not open. Use `MemberRef` |
    | S9 | MED | `logindata/api/admin_router.py:140-361` | Admin uses proxy codenames `logindata.*_logindatum` / `logindata.*_authgroup` (`logindata/models.py:9-29`, `admin.py:212-213`) | API checks `auth.*_user` / `auth.*_group`. Account managers are locked out of the SPA, and `auth.*` holders (inert before) gain account management. Needs a data migration or a code change, plus a decision |
    | S10 | LOW | list endpoints (`members/api/router.py:320`, list_messages, list_excursions) | Changelist also needs the global `view_<model>`/`change_<model>` model perm | Row scoping only (`contrib/permissions.py:11 scope_queryset`, which itself mirrors `FilteredQuerysetAdminMixin` correctly). Probably benign; decide explicitly |
    | S11 | LOW | LJP/participant rows; invite-as-user/password reset; `GET /groups` | Leaders only / bulk scoped / view_group | `change_obj_freizeit` includes global; fetch by id unscoped; led groups returned without view_group (intentional per docstring) |
    | S12 | LOW | transaction edit `finance/api/router.py:559` | `change_statement` (global) + `change_transaction` | `process_statementsubmitted` only. Different gate, not clearly looser |
    | — | info | validation | Admin forms check IBAN, group-name regex, leaders limited to "Jugendleiter" group, startpage `urlname` regex (`startpage/admin.py:26-52`) | Not repeated in the API (data integrity, not authz) |
    
    What is consistent (verified by the forks): row scoping via `scope_queryset` everywhere; write-side field-change permissions for members (`members/api/router.py:117-121`); finance generate/reduce/confirm/reject/unconfirm/summary global perms; ledgers; message/attachment object perms; draft-only delete; logindata `rights` refusals (slightly stricter).
    
    ### 2b. Feature coverage (MISSING / PARTIAL only; everything else is COVERED, see the per-area notes)
    | Admin feature (source) | Status | Gap |
    |---|---|---|
    | members `create_object_from` (`members/admin.py:489`): new excursion/message from a selection, add to an existing list/excursion/message | PARTIAL | Only "new note list" and the crisis list exist |
    | mailer `?members=[ids]` pre-fill (`mailer/admin.py:122`, used from `members/admin.py:478,510,520`) | MISSING | "Write a mail to the selected members" from the member list |
    | Ad-hoc crisis intervention list (`members/admin.py:818`) | PARTIAL | The API accepts youth leaders/groups; the SPA modal doesn't send them |
    | Unconfirmed registrations / waiters: bulk confirm, demote, invite | PARTIAL | One at a time only; "pending/confirmed invitation for group X" filters only approximated |
    | Request registration form for an unconfirmed member (`members/api/router.py:888`) | PROBABLE BUG | Uses `Member.objects` (confirmed only), so likely 404. Only test uses a confirmed member (`members/tests/api_crud.py:535`) |
    | Training records: members adding their own trainings | PARTIAL | Create needs `add_global_membertraining` (`router.py:469`) |
    | SJR application document | PARTIAL | SPA always sends `bill_id=null` |
    | Klettertreff overview action (`members/admin.py:2334`, `klettertreff_overview.html`) | MISSING | |
    | Statement: delete/add transactions on a submitted statement | MISSING | The admin workflow "delete transactions, then regenerate" is impossible |
    | `finance/admin_rulesets.py` (12th admin module): RoleAssignment CRUD (:40), RuleSet list / import-from-config / dry-run (:88-210) | MISSING | RoleAssignment is the only UI for `ctx.roles`. A ported dry-run needs an object check (admin: any `view_ruleset` holder can evaluate any statement, :183) |
    | Mailer send result | PARTIAL | API doesn't report failed/partly-sent; no bulk send |
    | `MailDeliveryState` list + "reactivate" (`mailer/admin.py:173`), `DeliveryAttempt` audit (:189) | MISSING | Bounced addresses can't be reactivated |
    | ludwigsburgalpin `make_overview` on a selection | PARTIAL | API takes `termin_ids`; SPA sends `null` (`events/routes.tsx:111`) |
    | legacy `material` app (MaterialCategory/MaterialPart/Ownership + photos) | MISSING | `/api/material` is the new `equipment` app; old rows were never migrated. Decide: import, export, or drop |
    | logindata per-user `user_permissions` (superuser in admin); create an account without a usable password | MISSING | minor |
    | django_celery_beat admin (periodic tasks) | MISSING | operator tool; `finance/tasks.py:82-113` creates tasks in code |
    | oauth2_provider admin | PARTIAL | superuser `/o/applications/` (`urls.py:41-48`) + tokens page; acceptable |
    | Admin index extras (`jdav_web/views.py:104-131`: startpage Links + docs link) | CHECK | Verify the SPA Dashboard has them |
    | Payment QR code (`static/js/qrcode.js`, `finance/templates/admin/confirmed_statement.html:5`) | CHECK | Verify the SPA has an equivalent |
    
    ## 3. Dependencies on the admin outside admin.py
    * **Blockers**
      * `mailer/migrations/0011_message_created_at.py:17,41` depends on `admin.0003` and reads `LogEntry`.
      * Mails to youth leaders use `reverse("admin:…")`, which raises `NoReverseMatch` once the admin is gone. They ignore `FRONTEND_BASE_URL`:
        * `members/models/member.py:425-426` (new unconfirmed registration);
        * `members/models/excursion.py:174-175` `get_absolute_url`, used in the participant-list mail at `:649` (text `texts.py:397`).
      * `MarkdownxField` in `startpage/models.py:21,51` and `migrations/0001`. Needs an AlterField to TextField before dropping `markdownx`.
    * **Existing bug:** `equipment/services.py:1033-1039` `material_link()`: with `frontend_base_url` empty, about 8 member mails link to `/kompass/material/...` on Django, where the admin returns 404.
    * **Login**
      * `LOGIN_REDIRECT_URL="/kompass"` (`settings/components/authentication.py:33`), also used as the passkey fallback (`logindata/login_views.py:321`) and after OIDC.
      * `admin.site.login = admin_login` (`urls.py:118`, `login_views.py:343-357`).
    * **urls.py:** :19, :33-34, :118, :127 `^kompass/?`, :128 `^jet/`, :129 `^admin/?` (unanchored redirect that drops the rest of the path), :135 `^_nested_admin/`, :147-149 `^markdownx/` (its upload view appears to have no auth check; unverified against the uv.lock version). The superuser-only `/o/applications/` (:41-48) is not admin and stays.
    * **Code:**
      * `contrib/admin.py` mixins
      * `contrib/rules.py:1` `import rules.contrib.admin`
      * `logindata/forms.py:19` `AdminLoginDatumCreationForm`
      * `contrib/templatetags/common.py:17`
      * `contrib ExtraButtonsMixin` (reverse admin)
    * **Settings/deps:**
      * INSTALLED_APPS in `settings/components/base.py`: `markdownx` :77, `nested_admin` :79, `jet` :83, `django.contrib.admin` :85
      * `settings/components/jet.py`
      * `[sidebar] disabled_apps` (`deploy/config/settings.toml:46-51`, `settings/local.py:137`) only drives jet's menu and becomes a dead config key
      * `pyproject.toml:17,19,20`
      * `.coveragerc` `./jet/*`
      * `auditlog3` (unused)
    * **Templates:**
      * `templates/admin/**` (17 overrides) and `templates/nesting/...`
      * 8 finance and 14 members `*/templates/admin/*`
      * `members/change_member*.html`, `mailer/change_form.html`, `mailer/confirm_send.html`
      * Keep `templates/registration/*` and `general/base.html` (login/2FA pages).
      * Hard-coded `/kompass` links in public Django pages: `startpage/templates/startpage/navigation.html:47`, `ludwigsburgalpin/templates/ludwigsburgalpin/base.html:12`, `logindata/templates/logindata/register_success.html:18`.
    * **Static:** `static/jet/` (~55 files), `static/admin/css/extra.css`, `static/admin/img/*`.
    * **Tests** (counts approximate):
      * `members/tests/basic.py` (~110 refs, imports 18 admin classes :40-57)
      * `finance/tests/admin.py` (47 tests) and `finance/tests/commands.py` (10 refs)
      * `logindata/tests/{two_factor_policy,two_factor,admin,webauthn_relying_party}.py`
      * `members/tests/account_takeover.py`
      * `mailer/tests/admin.py`
      * `material/tests.py`, `ludwigsburgalpin/tests.py`, `contrib/tests.py`
      * `from .admin import *` in the finance/mailer/logindata tests `__init__`
      * Under the 100% coverage gate, admin code and its tests must be removed in the same PR. Behaviour the admin tests pin down and that needs API tests is listed in finance_mailer.md (frozen fields after submit, excursion reassignment, confirm failure reasons, etc.).
    * **Mail links that already switch to the SPA:** `mailer/mailutils.py:71-82,124-140` (`SPA_FLOW_PATHS`/`flow_link`) for the secret-key flows. `List-Unsubscribe` (`mailutils.py:29`) and the group link (`group.py:117`) always point at Django public views.
    * **Docs:**
      * user_manual: getstarted, members, waitinglist, excursions, finance, training, myprofile. All admin screenshots/links; some links are already broken (`/kompassmembers/`).
      * development_manual: `deployment.rst:130,296,308-381` (wrongly claims `frontend_base_url` switches all notification links), `authentication.rst:8,34-35,77,240`, `mail_routing.rst:65`, `finance_rules.rst:86,530-532`, `setup.rst:40-46`.
    
    ## 4. Deployment / cutover today
    * **Images:** the SPA is a separate image `ghcr.io/chrisflav/kompass-spa` (`docker/production/spa/Dockerfile`: npm build, then nginx). `VITE_OAUTH_CLIENT_ID=kompass-frontend-dev` is baked in at build time and the API base is same-origin. A separate `spa_master` uwsgi (`entrypoint-spa-master.sh`, `kompass-spa.uwsgi.ini`, socket `/tmp/uwsgi-spa`) uses the same app image.
    * **Domains:** the SPA runs on a separate "pilot" domain at 127.0.0.1:3001 (`deploy/docker-compose.yaml:64-76`, `deploy/config/settings.toml:57-72`, `deployment.rst:308-381`).
      * `spa.nginx.conf:79` passes only `api|o|accounts|oidc|media` to Django and rewrites `/o/` to `/de/o/` (:89). Everything else, including `/kompass/*`, goes to index.html.
      * The main domain (3000) sends everything to Django, so `/kompass` is the admin there.
      * `vite.config.ts` has no `base`, so the SPA must own a domain root.
    * **Login:** PKCE against Django `/o/authorize/` → `LOGIN_URL` (`/accounts/login/` or `/oidc/authenticate/`) → `/callback`. The Django session cookie on the SPA domain is what makes protected `/media/` work (session + `is_staff`, not the bearer token).
      * `ensure_frontend_oauth_app --redirect-uri https://<domain>/callback` is manual; no entrypoint runs it.
      * PKCE is enforced only for `[oauth] frontend_client_id`.
      * WebAuthn origins derive from `frontend_base_url` (`logindata/two_factor.py:22`). **Unverified:** moving the domain may invalidate already-registered passkeys.
    * **Bookmarks and old mails:**
      * `legacyRedirectRoutes` (`frontend/src/features/public/routes.tsx:49-75`) only cover the public flows (plus `/kompass/material/:id`).
      * `/de/kompass/<app>/<model>/<id>/change/` (the form real admin links take), `/admin` and `/jet/` all land on NotFound.
    * **Operator changes for "SPA default":**
      * point the main domain at 3001 (or merge the two nginx configs);
      * add the host to `allowed_hosts`, `csrf_trusted_origins` and `trust_forwarded_proto_hosts`;
      * register the OAuth redirect URI;
      * set `frontend_base_url`;
      * possibly update the external OIDC provider's redirect URI.
    * **Public URLs the SPA nginx doesn't pass through:** they must be added or proven obsolete: `/newsletter/unsubscribe` (the List-Unsubscribe target!), `/LBAlpin/Programm`, `/de/...` startpage pages, `/members/...` paths without SPA redirects, `/markdownx/`.
    * **Release policy:**
      * No CHANGELOG or MIGRATION.md on main.
      * Tags v2.0.1-v2.0.3 exist (pyproject still says 2.0.1).
      * `releases.rst:33`: `:latest` follows main.
      * Issue #232 (versioned releases, major/minor) is open, so there is no rule yet for what counts as a MAJOR change.
    * **In flight:**
      * Close #295 or mark it superseded.
      * Open PRs that add admin-only features and would widen the gap: #281, #283, #284, #287, #260, #261.
      * Open issues about admin behaviour: #275, #265, #264, #31, #30, #29.
    
    ## 5. Proposed PR sequence
    Phase A can merge now (no operator impact, fixes live API issues). Phase B adds features, also safe now. Phase C prepares the cutover without changing defaults. Phase D/E need the release decision.
    
    | # | Title | Scope / files | Acceptance | Risk |
    |---|---|---|---|---|
    | A1 | API: enforce field view permissions | `members/api/schemas.py` (MemberOut, ExcursionOut): null/omit fields per `field_view_permissions`; SPA hides them | Tests: a user without `may_set_auth_user`/`may_change_organizationals`/`view_approval_excursion` gets no values; admin parity | Low |
    | A2 | API: training success requires manage_success_trainings; member reassignment checked | `members/api/router.py:469-521` | Owner cannot set participated/passed; `member_id` change requires change perm on the target | Low |
    | A3 | API: scope message recipients | `mailer/api/router.py:133-146` (+EmailAddress) | ids outside `scope_queryset(Member)` get 422/403 unless the user has global list | Low |
    | A4 | API: finance status/field locks | `finance/api/router.py:92-108,184-188,300-304,452,480,503` | Excursion immutable after create and must be viewable/led; bills only `costs_covered` after submit, nothing after confirm; no proof/bill add after submit; uniqueness gives 422 | Med (finance workflows) |
    | A5 | API: account guard on registration delete/unconfirm/demote | `members/api/router.py:400` etc. | Ports `members/tests/account_takeover.py` cases to the API | Low |
    | A6 | API: participant/note-list/leader payloads use MemberRef | `inlines_excursion.py:61`, `schemas.py:400,918` + SPA | No contact data for members the caller may not view | Med (SPA screens may rely on fields) |
    | A7 | Decide + implement is_staff gate and logindata codenames | `contrib/api/auth.py` (or document), `logindata/api/admin_router.py` + data migration | Explicit decision recorded; tests | **Needs owner decision**; may be operator-visible |
    | A8 | Fix registration-form lookup for unconfirmed members; material_link fallback | `members/api/router.py:888`, `equipment/services.py:1033` | Test with an unconfirmed member; no `/kompass/material` link on the Django host | Low |
    | B1 | Finance: delete/add transactions on submitted statements | `finance/api/router.py`, StatementReview.tsx | Delete then regenerate works; perms = admin's | Low |
    | B2 | Finance: RoleAssignment CRUD + RuleSet list/import/dry-run (with object check) | new `finance/api/rulesets.py`, SPA admin screens | Ports `finance/tests/commands.py` admin parts | Med |
    | B3 | Mailer: delivery state/reactivate + audit; send result reporting | `mailer/api/router.py`, mailer SPA | Ports `mailer/tests/admin.py` L160-177, 440-456 | Low |
    | B4 | Members: bulk actions + "mail/excursion/list from selection" and add-to-existing | members API + `features/members/routes.tsx` | Parity with `create_object_from` and the `?members=` pre-fill | Med |
    | B5 | Small gaps: Klettertreff overview, SJR bill picker, crisis-list leaders/groups in SPA, Termin selection export, validation (IBAN, group name, Jugendleiter, urlname), Dashboard links, QR code | various | each with tests | Low |
    | B6 | Legacy `material` data decision (import to equipment / export / drop) | management command or migration | **Needs owner decision** | Med |
    | B7 | Celery-beat / user_permissions: document as shell/superuser-only or add minimal screens | docs or API | Decision recorded | Low |
    | C1 | Mail links to SPA routes | `member.py:425`, `excursion.py:174,649`; a helper using `FRONTEND_BASE_URL`; fix `deployment.rst:377` | No `reverse("admin:")` left in mail code paths | Low (behind setting) |
    | C2 | SPA legacy redirects for admin URLs | `frontend/src/features/public/routes.tsx`: `(/de)?/kompass/<app>/<model>/<id>/change/` → SPA route map, `/admin`, `/jet/` → `/kompass` | Unit tests per model mapping | Low |
    | C3 | SPA nginx: pass through remaining Django public URLs; optional entrypoint `ensure_frontend_oauth_app` | `docker/production/nginx/spa.nginx.conf`, entrypoints | `/newsletter/unsubscribe`, `/LBAlpin/Programm` etc. reach Django on the SPA domain | Med |
    | C4 | Parity tests: API equivalents of the admin tests | `finance/api/tests_*`, `mailer`, `members` | List in finance_mailer.md/members.md covered | Low |
    | C5 | Freeze admin: no new admin features; rebase/redirect #281/#283/#284/#287/#260/#261 to the API | process | — | — |
    | D1 | **Make SPA the default** (MAJOR) | `deploy/docker-compose.yaml` (main domain → SPA nginx), settings.toml template, `LOGIN_REDIRECT_URL`, public templates' `/kompass` links, deployment.rst upgrade guide | Fresh deploy and an upgrade both work; old bookmarks redirect; passkeys still valid (verify WebAuthn origin) | **High; wait for release policy (#232)** |
    | E1 | Remove admin code (one PR because of the coverage gate) | all `admin.py`, `finance/admin_rulesets.py`, `contrib/admin.py` mixins, templates/admin, static/jet, `jdav_web/views.py:104-131`, `admin_login`, urls :19,:33-34,:118,:127-135, INSTALLED_APPS jet/nested_admin/admin, `settings/components/jet.py`, admin tests (port leftover coverage), rework `mailer/migrations/0011` dependency, `[sidebar]` key | `manage.py check`, migrate from scratch and from an existing DB, 100% coverage | High; after D1 has shipped in a release |
    | E2 | Drop markdownx | AlterField MarkdownxField→TextField, remove urls :147-149, dep | migrations apply; CMS editor works | Low |
    | E3 | Docs + changelog | user_manual screenshots/links, development_manual pages listed above, CHANGELOG/upgrade notes | — | Low |
    
    ## Open questions / unsure
    * Is the `is_staff` loss (S1) intended? The PR #295 body claims "the API enforces exactly what the admin did", which is not true for is_staff, field-view perms, or the logindata codenames.
    * Does `StatementOut.transfers` read the frozen obligations or recompute them (finance_mailer.md)?
    * Could moving the SPA to the main domain break WebAuthn passkeys and the external OIDC redirect URI?
    * Does the markdownx upload view require auth in the pinned version?
    * S10: whether to also require the global model `view_` perm on lists.
    
[320] Admin-removal gap analysis: deploy.md (main @ 54afcd39, 2026-12-05)
    # Deployment / cutover findings (main @ 54afcd39)
    
    Paths relative to /tmp/kmain/chrisflav-kompass-54afcd3/.
    
    ## How the SPA is built and served today
    - **Separate image**: `ghcr.io/chrisflav/kompass-spa` built from `docker/production/spa/Dockerfile`
      (node:22 build stage `npm run build` -> nginx serving `/var/www/kompass_spa`, l.6-37). Build args baked
      in at build time: `VITE_API_BASE=""` (same-origin, l.19), `VITE_OAUTH_CLIENT_ID="kompass-frontend-dev"` (l.23).
      Published by CI (`.github/workflows/build-test-shared.yml:212-226`) next to `kompass` and `kompass-nginx`;
      release tags too (`docs/source/development_manual/releases.rst:29-31`).
    - **Separate backend worker pool**: service `spa_master` (same `kompass` image, `entrypoint-spa-master.sh`
      -> `kompass-spa.uwsgi.ini`, socket `/tmp/uwsgi-spa/kompass.sock`, 4 procs x 4 threads, harakiri 30).
      It does no migrate/collectstatic (entrypoint-spa-master.sh:7-11); `master` still owns init + `importruleset`.
    - **Separate domain, not a path**: `spa` service publishes `127.0.0.1:3001` (`docker/production/docker-compose.yaml:58-70`,
      `deploy/docker-compose.yaml:64-76`); Django site (`nginx` -> `master`) stays on `3000`.
      Operator points a *second domain* (example `neu.jdav-town.de`) at 3001 — "pilot"
      (`docs/source/development_manual/deployment.rst:308-381`, `deploy/config/settings.toml:57-72`).
    - SPA nginx (`docker/production/spa/spa.nginx.conf`): proxies `^(/xx)?/(api|o|accounts|oidc|media)(/|$)` to
      Django (l.79), rewrites `/o/` -> `/de/o/` (l.89-93), serves `/static`, everything else -> `index.html` (l.133-136).
      So on the SPA domain **`/kompass/*` is the SPA** (`frontend/src/routes.tsx` `path="/kompass/*"`), and
      `/` is the SPA's public site.
    - Django nginx (`docker/production/nginx/kompass.nginx.conf:24-27`) proxies everything to Django: on the
      main domain **`/kompass` is the Django admin** (`jdav_web/jdav_web/urls.py` `re_path(r"^kompass/?", admin.site.urls)`
      inside i18n_patterns), `/admin` redirects to `/kompass`, `/jet/`, `/_nested_admin/`, `/markdownx/` live there.
    - `frontend/vite.config.ts:45-48`: no `base` -> assets at `/assets/`, app expects to own the origin root.
      It cannot be mounted under a sub-path of the Django domain without a `base` change + router basename.
    - No MIGRATION.md and no CHANGELOG on main. Dev compose (`docker/development`) does not run the SPA
      (Vite dev server separately on 5173; CORS for it only when DEBUG, `settings/components/api.py:44-48`).
    
    ## Auth / login flow
    - SPA: OAuth2 Auth-Code + PKCE against Django's own provider `/o/authorize/` -> anonymous user to
      `LOGIN_URL` = `/accounts/login/` (or `/oidc/authenticate/` when `[oidc] enabled`)
      (`settings/components/authentication.py:41-43`) -> back to `/o/authorize` -> `/callback` (SPA) -> bearer token.
      The Django login sets a **session cookie on the SPA origin** too; `/media/` protected files rely on that
      session + `is_staff` (`jdav_web/views.py:90-99`), not the bearer token.
    - Client registration: `manage.py ensure_frontend_oauth_app --redirect-uri https://<spa-domain>/callback`
      (`contrib/management/commands/ensure_frontend_oauth_app.py`), PKCE enforced only for
      `[oauth] frontend_client_id` (`settings/components/oauth.py:9-13`). Must match `VITE_OAUTH_CLIENT_ID`.
    - `LOGIN_REDIRECT_URL = "/kompass"` (`authentication.py:33`). Used when login has no `next`
      (BuiltinLoginView, OIDC callback, `logindata/login_views.py:321` passkey). On the SPA domain that lands in the
      SPA, on the Django domain in the admin. Works for both as long as path stays `/kompass`.
    - `admin.site.login = login_views.admin_login` (`urls.py:118`; `login_views.py:343-357`) uses
      `reverse("admin:index")` as fallback — must be removed with the admin.
    - OIDC callback registered at the IdP is `https://<domain>/oidc/callback/` (`docs/.../authentication.rst:247`):
      if the SPA becomes the main domain, the IdP's redirect URI stays valid only if `/oidc/` is proxied (it is, l.79).
    - Settings for the SPA domain: `allowed_hosts`, `csrf_trusted_origins`, `trust_forwarded_proto_hosts`
      (`deploy/config/settings.toml:59-69`, docs deployment.rst:351-372); WebAuthn RP id / origins depend on
      `frontend_base_url` (`settings/components/two_factor.py:22`, authentication.rst:128-151) — moving the SPA to
      the main host can change the WebAuthn origin/RP id => **registered passkeys may stop working** if rp_id changes. Verify.
    
    ## Links in sent mail
    - `[django] frontend_base_url` (`settings/components/base.py:25`; default '' in `deploy/config/settings.toml:72`)
      switches only the *secret-key flow* links (`mailer/mailutils.py:71-82,129-140`) and material links
      (`equipment/services.py:1033-1039`) to the SPA.
    - Still hard-wired to the **admin** regardless of setting:
      - `members/models/member.py:425-427` — "new unconfirmed registration" mail to youth leaders links
        `admin:members_memberunconfirmedproxy_change`.
      - `members/models/excursion.py:174-175` `get_absolute_url` = `admin:members_freizeit_change`, used in the
        crisis-intervention/participant-list mail `excursion.py:649` (text `settings/components/texts.py:397`).
    - Still to Django public views (fine while the Django public site lives): `List-Unsubscribe` header
      `mailer/mailutils.py:29` (no key, always Django), group link `members/models/group.py:113-117`.
    - Bug-ish: `material_link` without `frontend_base_url` yields `<django-host>/kompass/material/...`, which on the
      Django domain is the *admin* (no such admin route -> 404). Material mails are only correct when
      `frontend_base_url` is set.
    
    ## Old bookmarks
    - SPA `legacyRedirectRoutes` (`frontend/src/features/public/routes.tsx:49-75`) cover only the public
      secret-key flows (`/members/...`, `/newsletter/unsubscribe`, `/login/register`, with and without `/de/`).
    - Only admin-shaped redirect: `/kompass/material/:id` -> parts (`features/material/routes.tsx:15-18,38`).
    - **No mapping for admin URLs** (`/kompass/<app>/<model>/`, `/kompass/<app>/<model>/<id>/change/`, `/de/kompass/...`,
      `/admin`, `/jet/`); in the SPA they fall to `kompassRoutes.tsx` `path="*"` NotFound. Note `/de/kompass/...`
      (Django's i18n prefix, which is what real admin links/mails carry) is not even under `/kompass/*` in the SPA router.
      Old mail links (unconfirmed-registration, excursion) therefore break after cutover unless redirects are added.
    
    ## What must change to make the SPA the default
    Option A (lowest risk, config only): point the main domain's TLS proxy at the `spa` service (3001) instead of
    `nginx` (3000); add main host to `trust_forwarded_proto_hosts`/`csrf_trusted_origins`; run
    `ensure_frontend_oauth_app --redirect-uri https://<main>/callback`; set `frontend_base_url = https://<main>`.
    Then `/kompass` and `/` are the SPA, Django reachable only via api|o|accounts|oidc|media|static.
    Lost on that domain: Django public site paths not in the SPA's proxy list (`/newsletter/unsubscribe`
    List-Unsubscribe header, `/LBAlpin/Programm`, `/de/...` startpage URLs, `/members/...` non-redirected paths,
    `/markdownx/`, `/o/applications/` superuser UI is still reachable via `/o/`). Needs an inventory before switching.
    Option B (code): ship one nginx/compose that does the above by default (merge `nginx` and `spa`, drop `spa_master`
    split or keep it), update `deploy/docker-compose.yaml` and docs. This changes operator config => breaking.
    
    Either way also: SPA-side redirects for `/admin`, `/kompass/<app>/<model>/...`, `/de/kompass/...`;
    backend `reverse("admin:...")` mail links -> SPA URLs (via FRONTEND_BASE_URL or a new spa_url helper);
    `LOGIN_REDIRECT_URL` and `admin_login` cleanup; `[sidebar] disabled_apps` (settings.toml:46-51, jet only)
    becomes dead config.
    
    ## Operator-visible changes (=> breaking / MAJOR)
    - TLS proxy target changes (3000 -> 3001 or merged nginx), new/changed compose services.
    - settings.toml: `frontend_base_url`, `allowed_hosts`, `csrf_trusted_origins`, `trust_forwarded_proto_hosts`,
      `[oauth] frontend_client_id`, possibly `webauthn_rp_id`; `[sidebar]` obsolete; `[api] cors_*` irrelevant same-origin.
    - One-off `ensure_frontend_oauth_app` run (not in any entrypoint today) — could be automated in entrypoint-master.sh.
    - Users' bookmarks to `/kompass/...` admin pages, and the IdP's redirect URI if domain changes.
    - `deploy/docker-compose.yaml` pins `:latest`, which tracks **main** (releases.rst:33): merging the cutover to main
      ships it to every `:latest` deployment immediately — so the cutover must be gated on a release decision.
    
    ## Release policy / GitHub state
    - Tags exist: v2.0.1, v2.0.2, v2.0.3; pyproject `version = "2.0.1"` on main. `releases.rst` documents tags,
      `release/X.Y` branches and backports but **no rule for when a MAJOR bump happens or what counts as breaking**, and
      no CHANGELOG. Open issue **#232** "enable docker container versions (releases)" — discussion asks to
      distinguish major/minor (v1.0/v1.1/v2.0); still open => policy undecided.
    - Open PRs relevant: **#295** (old mega-PR, admin removal; superseded piecemeal, should be closed/rebased);
      admin-only features in flight that would add gaps: **#281** (admin view: search youth leaders by
      qualification, issue #105), **#283** (waiting-list invite without contact email, #264), **#287**
      (override alt-email confirmation, #286), **#284** (EmailAddress.external_email, #262), **#260** (LJP report
      fields), **#261** (configurable youth leader group, #231); **#321** OpenAPI titles; **#317** PDF filenames.
    - Open issues tied to admin UX: #275 (re-enable inline related-edit of excursion participants — admin-specific),
      #265, #264, #31 (LogEntry logging, admin-based), #30 (admin dropdown actions as buttons), #29 (permission check view).
    
[321] Admin-removal gap analysis: deps.md (main @ 54afcd39, 2026-12-05)
    # Admin dependencies outside admin.py (main @ 54afcd39)
    
    Paths relative to /tmp/kmain/chrisflav-kompass-54afcd3/.
    
    ## A. Runtime Python code that needs the admin
    
    | Where | What | Impact on removal |
    |---|---|---|
    | jdav_web/finance/admin_rulesets.py (210 lines) | A **12th admin module** not named admin.py: `RoleAssignmentAdmin` (:40), `ObligationInline` (:53, used by finance/admin.py:22), `RuleSetAdmin` (:88, ExtraButtonsMixin, changelist POST upload/dry-run, template admin/finance/ruleset/change_list.html :124) | Must be in the inventory/coverage matrix; delete with finance/admin.py |
    | jdav_web/jdav_web/urls.py:19,33-34,118,127-128,135 | `admin.site` header/title, `admin.site.login = login_views.admin_login`, `^kompass/?` -> admin.site.urls, `^jet/`, `^admin/?` RedirectView(url="/kompass"), `^_nested_admin/` | Remove; replace /kompass + /admin with redirects/SPA |
    | jdav_web/jdav_web/views.py:6,104-131 | `custom_admin_view` / `custom_app_index` monkeypatch `admin.site.index` / `app_index` (renders admin/index.html with startpage Link list + docs URL) | Remove; SPA Dashboard is the replacement (check it shows external Links + docs link) |
    | jdav_web/logindata/login_views.py:343-356 | `admin_login` fallback `reverse("admin:index")` | Remove together with admin |
    | jdav_web/members/models/member.py:425-426 | `notify_jugendleiters_about_confirmed_mail`: **mail to youth leaders** links `prepend_base_url(reverse("admin:members_memberunconfirmedproxy_change", ...))` -> `/de/kompass/members/memberunconfirmedproxy/<id>/change/` | **NOT switched by FRONTEND_BASE_URL.** SPA equivalent `/kompass/registrations/:id`. Breaks (NoReverseMatch -> exception in mail path!) once admin URLs are gone |
    | jdav_web/members/models/excursion.py:174-175 | `Freizeit.get_absolute_url()` = `reverse("admin:members_freizeit_change")` | Used by :649 NOTIFY_EXCURSION_PARTICIPANT_LIST **mail to youth leaders** (`{excursion_link}`, texts.py:397) and members/templates/members/change_member.html:26. NOT switched by FRONTEND_BASE_URL. SPA equivalent `/kompass/excursions/:id`. NoReverseMatch after removal |
    | jdav_web/equipment/services.py:1033-1039 | `material_link()`: with empty FRONTEND_BASE_URL falls back to `prepend_base_url("/kompass/material...")` on the Django host = **the admin**, where /kompass/material/mine is a 404/admin page | Bug today for deployments without frontend_base_url (material mails to members, ~8 call sites :1025-1327) |
    | jdav_web/contrib/rules.py:1 | `import rules.contrib.admin` | Harmless import but drop it (needs django.contrib.admin installed? rules.contrib.admin imports django.contrib.admin) |
    | jdav_web/logindata/forms.py:8,19 | `AdminLoginDatumCreationForm(AdminUserCreationForm)` (auth app, not admin) | Admin-only form; delete with logindata/admin.py (API uses UserCreationForm, admin_router.py:162) |
    | jdav_web/mailer/migrations/0011_message_created_at.py:17,41 | Data migration uses `apps.get_model("admin","LogEntry")` and **depends on `("admin","0003_logentry_add_action_flag_choices")`** | **Blocker**: removing `django.contrib.admin` from INSTALLED_APPS breaks the migration graph. Needs migration squash/rewrite (make dependency conditional or drop LogEntry backfill with `run_before`/try-except on LookupError) |
    | jdav_web/startpage/models.py:8,21,51 + startpage/migrations/0001_initial.py:5,32,65 | `MarkdownxField` (Section/Post `website_text`) | markdownx can only be dropped after an AlterField to TextField and keeping `import markdownx.models` in 0001 (or editing old migration). Not an admin package strictly; can stay |
    | logindata/middleware.py:19-28, jdav_web/views.py:88-98 | Comments reference "admin's" logout; `media_protected` requires session + `is_staff` | SPA file links (`proof_url`, `file_url` = `/media/...` in finance/api/schemas.py:114,137, members/api/inlines_member.py:132) rely on the **Django session cookie** (created at /o/authorize login), not the bearer token. Keep sessions; verify cross-domain behaviour |
    | logindata/oidc.py:63-66, logindata/models.py:298 | `is_staff` ("Kompass-Zugang") set from OIDC group | Semantics of is_staff = admin access; still used by media_protected + finance rules (`rules.is_staff`, finance/models.py:197,1333). Keep, rename label in SPA only |
    
    ## B. Settings / deps
    
    - jdav_web/jdav_web/settings/components/base.py:63-91 INSTALLED_APPS: `markdownx`(77), `nested_admin`(79), `django_celery_beat`(80), `jet`(83, must precede admin), `django.contrib.admin`(85).
    - TEMPLATES DIRS base.py:121 = config/templates + jdav_web/templates (admin overrides live there); APP_DIRS True.
    - settings/components/jet.py (whole file): JET_* and JET_SIDE_MENU_ITEMS; filtered by `SIDEBAR_DISABLED_APPS` (settings/local.py:136-137, `[sidebar] disabled_apps`, documented in deploy/config/settings.toml:46-51). **The SPA/API ignore `[sidebar] disabled_apps`** (no reference in frontend/src or any api/) -> operators who hid e.g. ludwigsburgalpin/material lose that.
    - settings/components/authentication.py:33 `LOGIN_REDIRECT_URL = "/kompass"` — used by built-in login success (no next), passkey login fallback login_views.py:321, mozilla OIDC callback. On the Django domain this lands in the admin.
    - authentication.py:41 LOGIN_URL = /oidc/authenticate/ or /accounts/login/ (already admin-free).
    - base.py:25 `FRONTEND_BASE_URL` ([django] frontend_base_url, default ''; deploy/config/settings.toml:72 ''). Also two_factor.py:22 WebAuthn origins.
    - pyproject.toml:17,19,20 `django-jet-reboot`, `django-markdownx`, `django-nested-admin`. `auditlog3` listed (:9) but unused anywhere in code (no import) — candidate for removal too.
    - jdav_web/.coveragerc `omit ./jet/*` (stale).
    - Third-party admins registered implicitly and only reachable via the admin: **django_celery_beat** (PeriodicTask/Crontab/Interval/Clocked/Solar; in jet menu jet.py:74-84), **oauth2_provider** (Application/AccessToken/RefreshToken/Grant/IDToken; partially replaced by superuser-only `/o/applications/` urls.py:41-48 and SPA tokens page), **auth.Permission** none. No SPA screen for celery beat schedules; finance/tasks.py:82-113 manages its own PeriodicTasks programmatically.
    
    ## C. Templates
    
    Project-level overrides jdav_web/templates/: admin/{app_index,base,base_site,change_form_object_tools,delete_confirmation,delete_selected_confirmation,extra_buttons,extra_view,index}.html, admin/edit_inline/{stacked,tabular}.html, admin/finance/statement/submit_line.html, admin/mailer/app_index.html, admin/members/{app_index.html, group/change_list.html, member/change_list.html, memberwaitinglist/submit_line.html}, nesting/admin/inlines/stacked.html. (templates/registration/* and general/base.html are login/2FA pages — keep.)
    
    App templates under */templates/admin/: finance: _statement_signatures, confirmed_statement, overview_submitted_statement, submit_statement, unconfirm_statement, finance/ruleset/{change_list,dry_run}, finance/statement/change_form. members: create_crisis_intervention_list, create_object_from, demote_to_waiter, freizeit_finance_overview, generate_seminar_report, generate_sjr_application, invite_as_user, invite_for_group(_text), invite_selected_as_user, invite_selected_for_group, klettertreff_overview, members/freizeit/memberonlistinline.
    
    Admin-extending templates outside admin/ dirs: members/templates/members/change_member.html (extends admin/change_form, admin: urls :7-10, `activity.get_absolute_url` :26), members/templates/members/change_member_unconfirmed.html, mailer/templates/mailer/change_form.html, mailer/templates/mailer/confirm_send.html (extends admin/base_site, static admin/style.css).
    
    Public Django templates linking to the admin by hard-coded `/kompass`:
    - startpage/templates/startpage/navigation.html:47 "Login" -> /kompass
    - ludwigsburgalpin/templates/ludwigsburgalpin/base.html:12 -> /kompass
    - logindata/templates/logindata/register_success.html:18 "login" -> /kompass (legacy password-set flow success page)
    These keep working if /kompass becomes the SPA on the same host; break if the SPA stays on a separate domain.
    
    contrib/templatetags/common.py:17 `get_documentation_url` only used by templates/admin/base.html:63.
    
    ## D. Static files
    jdav_web/static/jet/ (css, themes/jdav-green, icons, jquery-ui, select2 — ~55 files), static/admin/css/extra.css, static/admin/img/ (5). static/js/qrcode.js (only used by finance/templates/admin/confirmed_statement.html:5 — payment QR code; check SPA has an equivalent). Plus collectstatic of jet/nested_admin/markdownx/admin package statics.
    
    ## E. Mail links (how SPA vs admin is chosen)
    mailer/mailutils.py:71-82 `SPA_FLOW_PATHS`, :124-140 `flow_link()` — uses FRONTEND_BASE_URL when set, else legacy Django view. Covers: unsubscribe, echo, registration, upload form, waitinglist confirm/leave, invitation confirm/reject, mail confirm, invite-as-user/password-reset (/login/register -> /passwort). SPA side mirrors this with `legacyRedirectRoutes` (frontend/src/features/public/routes.tsx:48-75, bare and `/de/` prefixed).
    
    Not covered by flow_link (still admin or legacy Django):
    1. NEW_UNCONFIRMED_REGISTRATION to youth leaders — admin change URL (member.py:425). **Admin link.**
    2. NOTIFY_EXCURSION_PARTICIPANT_LIST to youth leaders — `Freizeit.get_absolute_url` admin URL (excursion.py:649). **Admin link.**
    3. `List-Unsubscribe` header on every mail: `prepend_base_url("/newsletter/unsubscribe")` (mailutils.py:29) — legacy Django view, keyless; not admin, but bypasses FRONTEND_BASE_URL.
    4. Group invitation `group_link` -> startpage:gruppe_detail (group.py:113-117) — public site, not admin.
    5. Material mails: `material_link()` -> /kompass/material/... (SPA path; on Django host without frontend_base_url this hits the admin) (equipment/services.py:1033).
    6. finance/admin.py:250-259 "download a receipt" link -> admin:finance_statement_summary (UI message only; API equivalent exists per finance/api/documents.py:6).
    Mails with no links: SEND_STATEMENT_SUMMARY (finance/models.py:1296, PDF attached), SEND_EXCURSION_CRISIS_LIST (excursion.py:615, PDF attached), NOTIFY_MOST_ACTIVE, 2FA notifications.
    No frontend redirect exists for admin-style paths (`/kompass/members/freizeit/<id>/change/`, `/de/kompass/...`) — already-sent mails and bookmarks would hit the SPA NotFound (frontend/src/kompassRoutes.tsx:44).
    
    ## F. URL patterns (jdav_web/jdav_web/urls.py)
    - :127 `^kompass/?` admin (inside i18n_patterns -> real URL /de/kompass/).
    - :128 `^jet/` jet.urls (related popups, model lookup, bookmarks).
    - :129 `^admin/?` -> RedirectView(url="/kompass"): non-anchored, drops the remainder of the path, so /admin/anything -> /kompass (-> /de/kompass/).
    - :135 `^_nested_admin/` nested_admin.urls (server-side templates for nested inlines).
    - :147-149 `^markdownx/` (upload + markdownify, outside i18n). markdownx's ImageUploadView has no auth check (venv copy at /task/work/venv/.../markdownx/views.py:33) — CSRF-protected only; only the admin MarkdownxWidget uses it (SPA does not reference markdownx). Can be removed with the admin (unverified against the locked version).
    - :41-48 `superuser_only` wraps django-oauth-toolkit `applications/` views (views.py:63-78) — independent of the admin, keep (it is the only UI to manage OAuth clients besides the admin's oauth2_provider pages).
    - :118 `admin.site.login = login_views.admin_login`.
    
    ## G. Tests touching the admin
    | File | admin refs | test fns in file |
    |---|---|---|
    | members/tests/basic.py | ~110 reverse("admin:...") + imports of 18 admin classes (:40-57) | 281 |
    | finance/tests/admin.py | 30 (StatementAdmin, TransactionAdmin) | 47 |
    | finance/tests/commands.py | 10 (:338-437 ruleset/roleassignment admin) | 35 |
    | mailer/tests/admin.py | MessageAdmin, DeliveryAttemptAdmin, MailDeliveryStateAdmin, submit_message | 19 |
    | logindata/tests/admin.py | 9 | 20 |
    | logindata/tests/two_factor_policy.py / two_factor.py / webauthn_relying_party.py | 15 / 12 / 8 (/kompass login redirect checks) | 61 / 49 / 10 |
    | members/tests/account_takeover.py | 8 (:482-589 admin add/delete/inviteasuser) | 75 |
    | material/tests.py | MaterialAdmin, NotTooOldFilter | 19 |
    | ludwigsburgalpin/tests.py | TerminAdmin, admin changelist (:47) | 5 |
    | contrib/tests.py | CommonAdminMixin (:15), ~8 refs | 23 |
    | jdav_web/tests.py, members/tests/views.py, equipment/tests.py, feedback/api/tests.py, contrib/tests_api_edges.py, members/tests/api.py | 1-3 refs each (mostly /kompass URLs or admin.site) | — |
    finance/tests/__init__.py:3, mailer/tests/__init__.py:4, logindata/tests/__init__.py:3 `from .admin import *`. 100% coverage gate (docs ci.rst:71) means admin code and tests must go together.
    
    ## H. Docs (docs/source)
    Admin-workflow pages with admin screenshots/links: user_manual/getstarted.rst (:17 screenshot, :75-78 links https://jdav-hd.de/kompass..., note broken `/kompassmembers/` without slash), members.rst (:44-129 changelist screenshots, :182-184 links), waitinglist.rst (:173,176), excursions.rst (:53-54), finance.rst, training.rst, myprofile.rst (images/*changelist*, members_change_tabs, finance_statement*). development_manual: deployment.rst (:130 initial admin user, :296 "Kompass administrative interface", :308-381 SPA pilot on second domain; :377-381 claims frontend_base_url switches notification links — **only true for flow_link mails, not for the two admin links in E.1/E.2**), authentication.rst (:8, :34-35 admin login replaced by redirect, :77, :240 OIDC admin login), mail_routing.rst:65 ("listed in the admin"), finance_rules.rst:86,530-532 (admin dry run), setup.rst:40-46 (createsuperuser "for the administration interface").
    
[322] Admin-removal gap analysis: finance_mailer.md (main @ 54afcd39, 2026-12-05)
    # Finance + Mailer: admin vs API/SPA gap notes (main @ 54afcd39)
    
    Paths are relative to /tmp/kmain/chrisflav-kompass-54afcd3/.
    
    ## Admin inventory
    
    ### jdav_web/finance/admin.py (also imports finance/admin_rulesets.py, which registers 2 more ModelAdmins)
    - LedgerAdmin (L35): plain ModelAdmin, so it uses Django's global model perms.
    - StatementAdmin (L57): ExtraButtonsMixin + CommonAdminMixin. Lists are scoped with `scope_queryset` (contrib/admin.py:247-258). It checks the object perms add_global/view_obj/change_obj/delete_obj (contrib/admin.py:286-318).
      - has_change_permission L68: False when the statement is confirmed. has_delete_permission L76: False when submitted.
      - get_fields/get_readonly_fields L116-131: `status` and `excursion` are always read-only, and every field is read-only once the statement is submitted.
      - get_inlines L133: a draft shows BillOnStatementInline (editable). A submitted statement shows BillOnSubmittedStatementInline (only `costs_covered` editable, L517-525), ObligationInline (read-only) and TransactionOnSubmittedStatementInline (L498: amount/member/reference/ledger editable, 140-character length warning, Django default can_delete/add).
      - save_model L102 sets created_by. The `_saveandsubmit` button (L82-100) redirects to submit.
      - Extra-button views (URL `<pk>/<name>/`):
        - submit_view L145: permission is change_obj. Templates: admin/freizeit_finance_overview.html (members/templates) or admin/submit_statement.html.
        - overview_view L197: global perm process_statementsubmitted. Template admin/overview_submitted_statement.html. POST branches:
          - confirm: validity check, then admin/confirmed_statement.html, with a separate error per validity state.
          - transaction_execution_confirm[_and_send]: statement.confirm plus send_summary (cc the user).
          - reject
          - generate_transactions
        - reduce_transactions_view L409: process_statementsubmitted.
        - unconfirm_view L422: may_manage_confirmed_statements. Template admin/unconfirm_statement.html. Note the typo `confired_by` at L441, so the admin never clears confirmed_by. The API at finance/api/router.py:429 does clear it.
        - statement_summary_view L464: may_manage_confirmed_statements. PDF from finance/statement_summary.tex plus the bill proofs.
      - Templates: finance/templates/admin/{submit_statement,overview_submitted_statement,confirmed_statement,unconfirm_statement,_statement_signatures}.html, finance/templates/admin/finance/statement/change_form.html, templates/admin/finance/statement/submit_line.html, members/templates/admin/freizeit_finance_overview.html.
    - TransactionAdmin L528: read-only. add, change and delete are all False.
    - BillAdmin L566: plain ModelAdmin with global Django perms (view/change_bill). It allows editing any bill in any status, including `refunded`.
    - finance/admin_rulesets.py:
      - RoleAssignmentAdmin L40: plain CRUD with global perms.
      - ObligationInline L53: read-only.
      - RuleSetAdmin L88: read-only. Its changelist POST "Import from configuration" (L138-164, template admin/finance/ruleset/change_list.html) runs import_from_directory. Its "Dry run" button L169 needs only view_ruleset, can evaluate ANY statement by pk (Statement.objects.filter), and renders admin/finance/ruleset/dry_run.html.
    
    ### jdav_web/mailer/admin.py
    - MessageAdmin L57: FilteredMemberFieldMixin + CommonAdminMixin + ObjectPermissionsModelAdmin.
      - Inline: AttachmentInline.
      - Action send_message L93: bulk, with confirm page mailer/confirm_send.html and a warning when some are already sent.
      - `_send` button in mailer/change_form.html (L112-120).
      - get_form `?members=[ids]` prefill L122. This is used by members/admin.py:478, 510 and 520.
      - submit_message L134: needs a member and an internal email, and reports NOT_SENT / PARTLY_SENT / success separately.
      - FilteredMemberFieldMixin (members/admin.py:122-157) limits the to_members and reply_to choices to members the user may list, unless the user has members.list_global_member.
    - EmailAddressAdmin L34: plain ModelAdmin with global perms, plus FilteredMemberFieldMixin on to_members. Fields: name, to_members, to_groups, internal_only.
    - MailDeliveryStateAdmin L173: list/edit with action `reactivate`, which clears suspended and the bounce counters.
    - DeliveryAttemptAdmin L189: read-only audit trail.
    - Templates: mailer/templates/mailer/{change_form,confirm_send}.html, templates/admin/mailer/app_index.html.
    
    ## Coverage matrix
    
    | Admin item | API (file:line) | SPA | Status |
    |---|---|---|---|
    | Ledger CRUD | finance/api/ledgers.py:53-88 (global perms, same as admin) | finance/Ledgers.tsx | COVERED |
    | Statement list (scoped) | finance/api/router.py:131 scope_queryset | Statements.tsx | COVERED |
    | Statement create | router.py:180 (add_global) | StatementFlow.tsx | COVERED, but see P1 |
    | Statement edit (draft) | router.py:282 (change_obj + submitted→422) | StatementFlow.tsx | COVERED, but see P1 |
    | Statement delete | router.py:326 delete_obj (not_submitted in the rule) | Statements.tsx | COVERED |
    | Save and submit / submit_view | router.py:337 (+ excursion guards) | StatementFlow.tsx | COVERED |
    | Excursion finance overview (submit_view excursion variant) | router.py:213 /overview (view_obj) | activities/Excursions.tsx | COVERED |
    | overview_view: list of transaction_issues, approval payload | StatementOut.transaction_issues (schemas.py:186), /approval router.py:638 | StatementReview.tsx:577, StatementApproval.tsx | COVERED |
    | overview: confirm (with per-validity messages) | router.py:392 confirm; returns a generic "not ready" 422 | StatementReview.tsx:299 shows validity_display | COVERED (UX: the per-case message comes from validity_display) |
    | overview: confirm_and_send | router.py:392 `?send=true` | StatementReview.tsx:274 | COVERED |
    | overview: reject | router.py:405 | StatementReview.tsx | COVERED |
    | overview: generate_transactions | router.py:365 | StatementReview.tsx | COVERED |
    | reduce_transactions | router.py:381 | StatementReview.tsx | COVERED |
    | unconfirm | router.py:420 | Statements.tsx | COVERED (fixes the admin typo) |
    | statement summary PDF | finance/api/documents.py:30 | Statements.tsx:384 | COVERED |
    | Bill inline (draft) add/edit/delete/proof | router.py:444/480/499/510 | StatementFlow.tsx, Bills.tsx | COVERED, but see P2/P3 |
    | BillOnSubmittedStatementInline (costs_covered only) | router.py:480 via _authorize_bill_change | StatementReview.tsx | PARTIAL: the API does not limit which fields can change (P2) |
    | ObligationInline (frozen payout) | StatementOut.transfers (finance/api/schemas.py:204, 273, from transfer_payload()) | StatementReview.tsx | COVERED (frozen_at is not shown; UNSURE whether transfer_payload reads the frozen obligations or recomputes them) |
    | Transaction inline edit | router.py:549 PATCH | StatementReview.tsx | COVERED, but the gate differs (P4) |
    | Transaction inline delete/add | none | none | MISSING. The admin tells finance staff to "delete them first" before regenerating; the API has no way to delete transactions, so a wrong set cannot be regenerated |
    | Transaction list/detail (read-only) | router.py:522/529 view_transaction | Transactions.tsx | COVERED |
    | BillAdmin standalone list/edit (incl. refunded) | router.py:437 (scoped by statement), PATCH refunded | Bills.tsx | COVERED (stricter scoping than the admin) |
    | RoleAssignment CRUD | none | none | MISSING. The rules read ctx.roles, so without this, roles can only be managed from a shell |
    | RuleSet list (read-only), Import from configuration | none | none | MISSING. The container start runs the import automatically; the manual re-import lives only in the admin |
    | RuleSet dry run | none | none | MISSING |
    | Message list/detail/create/edit/delete | mailer/api/router.py:110-171 | mailer/messages.tsx | COVERED, but see P5 |
    | Attachments inline | router.py:195-222 | messages.tsx | COVERED |
    | Send (`_send`, bulk action, internal-email check) | router.py:174 submit | messages.tsx | PARTIAL: one message at a time, no NOT_SENT/PARTLY_SENT distinction in the response (it returns the message; check whether `sent` reflects it) |
    | `?members=[...]` prefill from member actions | none | none | MISSING (the members admin actions "send mail to selected" depend on it; this overlaps with the members scope) |
    | EmailAddress CRUD | router.py:54-103 (global perms) | mailer/addresses.tsx | COVERED (adds allowed_senders), see P6 |
    | MailDeliveryState list + reactivate | none | none | MISSING (operational: bounced forwards stay suspended) |
    | DeliveryAttempt audit list | none | none | MISSING |
    
    ## Permission concerns (API looser than admin)
    
    - **P1 Statement excursion binding**: finance/api/router.py:184-188 and 300-304. On create and on PATCH, `excursion_id` accepts any Freizeit pk (get_object_or_404) with no check that the caller leads or may view that excursion. The admin never let a user set `excursion`: it is always read-only (admin.py:127), and the add form has no excursion field. Excursion statements came from FreizeitAdmin. A user holding add_global_statement (granted to rules.is_staff for add_obj) can therefore attach a draft to someone else's excursion. As its creator, they then see `/overview` (participants, LJP and allowance recipients with bank-account validity) and may submit it. PATCH also does not check `excursion` uniqueness, so a duplicate excursion gives an IntegrityError (500). Fix: require `members.view_obj_freizeit` (or leads_excursion) on the target excursion, and check uniqueness on update.
    - **P2 Bill edits on submitted/confirmed statements**: router.py:92-108 and 480-496. `_authorize_bill_change` falls back to `finance.change_obj_billonstatementproxy` (finance/models.py:1471-1477 = (creator|leader|change_global_billonstatementproxy) & (not_submitted | process_statementsubmitted)). This does not limit fields and does not check `confirmed`. In the admin, a submitted statement exposes only `costs_covered` (admin.py:524-525), and a confirmed one is not editable at all (admin.py:71-73). Through the API, a finance officer who is the creator or leader, or who holds change_global_billonstatementproxy, can change amount/paid_by/description/refunded on submitted AND confirmed statements, which changes paid-out figures after the fact. Fix: once the statement is submitted, allow only costs_covered (and refunded?), and refuse everything once it is confirmed.
    - **P3 Proof upload / bill create for change_global_statement holders**: router.py:452 and 503 use `change_obj_statement`, which has_global_perm("finance.change_global_statement") grants regardless of status (models.py:203-204). So a global changer can replace proofs or add bills on submitted or confirmed statements. The admin made proof read-only after submit and blocked confirmed statements. Fix: add a `not statement.submitted` guard, as in update_statement.
    - **P4 Transaction PATCH gate**: router.py:559 requires only global `process_statementsubmitted`, plus the statement being submitted and not confirmed. The admin inline required the statement change perm on a submitted statement, which means change_global_statement, plus the Django inline perm change_transaction. The gate is not strictly looser, but it is a different gate. Check the group configuration. The member_id field accepts any member (same as the admin).
    - **P5 Message recipients unfiltered**: mailer/api/router.py:133-146 `to_members.set(payload.to_members)` / `reply_to.set(...)` accepts any member ids. The admin limited these choices to `member.filter_queryset_by_permissions` unless list_global_member (members/admin.py:122-157). The SPA only offers the scoped /api/members list, but the API itself lets a youth leader mail any member (including the group's own address book). That is a permission regression. Fix: intersect the ids with scope_queryset(Member) and 422 on the rest. The same applies to EmailAddress.to_members (P6), but that needs the global add/change_emailaddress perm, so it is low risk.
    - Equal to the admin (no regression): the global gates on generate/reduce/confirm/reject/unconfirm/summary, Ledger, list scoping of Statement and Message, Message object perms, the attachment perms, and delete_obj (not_submitted).
    - Minor: list_bills (router.py:437) returns bills of statements that are listable but not viewable (`_viewable=False` rows of scope_queryset). The changelist showed these rows but refused to open them. The admin BillAdmin was global anyway. Low risk.
    - The admin dry run (admin_rulesets.py:183) evaluates any statement for a holder of view_ruleset, with no object check. Whoever ports it should gate it on view_obj_statement or the global statement view.
    
    ## Behaviour the admin tests pin down that needs API test equivalents
    finance/tests/admin.py:
    - Delete is forbidden once submitted (L105).
    - Fields are read-only when submitted (L125); the API test should cover bill fields too (P2).
    - Excursion vs short_description fields (L111): the API should test that excursion cannot be reassigned (P1).
    - Confirmed statements cannot be changed (L702).
    - Every overview_view branch, including the validity-specific failures (L455-557) and "generate_transactions when transactions already exist" (L572).
    - Permission refusals: submit (L139) and summary (L773).
    - unconfirm clears its fields (L730).
    - Transaction read-only behaviour (L827-851).
    
    finance/api/tests_parity.py exists; check that it covers L455-557 and L702.
    
    mailer/tests/admin.py:
    - submit with no member or an external email (L193/214).
    - NOT_SENT / PARTLY_SENT (L160/177): the API test should assert the result is reported.
    - created_by is not changed on update (L126).
    - `?members` prefill (L323-351): needs an SPA equivalent.
    - MailDeliveryState reactivate (L440-449) and DeliveryAttempt read-only (L456): there are no API endpoints, so nothing to port until those exist.
    
[323] Admin-removal gap analysis: members.md (main @ 54afcd39, 2026-12-05)
    # members/admin.py gap analysis (main @ 54afcd39)
    
    Paths: admin = jdav_web/members/admin.py, API = jdav_web/members/api/*.py, SPA = frontend/src/features/{members,activities}/.
    Shared admin plumbing from jdav_web/contrib/admin.py: CommonAdminMixin (has_*_permission via rules `add_global/view_obj/change_obj/delete_obj`, get_queryset -> contrib.permissions.scope_queryset), FieldPermissionsAdminMixin (field_view_permissions hide fields, field_change_permissions make them readonly), ExtraButtonsMixin (`<pk>/<url_name>/` per-object views; object fetched by pk WITHOUT get_queryset scoping, gated only by button.permission or has_change_permission(obj)).
    
    ## Registered ModelAdmins (admin:2379-2388)
    
    | # | Admin item | admin file:line | API equivalent | SPA | Status |
    |---|---|---|---|---|---|
    | 1 | MemberAdmin list (scoped via scope_queryset, activity score, group filter, `_viewable` link) | 290, 426, 793 | GET /api/members/ router.py:319 (scope_queryset) | members/routes.tsx MembersList, groups/:groupId/members | COVERED |
    | 2 | MemberAdmin change form (fieldsets, readonly echoed/gcc_valid) | 291-405 | GET/PATCH /api/members/{id} router.py:1078/1084, _apply_member_update :109 | MemberDetailPage | PARTIAL - field VIEW permissions not enforced (see P1); IBAN validation (MemberAdminForm.clean_iban admin:274) not in API (model has no validator, member.py:110) |
    | 3 | field_change_permissions user/group/organizationals | 399-405 | router.py:116-121 (403 when supplied) | maySetAuthUser routes.tsx:991 | COVERED (write) |
    | 4 | AccountGuardAdminMixin (member_change_refusal on form, login_refusal on delete) | 88-119 | _apply_member_update :130; delete_member :1101-1109 | - | COVERED for Member; MISSING on DELETE /registrations (P3) |
    | 5 | Inline EmergencyContact | 191 | inlines_member.py:208-271 | members/routes.tsx, Registrations.tsx | COVERED |
    | 6 | Inline MemberDocument | 201 | inlines_member.py:283-310 | members/routes.tsx | COVERED |
    | 7 | Inline TrainingOnMember (+ field_change_permissions participated/passed -> manage_success_trainings) | 176-188 | /api/members/trainings router.py:449-535, certificate inlines_member.py:471 | routes.tsx:1831-1990 | PARTIAL - manage_success_trainings NOT enforced (P2); members can no longer add their own trainings (create needs add_global_membertraining router.py:469, admin inline used add_obj = is_oneself) |
    | 8 | Inline PermissionOnMember (plain Django perms) | 170 | inlines_member.py:367-406 | routes.tsx:2178 | COVERED |
    | 9 | Action create_object_from (new NoteList / Excursion / Message / CrisisList from selection; or add to existing) template admin/create_object_from.html | 489-601 | only POST /note-lists + /participants; crisis list documents.py:307 | routes.tsx:449-620 (only "Notizliste aus Auswahl", "Kriseninterventionsliste") | PARTIAL - missing: create Excursion from selection, create Message from selection (mailer compose has no member prefill), "add to existing" NoteList/Excursion/Message |
    | 10 | Action request_echo + button requestecho | 603, 625 | POST /{id}/request-echo router.py:795 | bulk routes.tsx:535 + detail | COVERED (SPA shows bulk only with change_global_member) |
    | 11 | Action invite_as_user_action (+template invite_selected_as_user.html), button inviteasuser / password reset (invite_as_user.html) | 648-771 | POST /{id}/invite-as-user :812, /{id}/request-password-reset :830 | bulk routes.tsx:557, detail | COVERED (SPA bulk gated on change_global_member, not may_invite_as_user - UI mismatch; no "has internal email" pre-check / pending-key warning) |
    | 12 | Action unconfirm | 811 | POST /{id}/unconfirm :845 | routes.tsx:592 | COVERED |
    | 13 | Custom URL create_crisis_intervention_list (template create_crisis_intervention_list.html) -> PDF | 407-424, 818-868 | POST /api/members/documents/crisis-intervention-list documents.py:307 (stricter: per-member view_obj_member) | routes.tsx:625-720 modal | PARTIAL - SPA modal omits youth_leaders/groups (API accepts youth_leader_ids/group_ids) |
    | 14 | send_mail_to (defined, NOT in actions list - dead code) | 475 | - | - | n/a |
    | 15 | show_excursions_link (excursions with ?has_participant) | 481 | ExcursionBrief.participant_ids, MemberOut.activities | Excursions.tsx participant filter | COVERED |
    | 16 | MemberUnconfirmedAdmin list (scope + leited groups unless may_manage_all_registrations) | 875, 977 | GET /registrations router.py:347 | Registrations.tsx | COVERED (equivalent; scope_queryset returns all for proxy, member.py:487) |
    | 17 | MemberUnconfirmed change form + "Save and confirm" (change_member_unconfirmed.html) | 880-946, response_change | GET/PATCH /registrations/{id} :366/:383, POST /{id}/confirm :853 | Registrations.tsx | COVERED |
    | 18 | Actions request_mail_confirmation / request_required_mail_confirmation | 987, 998 | POST /{id}/request-mail-confirmation?rerequest= :871 | Registrations.tsx | COVERED (per item only) |
    | 19 | Action confirm (bulk) | 1010 | /{id}/confirm | per item | PARTIAL - no bulk |
    | 20 | demote_to_waiter action+button (demote_to_waiter.html) | 1040-1083 | POST /{id}/demote-to-waiter :901 | Registrations.tsx | COVERED (per item only, no bulk) |
    | 21 | Button request_registration_form (request_registration_form.html) | 1085 | POST /{id}/request-registration-form :888 | Registrations.tsx:536, routes.tsx:2355 | PARTIAL/BUG? - API resolves via Member.objects (confirmed=True only, member.py:38-40) and change_obj_member, so on an unconfirmed registration it presumably 404s; admin gate was change_obj_memberunconfirmedproxy. Only tested on a confirmed member (tests/api_crud.py:535). Verify. |
    | 22 | MemberWaitingListAdmin list (scope_queryset; filters pending/confirmed invitation per group, age, gender) | 1196-1318 | GET /waiters :672 | Waiters.tsx | PARTIAL - "pending/confirmed invitation for group X" filters approximated by latest-invitation-status filter only |
    | 23 | Waiter change form, readonly application_date/sent_reminders | 1197-1235 | GET/PATCH /waiters/{id} :682/:694 (WaiterUpdate excludes readonly) | Waiters.tsx | COVERED |
    | 24 | Inline InvitationToGroup (readonly) | 1131 | GET /waiters/{id}/invitations inlines_group.py:360 | Waiters.tsx | COVERED |
    | 25 | Actions ask_for_wait_confirmation / mail confirmations (allowed_permissions change_global_memberwaitinglist) | 1249-1298 | /waiters/{id}/request-wait-confirmation :743, request-mail-confirmation :759 | Waiters.tsx | COVERED (per item only) |
    | 26 | ask_for_registration_action + button invite (invite_for_group.html -> invite_for_group_text.html two-step with editable text; requires group.contact_email) | 1320-1421, submit_line.html | POST /waiters/{id}/invite :712 (text override) | Waiters.tsx:521-620 | COVERED single; PARTIAL - no bulk invite of several waiters |
    | 27 | GroupAdmin CRUD (plain ModelAdmin, Django global perms; GroupAdminForm name regex, leiters limited to group "Jugendleiter") | 1429-1480 | /groups router.py:156-229 | Groups.tsx | PARTIAL - name regex (STARTPAGE_URL_NAME_PATTERN) and leiters restriction not validated in API |
    | 28 | Group inlines RegistrationPassword, PermissionOnGroup | 1424, 164 | inlines_group.py:210-316 | admin/RegistrationPasswords.tsx, PermissionGroups.tsx | COVERED |
    | 29 | GroupAdmin custom URL action/: group_overview (xlsx), group_checklist (LaTeX PDF) (group/change_list.html) | 1467-1530 | POST /api/members/documents/groups/overview, /checklist documents.py:107/119 | Groups.tsx:83 | COVERED |
    | 30 | ActivityCategoryAdmin / TrainingCategoryAdmin (plain) | 1533, 218 | router.py:927-1015 | Categories.tsx | COVERED |
    | 31 | FreizeitAdmin list (scope_queryset), ParticipantFilter, groups, approved | 1917-1925 | GET /excursions :235 | Excursions.tsx | COVERED |
    | 32 | FreizeitAdmin change form; approval fieldset field_view_permissions (view_approval_excursion) / field_change (manage_approval_excursion); jugendleiter limited to "Jugendleiter" group | 1925-1973, 1537 | GET/PATCH /excursions/{id} :268/:280 | Excursions.tsx:725-860 | PARTIAL - approval fields always returned/displayed (P1); jugendleiter restriction not validated |
    | 33 | save_model sets statement.created_by | 1984 | (finance fork) | | check in finance |
    | 34 | Inline MemberOnList (GenericTabularInline, prefill via ?members=, head/organizer count, memberonlistinline.html) | 1760-1828 | /excursions/{id}/participants, /note-lists/{id}/participants, /participants/{id} inlines_excursion.py:261-334 | Excursions.tsx, NoteLists.tsx | COVERED (perm nuance P5, data exposure P4) |
    | 35 | Inline LJPOnList + InterventionOnLJP + LJPProposalForm goal/category validation | 1689-1736 | inlines_excursion.py:342-442, _validate_ljp_combination :245 | Excursions.tsx | COVERED (perm nuance P5) |
    | 36 | Inline StatementOnList (+BillOnExcursion, derived answer form) | 1559-1686 | finance API (other fork) | Excursions.tsx statement tab / finance | see finance fork |
    | 37 | Button crisis_intervention_list (PDF) | 2006 | documents.py:150 | Excursions.tsx:943 | COVERED |
    | 38 | Button notes_list (PDF) | 2017 | documents.py:172 | Excursions.tsx | COVERED |
    | 39 | Downloads ljp_vbk (xlsx), ljp_report_docx, ljp_report_costs_and_participants (PDF), ljp_proofs (PDF+attachments) + button seminar_report (generate_seminar_report.html) | 2032-2124, 2258-2290 | documents.py:187-255 | Excursions.tsx Menu | COVERED |
    | 40 | Button sjr_application (generate_sjr_application.html: choose invoice among bills with proof) -> filled PDF | 2126-2190 | documents.py:258 (bill_id) | Excursions.tsx:985-994 sends bill_id=null | PARTIAL - SPA cannot select the invoice ("BACKEND-GAP" comment; GET /api/finance/bills exists, finance/api/router.py:437, could be used) |
    | 41 | Button finance_overview (freizeit_finance_overview.html) incl. SUBMIT statement (allowance_to_valid, ljp proofs checks) | 2192-2255 | GET /api/finance/statements/{id}/overview; submit via finance flow | Excursions.tsx:1122-1170 (read-only), finance StatementFlow | COVERED (submit moved to finance; verify same validations in finance fork) |
    | 42 | MemberNoteListAdmin (plain perms) + inline MemberOnList | 1830 | /note-lists router.py:622-666 | NoteLists.tsx | COVERED (data exposure P4) |
    | 43 | Button summary (notelist PDF) | 1846 | documents.py:290 | NoteLists.tsx:280 | COVERED |
    | 44 | KlettertreffAdmin (plain perms) + attendee inline; jugendleiter limited to "Jugendleiter" | 2293-2331 | /klettertreff router.py:552-616, attendees inlines_group.py:323-356 | Klettertreff.tsx | COVERED (jugendleiter restriction not validated) |
    | 45 | Klettertreff action overview (admin/klettertreff_overview.html matrix of attendance / leaders) | 2334-2347 | none | none | MISSING |
    | 46 | MemberTrainingAdmin standalone | 2361 | /trainings | Trainings.tsx | COVERED (perm P2) |
    | 47 | templates/admin/members/app_index.html ("Meine Jugendgruppen", intro text) | - | GET /groups (led groups) | members/Meine.tsx, Dashboard | COVERED |
    | 48 | FilteredMemberFieldMixin (FK/M2M member pickers scoped) - used by mailer/admin.py:12,34,58 only | 122-157 | mailer fork | | n/a here |
    
    Templates used by members admin: members/templates/admin/{create_crisis_intervention_list, create_object_from, demote_to_waiter, freizeit_finance_overview, generate_seminar_report, generate_sjr_application, invite_as_user, invite_for_group, invite_for_group_text, invite_selected_as_user, invite_selected_for_group (unused?), klettertreff_overview, request_registration_form}.html, members/templates/admin/members/freizeit/memberonlistinline.html, members/templates/members/change_member{,_unconfirmed}.html, templates/admin/members/{app_index.html, member/change_list.html, group/change_list.html, memberwaitinglist/submit_line.html}, templates/admin/extra_buttons.html, change_form_object_tools.html.
    Generators: members/pdf.py (render_tex, render_docx, fill_pdf_form, render_tex_with_attachments, generate_crisis_intervention_list_pdf), members/excel.py (generate_group_overview, generate_ljp_vbk) - all reused by members/api/documents.py.
    
    ## Permission concerns (API looser than admin)
    
    P1 (HIGH, read leak) Field VIEW permissions dropped.
     - MemberOut (schemas.py:135-197) always returns user_id/user_display, good_conduct_certificate_presented_date, has_key, has_free_ticket_gym. Admin hid them without members.may_set_auth_user / members.may_change_organizationals (admin:392-397, 949-954 via FieldPermissionsAdminMixin contrib/admin.py:205-236). SPA renders orgRows unconditionally (members/routes.tsx:1296, 1474).
     - ExcursionOut (schemas.py:382-418) always returns approved/approval_comments; admin required members.view_approval_excursion (admin:1966-1969). SPA approvalRows (Excursions.tsx:725-760) shown to all.
     Fix: resolve these fields to null / omit unless perm, or split schemas; SPA hide.
    
    P2 (HIGH, write/integrity) Training success status self-approval.
     - PATCH /api/members/trainings/{id} (router.py:497-521) lets anyone with change_obj_membertraining - i.e. the member themself (is_oneself, models/training.py:69) - set participated/passed. Admin made these readonly without members.manage_success_trainings (admin:185-188). Perm is not referenced anywhere in API or SPA.
     - Same route lets the caller change member_id to ANOTHER member without any check on the target (authorize only against the old training.member). Re-assigning a training to someone they cannot change.
     Fix: gate participated/passed on manage_success_trainings; on member_id change authorize change_obj_membertraining against the new member (or forbid).
    
    P3 (MEDIUM, takeover guard) DELETE /api/members/registrations/{id} (router.py:400-410) has no login_refusal; admin MemberUnconfirmedAdmin inherits AccountGuardAdminMixin.has_delete_permission (admin:98, 875). Chain: POST /{id}/unconfirm (change_obj_member, no login_refusal) then delete as registration strips a rights-holding account's member record. Also demote-to-waiter (:901) deletes the member record without login_refusal (admin parity, but same risk). Fix: add login_refusal to delete_registration (and demote, unconfirm).
    
    P4 (MEDIUM, read leak) Embedded MemberBrief carries email, phone_number, birth_date, comments (schemas.py:73-100):
     - ExcursionParticipantOut.member (inlines_excursion.py:61) - every participant of an excursion the caller merely leads, incl. those with may_view_member=false (docstring admits the caller may not view them).
     - MemberNoteListOut.members (schemas.py:918) - every member on a note list for global view_membernotelist holders.
     - ExcursionOut.jugendleiter (schemas.py:400).
     Admin inlines rendered only the member's name (select). MemberRef (schemas.py:60) exists for exactly this. Fix: use MemberRef (+ fields only when may_view_member).
    
    P5 (LOW) LJP proposal/intervention and participant rows are authorized with change_obj_freizeit (is_leader | change_global_freizeit) (inlines_excursion.py:168-236), whereas admin inline rules were is_leader only (models/ljp.py:85, member_on_list.py:32). Holders of change_global_freizeit gain edit rights. Probably intended; confirm.
    
    P6 (LOW) invite-as-user / request-password-reset (router.py:812-842) fetch any Member by pk without view/list scoping (only may_invite_as_user + login_refusal). Parity with the admin extra button (unscoped, ExtraButtonsMixin contrib/admin.py:166), but the admin bulk action was limited to the caller's scoped changelist. Acceptable; note.
    
    P7 (LOW) GET /groups (router.py:156) returns led groups (incl. contact email, invitation text, registration-password flag) to non-view_group users; admin required members.view_group. Intentional per docstring.
    
    Stricter than admin (functional regressions, not security): ad-hoc crisis list now requires view_obj_member per member (admin only needed staff); member self-service training creation now needs add_global_membertraining; SPA bulk actions gated on change_global_member (routes.tsx:535-592) hide request-echo/unconfirm from scoped leaders who could do it in admin, and invite-as-user is gated on change_global_member instead of may_invite_as_user.
    
    Validation gaps (admin forms not mirrored): IBAN validity (admin:279), group name regex (admin:1430), leiters/jugendleiter restricted to group "Jugendleiter" (admin:1446, 1554, 2299).
    
    ## MISSING / PARTIAL summary
    MISSING: Klettertreff overview (admin:2334).
    PARTIAL: create_object_from (Excursion/Message from selection, add-to-existing); SJR invoice selection in SPA; crisis list leaders/groups in SPA; bulk confirm/demote/registration & waiter actions (per-item only); waiter invitation-per-group filters; request-registration-form on unconfirmed registrations (probable 404); field-view perms; manage_success_trainings; validations above.
    
[324] Admin-removal gap analysis: small_apps.md (main @ 54afcd39, 2026-12-05)
    # Gap notes: contrib mixins, material, ludwigsburgalpin, startpage, logindata, third-party admins
    
    Base: /tmp/kmain/chrisflav-kompass-54afcd3 (main 54afcd39). All paths are relative to jdav_web/ unless stated otherwise.
    
    ## 1. contrib/admin.py: shared mixins
    
    | Mixin | What it enforces or provides | Used by |
    |---|---|---|
    | `ExtraButtonsMixin` (l.53) | `@extra_button` lets a method declare an extra change-view button and a URL `<pk>/<name>/` in `get_urls` (l.137). Without an explicit `permission`, the button falls back to `has_change_permission(obj)`. Its links are built with `reverse("admin:…")` (l.103, 170, 177). | MemberAdmin, MemberUnconfirmedAdmin, MemberWaitingListAdmin, MemberNoteListAdmin, FreizeitAdmin, StatementAdmin, RuleSetAdmin |
    | `FieldPermissionsAdminMixin` (l.195) | `field_view_permissions` hides a field from a user who lacks the perm. `field_change_permissions` makes a field read-only for such a user. | through CommonAdminMixin. The fields are set at members/admin.py:185 (TrainingOnMemberInline: participated/passed → `manage_success_trainings`), :392/:399 (MemberAdmin), :948/:955 (MemberUnconfirmedAdmin) and :1965 (Freizeit `approved` → `view_approval_excursion`). |
    | `ChangeViewAdminMixin` (l.232) | Turns PermissionDenied into a message plus a redirect. | CommonAdminMixin |
    | `FilteredQuerysetAdminMixin.get_queryset` (l.247) | Calls `contrib.permissions.scope_queryset` directly (contrib/permissions.py:11). | CommonAdminMixin |
    | `CommonAdminMixin` (l.263) | `has_add` → `<app>.add_global_<model>`. `has_view(None)` → `<app>.view_<model>`. `has_view(obj)` → `view_obj_<model>` (falls back to change). `has_change(None)` → `view_<model>`. `has_change(obj)` → `change_obj_<model>`. `has_delete(None)` → `delete_global_<model>`. `has_delete(obj)` → `delete_obj_<model>`. | MemberAdmin, MemberUnconfirmedAdmin, MemberWaitingListAdmin, FreizeitAdmin, MemberTrainingAdmin, StatementAdmin, MessageAdmin |
    | `CommonAdminInlineMixin` (l.374) | The same rules for inlines, keyed on the parent obj (`add_obj` etc.). | the members inlines (Training/EmergencyContact/MemberDocument/InvitationToGroup/BillOnExcursion/StatementOnList/InterventionOnLJP/LJPOnList/MemberOnList), finance BillOnStatementInline, mailer AttachmentInline |
    
    ### Does the API reproduce these checks?
    - **Row scoping: yes, by construction.** The admin and the API call the same `scope_queryset`. The API calls it at members/api/router.py:245, 330, 463, 675, finance/api/router.py:152, 440 and mailer/api/router.py:122.
    - **The admin's model-level gate is not reproduced.** Opening a changelist in the admin required (a) `is_staff` (AdminSite.has_permission) and (b) the global Django perm `<app>.view_<model>` (CommonAdminMixin.has_view/has_change with obj=None). The API list endpoints call `scope_queryset` without `authorize_any(view_…)`, for example `list_members` (members/api/router.py:320-330), `list_messages` (mailer/api/router.py:109-122) and `list_excursions` (:236-245). A user who holds no `members.view_member` but has member-level ACLs now gets the rows that `filter_queryset_by_permissions` grants. In the admin, that user was shut out. This is probably benign because row scoping is the real ACL, but it is **looser than the admin** and needs an explicit decision.
    - **`is_staff` is no longer enforced anywhere in the API.** contrib/api/auth.py binds any active user's token, `/o/authorize` has no staff check (logindata/oauth.py), and the SPA's `ProtectedRoute` (frontend/src/components/Layout.tsx:10) checks only that a token exists. Accounts that are active but not staff could never use the admin, yet they can use the SPA and API with all their rules perms. Examples are OIDC users outside `OIDC_GROUP_STAFF` (logindata/oidc.py:63) and accounts created through "add user", where `is_staff` defaults to False. The SPA labels the flag "Kompass-Zugang" (frontend/src/features/admin/Users.tsx:105), which implies a gate that no longer exists. `media_protected` still requires `is_staff` (jdav_web/views.py:97), so the behaviour is inconsistent. **This is the most significant permission regression in this scope, especially for OIDC sections that relied on the staff group as the access switch.**
    - **Read-side `field_view_permissions` are not reproduced.** The write side is: `_apply_member_update` checks `may_change_member_group`, `may_set_auth_user` and `may_change_organizationals` (members/api/router.py:117-121). The read side is not: `retrieve_member` (members/api/router.py:1078-1081) returns `MemberOut` with `user_id`/`user_display` (schemas.py:151, 231) and the organizational fields (schemas.py:176, 185) to anyone who has `view_obj_member`. The admin hid these fields. This is a minor information leak, and the members analysis should confirm it.
    
    ## 2. material/admin.py: legacy material
    - MaterialCategoryAdmin (l.12, fields `name`). MaterialAdmin (l.47): list_display includes `not_too_old` and a thumbnail, search on name/description, filters NotTooOldFilter/category/owner, OwnershipInline (l.17). There are no actions, no custom URLs and no permission overrides, so plain Django `material.*` perms apply.
    - **`/api/material` is NOT backed by MaterialPart.** It is the new `equipment` app (jdav_web/api.py: "the old material app is admin-only"; equipment/apps.py:6 says it is "apart from the old material app"). The equipment migrations import nothing from `material` and contain no data migration. No code outside material/ references MaterialPart or Ownership.
    - Effect: once the admin is removed, the legacy MaterialPart, MaterialCategory and Ownership rows (including `photo` files under media/images) can no longer be viewed or edited, and nothing migrates them into equipment. **MISSING. Someone must decide between (a) a one-off import into equipment, (b) a read-only export, or (c) dropping the app.** material/tests.py:9-10 imports `material.admin`.
    - The SPA's `/kompass/material/:id` (frontend/src/features/material/routes.tsx:15, 38) redirects to equipment `parts/:id`. That is an ID-space mismatch with any old MaterialPart link, but only a cosmetic one.
    
    ## 3. ludwigsburgalpin/admin.py
    - TerminAdmin: list_display, filter on group, ordering. The action `make_overview` builds an Excel file from the selected Termine through `generate_termin_overview`.
    - API: CRUD at ludwigsburgalpin/api/router.py:35-83 (view/add/change/delete_termin, the same perms as the admin). Excel export at ludwigsburgalpin/api/documents.py:37 (`termin_ids` optional). Public submission at ludwigsburgalpin/api/public.py:36.
    - SPA: frontend/src/features/events/routes.tsx (list/detail/form, group filter). The Excel button always sends `termin_ids: null` (routes.tsx:111), so it exports **all** Termine instead of the selected or filtered ones. Status: **PARTIAL (minor UX)**.
    
    ## 4. startpage/admin.py
    - PostAdmin (l.37): inlines Image and MemberOnPost, a form that validates `urlname` against `STARTPAGE_URL_NAME_PATTERN` (l.26-33). SectionAdmin (l.56) has the same urlname regex (l.45-52). FAQAdmin and LinkAdmin are plain. There are no actions, custom URLs or permission overrides, so the plain `startpage.*` perms apply.
    - API: startpage/api/router.py:77-358 covers sections, posts, faqs, links (+icon upload :250), images (:272-310) and member-on-posts (:319-358). Every route uses the same Django perms.
    - SPA: frontend/src/features/cms/{PostRoutes,SectionRoutes,FaqRoutes,LinkRoutes}.tsx. Image and MemberOnPost inlines are in PostRoutes.tsx (from l.652).
    - **Gap:** the API does not validate `urlname` against `STARTPAGE_URL_NAME_PATTERN`. The regex lives only in the admin forms, the model has just `max_length` (startpage/models.py:20, 47), and create/update (router.py:83-155) call only `full_clean`. A urlname with "/" or "?" etc. can be stored, and the public URLconf (startpage/urls.py:23-36) cannot route it. Status: **PARTIAL**. Fix: move the RegexValidator onto the model fields.
    
    ## 5. logindata/admin.py
    - AuthGroupAdmin (l.62) on the proxy `AuthGroup`: fields name, permissions and two_factor_requirement. `clean` refuses to grant permissions that the caller lacks and applies `group_requirement_change_refusal`. `has_delete_permission` applies `group_deletion_refusal`.
    - LoginDatumAdmin (l.113) on the proxy `LoginDatum`: superuser-only `is_superuser`/`user_permissions` (l.145-150), `account_refusal` on change/delete, `credential_refusal` on the password change, a groups grant check, `requirement_change_refusal` and the two-factor requirement setting.
    - `RegistrationPassword` is registered plain.
    - API: logindata/api/admin_router.py. Users l.137-275 (list/create/get/patch/set-password/reset-two-factor/delete). Groups l.279-355. Permissions l.358. Registration passwords l.371-401. Every refusal from logindata.rights is reused, and the API is stricter in places: an is_staff grant needs a staff caller (l.194) and an account cannot delete itself (l.270).
    - SPA: frontend/src/features/admin/{Users,PermissionGroups,RegistrationPasswords,TwoFactor,AccessTokens}.tsx.
    - Gaps:
      1. **Permission codename mismatch.** The admin, as ModelAdmins on proxy models, checks `logindata.{view,add,change,delete}_logindatum` and `…_authgroup` (see logindata/tests/admin.py:24-31). The API checks `auth.{view,add,change,delete}_user` and `auth.*_group` (admin_router.py:140, 163, 179, 186, 220, 243, 267, 281, 287, 321, 327, 349, 361). As a result, (a) non-superuser account managers who were granted the logindata perms in the admin are refused in the SPA (a functional regression), and (b) anyone holding `auth.*_user`/`auth.*_group` gains account management in the SPA, although those perms did nothing in the admin because auth.User/Group are unregistered (l.210-211). The logindata.rights guards limit escalation, but this is still looser than the admin. A data migration or a decision on the codenames is needed.
      2. **`user_permissions` (per-user permissions) can be neither viewed nor edited** in the API or SPA (admin_schemas.py:54-104). In the admin this was superuser-only. Status: MISSING (superuser audit gap). The rights checks still count these perms.
      3. Creating an account without a usable password (Django's AdminUserCreationForm option, logindata/forms.py:19) is not offered. The API uses UserCreationForm (admin_router.py:164). Minor.
    - Tests: logindata/tests/admin.py (303 lines) drives the admin views and must be deleted. Its rules are mirrored in logindata/tests/api_admin.py.
    
    ## 6. Other registrations
    - finance/admin_rulesets.py (in addition to the 11 admin.py files):
      - RoleAssignmentAdmin (l.41, CRUD on role/member/valid_from/valid_to). **MISSING in API and SPA.** Finance rules read `ctx.roles`, so this data has no other edit path.
      - RuleSetAdmin (l.89) is read-only. Its changelist POST "import from configuration" (l.144) and its `dry_run_view` extra button (l.166, template admin/finance/ruleset/dry_run.html) have **no API equivalent**. The import still works through `manage.py importruleset`, at container start and through the poll task (finance/tasks.py:48). docs/source/development_manual/finance_rules.rst:86 documents "on demand from the admin".
      - ObligationInline is read-only.
      - The finance analysis should confirm all of this.
    - Third-party admins that vanish with django.contrib.admin:
      - **django_celery_beat** (PeriodicTask, Interval/Crontab/Solar/Clocked schedules; listed in the jet menu, jdav_web/settings/components/jet.py:76-85): no API or SPA. Tasks are created in code or migrations (finance/tasks.py:87-113, equipment/migrations/0002). After removal, superusers lose the ability to inspect or pause schedules except through the shell. Status: MISSING (operator tooling, acceptable if documented).
      - **oauth2_provider** (Application, AccessToken, RefreshToken, Grant, IDToken). Applications are covered by `/o/applications/` (superuser_only, jdav_web/urls.py:44-51, views.py:60; documented in authentication.rst:198). Personal tokens are covered by logindata/api/tokens_router.py, where a superuser sees every account's tokens (l.110-115). There is no UI to revoke another user's OAuth session tokens, but deactivating the account invalidates them (contrib/api/auth.py:51). Status: PARTIAL, acceptable.
      - django.contrib.auth User/Group are unregistered (logindata/admin.py:210-211). django.contrib.sites is not installed. markdownx, mozilla_django_oidc, rules and djcelery_email register no ModelAdmin. jet's own models (bookmarks) disappear along with jet.
      - equipment and feedback have no admin.py. They are SPA/API-only already, so the admin is no fallback for them.
    
[325] Admin-removal gap analysis: pr295.md (main @ 54afcd39, 2026-12-05)
    Implements both steps of `MIGRATION.md`: a REST API over the existing Django
    models, and a TypeScript SPA that replaces the Django admin as the tool people
    actually use.
    
    ## Breaking change: the Django admin is gone
    
    `django.contrib.admin`, `jet` and `nested_admin` are out of `INSTALLED_APPS`,
    and every `admin.py` in the project has been deleted. That was where nearly all
    authenticated functionality lived — custom actions, multi-step workflows and the
    PDF/Excel/DOCX generators — so it was ported rather than dropped. **Anyone whose
    workflow is "log in at `/kompass` and use the admin" needs the SPA deployed
    before this merges.**
    
    `/kompass` is deliberately absent from `urls.py` now: the SPA owns that path and
    is expected to be served in front of Django.
    
    ## The API
    
    django-ninja (chosen over DRF for Pydantic typing and a high-fidelity OpenAPI
    schema, which is what the TypeScript client is generated from), mounted at
    `/api/`, schema at `/api/openapi.json`, docs at `/api/docs`. Roughly 270 routes
    across three surfaces:
    
    - **authenticated CRUD and workflows** — members, finance, mailer, material,
      activities, logindata; the admin's actions and document generators
    - **public token-keyed flows** — registration, waiting list, invitations, echo,
      unsubscribe, all `auth=None` and keyed by secret
    - **public read content** — the startpage, for the public site
    
    Auth is a bearer token from the project's own OAuth2/OIDC provider at `/o/`
    (`django-oauth-toolkit`); no new token system. The SPA uses Auth-Code + PKCE.
    
    Authorization delegates into the existing `django-rules` predicates via
    `user.has_perm(perm, obj)`, so the API enforces exactly what the admin did,
    with `contrib.permissions.scope_queryset` as the row-level counterpart for
    lists. A 403 distinguishes a refusal written for the user (`Forbidden`) from one
    carrying a permission codename, so the client never prints internals.
    Validation errors come back per-field (422) so the SPA can render each message
    on its own input.
    
    ## The SPA
    
    `frontend/` — React + react-router + react-query + openapi-fetch, generated from
    the OpenAPI schema. Serves both the authenticated admin replacement at
    `/kompass` and the public site, plus standalone pages for the secret-key flows.
    `FRONTEND_BASE_URL` makes outgoing mail link at the SPA's routes instead of the
    old Django views; leaving it empty keeps the legacy behaviour.
    
    A `feedback` app is new, backing a feedback button on every page and an inbox
    for what it collects.
    
    ## What is *not* in here
    
    - **No deployment wiring.** Nothing in `docker/` or `deploy/` builds or serves
      `frontend/`. That has to land before this is useful in production.
    - **The legacy Django public site is still served** — `startpage`, `members`
      and the rest still answer on their old URLs, in parallel with the SPA. Nothing
      forces traffic to the new site yet, which is what makes a staged cutover
      possible.
    
    ## Testing
    
    - Backend: 603 tests (`make dev test`), passing.
    - Frontend: 1021 tests across 33 files (`vitest run`), plus `tsc --noEmit`.
    
    ## Review notes
    
    The diff is large and a good part of it is generated — `frontend/openapi.json`,
    `frontend/src/api/schema.d.ts` and `package-lock.json` account for ~40k of the
    ~105k added lines.
    
    One wrinkle worth knowing: `openapi.json` embeds a domain from whatever
    `settings.toml` the exporting machine has (currently `flavigny.de`), so it
    churns depending on who regenerates it. Worth pinning that setting for schema
    export.
    
    🤖 Generated with [Claude Code](https://claude.com/claude-code)
    
    
