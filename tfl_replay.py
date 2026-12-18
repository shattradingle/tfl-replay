"""Replay archived TfL disruption feeds by station and time.

Reports only what the captured feeds said at or before the cutoff. Missing and
failed feed captures are disclosed, and conflicting step-free notices are
surfaced as evidence to review, not travel advice.
"""
import argparse
import gzip
import http.client
import json
import re
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

MODES = ("dlr", "elizabeth-line", "national-rail", "overground", "tube")
INTERVAL = timedelta(minutes=15)
GAP = timedelta(minutes=20)
ATTRIBUTION = (
    "Powered by TfL Open Data. Contains OS data © Crown copyright and "
    "database rights 2016."
)
HERE = Path(__file__).resolve().parent
BUNDLED_ARCHIVE = HERE / "fixtures" / "archive-2026-12-15"
LIVE_ARCHIVE = HERE / "archive"

STEP_RE = re.compile(r"step[\s-]?free|\blifts?\b", re.I)
POSITIVE_RE = re.compile(r"\b(?:available|enter|entry|use|open|via)\b", re.I)
NEGATIVE_RE = re.compile(
    r"not available|unavailable|no step[\s-]?free access|out of service|closed|"
    r"cannot|can't|can not|unable|do not use|don't use|avoid|not open|no access",
    re.I,
)
BLOCK_START_RE = re.compile(
    r"(?:not available|unavailable|closed|out of service|no step[\s-]?free access)[^.]*",
    re.I,
)
PLACE_RE = re.compile(
    r"([A-Z][A-Za-z'’.-]*(?:\s+[A-Z][A-Za-z'’.-]*){0,3})\s+"
    r"(?:entrance|exit|concourse|shops|ticket hall)"
)
STOP_PLACES = {"station", "this", "that", "main", "alternative", "the"}
LIFTS_URL = "https://api.tfl.gov.uk/Disruptions/Lifts/"
UNAVAILABLE_RE = re.compile(
    r"no step[\s-]?free access|step[\s-]?free access is not available|"
    r"manual boarding ramps? are not in service|ramp.{0,30}not in service",
    re.I,
)
PLANNED_RE = re.compile(
    r"planned maintenance|replacement work|\buntil\s+(?:spring|summer|autumn|winter|early|late|mid-|\d{4})",
    re.I,
)
FAULT_RE = re.compile(
    r"faulty lift|unavailability of (?:station )?staff|\bdue to a fault\b|not in service",
    re.I,
)
LEDGER_CAVEAT = (
    "Observed slots only; never extrapolated across gaps or failed reads. "
    "Internal lift maintenance logs are separate (e.g. via TfL FOI)."
)


def _parse_time(value):
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() is None:
        raise ValueError("timestamps must include a timezone")
    return moment


def load_archive(root):
    frames = []
    for path in sorted(Path(root).glob("*.json.gz")):
        try:
            with gzip.open(path, "rt", encoding="utf-8") as source:
                frame = json.load(source)
            captured = _parse_time(frame["at"])
            feeds = frame["feeds"]
            errors = frame.get("errors", {})
            if not isinstance(feeds, dict) or not isinstance(errors, dict):
                raise TypeError("feeds and errors must be objects")
            for mode, feed in feeds.items():
                rows = feed.get("rows", []) if isinstance(feed, dict) else None
                if not isinstance(rows, list) or any(
                    not isinstance(row, dict) for row in rows
                ):
                    raise TypeError(f"feed {mode!r} must hold a rows list of objects")
            if "lifts" in frame:
                lifts = frame["lifts"]
                lift_rows = lifts.get("rows", []) if isinstance(lifts, dict) else None
                if not isinstance(lift_rows, list) or any(
                    not isinstance(row, dict) for row in lift_rows
                ):
                    raise TypeError("lifts feed must hold a rows list of objects")
        except (EOFError, KeyError, OSError, TypeError, ValueError) as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
        frames.append({"path": path, "captured": captured, "frame": frame})
    frames.sort(key=lambda item: (item["captured"], item["path"].name))
    return frames


