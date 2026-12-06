VERDICT: CHANGES NEEDED

# Review of chrisflav/kompass#425 at ed84446a

Scope: H4 (spoofed `X-Forwarded-For` gave every request its own throttle bucket) and M1 (no
brute-force limit on `/accounts/login/`).

Overall the design is sound. `client_ip` reads from the right end of the header. nginx
realip plus `uwsgi_param HTTP_X_FORWARDED_FOR $remote_addr` hands Django exactly one address.
The scoped throttles cover every `auth=None` route that checks a password or a secret key, and
the HTML password pages share the API bucket. The login limit is fail-open and leaves OIDC,
passkey and 2FA alone. The tests are focused and readable. Two bypasses remain, and they
reopen H4 for realistic attackers.

**CI:** every check at ed84446a passed (build/test, check-source, translations, pre-commit,
docs, frontend). `deploy` was skipped.

**Local run:** `contrib.tests_ratelimit` and `logindata.tests` give 319 OK. That is with
`compilemessages`, Python 3.13, `.agent/config` and LocMem cache. A local full-suite run
was stopped before it finished, with no failures up to that point. CI's full run is green.

## Blocking

1. **IPv6 attackers still get unlimited buckets.**
   - Where: `jdav_web/contrib/ratelimit.py:15-21`. It is used by every throttle in
     `contrib/api/throttling.py:33` and by `logindata/login_limit.py:31`.
   - What happens: the key is the full client address. Any IPv6 host (every VPS, most home
     connections) has at least a /64, which is 2^64 source addresses. The attacker gives each
     request a new source address. No header spoofing is needed, and nginx/realip and
     `NUM_PROXIES` do not help.
   - Result: unlimited guessing of `RegistrationPassword` (`/api/members/public/register/verify`,
     `members:register`) and of the echo birth date, and an unlimited per-address login limit.
     This is exactly the H4 outcome. The documented setup (Apache on the host, `ProxyPass` to
     port 3000) serves IPv6 whenever the host has it.
   - Fix: key IPv6 addresses by their /64 network (django-ratelimit's default `ipv6_mask` is
     64), e.g. `ipaddress.ip_network(f"{addr}/64", strict=False)` in `client_ip` or in a
     separate `rate_key()`. Add a test where two addresses in one /64 share a bucket. The test
     helper `new_address()` creates a new /64 for each call, so this would slot in easily.

2. **The shipped compose still lets direct clients spoof the header.**
   - Where: `deploy/docker-compose.yaml:35` and `deploy/complete/docker-compose.yaml:31`
     publish `"3000:80"` on all interfaces. `docker/production/nginx/kompass.nginx.conf:17-22`
     trusts `172.16.0.0/12`, `10.0.0.0/8` and the other private ranges.
   - What happens: on a dual-stack host with an IPv4-only docker network (the default), Docker
     forwards IPv6 connections to the published port through `docker-proxy`. The container
     then sees the bridge gateway (`172.x.0.1`) as the peer, and that address is in
     `set_real_ip_from`. A client that connects to `[host-ipv6]:3000` directly and sends
     `X-Forwarded-For: <random>` gets that random value as `$remote_addr`, so a fresh bucket
     for every request. The same holds for rootless Docker / slirp port drivers, and for any
     neighbour on a private LAN or VPC.
   - The new docs say "do not make port 3000 reachable from the internet", but the shipped
     files do exactly that. The task asked for a safe default for the shipped compose.
   - Fix: publish `"127.0.0.1:3000:80"` in both compose files, as the SPA already does with
     `127.0.0.1:3001`. The documented TLS proxy reaches it via `localhost` anyway. If that is
     not acceptable, narrow `set_real_ip_from` to the compose network's subnet and document the
     IPv6 / docker-proxy case.

## Non-blocking

3. **Throttle counting is neither atomic nor thread-safe.**
   - Where: `contrib/api/throttling.py:26-30` and `:59`. One shared `ScopedThrottle` instance
     serves all requests, and ninja's `SimpleRateThrottle.allow_request` keeps
     `self.key`/`self.history`/`self.now` on the instance and does a `get`, then a `set`, of a
     list.
   - Result: N concurrent requests from one address all read the same history and add only
     one entry. Under SPA uwsgi (`processes = 4`, `threads = 4`) thread A's request can even be
     written to thread B's key. With about 16 concurrent workers an attacker gets several times
     the nominal 30/h.
   - This is a ninja design limit and was already there, but the `password` scope is the one
     that matters. Suggest an `add`/`incr` fixed-window counter like `login_limit.py` uses, at
     least for `PASSWORD_THROTTLE`, and setting `self.key`/`self.history` locally rather than
     on the shared instance.
4. **The HTML twins of the `public_form` routes are not throttled.**
   - `members:register_waiting_list` (`members/views.py:498`, sends a confirmation mail to any
     address) and `ludwigsburgalpin:index` still allow unlimited flooding. So does
     `mailer:unsubscribe` POST (`mailer/views.py:41`, sends a mail and acts as an oracle for
     which addresses are members).
   - The PR body counts "unlimited flooding of the waiting list" as fixed, but only the API
     route is fixed.
   - Fix: `@throttle_posts(<public_form throttle>)` on those views, the same pattern as the
     password pages.
5. **`password` 30/h per address also counts the non-guessing steps.**
   - `throttle_posts` counts every POST to `members:register`/`members:echo`: every step of
     the form, and every re-submit after a validation error.
   - Families or a club event behind one NAT can hit 30/h. Consider counting only POSTs that
     actually check the password, or a somewhat higher default.
6. **Smaller points**
   - `throttle_posts` answers with bare `text/plain`. That is acceptable for an abuse path,
     but users of the legacy pages see an unstyled page.
   - `NUM_PROXIES` defaults to `1` even for `runserver`/dev. That is harmless, but worth one
     line in the dev docs.
   - The login test `test_the_lockout_passes` simulates expiry with `delete_many` instead of
     time. It is fine, but it does not test that `touch` keeps extending the window.
   - The PR body's claim that "an old nginx image with new Django is spoofable only if
     clients reach nginx directly" is right. Note the overlap with finding 2.

## Checked and OK

- `client_ip` index arithmetic. `NINJA_NUM_PROXIES` is kept in sync.
- nginx `real_ip_header` is non-recursive, so it takes the last entry, which is correct for
  one TLS proxy.
- The `uwsgi_param` is in every `uwsgi_pass` location, in both vhosts.
- Every `auth=None` route that checks a password or a secret has a scoped throttle, and each
  scoped list repeats the defaults.
- `PASSWORD_THROTTLE` is the same instance and cache key for the API and the HTML pages.
- The login lock is checked before authenticating, so it gives no username-enumeration timing
  difference.
- `invalid_login` is the only error that counts. Inactive users and empty passwords are not
  counted.
- `record_success` clears only the per-username count.
- Fail-open with `ignore_exc` memcached is correct: `incr` returns `None`, which raises
  `ValueError` and then `set`.
- `form_invalid` returns 429 with a template message, and the 2FA redirect is kept.
- The admin login goes to `LOGIN_URL`, so there is no second password form.
- The OIDC and passkey views are untouched.
