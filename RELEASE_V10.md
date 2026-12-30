# Prices v10 — offline build, market inspection and delivery


## Correctness and features
- Sanitize rolling state for *all* markets (including absent ones), discard malformed, future and expired records, sort/deduplicate timestamps and bound samples. Preserve last-change records for temporarily missing quotes, with a 14-day bound, so a returning unchanged BTC quote is not mistaken for a new quote. No schema migration is required.
- Reject duplicate symbols across groups and prevent `python -O` from bypassing validation. Add `input_mode` to generated source/health metadata. `--require-live` refuses fixture output, including an optional Parsian fixture. The existing transaction test explicitly models network input before exercising the unchanged GitHub workflow's publication step locally; no network or push occurs.
- Standalone, RTL, responsive, no-CDN market dashboard: inspect a local JSON snapshot, see available/old/missing rows and observation times, search/filter/sort, export filtered results as CSV. An invalid import preserves the prior view. The bundled example is historical/fixture, never labeled live. CSV protects formula-prefixed values. No server, Android changes or external network request.

## CI design
- Successful publication defaults on for `main` only, with `deliver: false` pipeline parameter for non-publishing validation. GitHub uses a run-specific prerelease draft targeted at the tested SHA; it is published only after all assets are accepted, and incomplete drafts may remain. Serv00 uses existing authenticated multipart upload contract; receipts checked when a digest is returned. Destinations run concurrently and are independent. No raw feed or fixture JSON is published as live market data.

## Verification
- 47 Python tests passed locally, including previous 33, corrupt/absent history, fixture rejection, duplicate detection, all four independent destination outcomes, multipart mock, GitHub draft sequence, failure-only bundle, and API log collector mocks.
- Chromium (system executable, headless) rendered the actual generated HTML at 360 and 1280 px: no horizontal page overflow; search, CSV download, malformed JSON rejection, preservation and valid import recovery passed. Browser opened via set_content because file:// navigation was blocked by local browser policy. Browser smoke is optional and not required by cloud CI.

