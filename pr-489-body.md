Second of three stacked PRs for the audit trail (taxis #676): #488 core → **#489 reads** → #490 API, SPA and admin log import. It contains #488's commits. It adds **reads**: API reads, downloads, protected media access and refused requests. It is planned for 3.0, after v2.2.0 is tagged.

The trail stores no data values. For reads that means no file names, no file paths, no search terms, no query values and no query keys a route doesn't declare.

## What a read entry stores

`audit/reads.py` wraps django-ninja's `Operation._result_to_response`, so every route is covered without touching it. A successful `GET` records one entry:

- **`read` of an object** (`kind = read`, `model` + `object_id`, empty `data`) when the route answers a model instance.
- **`list`** when the route answers a list:
  - `{"ids": [...]}`: the ids of the rows the answer was built from, taken from the already-evaluated queryset (no query, only the id per row);
  - rows that name a member (participants, attendees, youth leaders) record the *member* ids, with `"via": "<row model>"`;
  - more than `[audit] max_list_ids` (1000) rows record `{"count": n}` instead, and so does a list of non-model rows;
  - an empty list is a `read` of the route, not a `list`.
- **`read` of the route** for anything else (a figure, a summary). The object comes from the path (`/members/{member_id}` reads member `member_id`, see `PARAM_MODELS`).
- **Filters by name only.** `{"filters": ["group", "search"]}`, never what was searched for. Only the query parameters the route declares are kept: the keys of its django-ninja query models (`reads.filter_names`, computed once per route). A client's other keys are dropped. At most 20 names are kept, each cut to 50 characters.

Downloads, media and refusals:

- **`export.downloaded`** (an event). It is recorded for a response with `Content-Disposition: attachment` or `inline`, whatever the method (most documents are made by a `POST`). It stores the **kind of document**, `{"document": "<route function name>"}` (e.g. `excursion_crisis_intervention_list`), plus the object from the path. It **does not store the file name**, which can hold a member's name ("Anmeldeformular_<name>").
- **`media`** (a read). Serving a protected upload under `/media/` records the **owner** only, as model + id. The file path is not stored, and the `path` URL parameter shows as `***` in the entry's endpoint, like link keys (`key`, `token`, `secret`, `password`, `code`).
- **`access.denied`** (an event). A **403** for a route about one object (an object id in the path) records the object, who asked, and from where. It is written by the middleware for any view, the API's and the remaining Django views alike. A 403 without an object in the path, and every 404, record nothing: they say nothing about anybody's data, and 404s would mostly record typos and crawlers.
- **Not recorded:** writes and failed requests (they are not reads), the public website (`/api/startpage/public/`, the same for every visitor) and downloads from the Django admin.

## The read buffer (`audit.context.ReadBuffer`)

Reads are by far the most frequent entries. Without a buffer, each request would pay an INSERT for them. They are kept per process and written together with one `bulk_create`. **Writes and events are never buffered.** They are written when their scope ends, as in #488.

**When the buffer is written,** whichever comes first:

- `[audit] read_buffer_size` (100) reads are waiting: the request that adds the 100th writes them;
- the oldest is `read_buffer_seconds` (10) old: checked whenever a request ends, and by a timer thread, so a quiet worker doesn't hold reads;
- a Celery task ends (`task_postrun`; billiard children leave with `os._exit`, which runs no exit hooks);
- the process exits (`atexit`).

`read_buffer_size = 0` (or 1) writes each request's reads when it ends. The test configs use that, so a test finds its entries at once.

**The timer thread.** The first buffered read of a process starts a daemon thread. Every `read_buffer_seconds` (at least 1 s) it writes what is due, then closes its own database connection.

- It survives any error. A failure while writing or closing is logged with `logger.exception`, and the loop goes on. A lost connection raises `InterfaceError`, which is not a `DatabaseError`.
- A dead timer is restarted: every buffered read checks that this process's thread is alive. A forked worker starts its own.

**Durability.**

- A write failure is logged and the reads are dropped; the request never fails because of the trail.
- **Graceful stop.** Both `uwsgi.ini` files set `die-on-term = true`, and `kompass.uwsgi.ini` sets `enable-threads = true`, which the timer needs. Both production entrypoints `exec uwsgi`, so uwsgi is PID 1 and gets `docker stop`'s SIGTERM. The workers then exit normally and `atexit` writes the buffer.
- **What can be lost.** A process that is *killed* (SIGKILL after `docker stop`'s timeout, the OOM killer, uwsgi's `harakiri`, a crash) loses the reads it still buffers: at most `read_buffer_size` reads, or `read_buffer_seconds`' worth. `audit.rst` says so, and the CHANGELOG has an operator note on `die-on-term` / `exec`.

## Performance, with the read buffer on (the default)

**Setup.**

- MariaDB 10.11 (local server, `mysqlclient`) and the #467 tooling: `seed_benchmark --scale 1 --today 2026-12-08`, then `benchmark_api --runs 5 --no-mutations`. The last run used `--compare` against the main run before it; that table is below.
- The data was seeded once on main (`20d9ae74`) and copied with `mariadb-dump`. This branch ran its own migration on its copy, so every run reads the same rows.
- Default audit settings: `read_buffer_size = 100`, `read_buffer_seconds = 10`. The branch (`b612a4b6`) contains #488, so this measures the whole trail: write capture and read recording.
- Runs were alternated on one otherwise idle machine: main, branch, main, branch. The routes counted are the 273 GETs answering 200 in every run, outside the public website. Buckets go by main's p50.

Medians over the routes in each row (ms). Δ and the ratios compare each branch run with the mean of the two main runs, route by route.

| routes (by main p50) | n | main #1 p50 / p95 | main #2 p50 / p95 | branch #1 p50 / p95 | branch #2 p50 / p95 | branch #1: Δ p50, ratio p50 / p95 | branch #2: Δ p50, ratio p50 / p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| **all recorded GETs** | 273 | 15.8 / 28.6 | 15.8 / 24.2 | 16.1 / 23.9 | 17.3 / 25.5 | −0.10 ms, **−0.8 %** / −6.4 % | +0.05 ms, **+0.4 %** / −4.5 % |
| < 5 ms | 13 | 2.6 / 4.7 | 2.0 / 3.6 | 3.1 / 4.9 | 2.3 / 3.5 | +0.55 ms, +26.5 % / +12.3 % | +0.10 ms, +8.3 % / −14.7 % |
| 5–15 ms | 114 | 10.1 / 16.4 | 9.9 / 13.4 | 10.2 / 13.6 | 10.7 / 14.3 | −0.20 ms, −2.1 % / −10.5 % | +0.10 ms, +1.4 % / −4.5 % |
| 15–50 ms | 94 | 24.8 / 36.3 | 23.7 / 34.8 | 22.0 / 32.8 | 23.3 / 31.8 | −1.25 ms, −5.5 % / −8.9 % | −0.15 ms, −0.5 % / −7.2 % |
| 50–200 ms | 42 | 76.1 / 119.9 | 74.7 / 109.8 | 72.5 / 101.0 | 72.9 / 104.6 | +5.02 ms, +5.9 % / −2.2 % | −1.67 ms, −2.2 % / −0.8 % |
| ≥ 200 ms | 10 | 619.5 / 1039.5 | 603.8 / 948.5 | 644.1 / 1012.6 | 634.7 / 997.2 | +49.8 ms, +6.7 % / −1.5 % | +41.5 ms, +5.6 % / +3.4 % |
| public website (not recorded) | 33 | 0.9 / 1.5 | 1.0 / 1.3 | 1.0 / 1.3 | 1.0 / 1.4 | +0.05 ms, +5.9 % / −13.0 % | +0.10 ms, +11.1 % / −3.4 % |

**Median per-route p50 ratio,** single runs: main #2 / main #1 **0.968**. Branch #1 is 0.992 / 1.051 against main #1 / main #2, and branch #2 is 1.012 / 1.050. Branch #2 / branch #1 is 0.989.

**Queries.** In branch run #1, every route ran exactly as many queries as on main. In run #2, three routes ran one more query: the call that filled the buffer. `ApiReadTestCase.test_with_the_read_buffer_a_read_costs_no_insert` checks the same: with `read_buffer_size = 100`, a GET sends no INSERT.

### The < 5 % p50 target: met

- Over all recorded GETs, the median route is **−0.8 % and +0.4 %** against the mean of the two main runs. The two main runs differ from each other by 3.2 %.
- Against single main runs, the median is 0.99–1.05, within that run-to-run noise.

The buckets that look worse are noise, not the trail:

- **< 5 ms (13 routes).** +26 % in one run, +8 % in the other. The public website records nothing, and it moved by +6 % / +11 % in the same runs.
- **≥ 200 ms (10 routes).** In-process A/B runs of these routes with read recording switched on and off, alternating in one process, gave −2.8 ms to +6 ms on 150–220 ms routes: both signs, below the noise. End-to-end A/B was ±20 % on this machine.

So the cost was measured directly instead:

- **Fixed, about 0.2 ms of CPU per recorded GET.** Building the entry and completing it with actor, client, IP, user agent and redacted path takes about 0.1 ms. The rest is the read's share of the buffered INSERT and its commit: a 100-row `bulk_create` takes 5–7.5 ms, so 0.05–0.1 ms per read. Most of that is Django preparing 13 fields per row. The request that fills the buffer pays it, or the timer thread does.
- **Per list row, about 0.35 µs** to take its id: 0.6 ms for the 1478 rows of `/api/finance/transactions`.
- **Per loaded model instance, about 1 µs (#488).** That is the `post_init` copy that later tells which fields a save changed, almost all of it Django's signal dispatch. The transaction list loads about 5900 instances, so 6 ms of 230.

From 5 ms up this stays under 4 %, which is below the noise. For the few routes that answer in 2–3 ms, it is 0.2 ms. A raw multi-row `INSERT` instead of `bulk_create` would save part of the insert's share, at the price of a write path of its own. I didn't do it, because the target is met. All of this is in `docs/source/development_manual/performance.rst` ("The audit trail").

The previous round measured +0.8 ms / +7 % on the 5–15 ms routes, against one pair of main runs. With two runs per side, alternated, that did not reproduce: −2.1 % and +1.4 %.

<details><summary><code>benchmark_api --compare</code>: main #2 → branch #2, every route</summary>

Database: MySQL/MariaDB 10.11.18-MariaDB-0+deb12u1, 5 runs per route.

| Route | Role | Status | Queries before → after | Median ms before → after | KiB |
|---|---|---:|---:|---:|---:|
| `GET /api/finance/statements` | office | 200 | 13 → 13 | 1145.2 → 1176.5 | 130.7 |
| `GET /api/finance/statements` | superuser | 200 | 10 → 10 | 984.7 → 1030.8 | 130.4 |
| `GET /api/mailer/messages` | office | 200 | 6 → 6 | 821.4 → 941.2 | 583.8 |
| `GET /api/mailer/messages` | superuser | 200 | 4 → 4 | 896.6 → 878.9 | 583.8 |
| `GET /api/members/` | youth_leader | 200 | 6 → 6 | 555.5 → 790.2 | 473.2 |
| `GET /api/members/` | superuser | 200 | 3 → 3 | 568.4 → 479.2 | 472.4 |
| `GET /api/members/` | office | 200 | 5 → 5 | 639.2 → 471.8 | 472.4 |
| `GET /api/finance/transactions` | office | 200 | 4 → 4 | 276.5 → 294.5 | 463.0 |
| `GET /api/finance/transactions` | superuser | 200 | 2 → 2 | 235.0 → 281.0 | 463.0 |
| `GET /api/members/excursions` | superuser | 200 | 5 → 5 | 208.1 → 256.5 | 104.1 |
| `GET /api/members/excursions` | office | 200 | 7 → 7 | 184.8 → 254.0 | 104.1 |
| `GET /api/members/trainings` | youth_leader | 200 | 7 → 7 | 182.5 → 235.2 | 181.3 |
| `GET /api/members/trainings` | office | 200 | 5 → 5 | 167.6 → 179.1 | 179.6 |
| `GET /api/finance/bills` | office | 200 | 4 → 5 | 110.4 → 141.7 | 302.9 |
| `GET /api/finance/rulesets/{ruleset_id}/dry-run` | office | 200 | 34 → 34 | 89.0 → 128.7 | 4.0 |
| `GET /api/finance/bills` | superuser | 200 | 2 → 2 | 108.4 → 115.8 | 302.9 |
| `GET /api/material/desk` | superuser | 200 | 16 → 16 | 83.8 → 114.9 | 35.3 |
| `GET /api/material/psa` | office | 200 | 5 → 5 | 93.1 → 102.7 | 185.1 |
| `GET /api/material/parts` | office | 200 | 6 → 6 | 94.4 → 95.3 | 214.7 |
| `GET /api/material/parts` | superuser | 200 | 4 → 4 | 82.5 → 93.9 | 214.7 |
| `GET /api/finance/roles/member-options` | office | 200 | 4 → 4 | 70.8 → 93.0 | 59.3 |
| `GET /api/members/klettertreff` | office | 200 | 5 → 5 | 86.2 → 91.0 | 88.6 |
| `GET /api/finance/roles/member-options` | superuser | 200 | 2 → 2 | 81.9 → 90.1 | 59.3 |
| `GET /api/material/desk` | office | 200 | 18 → 18 | 84.8 → 89.9 | 35.3 |
| `GET /api/members/trainings` | superuser | 200 | 3 → 3 | 99.9 → 88.1 | 179.6 |
| `GET /api/material/psa` | superuser | 200 | 3 → 3 | 97.3 → 86.6 | 185.1 |
| `GET /api/finance/rulesets/{ruleset_id}/dry-run` | superuser | 200 | 32 → 32 | 88.7 → 83.7 | 4.0 |
| `GET /api/members/registrations/{registration_id}` | youth_leader | 200 | 32 → 32 | 81.3 → 81.8 | 1.6 |
| `GET /api/members/youth-leaders/search` | office | 200 | 7 → 7 | 81.3 → 75.1 | 46.7 |
| `GET /api/members/{member_id}` | youth_leader | 200 | 28 → 28 | 73.5 → 75.0 | 4.8 |
| `GET /api/members/youth-leaders/search` | superuser | 200 | 5 → 5 | 69.0 → 73.0 | 46.7 |
| `GET /api/members/klettertreff` | superuser | 200 | 3 → 3 | 65.0 → 72.8 | 88.6 |
| `GET /api/finance/statements/{statement_id}` | office | 200 | 21 → 21 | 63.6 → 72.6 | 6.1 |
| `GET /api/finance/statements/{statement_id}/form` | office | 200 | 21 → 21 | 41.5 → 68.8 | 1.2 |
| `GET /api/finance/statements/{statement_id}/preflight` | office | 200 | 18 → 18 | 52.0 → 68.5 | 0.3 |
| `GET /api/finance/statements/{statement_id}/form` | youth_leader | 200 | 23 → 23 | 70.5 → 65.3 | 1.2 |
| `GET /api/finance/statements` | youth_leader | 200 | 13 → 13 | 69.7 → 64.3 | 3.4 |
| `GET /api/material/types/{type_id}` | office | 200 | 24 → 24 | 59.4 → 63.6 | 8.7 |
| `GET /api/members/{member_id}` | office | 200 | 20 → 20 | 69.6 → 62.6 | 4.8 |
| `GET /api/finance/statements/{statement_id}` | youth_leader | 200 | 21 → 21 | 66.9 → 61.3 | 6.1 |
| `GET /api/material/types/{type_id}` | superuser | 200 | 22 → 22 | 53.3 → 60.7 | 8.7 |
| `GET /api/finance/statements/{statement_id}/overview` | youth_leader | 200 | 16 → 16 | 75.9 → 59.6 | 1.8 |
| `GET /api/finance/statements/{statement_id}/preflight` | youth_leader | 200 | 20 → 20 | 52.0 → 59.1 | 0.3 |
| `GET /api/material/recipients` | youth_leader | 200 | 3 → 3 | 54.3 → 58.2 | 59.3 |
| `GET /api/startpage/links` | youth_leader | 200 | 2 → 2 | 6.1 → 58.2 | 0.2 |
| `GET /api/members/waiters` | office | 200 | 5 → 5 | 58.3 → 55.0 | 81.8 |
| `GET /api/finance/statements/{statement_id}/preflight` | superuser | 200 | 16 → 16 | 51.8 → 54.7 | 0.3 |
| `GET /api/finance/statements/{statement_id}/form` | superuser | 200 | 19 → 19 | 84.8 → 54.3 | 1.2 |
| `GET /api/finance/statements/{statement_id}/overview` | office | 200 | 15 → 15 | 43.2 → 53.2 | 1.8 |
| `GET /api/material/types/{type_id}` | youth_leader | 200 | 22 → 23 | 56.3 → 52.1 | 1.4 |
| `GET /api/startpage/posts` | office | 200 | 4 → 4 | 29.1 → 50.3 | 66.2 |
| `GET /api/material/parts/lookup` | office | 200 | 19 → 19 | 41.6 → 49.5 | 0.6 |
| `GET /api/material/mine` | youth_leader | 200 | 14 → 14 | 47.6 → 49.1 | 2.7 |
| `GET /api/material/parts/{part_id}` | office | 200 | 19 → 19 | 39.9 → 49.0 | 0.6 |
| `GET /api/members/registrations/{registration_id}` | office | 200 | 17 → 17 | 63.6 → 48.1 | 1.6 |
| `GET /api/finance/bills/{bill_id}` | office | 200 | 7 → 7 | 27.2 → 46.7 | 0.3 |
| `GET /api/material/types` | youth_leader | 200 | 15 → 15 | 50.6 → 45.7 | 11.4 |
| `GET /api/finance/statements/{statement_id}/overview` | superuser | 200 | 13 → 13 | 43.4 → 45.3 | 1.8 |
| `GET /api/material/types` | superuser | 200 | 15 → 15 | 41.2 → 43.8 | 11.4 |
| `GET /api/material/recipients` | office | 200 | 3 → 3 | 43.0 → 43.7 | 59.3 |
| `GET /api/members/{member_id}` | superuser | 200 | 10 → 10 | 39.9 → 43.5 | 4.8 |
| `GET /api/material/recipients` | superuser | 200 | 3 → 3 | 46.2 → 42.6 | 59.3 |
| `GET /api/members/excursions/{excursion_id}` | youth_leader | 200 | 12 → 12 | 37.4 → 42.2 | 0.9 |
| `GET /api/finance/statements/{statement_id}` | superuser | 200 | 18 → 18 | 77.1 → 40.5 | 6.1 |
| `GET /api/members/groups` | office | 200 | 6 → 6 | 32.9 → 38.0 | 78.8 |
| `GET /api/members/klettertreff/overview` | office | 200 | 8 → 8 | 31.0 → 36.6 | 10.6 |
| `GET /api/material/parts/{part_id}` | superuser | 200 | 17 → 17 | 29.3 → 36.0 | 0.6 |
| `GET /api/material/reservations/{reservation_id}` | office | 200 | 12 → 12 | 40.5 → 34.7 | 1.3 |
| `GET /api/material/types` | office | 200 | 15 → 15 | 45.1 → 34.1 | 11.4 |
| `GET /api/members/groups/{group_id}` | office | 200 | 6 → 6 | 15.2 → 33.5 | 1.8 |
| `GET /api/finance/statements/{statement_id}/approval` | youth_leader | 200 | 12 → 12 | 23.6 → 33.3 | 0.5 |
| `GET /api/material/parts/{part_id}` | youth_leader | 200 | 13 → 13 | 30.9 → 33.1 | 0.6 |
| `GET /api/material/reservations` | youth_leader | 200 | 10 → 10 | 57.3 → 33.0 | 2.6 |
| `GET /api/material/parts/lookup` | superuser | 200 | 17 → 17 | 26.9 → 32.8 | 0.6 |
| `GET /api/members/waiters` | superuser | 200 | 3 → 3 | 31.3 → 32.5 | 81.8 |
| `GET /api/members/excursions` | youth_leader | 200 | 8 → 8 | 28.7 → 32.0 | 2.7 |
| `GET /api/members/{member_id}/emergency-contacts` | youth_leader | 200 | 13 → 13 | 27.7 → 32.0 | 0.1 |
| `GET /api/material/reservations/{reservation_id}` | superuser | 200 | 10 → 10 | 40.7 → 31.7 | 1.3 |
| `GET /api/material/reservations/{reservation_id}` | youth_leader | 200 | 12 → 12 | 26.4 → 31.5 | 1.3 |
| `GET /api/material/mine` | superuser | 200 | 8 → 8 | 33.8 → 31.3 | 0.1 |
| `GET /api/startpage/faqs` | youth_leader | 403 | 3 → 3 | 7.6 → 30.8 | 0.1 |
| `GET /api/members/excursions/{excursion_id}` | superuser | 200 | 10 → 10 | 23.5 → 30.7 | 0.9 |
| `GET /api/members/registrations` | office | 200 | 5 → 5 | 31.3 → 30.5 | 18.2 |
| `GET /api/material/parts/match` | office | 200 | 4 → 4 | 16.6 → 29.9 | 0.3 |
| `GET /api/members/groups` | superuser | 200 | 4 → 4 | 34.3 → 28.7 | 78.8 |
| `GET /api/members/excursions/{excursion_id}` | office | 200 | 12 → 12 | 33.4 → 28.5 | 0.9 |
| `GET /api/members/klettertreff/overview` | superuser | 200 | 6 → 6 | 19.8 → 28.3 | 10.6 |
| `GET /api/material/parts/lookup` | youth_leader | 200 | 13 → 13 | 33.7 → 28.2 | 0.6 |
| `GET /api/members/activity-categories/{category_id}` | youth_leader | 403 | 3 → 3 | 10.1 → 27.9 | 0.1 |
| `GET /api/finance/statements/{statement_id}/approval` | office | 200 | 11 → 11 | 26.9 → 27.7 | 0.5 |
| `GET /api/members/registrations/{registration_id}` | superuser | 200 | 7 → 7 | 25.9 → 27.5 | 1.6 |
| `GET /api/members/excursions/{excursion_id}/participants` | youth_leader | 200 | 8 → 8 | 40.9 → 27.4 | 4.1 |
| `GET /api/members/{member_id}/permission-members` | youth_leader | 403 | 3 → 4 | 10.9 → 27.2 | 0.1 |
| `GET /api/members/trainings/{training_id}` | youth_leader | 200 | 9 → 9 | 23.2 → 26.5 | 0.3 |
| `GET /api/material/mine` | office | 200 | 10 → 10 | 40.2 → 25.9 | 0.1 |
| `GET /api/material/loans` | youth_leader | 200 | 5 → 5 | 18.7 → 25.7 | 1.4 |
| `GET /api/startpage/posts` | superuser | 200 | 2 → 2 | 27.4 → 25.6 | 66.2 |
| `GET /api/mailer/messages/{message_id}` | youth_leader | 200 | 10 → 10 | 40.2 → 25.5 | 0.7 |
| `GET /api/finance/statements/{statement_id}/approval` | superuser | 200 | 9 → 9 | 20.1 → 25.2 | 0.5 |
| `GET /api/ludwigsburgalpin/enums` | office | 200 | 3 → 3 | 11.0 → 25.1 | 2.6 |
| `GET /api/members/selection/targets` | office | 200 | 6 → 6 | 36.2 → 24.5 | 19.5 |
| `GET /api/mailer/messages` | youth_leader | 200 | 7 → 7 | 29.9 → 23.6 | 5.8 |
| `GET /api/mailer/messages/{message_id}` | superuser | 200 | 8 → 8 | 17.5 → 23.4 | 0.7 |
| `GET /api/material/reservations` | superuser | 200 | 4 → 4 | 10.4 → 23.4 | 0.0 |
| `GET /api/finance/statements/{statement_id}/transactions` | youth_leader | 200 | 7 → 7 | 23.0 → 23.2 | 0.0 |
| `GET /api/members/excursions/{excursion_id}/ljp-proposal` | youth_leader | 200 | 8 → 8 | 22.4 → 23.0 | 0.6 |
| `GET /api/members/ljp-proposals/{proposal_id}/interventions` | youth_leader | 200 | 8 → 8 | 19.5 → 22.7 | 0.2 |
| `GET /api/members/youth-leaders/options` | office | 200 | 7 → 7 | 27.1 → 22.5 | 3.9 |
| `GET /api/members/registrations/{registration_id}/emergency-contacts` | youth_leader | 200 | 10 → 10 | 25.6 → 22.3 | 0.0 |
| `GET /api/mailer/messages/{message_id}` | office | 200 | 10 → 10 | 27.2 → 21.9 | 0.7 |
| `GET /api/members/{member_id}/documents` | youth_leader | 200 | 10 → 10 | 23.8 → 21.7 | 0.0 |
| `GET /api/feedback/{feedback_id}` | office | 200 | 5 → 5 | 30.4 → 21.5 | 0.3 |
| `GET /api/finance/bills` | youth_leader | 200 | 5 → 5 | 27.2 → 21.5 | 9.0 |
| `GET /api/members/selection/targets` | youth_leader | 200 | 6 → 6 | 21.6 → 21.1 | 0.5 |
| `GET /api/members/selection/targets` | superuser | 200 | 4 → 4 | 26.4 → 21.0 | 19.5 |
| `GET /api/feedback` | office | 200 | 4 → 4 | 18.4 → 21.0 | 17.7 |
| `GET /api/members/youth-leaders/options` | youth_leader | 200 | 4 → 4 | 17.1 → 21.0 | 3.9 |
| `GET /api/finance/bills/{bill_id}` | youth_leader | 200 | 8 → 8 | 30.6 → 21.0 | 0.3 |
| `GET /api/finance/roles` | superuser | 200 | 2 → 2 | 6.5 → 20.3 | 0.0 |
| `GET /api/members/training-categories` | office | 200 | 4 → 4 | 14.1 → 20.2 | 0.2 |
| `GET /api/members/excursions/{excursion_id}/ljp-proposal` | office | 200 | 6 → 6 | 16.7 → 19.8 | 0.6 |
| `GET /api/members/klettertreff/{klettertreff_id}` | office | 200 | 6 → 6 | 24.2 → 19.4 | 1.2 |
| `GET /api/members/waiters` | youth_leader | 200 | 5 → 5 | 14.3 → 19.3 | 0.0 |
| `GET /api/startpage/member-on-posts` | youth_leader | 403 | 3 → 3 | 8.5 → 19.3 | 0.1 |
| `GET /api/material/reservations` | office | 200 | 6 → 6 | 16.8 → 19.2 | 0.0 |
| `GET /api/startpage/links/{link_id}` | youth_leader | 403 | 3 → 3 | 9.0 → 19.2 | 0.1 |
| `GET /api/mailer/email-addresses/{address_id}` | office | 200 | 7 → 7 | 15.2 → 19.1 | 0.2 |
| `GET /api/finance/rulesets/{ruleset_id}/dry-run` | youth_leader | 403 | 3 → 3 | 9.4 → 19.1 | 0.1 |
| `GET /api/members/refs` | office | 200 | 4 → 4 | 18.4 → 19.0 | 0.8 |
| `GET /api/members/registrations/{registration_id}/emergency-contacts` | office | 200 | 5 → 5 | 20.0 → 18.9 | 0.0 |
| `GET /api/members/trainings/{training_id}` | office | 200 | 8 → 8 | 19.7 → 18.7 | 0.3 |
| `GET /api/members/note-lists/{notelist_id}/participants` | office | 200 | 6 → 6 | 16.7 → 18.5 | 5.0 |
| `GET /api/mailer/messages/{message_id}/attachments` | youth_leader | 200 | 7 → 7 | 16.4 → 18.3 | 0.0 |
| `GET /api/members/waiters/{waiter_id}` | youth_leader | 403 | 7 → 8 | 15.1 → 18.1 | 0.1 |
| `GET /api/logindata/two-factor` | office | 200 | 7 → 7 | 15.5 → 18.0 | 0.3 |
| `GET /api/members/{member_id}/permission-members` | office | 200 | 5 → 5 | 16.4 → 17.9 | 0.0 |
| `GET /api/members/excursions/{excursion_id}/participants` | office | 200 | 6 → 6 | 18.4 → 17.9 | 4.1 |
| `GET /api/logindata/permissions` | superuser | 200 | 2 → 2 | 15.7 → 17.8 | 48.6 |
| `GET /api/material/groups` | office | 200 | 3 → 3 | 10.6 → 17.8 | 0.3 |
| `GET /api/members/youth-leaders/options` | superuser | 200 | 5 → 5 | 21.6 → 17.6 | 3.9 |
| `GET /api/members/activity-categories` | office | 200 | 4 → 4 | 9.6 → 17.6 | 0.5 |
| `GET /api/material/parts` | youth_leader | 403 | 4 → 4 | 14.9 → 17.6 | 0.1 |
| `GET /api/members/groups` | youth_leader | 200 | 7 → 7 | 20.1 → 17.5 | 1.8 |
| `GET /api/material/groups` | superuser | 200 | 3 → 3 | 8.4 → 17.4 | 0.3 |
| `GET /api/members/registrations` | superuser | 200 | 3 → 3 | 19.3 → 17.3 | 18.2 |
| `GET /api/ludwigsburgalpin/termine` | office | 200 | 4 → 4 | 14.7 → 17.2 | 22.7 |
| `GET /api/logindata/two-factor` | youth_leader | 200 | 7 → 7 | 12.8 → 17.1 | 0.3 |
| `GET /api/members/note-lists/{notelist_id}` | superuser | 200 | 3 → 3 | 10.6 → 17.0 | 1.3 |
| `GET /api/members/registrations` | youth_leader | 200 | 6 → 6 | 17.4 → 17.0 | 0.6 |
| `GET /api/members/klettertreff/{klettertreff_id}/attendees` | office | 200 | 5 → 5 | 13.5 → 16.9 | 1.0 |
| `GET /api/members/note-lists/{notelist_id}` | office | 200 | 5 → 5 | 14.5 → 16.8 | 1.3 |
| `GET /api/finance/statements/{statement_id}/transactions` | office | 200 | 5 → 5 | 17.3 → 16.7 | 0.0 |
| `GET /api/ludwigsburgalpin/termine/{termin_id}` | office | 200 | 4 → 4 | 12.8 → 16.7 | 0.7 |
| `GET /api/feedback` | superuser | 200 | 2 → 2 | 12.0 → 16.6 | 17.7 |
| `GET /api/logindata/permission-groups` | youth_leader | 403 | 3 → 3 | 8.1 → 16.6 | 0.1 |
| `GET /api/members/me` | youth_leader | 200 | 4 → 4 | 12.5 → 16.4 | 0.6 |
| `GET /api/finance/rulesets/{ruleset_id}` | office | 200 | 4 → 4 | 13.0 → 16.1 | 0.8 |
| `GET /api/startpage/posts/{post_id}` | office | 200 | 6 → 6 | 12.8 → 16.0 | 0.6 |
| `GET /api/finance/rulesets` | office | 200 | 4 → 4 | 19.3 → 15.9 | 0.3 |
| `GET /api/logindata/permissions` | office | 403 | 3 → 3 | 9.6 → 15.8 | 0.1 |
| `GET /api/members/training-categories/{category_id}` | office | 200 | 4 → 4 | 13.3 → 15.7 | 0.1 |
| `GET /api/material/parts/match` | youth_leader | 200 | 4 → 4 | 13.4 → 15.7 | 0.3 |
| `GET /api/finance/transactions/{transaction_id}` | youth_leader | 403 | 3 → 4 | 9.7 → 15.6 | 0.1 |
| `GET /api/members/me` | office | 200 | 4 → 4 | 14.8 → 15.5 | 10.7 |
| `GET /api/finance/transactions/{transaction_id}` | office | 200 | 4 → 4 | 11.9 → 15.4 | 0.3 |
| `GET /api/mailer/messages/{message_id}/attachments` | office | 200 | 5 → 5 | 18.3 → 15.2 | 0.0 |
| `GET /api/startpage/member-on-posts` | office | 200 | 4 → 4 | 13.2 → 15.1 | 0.0 |
| `GET /api/material/groups` | youth_leader | 200 | 3 → 3 | 11.5 → 15.1 | 0.3 |
| `GET /api/members/waiters/{waiter_id}/invitations` | youth_leader | 403 | 6 → 7 | 28.3 → 14.9 | 0.1 |
| `GET /api/logindata/users/{user_id}` | superuser | 200 | 7 → 7 | 14.8 → 14.3 | 0.4 |
| `GET /api/logindata/two-factor` | superuser | 200 | 7 → 7 | 13.1 → 14.3 | 0.3 |
| `GET /api/members/youth-leaders/{member_id}/contact` | office | 404 | 4 → 4 | 16.7 → 14.3 | 0.1 |
| `GET /api/members/refs` | youth_leader | 200 | 4 → 4 | 18.1 → 14.3 | 0.8 |
| `GET /api/members/note-lists/{notelist_id}/participants` | superuser | 200 | 4 → 4 | 14.2 → 14.2 | 5.0 |
| `GET /api/startpage/sections` | office | 200 | 4 → 4 | 13.8 → 14.2 | 0.3 |
| `GET /api/startpage/links/{link_id}` | office | 200 | 4 → 5 | 12.6 → 14.0 | 0.2 |
| `GET /api/mailer/delivery-states` | youth_leader | 403 | 3 → 3 | 7.9 → 14.0 | 0.1 |
| `GET /api/members/groups/{group_id}/permission-groups` | office | 200 | 5 → 5 | 15.6 → 13.9 | 0.0 |
| `GET /api/finance/rulesets/configuration` | office | 200 | 3 → 3 | 8.3 → 13.9 | 0.1 |
| `GET /api/members/{member_id}/emergency-contacts` | office | 200 | 5 → 5 | 17.2 → 13.8 | 0.1 |
| `GET /api/members/waiters/{waiter_id}/invitations` | office | 200 | 5 → 5 | 13.0 → 13.6 | 0.0 |
| `GET /api/members/trainings/{training_id}` | superuser | 200 | 6 → 6 | 21.1 → 13.3 | 0.3 |
| `GET /api/members/klettertreff/{klettertreff_id}` | superuser | 200 | 4 → 4 | 15.0 → 13.3 | 1.2 |
| `GET /api/finance/rulesets` | youth_leader | 403 | 3 → 3 | 6.6 → 13.3 | 0.1 |
| `GET /api/members/{member_id}/documents` | office | 200 | 5 → 5 | 21.3 → 13.0 | 0.0 |
| `GET /api/startpage/posts` | youth_leader | 403 | 3 → 3 | 10.5 → 12.9 | 0.1 |
| `GET /api/finance/bills/{bill_id}` | superuser | 200 | 4 → 4 | 9.0 → 12.7 | 0.3 |
| `GET /api/material/loans` | superuser | 200 | 3 → 3 | 9.7 → 12.7 | 0.0 |
| `GET /api/members/ljp-proposals/{proposal_id}/interventions` | office | 200 | 6 → 6 | 15.2 → 12.7 | 0.2 |
| `GET /api/feedback/{feedback_id}` | youth_leader | 403 | 3 → 3 | 9.8 → 12.7 | 0.1 |
| `GET /api/members/activity-categories/{category_id}` | office | 200 | 4 → 4 | 10.5 → 12.6 | 0.1 |
| `GET /api/finance/rulesets` | superuser | 200 | 2 → 2 | 11.9 → 12.5 | 0.3 |
| `GET /api/members/youth-leaders/search-options` | office | 200 | 5 → 5 | 9.3 → 12.5 | 0.3 |
| `GET /api/startpage/sections/{section_id}` | youth_leader | 403 | 3 → 3 | 8.8 → 12.5 | 0.1 |
| `GET /api/material/locations` | superuser | 200 | 3 → 3 | 8.8 → 12.4 | 0.2 |
| `GET /api/material/deficits` | office | 200 | 4 → 4 | 14.0 → 12.4 | 0.0 |
| `GET /api/members/excursions/{excursion_id}/participants` | superuser | 200 | 4 → 4 | 15.6 → 12.3 | 4.1 |
| `GET /api/mailer/delivery-states` | office | 200 | 4 → 4 | 10.0 → 12.2 | 0.0 |
| `GET /api/startpage/sections/{section_id}` | office | 200 | 4 → 4 | 9.9 → 12.2 | 0.1 |
| `GET /api/logindata/permission-groups` | office | 403 | 3 → 3 | 9.6 → 12.2 | 0.1 |
| `GET /api/mailer/email-addresses/{address_id}` | superuser | 200 | 5 → 5 | 13.3 → 12.1 | 0.2 |
| `GET /api/finance/rulesets/{ruleset_id}` | youth_leader | 403 | 3 → 3 | 10.3 → 12.1 | 0.1 |
| `GET /api/ludwigsburgalpin/termine/{termin_id}` | youth_leader | 403 | 3 → 3 | 6.5 → 12.1 | 0.1 |
| `GET /api/members/groups/{group_id}/registration-passwords` | office | 200 | 5 → 5 | 19.1 → 12.0 | 0.0 |
| `GET /api/finance/transactions` | youth_leader | 403 | 3 → 3 | 8.5 → 12.0 | 0.1 |
| `GET /api/startpage/sections` | youth_leader | 403 | 3 → 3 | 6.5 → 12.0 | 0.1 |
| `GET /api/ludwigsburgalpin/termine` | superuser | 200 | 2 → 2 | 10.3 → 11.9 | 22.7 |
| `GET /api/members/youth-leaders/search` | youth_leader | 403 | 3 → 3 | 12.7 → 11.9 | 0.1 |
| `GET /api/mailer/delivery-attempts` | superuser | 200 | 4 → 4 | 9.6 → 11.8 | 0.0 |
| `GET /api/feedback/{feedback_id}` | superuser | 200 | 3 → 3 | 10.1 → 11.8 | 0.3 |
| `GET /api/finance/roles` | office | 200 | 4 → 4 | 13.1 → 11.8 | 0.0 |
| `GET /api/logindata/users/{user_id}` | office | 403 | 3 → 4 | 7.4 → 11.8 | 0.1 |
| `GET /api/startpage/images` | office | 200 | 4 → 4 | 13.9 → 11.7 | 0.0 |
| `GET /api/logindata/permission-groups/{group_id}` | superuser | 200 | 5 → 5 | 12.4 → 11.6 | 1.3 |
| `GET /api/members/note-lists` | office | 200 | 4 → 4 | 25.7 → 11.6 | 3.0 |
| `GET /api/mailer/delivery-attempts` | youth_leader | 403 | 3 → 3 | 8.6 → 11.6 | 0.1 |
| `GET /api/members/groups/{group_id}/permission-groups` | youth_leader | 403 | 3 → 4 | 8.4 → 11.4 | 0.1 |
| `GET /api/members/note-lists/{notelist_id}/participants` | youth_leader | 403 | 4 → 4 | 11.8 → 11.4 | 0.1 |
| `GET /api/material/parts/match` | superuser | 200 | 4 → 4 | 16.4 → 11.3 | 0.3 |
| `GET /api/mailer/email-addresses` | office | 200 | 4 → 4 | 11.7 → 11.3 | 4.3 |
| `GET /api/finance/roles` | youth_leader | 403 | 3 → 3 | 9.5 → 11.3 | 0.1 |
| `GET /api/startpage/posts/{post_id}` | superuser | 200 | 4 → 4 | 7.0 → 11.2 | 0.6 |
| `GET /api/finance/ledgers/` | office | 200 | 4 → 4 | 11.6 → 11.2 | 0.1 |
| `GET /api/startpage/faqs` | office | 200 | 4 → 4 | 9.3 → 11.2 | 0.0 |
| `GET /api/finance/ledgers/{ledger_id}` | youth_leader | 403 | 3 → 3 | 11.9 → 11.2 | 0.1 |
| `GET /api/mailer/email-addresses` | youth_leader | 403 | 3 → 3 | 8.3 → 11.2 | 0.1 |
| `GET /api/material/categories` | youth_leader | 200 | 3 → 3 | 9.2 → 11.2 | 0.0 |
| `GET /api/startpage/images` | youth_leader | 403 | 3 → 3 | 8.1 → 11.2 | 0.1 |
| `GET /api/mailer/email-addresses/{address_id}` | youth_leader | 403 | 3 → 3 | 8.5 → 11.1 | 0.1 |
| `GET /api/members/groups/{group_id}` | superuser | 200 | 4 → 4 | 12.4 → 11.0 | 1.8 |
| `GET /api/members/{member_id}/permission-members` | superuser | 200 | 3 → 3 | 11.3 → 10.9 | 0.0 |
| `GET /api/logindata/tokens` | youth_leader | 200 | 2 → 2 | 8.6 → 10.9 | 0.0 |
| `GET /api/members/{member_id}/documents` | superuser | 200 | 3 → 3 | 7.2 → 10.8 | 0.0 |
| `GET /api/material/sizes` | youth_leader | 200 | 3 → 3 | 11.0 → 10.8 | 0.0 |
| `GET /api/members/excursions/{excursion_id}/ljp-proposal` | superuser | 200 | 4 → 4 | 12.1 → 10.7 | 0.6 |
| `GET /api/members/auth-users` | office | 200 | 5 → 5 | 15.9 → 10.7 | 0.2 |
| `GET /api/logindata/registration-passwords` | office | 403 | 3 → 3 | 10.5 → 10.7 | 0.1 |
| `GET /api/members/youth-leaders/{member_id}/contact` | youth_leader | 403 | 3 → 4 | 7.9 → 10.7 | 0.1 |
| `GET /api/material/sizes` | superuser | 200 | 3 → 3 | 12.3 → 10.6 | 0.0 |
| `GET /api/members/klettertreff/overview` | youth_leader | 403 | 3 → 3 | 9.2 → 10.6 | 0.1 |
| `GET /api/members/klettertreff/{klettertreff_id}/attendees` | superuser | 200 | 3 → 3 | 13.9 → 10.5 | 1.0 |
| `GET /api/mailer/delivery-attempts` | office | 200 | 6 → 6 | 13.1 → 10.5 | 0.0 |
| `GET /api/logindata/users` | office | 403 | 3 → 3 | 10.2 → 10.3 | 0.1 |
| `GET /api/members/note-lists/{notelist_id}` | youth_leader | 403 | 3 → 3 | 11.6 → 10.3 | 0.1 |
| `GET /api/material/psa` | youth_leader | 403 | 3 → 3 | 9.3 → 10.3 | 0.1 |
| `GET /api/members/groups/{group_id}/registration-passwords` | youth_leader | 403 | 3 → 4 | 18.9 → 10.2 | 0.1 |
| `GET /api/finance/ledgers/` | youth_leader | 403 | 3 → 3 | 8.7 → 10.2 | 0.1 |
| `GET /api/members/waiters/{waiter_id}` | office | 200 | 5 → 5 | 14.3 → 10.1 | 0.5 |
| `GET /api/material/sizes` | office | 200 | 3 → 3 | 10.1 → 10.0 | 0.0 |
| `GET /api/material/loans` | office | 200 | 3 → 3 | 15.8 → 10.0 | 0.0 |
| `GET /api/members/groups/{group_id}` | youth_leader | 403 | 3 → 4 | 7.5 → 10.0 | 0.1 |
| `GET /api/members/klettertreff` | youth_leader | 403 | 3 → 3 | 9.4 → 10.0 | 0.1 |
| `GET /api/logindata/users` | superuser | 200 | 3 → 3 | 11.3 → 9.9 | 0.5 |
| `GET /api/members/training-categories/{category_id}` | youth_leader | 403 | 3 → 3 | 6.8 → 9.9 | 0.1 |
| `GET /api/startpage/posts/{post_id}` | youth_leader | 403 | 3 → 3 | 9.4 → 9.9 | 0.1 |
| `GET /api/members/youth-leaders/search-options` | youth_leader | 403 | 3 → 3 | 8.7 → 9.8 | 0.1 |
| `GET /api/logindata/registration-passwords` | youth_leader | 403 | 3 → 3 | 7.4 → 9.8 | 0.1 |
| `GET /api/logindata/tokens` | superuser | 200 | 2 → 2 | 5.6 → 9.7 | 0.0 |
| `GET /api/material/desk` | youth_leader | 403 | 3 → 3 | 9.0 → 9.7 | 0.1 |
| `GET /api/feedback` | youth_leader | 403 | 3 → 3 | 9.8 → 9.6 | 0.1 |
| `GET /api/finance/ledgers/{ledger_id}` | office | 200 | 4 → 4 | 11.8 → 9.5 | 0.0 |
| `GET /api/finance/rulesets/configuration` | youth_leader | 403 | 3 → 3 | 10.6 → 9.5 | 0.1 |
| `GET /api/material/deficits` | youth_leader | 403 | 3 → 3 | 10.0 → 9.5 | 0.1 |
| `GET /api/members/{member_id}/emergency-contacts` | superuser | 200 | 3 → 3 | 8.3 → 9.4 | 0.1 |
| `GET /api/mailer/delivery-states` | superuser | 200 | 2 → 2 | 7.2 → 9.3 | 0.0 |
| `GET /api/finance/roles/member-options` | youth_leader | 403 | 3 → 3 | 10.0 → 9.3 | 0.1 |
| `GET /api/ludwigsburgalpin/termine` | youth_leader | 403 | 3 → 3 | 8.5 → 9.2 | 0.1 |
| `GET /api/members/training-categories` | youth_leader | 403 | 3 → 3 | 7.2 → 9.0 | 0.1 |
| `GET /api/members/auth-users` | youth_leader | 403 | 3 → 3 | 10.5 → 8.9 | 0.1 |
| `GET /api/material/locations` | youth_leader | 200 | 3 → 3 | 8.8 → 8.8 | 0.2 |
| `GET /api/finance/rulesets/{ruleset_id}` | superuser | 200 | 2 → 2 | 5.7 → 8.7 | 0.8 |
| `GET /api/material/deficits` | superuser | 200 | 2 → 2 | 8.2 → 8.7 | 0.0 |
| `GET /api/logindata/permission-groups/{group_id}` | office | 403 | 3 → 4 | 10.0 → 8.7 | 0.1 |
| `GET /api/ludwigsburgalpin/enums` | youth_leader | 403 | 3 → 3 | 7.5 → 8.7 | 0.1 |
| `GET /api/logindata/permission-groups/{group_id}` | youth_leader | 403 | 3 → 4 | 9.0 → 8.7 | 0.1 |
| `GET /api/finance/transactions/{transaction_id}` | superuser | 200 | 2 → 2 | 9.0 → 8.6 | 0.3 |
| `GET /api/finance/statements/{statement_id}/transactions` | superuser | 200 | 3 → 3 | 13.2 → 8.6 | 0.0 |
| `GET /api/startpage/links` | office | 200 | 2 → 2 | 13.0 → 8.6 | 0.2 |
| `GET /api/logindata/tokens` | office | 200 | 2 → 2 | 8.7 → 8.6 | 0.0 |
| `GET /api/members/klettertreff/{klettertreff_id}/attendees` | youth_leader | 403 | 3 → 3 | 9.3 → 8.6 | 0.1 |
| `GET /api/members/ljp-proposals/{proposal_id}/interventions` | superuser | 200 | 4 → 4 | 9.0 → 8.5 | 0.2 |
| `GET /api/members/note-lists` | youth_leader | 403 | 3 → 3 | 11.8 → 8.5 | 0.1 |
| `GET /api/members/note-lists` | superuser | 200 | 2 → 2 | 5.4 → 8.3 | 3.0 |
| `GET /api/startpage/member-on-posts` | superuser | 200 | 2 → 2 | 9.9 → 8.3 | 0.0 |
| `GET /api/material/locations` | office | 200 | 3 → 3 | 9.6 → 8.3 | 0.2 |
| `GET /api/logindata/permissions` | youth_leader | 403 | 3 → 3 | 8.4 → 8.3 | 0.1 |
| `GET /api/mailer/messages/{message_id}/attachments` | superuser | 200 | 3 → 3 | 9.5 → 8.2 | 0.0 |
| `GET /api/logindata/users` | youth_leader | 403 | 3 → 3 | 12.6 → 8.1 | 0.1 |
| `GET /api/members/me` | superuser | 200 | 2 → 2 | 9.1 → 8.0 | 0.5 |
| `GET /api/logindata/users/{user_id}` | youth_leader | 403 | 3 → 4 | 10.4 → 8.0 | 0.1 |
| `GET /api/members/refs` | superuser | 200 | 2 → 2 | 10.6 → 7.9 | 0.8 |
| `GET /api/members/registrations/{registration_id}/emergency-contacts` | superuser | 200 | 3 → 3 | 6.8 → 7.8 | 0.0 |
| `GET /api/startpage/faqs` | superuser | 200 | 2 → 2 | 7.3 → 7.7 | 0.0 |
| `GET /api/members/activity-categories` | youth_leader | 403 | 3 → 3 | 8.7 → 7.7 | 0.1 |
| `GET /api/members/waiters/{waiter_id}` | superuser | 200 | 3 → 3 | 7.8 → 7.6 | 0.5 |
| `GET /api/members/groups/{group_id}/permission-groups` | superuser | 200 | 3 → 3 | 12.8 → 7.6 | 0.0 |
| `GET /api/material/categories` | superuser | 200 | 3 → 3 | 6.9 → 7.6 | 0.0 |
| `GET /api/members/youth-leaders/search-options` | superuser | 200 | 3 → 3 | 6.3 → 7.5 | 0.3 |
| `GET /api/logindata/permission-groups` | superuser | 200 | 2 → 2 | 9.2 → 7.5 | 0.5 |
| `GET /api/mailer/email-addresses` | superuser | 200 | 2 → 2 | 5.8 → 7.4 | 4.3 |
| `GET /api/material/categories` | office | 200 | 3 → 3 | 7.7 → 7.4 | 0.0 |
| `GET /api/finance/ledgers/{ledger_id}` | superuser | 200 | 2 → 2 | 6.1 → 7.3 | 0.0 |
| `GET /api/members/auth-users` | superuser | 200 | 3 → 3 | 8.2 → 7.0 | 0.2 |
| `GET /api/members/waiters/{waiter_id}/invitations` | superuser | 200 | 3 → 3 | 10.5 → 7.0 | 0.0 |
| `GET /api/finance/rulesets/configuration` | superuser | 200 | 1 → 1 | 4.7 → 7.0 | 0.1 |
| `GET /api/members/klettertreff/{klettertreff_id}` | youth_leader | 403 | 3 → 3 | 10.9 → 6.9 | 0.1 |
| `GET /api/members/groups/{group_id}/registration-passwords` | superuser | 200 | 3 → 3 | 8.5 → 6.7 | 0.0 |
| `GET /api/startpage/links` | superuser | 200 | 2 → 2 | 6.2 → 6.7 | 0.2 |
| `GET /api/startpage/images` | superuser | 200 | 2 → 2 | 5.2 → 6.5 | 0.0 |
| `GET /api/members/activity-categories` | superuser | 200 | 2 → 2 | 5.3 → 6.3 | 0.5 |
| `GET /api/finance/ledgers/` | superuser | 200 | 2 → 2 | 8.5 → 6.3 | 0.1 |
| `GET /api/members/enums` | youth_leader | 200 | 1 → 1 | 4.0 → 6.3 | 0.2 |
| `GET /api/logindata/registration-passwords` | superuser | 200 | 2 → 2 | 5.8 → 6.2 | 0.0 |
| `GET /api/members/training-categories` | superuser | 200 | 2 → 2 | 5.6 → 6.1 | 0.2 |
| `GET /api/startpage/sections` | superuser | 200 | 2 → 2 | 7.5 → 6.1 | 0.3 |
| `GET /api/startpage/sections/{section_id}` | superuser | 200 | 2 → 2 | 5.9 → 6.0 | 0.1 |
| `GET /api/startpage/links/{link_id}` | superuser | 200 | 2 → 2 | 8.8 → 6.0 | 0.2 |
| `GET /api/members/activity-categories/{category_id}` | superuser | 200 | 2 → 2 | 6.7 → 5.9 | 0.1 |
| `GET /api/members/activities/enums` | superuser | 200 | 1 → 1 | 5.7 → 5.9 | 1.9 |
| `GET /api/finance/enums` | office | 200 | 1 → 1 | 4.7 → 5.7 | 0.1 |
| `GET /api/members/activities/enums` | office | 200 | 1 → 1 | 4.5 → 5.4 | 1.9 |
| `GET /api/members/enums` | office | 200 | 1 → 1 | 6.8 → 5.1 | 0.2 |
| `GET /api/ludwigsburgalpin/termine/{termin_id}` | superuser | 200 | 2 → 2 | 14.3 → 5.0 | 0.7 |
| `GET /api/members/enums` | superuser | 200 | 1 → 1 | 4.4 → 4.9 | 0.2 |
| `GET /api/members/youth-leaders/{member_id}/contact` | superuser | 404 | 2 → 2 | 7.2 → 4.9 | 0.1 |
| `GET /api/ludwigsburgalpin/enums` | superuser | 200 | 1 → 1 | 5.0 → 4.9 | 2.6 |
| `GET /api/members/training-categories/{category_id}` | superuser | 200 | 2 → 2 | 6.3 → 4.8 | 0.1 |
| `GET /api/members/activities/enums` | youth_leader | 200 | 1 → 1 | 6.7 → 4.7 | 1.9 |
| `GET /api/finance/enums` | superuser | 200 | 1 → 1 | 4.9 → 4.3 | 0.1 |
| `GET /api/finance/enums` | youth_leader | 200 | 1 → 1 | 4.6 → 3.7 | 0.1 |
| `GET /api/ludwigsburgalpin/public/enums` | youth_leader | 200 | 0 → 0 | 2.0 → 2.5 | 2.6 |
| `GET /api/startpage/public/groups/{group_name}` | youth_leader | 200 | 0 → 0 | 0.8 → 2.4 | 0.6 |
| `GET /api/ping` | superuser | 200 | 0 → 0 | 1.2 → 2.3 | 0.0 |
| `GET /api/ludwigsburgalpin/public/enums` | superuser | 200 | 0 → 0 | 2.5 → 2.3 | 2.6 |
| `GET /api/members/public/enums` | office | 200 | 0 → 0 | 1.9 → 2.3 | 0.2 |
| `GET /api/ludwigsburgalpin/public/enums` | office | 200 | 0 → 0 | 2.0 → 2.3 | 2.6 |
| `GET /api/startpage/public/site` | youth_leader | 200 | 0 → 0 | 0.8 → 2.3 | 0.3 |
| `GET /api/members/public/enums` | superuser | 200 | 0 → 0 | 2.5 → 2.2 | 0.2 |
| `GET /api/members/public/enums` | youth_leader | 200 | 0 → 0 | 1.8 → 1.9 | 0.2 |
| `GET /api/startpage/public/index` | superuser | 200 | 0 → 0 | 1.1 → 1.8 | 3.4 |
| `GET /api/startpage/public/sections/{section_name}` | superuser | 200 | 0 → 0 | 0.9 → 1.7 | 0.1 |
| `GET /api/startpage/public/faqs` | superuser | 200 | 0 → 0 | 1.0 → 1.5 | 0.0 |
| `GET /api/startpage/public/groups/{group_name}` | office | 200 | 0 → 0 | 1.4 → 1.5 | 0.6 |
| `GET /api/startpage/public/groups/{group_name}` | superuser | 200 | 0 → 0 | 1.2 → 1.4 | 0.6 |
| `GET /api/startpage/public/sections/{section_name}/posts/{post_name}` | youth_leader | 200 | 0 → 0 | 1.2 → 1.4 | 4.2 |
| `GET /api/ping` | office | 200 | 0 → 0 | 1.0 → 1.3 | 0.0 |
| `GET /api/ping` | youth_leader | 200 | 0 → 0 | 1.1 → 1.3 | 0.0 |
| `GET /api/startpage/public/sections/{section_name}/posts/{post_name}` | superuser | 200 | 0 → 0 | 1.1 → 1.2 | 4.2 |
| `GET /api/startpage/public/sections` | youth_leader | 200 | 0 → 0 | 0.7 → 1.2 | 0.3 |
| `GET /api/startpage/public/berichte` | superuser | 200 | 0 → 0 | 1.5 → 1.1 | 9.1 |
| `GET /api/startpage/public/sections` | superuser | 200 | 0 → 0 | 0.8 → 1.1 | 0.3 |
| `GET /api/startpage/public/aktuelles` | office | 200 | 0 → 0 | 0.7 → 1.1 | 9.1 |
| `GET /api/startpage/public/berichte` | office | 200 | 0 → 0 | 0.9 → 1.1 | 9.1 |
| `GET /api/startpage/public/faqs` | youth_leader | 200 | 0 → 0 | 1.0 → 1.1 | 0.0 |
| `GET /api/startpage/public/navigation` | superuser | 200 | 0 → 0 | 0.8 → 1.0 | 1.2 |
| `GET /api/startpage/public/groups` | superuser | 200 | 0 → 0 | 1.4 → 1.0 | 0.8 |
| `GET /api/startpage/public/sections/{section_name}` | office | 200 | 0 → 0 | 1.6 → 1.0 | 0.1 |
| `GET /api/startpage/public/sections/{section_name}/posts/{post_name}` | office | 200 | 0 → 0 | 1.0 → 1.0 | 4.2 |
| `GET /api/startpage/public/index` | youth_leader | 200 | 0 → 0 | 1.2 → 1.0 | 3.4 |
| `GET /api/startpage/public/aktuelles` | youth_leader | 200 | 0 → 0 | 0.9 → 1.0 | 9.1 |
| `GET /api/startpage/public/berichte` | youth_leader | 200 | 0 → 0 | 1.1 → 1.0 | 9.1 |
| `GET /api/startpage/public/groups` | youth_leader | 200 | 0 → 0 | 1.0 → 1.0 | 0.8 |
| `GET /api/startpage/public/site` | superuser | 200 | 0 → 0 | 1.6 → 0.9 | 0.3 |
| `GET /api/startpage/public/faqs` | office | 200 | 0 → 0 | 0.8 → 0.9 | 0.0 |
| `GET /api/startpage/public/sections` | office | 200 | 0 → 0 | 0.9 → 0.9 | 0.3 |
| `GET /api/startpage/public/aktuelles` | superuser | 200 | 0 → 0 | 0.6 → 0.8 | 9.1 |
| `GET /api/startpage/public/site` | office | 200 | 0 → 0 | 1.1 → 0.8 | 0.3 |
| `GET /api/startpage/public/groups` | office | 200 | 0 → 0 | 1.0 → 0.8 | 0.8 |
| `GET /api/startpage/public/navigation` | youth_leader | 200 | 0 → 0 | 0.9 → 0.8 | 1.2 |
| `GET /api/startpage/public/sections/{section_name}` | youth_leader | 200 | 0 → 0 | 1.0 → 0.8 | 0.1 |
| `GET /api/startpage/public/navigation` | office | 200 | 0 → 0 | 0.8 → 0.7 | 1.2 |
| `GET /api/startpage/public/index` | office | 200 | 0 → 0 | 1.1 → 0.6 | 3.4 |

</details>

## Tests

- `audit/tests/reading.py`:
  - a read of one object; a list records its ids, a long list its count, an empty list a read; rows naming a member record the members (`via`); otherwise the object comes from the path;
  - `test_no_query_values_are_stored`, and `test_only_declared_filters_are_stored_capped`: an undeclared key ("Olga Ötzi") is not kept, and 30 long declared names are cut to 20 names of 50 characters;
  - `test_a_list_keeps_the_filters_the_route_declares`: through the API, `GET /api/members/trainings?member=…&Olga=1` stores `["member"]`;
  - downloads store the route name, and "Anmeldeformular_Olga.pdf" is absent; writes and failures are not reads;
  - `test_a_refusal_for_one_object_is_a_security_event` (`access.denied`); secret path parameters are redacted, and a stored path has no key;
  - the buffer: reads are written in batches; the timer writes what a quiet worker holds; `test_the_timer_survives_any_error` (an `InterfaceError` and a `RuntimeError` are logged, the loop goes on, and the connection is closed every round); `test_a_dead_timer_is_restarted`; a Celery task writes its reads when it ends; a request with only reads writes nothing itself;
  - query counts: unbuffered, one insert whatever the rows; buffered, none;
  - the public website is not recorded.
- `jdav_web/tests.py`: served media entries have empty `data` and no file name in the endpoint.
- `members/tests/api_documents.py`: the crisis list download stores `{"document": "excursion_crisis_intervention_list"}`.

## Checks run

- Full backend suite on the top of the stack (#490's head, which contains this branch): **3162 tests OK, coverage 100 %**, SQLite `--parallel 6`. `audit` + `mailer` on this head: 500 tests OK.
- `pre-commit run --all-files`, `makemigrations --check` and `makemessages` are clean.
- #488 (`delivery.suspended` without the bounce status, the squashed `0001_initial`) is merged in with normal merges, and through it current main (`20d9ae74`, up to #491).

**CHANGELOG.** The entries, including the uwsgi `die-on-term` / `exec` operator note, stay under *Unreleased*. They move to a 3.0 section once v2.2.0 is tagged, which it isn't yet (the latest tag is v2.1.0).

🤖 Generated with [Claude Code](https://claude.com/claude-code)
