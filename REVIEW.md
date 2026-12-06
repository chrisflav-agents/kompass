VERDICT: APPROVE

# Review of chrisflav/kompass#422 (backport of #419 to release/2.0), head 3334d3fd

Independent review against `release/2.0`. One commit, 22 files; `contrib/tex.py` is byte-identical to main's.

## Test run (CI on release/2.0 does not run the backend suite, so run locally)

- Head 3334d3fd, Python 3.13, deps from `uv export` (mysqlclient/uwsgi replaced by a pymysql stub), sqlite + locmem
  cache via a throwaway settings module, `KOMPASS_CONFIG_DIR_PATH` = main's `.agent/config/settings.toml` +
  `docker/test/config/texts.toml` + `default_static_path=jdav_web/static`. Real `pdflatex` (TeX Live 2022) and
  `pandoc` 2.17.1.1 present, so the PDF/DOCX tests ran (none skipped for a missing pdflatex).
- `manage.py test --parallel 6` (**all apps**, which covers members, finance and contrib): **Ran 1461 tests, OK (skipped=2)**.
  The 2 skips are the older `@skip` tests in `members/tests/basic.py`.
- Caveat: the first full run aborted with `TypeError: cannot pickle 'traceback' object`. That means one test raised an
  error that the parallel runner could not pass back without `tblib`, so I can't name the test. After installing `tblib`, the
  re-run was fully green. This looks like a one-off flake (the suite has known pdflatex/statement-summary flakes), but I didn't
  reproduce it.
- Not run: `make test` (needs docker, which isn't available) and MariaDB.

## Checked, OK

1. **Escaping.** Every `.tex` template is rendered by `generate_tex` → `engines["tex"]`, and that covers every path:
   the admin actions, `members/views.py` (public registration form), `members/api/public.py` (`/registration-form/{key}`, no auth),
   `members/api/documents.py`, `finance/admin.py`, `finance/models.py`, `finance/api/documents.py`, and the crisis list in `pdf.py`.
   No other `get_template`/`render_to_string` of a `.tex` file, and no other `pdflatex`/`pandoc`/`subprocess` call is left.
   All 11 templates use only `block/extends/load/if/for/with/checked_if_true` tags, and `checked_if_true` now escapes its argument.
   Every `{{ }}`, including the filter chains `index`, `add`, `plus`, `date_short`, `localtime`, comes out escaped.
   The `TexSafe` producers (`ticket_tag` = digits only, `address_multiline`, `qualities_tex`, `skill_summary`) escape every part.
   `GROUP_CHECKLIST_TEXT` comes from config. Probed through the engine: `\input{/etc/passwd}`, `\def\x{\x}\x`,
   `^^5cinput`, `\csname…`, `\\[5cm]`, `\write18`, NUL/ESC and `\n\n` are all neutralised in `{{v}}`, `{{v|esc_all}}`, `{{v|upper}}`,
   `{{v|lower|safe}}`, `{% with %}` and `{% checked_if_true %}`. `esc_all` on an already-escaped value doesn't escape it twice.
2. **pdflatex.** The arguments are `-no-shell-escape -interaction=nonstopmode -halt-on-error -- document.tex`, with a fixed source name
   (so the file name can't be used for injection) and a per-render `mkdtemp` cwd that is always removed. I checked each setting with real pdflatex:
   - An absolute `\input`, `../` traversal and dotfiles are refused (`openin_any = p`), and `\openout` to /tmp is refused (`openout_any = p`).
   - `\write18` does nothing.
   - `\def\x{\x}\x` is killed (-9) at the timeout through `killpg`.
   - The relative logo `general/img/dav_logo_sektion.png` resolves through `TEXINPUTS`.
3. **pandoc.** Stage 1 runs `--sandbox --from=latex --to=json --`; `\input` of /etc files is not included. `without_images` strips the
   `Image` nodes before the unsandboxed json→docx stage, which keeps the workaround for pandoc 2.17 safe. Both stages are under the timeout.
4. **Scope.** Nothing unrelated changed. The template edits only drop `|esc_all` or `settings_value`/absolute logo paths, plus one whitespace fix.
   The `tex_injection.py` tests cover the view and API registration form, every document endpoint, the sandbox, the timeout
   and legitimate text (`Ümläute ß é`, line breaks). They pass.

## Blocking

None.

## Non-blocking

- **Deployment (Heidelberg v2.0.x): check the custom `CONFIG_DIR/templates/members/registration_form.tex` before rolling this out.**
  The tex engine now escapes it too. Two things in such a template would break the public registration-form PDF:
  - a logo or image referenced by an absolute path, e.g. the old `{% settings_value 'DEFAULT_STATIC_PATH' as static_root %}{{ static_root }}/…png`.
    I verified that paranoid mode refuses it (`pdftex.def Error … (openin_any = p)`), and `_` in the path would now be escaped as well.
  - any `{{ }}` that relied on emitting raw LaTeX.

  Use paths relative to the static dir (`general/img/…`), as `tex_base.tex` now does.
- `{% firstof %}` and `{% cycle %}` (and `{% blocktranslate %}` variables) print values unescaped in this engine: `{% firstof v %}` with
  `v="\input{/etc/passwd}"` was output verbatim. No shipped template uses these tags, but an operator's config template could. The
  sandbox (`openin_any=p`, timeout) still contains the damage. Same as main/#419. Worth a follow-up that converts or forbids these tags.
- Characters outside the default LaTeX encoding (e.g. U+2028, emoji) still make pdflatex fail. That was true before this PR and only affects
  that one document, but the user now gets a TexRenderError instead of a PDF.
- Newlines become spaces, so paragraph breaks in `ljpproposal.goal_strategy` and in descriptions collapse in the DOCX/PDF. Main does the same.
- The docstring comment in `contrib/tex.py:57` mentions `esc_lines`, which doesn't exist on release/2.0 (it was copied verbatim from main).
