# tfl-replay

TfL's disruption API only tells you what is closed right now. I wanted to ask what it said about a station an hour ago, and see where the feeds contradicted themselves.

So I logged the five disruption feeds every 15 minutes for a bit over two days: 198 gzipped snapshots from 23:30 UTC on 15 Dec to 00:45 UTC on 18 Dec 2026, covering Tube, Overground, Elizabeth line, DLR and National Rail.

[Open the archive explorer](https://shattradingle.github.io/tfl-replay/)

![Archive explorer showing the Liverpool Street conflict](docs/screenshot.png)

Two contradictions fell out of the first pass:

- **Liverpool Street, 23:00 UTC on 16 Dec – 00:30 UTC on 17 Dec (7 samples).** One notice says step-free entry is via Broadgate and the alternative lift is in the Broadgate shops. Another says step-free access via the Broadgate entrance and Liverpool Street National Rail concourse is unavailable because of a faulty lift, and directs passengers to Moorgate.
- **London Bridge, 23:30 UTC on 15 Dec–06:30 UTC on 16 Dec (29 samples).** One notice sends passengers to Borough High Street for the Northern line after a Jubilee line lift fault. Another says Borough High Street and Northern line step-free access are unavailable and sends them to the National Rail concourse for the Jubilee line.

Each window is bounded in the archive: the Broadgate pair appears at slots 094–100 and is absent at 093 and 101, while the London Bridge pair starts on the first snapshot and ends at slot 028; at slot 029 the Jubilee notice was rewritten and the pair no longer conflicts. Repeats of the same incident across feeds and station labels count once. There are also 31 snapshots with a missing or failed feed, including a nine-snapshot outage (slots 040–048) and slot 076 where every feed failed. The output reports those gaps instead of treating an empty feed as "no disruption".

## CLI

Python 3.11+, stdlib only.

```bash
# Replay one station at a cutoff (uses the latest snapshot at or before it)
python3 tfl_replay.py replay "Liverpool Street" --at 2026-12-16T23:10:00Z

# Scan the archive for contradictory step-free notices
python3 tfl_replay.py conflicts

# Coverage, gaps and failed feeds
python3 tfl_replay.py coverage

# Observed step-free outage slots per station (never extrapolated across gaps)
python3 tfl_replay.py ledger

# Capture one live snapshot into archive/ (5 disruption feeds + Disruptions/Lifts)
python3 tfl_replay.py sample --archive archive
```

`--json` works with `replay`, `conflicts`, `coverage` and `ledger`. Read commands default to the frozen fixture in `fixtures/archive-2026-12-15`; `sample` defaults to `archive/`, which the scheduled workflow appends to. Station queries match labels containing the query, so `"Liverpool Street"` includes the Underground and National Rail labels too. Note that GitHub Actions cron can throttle 15-minute schedules to multi-hour gaps, so treat `archive/` cadence honestly via `coverage` or `ledger` rather than assuming every slot ran.

## How it works

Each snapshot is a gzipped JSON file:

```json
{
  "at": "2026-12-16T23:00:00.545477+00:00",
  "feeds": {
    "tube": {
      "date": "...",
      "rows": [
        {"commonName": "...", "description": "...", "fromDate": "...", "toDate": "..."}
      ]
    }
  },
  "errors": {"overground": "URLError"}
}
```

A row is active when `fromDate <= captured_at < toDate`. `replay` filters rows for the station, then collapses consecutive snapshots into events, starting a new event whenever the active notices, missing feeds or failed feeds change, or the archive jumps by more than 20 minutes. `requested_slot_observed` is false if the newest snapshot is more than 15 minutes older than the cutoff.

`conflicts` looks at step-free notices in each snapshot, strips the leading station/headline prefix to merge duplicates, and pairs two notices attached to the same station when one says a place is unavailable and the other recommends that place. Station labels are normalised by stripping type words (`Underground`, `Rail`, `DLR`, `Overground`, `Elizabeth line`, `Station`) and a leading `London`, so `Liverpool Street Underground Station` and `London Liverpool Street Rail Station` pair while `Wimbledon` and `Wimbledon Park` stay distinct. It's a regex heuristic on notice text, so treat a hit as a lead to check against the live feed rather than travel advice; it does not query the journey planner or claim a route was broken.

New `sample` runs also store TfL's structured `Disruptions/Lifts/` feed under an optional `"lifts"` key (backward-compatible with older snapshots that only carry the five disruption feeds). `ledger` reports observed unavailable-notice slots and hours per station alongside `planned_works` vs `fault_or_staffing` counts and any conflict episodes, without extrapolating across gaps or failed reads. Internal lift maintenance logs are a separate dataset (TfL discloses those via FOI).

## Explorer and development

The static explorer lives in `docs/` and is served by GitHub Pages. Its data comes from the fixture via:

```bash
python3 build_site.py
python3 -m unittest -q
```

`docs/data.json` is generated but committed so the page works without a build step in the browser. The tests workflow (`.github/workflows/tests.yml`) runs the suite on Python 3.11–3.14 for every push and pull request, and fails if `docs/data.json` differs from a fresh build. The scheduled workflow in `.github/workflows/sample.yml` runs at minutes 2/17/32/47, captures one snapshot into `archive/`, runs the tests and commits the snapshot. Live captures accumulate in `archive/`; the explorer and tests stay pinned to the frozen fixture, so they can't drift with the live feed.

The archive loader handles malformed snapshots and per-feed request failures explicitly; there are regression tests for both real conflict windows plus synthetic cases for expiry, cutoff boundaries, missing/failed feeds, label variants, negated advice, cross-station isolation, corrupt files, collection failures, coverage gaps, sampling, site generation and CLI output.

## Data

Feed data from Transport for London via `api.tfl.gov.uk`.

Powered by TfL Open Data. Contains OS data © Crown copyright and database rights 2016.
