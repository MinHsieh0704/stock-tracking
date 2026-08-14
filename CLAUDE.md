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
  **Known defect:** Yahoo sometimes turns an already-published daily bar into `null` after the fact
  (2026-08-03 vanished for 009816 / 00981A / 00991A / 00403A / 00988A on 08-04). Hence the local price
  cache below, plus the trading-calendar check that refuses to compute 「當日」 from a stale base date.

## Commands

- **Price cache:** `prices_cache.json` (tracked in git) — `{code: {"YYYY-MM-DD": close}}`, written on every run.
  Used to backfill days the API drops; delete it and it rebuilds, but any history Yahoo has since removed is
  gone for good. Stores raw closes only — adjusted closes get rescaled by Yahoo on each ex-dividend date.
- **Test:** _TBD_ (currently verified manually: current price must match the live quote; insufficient-history periods show "無資料").
