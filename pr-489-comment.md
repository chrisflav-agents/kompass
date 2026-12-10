Finished for the 3.0 merge (head `b612a4b6`):

- **Benchmark with the read buffer on** (the default), on MariaDB 10.11 with the #467 tooling. Two runs each of main and this branch, alternated, on the same seeded data. The median per-route p50 is **−0.8 % and +0.4 %** against the mean of the main runs; main against main differs by 3.2 %. So the **< 5 % target is met.** No route makes an extra query, except the call that fills the buffer.
- The cost is measured in-process, because the end-to-end noise is larger than the effect: about 0.2 ms of CPU per recorded GET (half building the entry, half its share of the 100-row insert), about 0.35 µs per list row, and about 1 µs per loaded instance for #488's `post_init`. The table and the breakdown are in the description and in `performance.rst` ("The audit trail").
- #488's changes (no bounce status in `delivery.suspended`, the squashed `0001_initial`) are merged in.
- The description is rewritten: entry kinds, the ReadBuffer with its flushing and durability, `access.denied`, and the benchmark. The proxy refuses `PATCH pulls/489`, so it couldn't be posted.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
