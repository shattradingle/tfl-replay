# Changelog

All notable changes to `tfl-replay` are documented in this file.

## [0.1.0] - 2026-12-25

### Added
- Frozen 198-snapshot TfL disruption archive (`fixtures/archive-2026-12-15`) covering Tube, Overground, Elizabeth line, DLR, and National Rail at 15-minute cadence.
- Stdlib-only CLI (`tfl-replay` / `tfl_replay.py`) with `replay`, `conflicts`, `coverage`, `ledger`, and `sample` subcommands (`--json` supported on all read commands).
- Structured `Disruptions/Lifts/` feed capture alongside the five mode disruption feeds in live `sample` snapshots (`archive/`).
- Static GitHub Pages archive explorer (`docs/`, built via `build_site.py`) with live conflict inspection for Liverpool Street and London Bridge.
- PEP 621 `pyproject.toml` packaging with `tfl-replay` console script entrypoint and least-privilege GitHub Actions CI (`tests.yml`, `pages.yml`, `sample.yml`).
- 45 unit and integration regression tests covering real conflict windows, cutoff boundaries, missing/failed feeds, corrupt frames, and static explorer data parity.
