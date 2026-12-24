# Prices v11 — validation and delivery hardening

Base: AASoftIR-prices-v10-Complete-Source.zip. Prices only; no BahaBar changes. No remote writes, live crawl, cloud build, real uploads or releases.

## Changes
- Dashboard: watchlist stored locally if browser storage is available; baseline JSON comparison with percent difference for overlapping valid prices; view-time staleness recomputed every minute and when returning to the tab. A clock-labelled quote older than 30 minutes is labelled old; missing/future clock evidence is unknown. Source observations are not rewritten. Reset filters, Persian/Arabic search normalization, compact mobile controls and frame-coalesced filtering. Reject malformed/offset-less/future-to-snapshot observation timestamps, invalid generation time and explicit non-TOMAN unit; preserve previous valid UI. Race guard for asynchronous file selection; CSV formula-prefix protection for leading whitespace. No network or external UI dependency.
- Validator: strict numeric JSON types for current and ranges (including USD before conversions); `--require-live` demands explicit network input mode. Crawler rejects optional fixture-only mode instead of fetching live homepage with a fixture. Schema and extractor version unchanged. Existing scheduled workflow unchanged byte-for-byte (SHA256 2bd7dbfdebf7d22269cd2670c48ec784b31daf4ff220f58d4193f6e2fb8b0713).

## Verification
