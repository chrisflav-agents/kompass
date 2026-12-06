VERDICT: APPROVE

Independent review of chrisflav/kompass#426 at 2dc1abe9a34e39e53c22a35c4a0576ee21444c72
("security: authenticate senders before applying mailing-list restrictions", H3).

## Summary
RCPT now only checks the claimed envelope (`routing.envelope_allowed`). DATA repeats that check,
and on restricted lists it also calls `verify_sender`. That requires exactly one `From:` address,
equal to the envelope sender, plus a `dmarc`/`spf`/`dkim=pass` for the exact envelope domain in an
`Authentication-Results` header that carries the configured `MAIL_AUTHSERV_ID`. If the id is unset,
these lists refuse all mail (fails closed). Restricted lists now refuse the null sender, which
fixes a real hole: `<>` used to match members who have no address. Unrestricted and personal
routes are not affected.
This fixes the reported spoof: a forged `MAIL FROM` with no trusted pass result gets `550 5.7.1` at DATA.

## Blocking
None.

## Verification
- CI at the head: everything green (`build / build`, which runs the tests, check-source,
  check-frontend, docs, pre-commit, check-translations). deploy was skipped, which is expected for a PR.
- Local run (py3.13): `manage.py test mailer` gave 288 OK. Full suite `--parallel 6`: 2436 tests OK (2 skipped).
- Parser probes against `authentication.parse`: none of these produced an extra or forged result:
  a quoted `;` inside `smtp.mailfrom`, an escaped `\)` inside a comment, an unbalanced `(` (the
  rest is dropped, so it fails closed), and an upper-case authserv-id with a version.

## Non-blocking
1. `jdav_web/mailer/authentication.py:102-108` trusts every `Authentication-Results` header with our
   id, wherever it sits in the message. So the security depends entirely on the MTA stripping these
   headers, and on the MTA and Python's `email` parser agreeing where the headers end (for example
   on a malformed header line that Python treats as the start of the body, or the other way round).
   Hardening: only trust the topmost contiguous A-R block, the headers our MTA just prepended,
   e.g. stop at the first `Received:`. The docs (mail_routing.rst) do make the stripping mandatory
   and describe how to test it, which is enough for this PR.
2. Possible regression for `internal_only` lists. Senders using our own domain who submit through
   our own MTA (authenticated submission, or the app itself sending as `…@DOMAIN`) often get no
   `Authentication-Results` at all. OpenDMARC/OpenDKIM skip authenticated or internal clients by
   default. Those senders would now be refused. Worth a sentence in the docs: the MTA must also
   stamp a pass, or a trusted marker, on mail submitted locally.
3. Nested lists: a forwarded copy re-enters LMTP with envelope `bounce+token@DOMAIN` and `From:`
   set to the munged list address. Because `From` ≠ envelope, it is refused whenever the
   inner list is restricted (`routing.py:150` → `authentication.py:159`). Before this PR, an `internal_only` inner list accepted it if `DOMAIN`
   was in the allowed domains. This is probably rare, but it should be documented or decided on
   purpose.
4. `authentication.py:159` requires an exact `From` == envelope match, which is stricter than DMARC
   alignment. Members whose provider uses a separate bounce address (VERP or ESP-style
   `MAIL FROM`) are refused even when `dmarc=pass` is present for their `From` domain. The docs
   name this price. A softer variant: authorise on the `From:` address when there is a
   `dmarc=pass` with a matching `header.from`, and fall back to the envelope plus SPF/DKIM
   otherwise.
5. Minor: `routing.sender_allowed` queries `allowed_senders` twice (`envelope_allowed` and then
   `is_restricted`). It's harmless. `_PROPERTY.findall` also matches `x.y=` text inside quoted
   property values (for example `smtp.mailfrom="… header.d=v.org"@…`). It only adds properties to
   the same, already-verified result, so it can't be exploited, but a stricter tokenizer would be
   cleaner.

## Tests
They're good. There are 33 unit tests for the parser and `verify_sender`, covering comments,
quoting, foreign authserv-ids, unaligned domains, multiple `From` headers and an unset authserv-id.
LMTP tests cover: a spoofed envelope that passes RCPT but is refused at DATA, forged A-R headers
being ignored, an authenticated member being forwarded, a mismatched `From`, the null sender at RCPT
and at DATA, and the handler path end to end. Missing: a test that pins down the nested-list
behaviour (item 3).
