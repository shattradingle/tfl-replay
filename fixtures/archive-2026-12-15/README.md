# Bundled archive: 15–18 Dec 2026

198 snapshots captured from `https://api.tfl.gov.uk/StopPoint/Mode/{mode}/Disruption` for modes `tube`, `overground`, `elizabeth-line`, `dlr`, `national-rail`.

- First: 2026-12-15T23:30:00Z (`000.json.gz`)
- Last: 2026-12-18T00:45:00Z (`197.json.gz`)
- Cadence: approximately 15 minutes
- 31 snapshots have at least one missing or failed feed

Each file holds the feed rows and response `Date` header at capture time, or an error class per failed feed. `errors` and missing feed keys are kept so later replay can distinguish "no disruption reported" from "feed not captured".

The notable episodes are in `README.md` at the repository root. Timestamps come from the capture time in each file (`at`), not from the machine local clock.

Powered by TfL Open Data. Contains OS data © Crown copyright and database rights 2016.