def _active_rows(item, needle):
    captured = item["captured"]
    for mode, feed in item["frame"]["feeds"].items():
        for row in feed.get("rows", []):
            common = str(row.get("commonName") or "").strip()
            if not common:
                continue
            if needle and needle not in common.casefold():
                continue
            text = " ".join(str(row.get("description") or "").split())
            if not text:
                continue
            try:
                active = _parse_time(row["fromDate"]) <= captured < _parse_time(
                    row["toDate"]
                )
            except (KeyError, TypeError, ValueError):
                continue
            if active:
                yield mode, common, text


def _state(item, needle):
    notices = sorted(_active_rows(item, needle))
    frame = item["frame"]
    unavailable = sorted(set(MODES) - set(frame["feeds"]))
    failed = sorted(frame.get("errors", {}))
    return {"notices": [list(row) for row in notices],
            "unavailable_feeds": unavailable, "failed_feeds": failed}


def replay(root, station, cutoff):
    query = station.strip()
    if not query:
        raise ValueError("provide a non-empty station fragment")
    if cutoff.utcoffset() is None:
        raise ValueError("cutoff must include a timezone")
    needle = query.casefold()
    events = []
    latest = None
    previous = None
    for item in load_archive(root):
        captured = item["captured"]
        if captured > cutoff:
            continue
        state = _state(item, needle)
        gap = previous is not None and captured - previous > GAP
        if not events or gap or state != events[-1]["state"]:
            events.append({
                "first_observed": captured.isoformat(),
                "first_source": item["path"].name,
                "last_observed": captured.isoformat(),
                "last_source": item["path"].name,
                "samples": 0,
                "gap_before": bool(gap),
                "state": state,
            })
        event = events[-1]
        event["last_observed"] = captured.isoformat()
        event["last_source"] = item["path"].name
        event["samples"] += 1
        latest = captured
        previous = captured
    observed = latest is not None and cutoff - latest <= INTERVAL
    return {
        "station_query": query,
        "cutoff": cutoff.isoformat(),
        "requested_slot_observed": observed,
        "latest_observation": latest.isoformat() if latest else None,
        "events": events,
        "attribution": ATTRIBUTION,
    }


def _sentences(text):
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]


def _place_name(part):
    found = PLACE_RE.search(part.strip())
    if not found:
        return None
    name = found.group(1).strip()
    if len(name) <= 2 or name.casefold() in STOP_PLACES:
        return None
    return name


def _blocked_places(text):
    places = set()
    for match in BLOCK_START_RE.finditer(text):
        clause = match.group(0)
        for route in re.finditer(r"\b(?:via|to/from|at)\s+(?:the\s+)?([^.;]+)",
                                 clause, re.I):
            tail = re.split(r"\b(?:due to|because|until|for)\b", route.group(1),
                            flags=re.I)[0]
            for part in re.split(r"\s+(?:and|or)\s+|/", tail):
                name = _place_name(part)
                if name:
                    places.add(name)
    return places


def _endorses(text, place):
    for sentence in _sentences(text):
        if not re.search(re.escape(place), sentence, re.I):
            continue
        if POSITIVE_RE.search(sentence) and not NEGATIVE_RE.search(sentence):
            return True
    return False


def _pair_conflict(first, second):
    places = set()
    if STEP_RE.search(first) and STEP_RE.search(second):
        for blocked, endorsed in ((first, second), (second, first)):
            for place in _blocked_places(blocked):
                if _endorses(endorsed, place):
                    places.add(place)
    return places


def _canonical(text):
    body = re.sub(r"^[^:.]{1,90}:\s*", "", text).strip()
    body = re.sub(r"\bworks\b", "work", body, flags=re.I)
    return re.sub(r"\W+", " ", body.lower()).strip()


def _station_base(name):
    base = name.casefold().replace("'", "").replace("’", "")
    base = re.sub(r"[^a-z0-9 ]+", " ", base)
    base = re.sub(
        r"\b(?:underground|rail|dlr|overground|elizabeth line|station)\b", " ", base
    )
    return " ".join(base.split())


def _station_tokens(name):
    tokens = _station_base(name).split()
    return tuple(tokens[1:] if tokens[:1] == ["london"] else tokens)


