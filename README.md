# tfl-replay

Replay what TfL's public disruption feeds said about a station at a chosen time. The live API only shows *now*; this keeps a timestamped record, discloses missing feeds, and flags step-free notices that contradict each other.

Includes 198 bundled snapshots (15-minute cadence, 23:30 UTC 15 Dec to 00:45 UTC 18 Dec 2026) covering tube, overground, Elizabeth line, DLR and National Rail disruption feeds.

## Quickstart

Python 3.11+, no dependencies.

```bash
# What did the feeds say about Liverpool Street at 23:10 UTC on 16 Dec?
python3 tfl_replay.py replay "Liverpool Street" --at 2026-12-16T23:10:00Z

# Find conflicting step-free notices across the archive
python3 tfl_replay.py conflicts

# Check coverage and feed failures
python3 tfl_replay.py coverage

# Capture a live snapshot (every read/write command accepts --archive DIR)
python3 tfl_replay.py sample --archive archive
```

Read commands default to `fixtures/archive-2026-12-15`. `sample` defaults to `archive`, which the scheduled workflow appends to. Add `--json` to `replay`, `conflicts` or `coverage` for machine-readable output.

## What the bundled week shows

Two step-free conflicts, both in snapshots with all five feeds captured:

| Station | Samples | Slots | Window (UTC) | Conflicting claims |
| --- | --- | --- | --- | --- |
| Liverpool Street | 7 | 094–100 | 23:00 16 Dec – 00:30 17 Dec | Works notice: alternative lift in the Broadgate shops, step-free entry via Broadgate. Fault notice: Elizabeth line step-free via Broadgate entrance / Liverpool St National Rail concourse unavailable (faulty lift), use Moorgate. |
| London Bridge | 29 | 000–028 | 23:30 15 Dec – 06:30 16 Dec | Fault notice: step-free to Jubilee line unavailable, use Borough High Street entrance for the Northern line. Works notice: Borough High Street entrance and Northern line step-free unavailable, use the National Rail concourse for the Jubilee line. |

Liverpool Street is bounded by slot 093 (22:45 UTC, works notice only) and slot 101 (00:45 UTC, works notice only). Slot 094 is the first with both notices; repeats of the same incident across feeds and station labels count once.

Archive coverage is not perfect: 31 of 198 snapshots have at least one missing or failed feed, including a 9-snapshot outage (slots 040–048) and slot 076 where all five feeds failed. `coverage` and `replay` show this rather than treating silence as "no disruption".

## Limits

- Conflicts are regex-based review leads, not travel advice or a verified statement about real lifts.
- The tool reports only what the captured feeds said. It does not query TfL's journey planner or claim a passenger's trip changed.
- The bundled archive is a single window, captured at a 15-minute cadence. Live sampling is scheduled every 15 minutes but GitHub may delay or skip scheduled runs; `coverage` reports gaps in whatever archive you point at.
- Feed requests time out after 10 seconds. Failures are stored per feed in `errors` and surfaced in output.

## Archive format

Each snapshot is one gzipped JSON file:

```json
{
  "at": "2026-12-16T23:00:00.545477+00:00",
  "feeds": {
    "tube": {"date": "...", "rows": [{"commonName": "...", "description": "...", "fromDate": "...", "toDate": "..."}]}
  },
  "errors": {"overground": "URLError"}
}
```

A notice is active when `fromDate <= captured_at < toDate`. `replay` collapses consecutive snapshots into events, splitting on a change in notices/missing/failed feeds or a gap over 20 minutes. `requested_slot_observed` is true only when the latest capture is within 15 minutes of the cutoff. Station queries match `commonName`, not the body of a notice. `conflicts` normalises descriptions into a canonical body before pairing, merges duplicate incidents across station labels, only pairs notices attached to the same station, and looks for one notice recommending a place that another says is unavailable.

## Automation

`.github/workflows/sample.yml` runs at minutes 2/17/32/47 and on manual dispatch: captures one snapshot into `archive/`, runs the tests, and commits the new snapshot. Tests always run against the bundled fixture so live archive growth cannot change their results. GitHub disables scheduled workflows after 60 days of repository inactivity and can delay runs during peak load.

## Tests

```bash
python3 -m unittest -v test_tfl_replay
```

30 tests: real-archive regression checks on both conflict episodes, cutoff boundaries, stale cutoffs, missing/failed feeds, plus synthetic tests for event splitting, expiry, conflict detection, duplicate merging, cross-station isolation, station-label variants, negated advice, station filtering, corrupt snapshots and malformed rows, feed collection failures, coverage gaps, sampling and CLI behaviour.

## Data attribution

Feed data from Transport for London via `api.tfl.gov.uk`.

Powered by TfL Open Data. Contains OS data © Crown copyright and database rights 2016.
