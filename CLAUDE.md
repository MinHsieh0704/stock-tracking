# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Coding guidelines

Supplied by claude-min-plugin: its SessionStart hook injects a ten-point summary into every
session. For the full text with rationale and examples, run `/claude-min-plugin:coding-guidelines`.

## Open decisions (resolved)

- **Language / runtime:** Python 3 (developed on 3.11). **Standard library only — no third-party packages.**
- **Market-data source:** Yahoo Finance chart API. Symbols use the `.TW` suffix (listed) — already
  appended automatically; pass `.TWO` explicitly for OTC.
  Returns are computed from **adjusted close (market-price total return)**, which differs slightly from
  the NAV-based returns published by cmoney / fund houses. cmoney's web pages are JS-rendered and not
  scrapable statically, so they are not used as the data source.
- **Backfill source:** TWSE `STOCK_DAY` (official, no API key, listed securities only). Used solely to
  fill bars Yahoo returns as `null`. Returns one **whole month** per request, so holes are grouped by
  month — one request per symbol-month. Raw closes only, so a backfilled point's adjusted close is
  reconstructed as `close × factor` (see `_merge_cache`). **Does not cover OTC (`.TWO`)** — that is TPEx,
  deliberately unsupported: the hole is left empty and a warning is printed.

  **Known defect (Yahoo):** the chart API's historical store drops already-published bars. Two distinct
  modes, confirmed against TWSE on 2026-08-14:
  - *T-1 lag (routine, self-heals):* the previous trading day reads `null` market-wide for a while, then
    backfills. 2026-08-03 vanished on 08-04 and was whole again by 08-14; 2026-08-13 was `null` on 08-14.
  - *Permanent holes (rare, never heal):* 2025-08-01 is still `null` for 2330 / 2308 / 2454 a year later,
    while TWSE has 1140 / 588 / 1350.

  This is **not** an auth or parameter problem — it is a separate backend. In one authenticated session
  `v7/finance/quote` returned 0050's 2026-08-13 close (106.7, matching TWSE) while `v8/finance/chart`
  returned `null` for the same day. That is also why Yahoo's own website shows the day fine.
  Hence the price cache below, the TWSE backfill, and the trading-calendar check that refuses to compute
  「當日」 from a stale base date.

## Commands

- **Price cache:** `report/prices_cache.json` (inside the **gitignored** `report/`) — `{code: {"YYYY-MM-DD": close}}`,
  written on every run.
  Stores raw closes only — adjusted closes get rescaled by Yahoo on each ex-dividend date.
  A **pure performance cache**: holes it cannot fill are fetched from TWSE, so deleting it is safe and it
  rebuilds on the next run (cold start ≈ 14 extra TWSE requests for this watchlist; warm runs make zero).
  Because the rebuild goes through TWSE it is also *more* complete than the old git-tracked file, which had
  never captured the permanently-dropped 2025-08-01 bars.
- **Test:** _TBD_ (currently verified manually: current price must match the live quote; insufficient-history periods show "無資料").
