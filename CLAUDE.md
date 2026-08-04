# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Coding guidelines

@.claude/guidelines.md

## Project status

A **stock-tracking script tool** for Taiwan-listed ETFs and stocks. Reads a watchlist, fetches
recent prices, computes period returns (1D / 1W / 1M / 3M / 6M / YTD / 1Y), ranks the top 3 ETFs per period
(individual stocks are not ranked), also computes each symbol's excess return vs 0050 and risk metrics
(annualized volatility, max drawdown), and renders an HTML report with tabbed tables + charts.

## Open decisions (resolved)

- **Language / runtime:** Python 3 (developed on 3.11). **Standard library only — no third-party packages.**
- **Package manager:** None required (stdlib only). Use `pip` only if a dependency is ever added.
- **Market-data source:** Yahoo Finance chart API
  (`https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=2y&interval=1d`). No API key needed.
  Symbols use the `.TW` suffix (listed) — already appended automatically; pass `.TWO` explicitly for OTC.
  Returns are computed from **adjusted close (market-price total return)**, which differs slightly from
  the NAV-based returns published by cmoney / fund houses. cmoney's web pages are JS-rendered and not
  scrapable statically, so they are not used as the data source.
  **Known defect:** Yahoo sometimes turns an already-published daily bar into `null` after the fact
  (2026-08-03 vanished for 009816 / 00981A / 00991A / 00403A / 00988A on 08-04). Hence the local price
  cache below, plus the trading-calendar check that refuses to compute 「當日」 from a stale base date.

## Commands

- **Install deps:** none (Python 3 standard library only)
- **Run the CLI:** `python track.py [watchlist.json] [output.html]` — writes a dated `report/report_YYYYMMDD.html` (run date, Taipei time), auto-opens it in the default browser, and prints a console summary.
- **Edit watchlist:** `watchlist.json` — `etf` / `stock` code arrays + optional `names` display map.
- **Price cache:** `prices_cache.json` (tracked in git) — `{code: {"YYYY-MM-DD": close}}`, written on every run.
  Used to backfill days the API drops; delete it and it rebuilds, but any history Yahoo has since removed is
  gone for good. Stores raw closes only — adjusted closes get rescaled by Yahoo on each ex-dividend date.
- **Test:** _TBD_ (currently verified manually: current price must match the live quote; insufficient-history periods show "無資料").
- **Lint / format:** _TBD_

<!--
Once there's real code, re-run /init (or just edit this file) to capture:
  - Non-obvious build/test/lint commands and flags
  - Code-style rules that differ from language defaults
  - Required env vars / secrets and where they live
  - Architectural decisions and gotchas
Keep this file minimal: only what Claude would otherwise get wrong.
-->