def _same_station(first_names, second_names):
    first_bases = [_station_tokens(name) for name in first_names]
    second_bases = [_station_tokens(name) for name in second_names]
    return any(one and one == two for one in first_bases for two in second_bases)


def _conflict_stations(first_names, second_names):
    return {
        name for name in first_names if _same_station({name}, second_names)
    } | {
        name for name in second_names if _same_station({name}, first_names)
    }


def _frame_notices(item, station):
    needle = station.casefold() if station else None
    groups = {}
    for _mode, common, text in _active_rows(item, needle):
        if not STEP_RE.search(text):
            continue
        key = _canonical(text)
        entry = groups.setdefault(key, {"texts": set(), "names": set()})
        entry["texts"].add(text)
        entry["names"].add(common)
    return {key: (sorted(entry["texts"])[0], entry["names"])
            for key, entry in groups.items()}


def find_conflicts(root, station=None):
    query = station.strip() if station else None
    episodes = []
    active = {}
    previous = None
    for item in load_archive(root):
        captured = item["captured"]
        if previous is not None and captured - previous > GAP:
            episodes.extend(active.values())
            active = {}
        texts = _frame_notices(item, query)
        names = sorted(texts)
        incomplete = bool(set(MODES) - set(item["frame"]["feeds"])) or bool(
            item["frame"].get("errors")
        )
        current = {}
        for index, first in enumerate(names):
            for second in names[index + 1:]:
                if not _same_station(texts[first][1], texts[second][1]):
                    continue
                places = _pair_conflict(texts[first][0], texts[second][0])
                if not places:
                    continue
                labels = _conflict_stations(texts[first][1], texts[second][1])
                pair = (first, second)
                episode = active.get(pair)
                if episode is None:
                    episode = {
                        "first_observed": captured.isoformat(),
                        "last_observed": captured.isoformat(),
                        "first_source": item["path"].name,
                        "last_source": item["path"].name,
                        "samples": 0,
                        "incomplete_samples": 0,
                        "places": [],
                        "notices": [texts[first][0], texts[second][0]],
                        "stations": sorted(labels),
                    }
                episode["last_observed"] = captured.isoformat()
                episode["last_source"] = item["path"].name
                episode["samples"] += 1
                episode["incomplete_samples"] += int(incomplete)
                episode["places"] = sorted(set(episode["places"]) | places)
                episode["stations"] = sorted(set(episode["stations"]) | labels)
                current[pair] = episode
        for pair, episode in active.items():
            if pair not in current:
                episodes.append(episode)
        active = current
        previous = captured
    episodes.extend(active.values())
    episodes.sort(key=lambda row: (row["first_observed"], row["notices"]))
    return {"station_query": query, "episodes": episodes,
            "attribution": ATTRIBUTION}


