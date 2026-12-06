VERDICT: APPROVE

Independent security review of chrisflav/kompass#423 "security: uploads cannot be served as active content"
(head 1fb33604, base main). Covers H2 and M2.

CI at 1fb33604: build / build (backend tests + coverage), check-source, check-frontend, pre-commit, docs,
check-translations all passed. `deploy` was skipped.

## Blocking
None.

## What I checked
- **Content sniffing** (`contrib/uploads.py`). Probed locally with real bytes:
  - Refused: HTML, SVG with script, truncated PNG, empty file, BMP, `<html>…%PDF-`, and WebP where WebP isn't allowed.
  - Accepted: PNG+HTML and GIF+HTML polyglots, but they are stored as `.png`/`.gif` and served `image/*` with nosniff
    and the sandbox CSP, so they don't run. `%PDF-<html>` is stored as `.pdf` and served `application/pdf` with nosniff,
    so it opens in the PDF viewer and is never rendered as HTML.
  - The client's filename is always replaced with `uuid4().hex` plus an extension chosen from the content. That removes
    the uppercase, double-extension and extension-vs-content tricks at upload time.
- **Upload paths**, all calling `accept_upload` with an allowlist that has no SVG or HTML:
  - member photo (`people/`, public) and startpage `Image.f` (`images/`, public). These previously had no type list.
  - `Link.icon`, documents, registration form (both the staff and the anonymous public route), training certificate,
    bill proof (create and replace), equipment type and part photos, inspection photo, and the manual (PDF only).
  - Admin/model path: `RestrictedFileField.clean` sniffs the content, and `pre_save` renames, so a `save()` without
    `full_clean` is covered too.
- **Markdownx** (M2):
  - The `include("markdownx.urls")` is replaced by explicit `upload/` and `markdownify/` routes behind
    `staff_member_required`.
  - `MARKDOWNX_UPLOAD_CONTENT_TYPES` is now JPEG/PNG only. markdownx 4.0.9 skips re-encoding only for SVG/GIF, so every
    accepted upload is now re-encoded.
  - `accept_upload` checks the content against the claimed type. markdownx's `get_unique_file_name` takes the extension
    from `upload.name`, which by then has been forced.
- **Headers**:
  - `media_headers` is applied on both the DEBUG `serve` path and the X-Accel path, for both public (`people|images`)
    and protected media. It sends nosniff, a CSP with `sandbox` (not on PDFs), and `Content-Disposition: attachment`
    unless the file is jpe?g/png/gif/webp/pdf (case-insensitive).
  - Both nginx `/protected` locations (`kompass.nginx.conf` and `spa.nginx.conf`) add nosniff and the CSP via a
    `map $uri`. `$uri` is the redirected `/protected/...` URI, the match is case-insensitive, and an empty value for
    `.pdf` sends no header.
  - Content-Disposition comes from Django and nginx keeps it across X-Accel-Redirect.
  - Neither server block has a `/media` location that skips Django, and there are no server-level `add_header`s
    that this would silently override.
- **Existing stored files** (`people/x.html`, `x.svg`, …): the header decision depends only on the extension, so they
  are served as attachments inside the sandbox. Existing files are not renamed, because `pre_save` only touches
  uncommitted files.
- **Tests** are meaningful. They cover sniffing, renaming, `save()` without `full_clean`, the headers for page, image
  and PDF, the nginx config staying in sync, anonymous/non-staff/staff markdownx, and the photo and startpage paths.

## Non-blocking
1. `mailer/api/router.py:240` (create_attachment) and `mailer/models.py:334` keep any file type and the original
   name, e.g. `attachments/x.html`. This is acceptable for mail attachments, because the protected (staff) media
   path is covered by the headers (attachment + sandbox + nosniff). It is still the one upload path that relies only on
   headers. Consider a random stored name.
2. Admin-only Django `ImageField`s with no forced rename: `material/models.py:39` (`images/`, **public** path) and
   `equipment/models.py:66,128,631`. `equipment/models.py:68` (manual) is a plain FileField. Pillow's extension list
   allows things like `.eps`/`.ps`/`.pdf`. The headers cover these too, and only staff can upload; note it for
   completeness.
3. The size checks run after content sniffing (e.g. `finance/api/router.py:80`, `equipment/api/router.py:109`), so
   Pillow opens oversized uploads before they are refused. That's cheap because verify does not decode, but checking
   the size first would be nicer.
4. UX: documents, certificates, registration forms and bill proofs now show `<hex>.pdf` instead of the uploader's
   filename (e.g. `MemberDocument.__str__`). Consider storing the original name separately if staff relied on it.
5. PDFs are exempt from the CSP (needed for the viewer). This is fine with nosniff and `application/pdf`; a separate
   cookieless media origin remains the long-term fix the finding recommends.
6. Pre-existing: `RestrictedFileField.clean` compares `max_upload_size` (MiB) against bytes, so the API routes call
   `full_clean(exclude=["f"])`. Not introduced here.