def coverage(root):
    frames = load_archive(root)
    gaps = []
    for before, after in zip(frames, frames[1:], strict=False):
        delta = after["captured"] - before["captured"]
        if delta > GAP:
            gaps.append({
                "after": before["captured"].isoformat(),
                "before": after["captured"].isoformat(),
                "missing_slots": max(
                    1, round(delta.total_seconds() / INTERVAL.total_seconds()) - 1
                ),
            })
    return {
        "snapshots": len(frames),
        "first": frames[0]["captured"].isoformat() if frames else None,
        "last": frames[-1]["captured"].isoformat() if frames else None,
        "interval_minutes": int(INTERVAL.total_seconds() // 60),
        "missing": gaps,
        "snapshots_with_missing_feeds": sum(
            1 for item in frames if set(MODES) - set(item["frame"]["feeds"])
        ),
        "snapshots_with_failed_feeds": sum(
            1 for item in frames if item["frame"].get("errors")
        ),
        "attribution": ATTRIBUTION,
    }


def _classify_notice(text):
    if PLANNED_RE.search(text):
        return "planned_works"
    if FAULT_RE.search(text):
        return "fault_or_staffing"
    return "other"


def _get_ledger_entry(entries, name, captured):
    tokens = _station_tokens(name)
    key = " ".join(tokens) or name.casefold()
    entry = entries.setdefault(
        key,
        {
            "station_key": key,
            "labels": set(),
            "slots": set(),
            "planned_slots": set(),
            "fault_slots": set(),
            "other_slots": set(),
            "lift_slots": set(),
            "first_observed": captured,
            "last_observed": captured,
            "conflict_episodes": 0,
        },
    )
    entry["labels"].add(name)
    entry["last_observed"] = captured
    return key, entry


def _display_name(labels, fallback):
    cleaned = sorted(
        {_station_base(label).title() for label in labels if _station_base(label)},
        key=lambda val: (len(val), val),
    )
    # Prefer the fuller "London Bridge" over bare "Bridge", but keep "Waterloo" concise.
    if fallback == "bridge" and "London Bridge" in cleaned:
        return "London Bridge"
    return cleaned[0] if cleaned else fallback.title()


def _ingest_ledger_frame(entries, idx, item, needle):
    captured = item["captured"].isoformat()
    seen_slots = {}
    for _mode, common, text in _active_rows(item, needle):
        if not UNAVAILABLE_RE.search(text):
            continue
        key, entry = _get_ledger_entry(entries, common, captured)
        entry["slots"].add(idx)
        seen_slots.setdefault(key, set()).add(_classify_notice(text))
    for key, kinds in seen_slots.items():
        if "planned_works" in kinds:
            entries[key]["planned_slots"].add(idx)
        if "fault_or_staffing" in kinds:
            entries[key]["fault_slots"].add(idx)
        if "other" in kinds:
            entries[key]["other_slots"].add(idx)
    lifts = item["frame"].get("lifts")
    if not isinstance(lifts, dict):
        return 0
    for row in lifts.get("rows", []):
        name = str(row.get("stopPointName") or "").strip()
        if name and (not needle or needle in name.casefold()):
            _key, entry = _get_ledger_entry(entries, name, captured)
            entry["lift_slots"].add(idx)
    return 1


def step_free_ledger(root, station=None):
    query = station.strip() if station else None
    needle = query.casefold() if query else None
    frames = load_archive(root)
    cov = coverage(root)
    conflicts = find_conflicts(root, station)
    entries = {}
    lifts_frames = sum(
        _ingest_ledger_frame(entries, idx, item, needle)
        for idx, item in enumerate(frames)
    )
    for episode in conflicts["episodes"]:
        for key in entries:
            if any(_same_station({key}, {label}) for label in episode["stations"]):
                entries[key]["conflict_episodes"] += 1

    interval_hours = INTERVAL.total_seconds() / 3600.0
    stations = [
        {
            "station_key": e["station_key"],
            "station": _display_name(e["labels"], e["station_key"]),
            "labels": sorted(e["labels"]),
            "observed_slots": len(e["slots"]),
            "observed_hours": round(len(e["slots"]) * interval_hours, 2),
            "planned_works_slots": len(e["planned_slots"]),
            "fault_or_staffing_slots": len(e["fault_slots"]),
            "other_slots": len(e["other_slots"]),
            "structured_lift_slots": len(e["lift_slots"]),
            "conflict_episodes": e["conflict_episodes"],
            "first_observed": e["first_observed"],
            "last_observed": e["last_observed"],
        }
        for e in entries.values()
    ]
    stations.sort(
        key=lambda row: (
            -row["conflict_episodes"],
            -row["fault_or_staffing_slots"],
            -row["observed_slots"],
            row["station_key"],
        )
    )
    return {
        "station_query": query,
        "snapshots": cov["snapshots"],
        "complete_snapshots": sum(
            1
            for item in frames
            if not (set(MODES) - set(item["frame"]["feeds"]))
            and not item["frame"].get("errors")
        ),
        "snapshots_with_missing_feeds": cov["snapshots_with_missing_feeds"],
        "snapshots_with_failed_feeds": cov["snapshots_with_failed_feeds"],
        "snapshots_with_lifts_feed": lifts_frames,
        "interval_minutes": cov["interval_minutes"],
        "first": cov["first"],
        "last": cov["last"],
        "gaps": cov["missing"],
        "conflict_episodes": len(conflicts["episodes"]),
        "stations": stations,
        "caveat": LEDGER_CAVEAT,
        "attribution": ATTRIBUTION,
    }


def _fetch_json_list(url):
    request = urllib.request.Request(url, headers={"User-Agent": "tfl-replay/1.0"})
    with urllib.request.urlopen(request, timeout=10) as response:
        rows = json.load(response)
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) for row in rows
        ):
            raise ValueError("unexpected feed shape")
        return {"date": response.headers.get("Date"), "rows": rows}


def collect():
    feeds, errors = {}, {}
    for mode in MODES:
        url = f"https://api.tfl.gov.uk/StopPoint/Mode/{mode}/Disruption"
        try:
            feeds[mode] = _fetch_json_list(url)
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            TimeoutError,
            OSError,
            ValueError,
        ) as exc:
            errors[mode] = type(exc).__name__
    return feeds, errors


def collect_lifts():
    try:
        return _fetch_json_list(LIFTS_URL), None
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        ValueError,
    ) as exc:
        return None, type(exc).__name__


def sample(root, now=None):
    stem = now or datetime.now(UTC)
    if stem.utcoffset() is None:
        raise ValueError("sample time must include a timezone")
    stem = stem.astimezone(UTC)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    feeds, errors = collect()
    lifts_feed, lifts_error = collect_lifts()
    if lifts_error:
        errors = {**errors, "lifts": lifts_error}
    frame = {"at": stem.isoformat(), "feeds": feeds, "errors": errors}
    if lifts_feed is not None:
        frame["lifts"] = lifts_feed
    path = root / f"sample-{stem.strftime('%Y%m%dT%H%M%SZ')}.json.gz"
    temporary = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(frame, ensure_ascii=False).encode("utf-8")
    temporary.write_bytes(gzip.compress(payload, mtime=0))
    temporary.replace(path)
    return {"saved": str(path), "captured": frame["at"],
            "feeds": sorted(feeds), "unavailable_feeds": sorted(set(MODES) - set(feeds)),
            "lifts_captured": lifts_feed is not None,
            "errors": errors, "attribution": ATTRIBUTION}


def _text_replay(result):
    lines = [
        f"Station query: {result['station_query']}",
        f"Cutoff: {result['cutoff']}",
        f"Observation within 15 minutes of cutoff: "
        f"{'yes' if result['requested_slot_observed'] else 'no'}",
        f"Latest observation used: {result['latest_observation'] or 'none'}",
    ]
    for event in result["events"]:
        gap = " (gap before)" if event["gap_before"] else ""
        lines.append("")
        lines.append(
            f"[{event['first_observed']} -> {event['last_observed']}]{gap} "
            f"{event['samples']} sample(s), "
            f"{event['first_source']} -> {event['last_source']}"
        )
        for mode, common, text in event["state"]["notices"]:
            lines.append(f"  - [{mode}] {common}: {text}")
        if event["state"]["unavailable_feeds"]:
            lines.append("  ! unavailable feeds: "
                         + ", ".join(event["state"]["unavailable_feeds"]))
        if event["state"]["failed_feeds"]:
            lines.append("  ! failed feeds: "
                         + ", ".join(event["state"]["failed_feeds"]))
    if not result["events"]:
        lines.append("")
        lines.append("No notices matched at or before the cutoff.")
    return "\n".join(lines)


def _text_conflicts(result):
    lines = [f"Station query: {result['station_query'] or 'all'}"]
    if not result["episodes"]:
        lines.append("No conflicting step-free notices flagged.")
    for episode in result["episodes"]:
        places = ", ".join(episode["places"])
        lines.append("")
        lines.append(
            f"{episode['first_observed']} -> {episode['last_observed']} "
            f"({episode['samples']} sample(s), {episode['first_source']} -> "
            f"{episode['last_source']}) places: {places}"
        )
        if episode["incomplete_samples"]:
            lines.append(
                f"  ! {episode['incomplete_samples']} sample(s) had missing or failed feeds"
            )
        lines.append(f"  stations/labels: {', '.join(episode['stations'])}")
        for notice in episode["notices"]:
            lines.append(f"  - {notice}")
    lines.append("")
    lines.append("Conflicts are review leads from the captured feeds, not travel advice.")
    return "\n".join(lines)


def _text_coverage(result):
    lines = [
        f"{result['snapshots']} snapshot(s), {result['interval_minutes']}-minute cadence",
        f"First: {result['first'] or 'none'}",
        f"Last: {result['last'] or 'none'}",
        f"Snapshots with missing feeds: {result['snapshots_with_missing_feeds']}",
        f"Snapshots with failed feeds: {result['snapshots_with_failed_feeds']}",
    ]
    for gap in result["missing"]:
        lines.append(
            f"Gap: {gap['after']} -> {gap['before']} "
            f"({gap['missing_slots']} missing slot(s))"
        )
    return "\n".join(lines)


def _text_ledger(result):
    lines = [
        f"Step-free ledger: {result['snapshots']} snapshot(s), "
        f"{result['complete_snapshots']} complete, "
        f"{result['snapshots_with_failed_feeds']} with failed feeds, "
        f"{result['snapshots_with_lifts_feed']} with structured lifts feed",
        f"Window: {result['first'] or 'none'} -> {result['last'] or 'none'} "
        f"({result['interval_minutes']}-min cadence, {len(result['gaps'])} gap(s))",
        f"Stations: {len(result['stations'])} · Conflict episodes: {result['conflict_episodes']}",
    ]
    for row in result["stations"][:25]:
        flag = f" · {row['conflict_episodes']} conflict(s)" if row["conflict_episodes"] else ""
        lifts = f" · {row['structured_lift_slots']} lift-feed" if row["structured_lift_slots"] else ""
        lines.append(
            f"  {row['station']}: {row['observed_hours']:.2f}h "
            f"({row['observed_slots']} slot(s): {row['fault_or_staffing_slots']} fault/staff, "
            f"{row['planned_works_slots']} works){lifts}{flag}"
        )
    lines.append("")
    lines.append(result["caveat"])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    replay_cmd = commands.add_parser("replay", help="notices visible at a cutoff time")
    replay_cmd.add_argument("station", help="case-insensitive station name fragment")
    replay_cmd.add_argument("--at", help="ISO timestamp with timezone, defaults to now")
    replay_cmd.add_argument("--archive", type=Path, default=BUNDLED_ARCHIVE)
    replay_cmd.add_argument("--json", action="store_true", help="print JSON")

    conflicts_cmd = commands.add_parser("conflicts", help="flag conflicting step-free notices")
    conflicts_cmd.add_argument("--station", help="optional case-insensitive filter")
    conflicts_cmd.add_argument("--archive", type=Path, default=BUNDLED_ARCHIVE)
    conflicts_cmd.add_argument("--json", action="store_true", help="print JSON")

    coverage_cmd = commands.add_parser("coverage", help="report archive coverage and gaps")
    coverage_cmd.add_argument("--archive", type=Path, default=BUNDLED_ARCHIVE)
    coverage_cmd.add_argument("--json", action="store_true", help="print JSON")

    ledger_cmd = commands.add_parser("ledger", help="summarise observed step-free outage slots")
    ledger_cmd.add_argument("--station", help="optional case-insensitive filter")
    ledger_cmd.add_argument("--archive", type=Path, default=BUNDLED_ARCHIVE)
    ledger_cmd.add_argument("--json", action="store_true", help="print JSON")

    sample_cmd = commands.add_parser("sample", help="capture one live snapshot")
    sample_cmd.add_argument("--archive", type=Path, default=LIVE_ARCHIVE)

    args = parser.parse_args()
    try:
        if args.command == "replay":
            cutoff = _parse_time(args.at) if args.at else datetime.now(UTC)
            result = replay(args.archive, args.station, cutoff)
            print(json.dumps(result, indent=2) if args.json else _text_replay(result))
        elif args.command == "conflicts":
            result = find_conflicts(args.archive, args.station)
            print(json.dumps(result, indent=2) if args.json else _text_conflicts(result))
        elif args.command == "coverage":
            result = coverage(args.archive)
            print(json.dumps(result, indent=2) if args.json else _text_coverage(result))
        elif args.command == "ledger":
            result = step_free_ledger(args.archive, args.station)
            print(json.dumps(result, indent=2) if args.json else _text_ledger(result))
        else:
            print(json.dumps(sample(args.archive), indent=2))
    except (EOFError, OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
