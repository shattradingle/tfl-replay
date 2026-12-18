"""Build docs/data.json for the static archive explorer."""
import json
import re
from pathlib import Path

from tfl_replay import (
    ATTRIBUTION,
    BUNDLED_ARCHIVE,
    GAP,
    MODES,
    _active_rows,
    _same_station,
    coverage,
    find_conflicts,
    load_archive,
)

HERE = Path(__file__).resolve().parent
OUT = HERE / "docs" / "data.json"
SUFFIX_RE = re.compile(
    r"\s+(?:(?:underground|rail|dlr|overground|elizabeth line)\s+)?station$", re.I
)


def _display(name):
    return SUFFIX_RE.sub("", name).strip() or name


def _station_groups(names):
    names = sorted(names)
    parent = list(range(len(names)))

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left in range(len(names)):
        for right in range(left + 1, len(names)):
            if _same_station({names[left]}, {names[right]}):
                parent[find(left)] = find(right)

    grouped = {}
    for index, name in enumerate(names):
        grouped.setdefault(find(index), []).append(name)

    groups = []
    used = set()
    for labels in grouped.values():
        display = min(
            (_display(label) for label in labels),
            key=lambda value: (len(value), value),
        )
        if display in used:
            raise ValueError(f"duplicate station display name: {display}")
        used.add(display)
        groups.append({"name": display, "labels": sorted(labels)})
    groups.sort(key=lambda item: item["name"].casefold())
    return groups


def _collect_active(frames):
    texts = []
    text_ids = {}

    def text_id(text):
        if text not in text_ids:
            text_ids[text] = len(texts)
            texts.append(text)
        return text_ids[text]

    active_by_frame = []
    names = set()
    for item in frames:
        by_label = {}
        for mode, common, text in _active_rows(item, None):
            names.add(common)
            by_label.setdefault(common, []).append([mode, common, text_id(text)])
        active_by_frame.append(by_label)
    return active_by_frame, texts, names


def _frame_rows(frames):
    rows = []
    for item in frames:
        frame = item["frame"]
        rows.append({
            "at": item["captured"].isoformat(),
            "source": item["path"].name,
            "missing": sorted(set(MODES) - set(frame["feeds"])),
            "failed": sorted(frame.get("errors", {})),
        })
    return rows


def _station_events(group, frames, active_by_frame, frame_rows):
    events = []
    previous = None
    for index, item in enumerate(frames):
        notices = sorted(
            notice
            for label in group["labels"]
            for notice in active_by_frame[index].get(label, [])
        )
        row = frame_rows[index]
        state = (tuple(notices), tuple(row["missing"]), tuple(row["failed"]))
        gap = previous is not None and item["captured"] - previous > GAP
        if not events or gap or state != events[-1]["state"]:
            events.append({
                "from": index,
                "to": index,
                "samples": 0,
                "notices": [list(notice) for notice in notices],
                "missing": row["missing"],
                "failed": row["failed"],
                "gap_before": bool(gap),
                "state": state,
            })
        events[-1]["to"] = index
        events[-1]["samples"] += 1
        previous = item["captured"]
    for event in events:
        del event["state"]
    return events


def _build_stations(names, frames, active_by_frame, frame_rows):
    stations = []
    for group in _station_groups(names):
        events = _station_events(group, frames, active_by_frame, frame_rows)
        stations.append({**group, "events": events, "conflict_ids": []})
    return stations


def _episode_station(stations, labels):
    label_set = set(labels)
    matches = [
        group for group in stations
        if set(group["labels"]) & label_set
    ]
    return max(
        matches,
        key=lambda group: (len(set(group["labels"]) & label_set), group["name"]),
        default=None,
    )


def _build_episodes(root, frames, stations):
    by_time = {item["captured"].isoformat(): index for index, item in enumerate(frames)}
    episodes = []
    for episode in find_conflicts(root)["episodes"]:
        replay_station = _episode_station(stations, episode["stations"])
        episodes.append({
            **episode,
            "from_index": by_time[episode["first_observed"]],
            "to_index": by_time[episode["last_observed"]],
            "replay_station": replay_station["name"] if replay_station else None,
        })
    for index, episode in enumerate(episodes):
        for station in stations:
            if set(station["labels"]) & set(episode["stations"]):
                station["conflict_ids"].append(index)
    return episodes


def build_data(root=BUNDLED_ARCHIVE):
    frames = load_archive(root)
    if not frames:
        raise ValueError("archive has no snapshots")

    active_by_frame, texts, names = _collect_active(frames)
    frame_rows = _frame_rows(frames)
    stations = _build_stations(names, frames, active_by_frame, frame_rows)
    episodes = _build_episodes(root, frames, stations)
    cover = coverage(root)
    return {
        "meta": {
            "snapshots": cover["snapshots"],
            "first": cover["first"],
            "last": cover["last"],
            "interval_minutes": cover["interval_minutes"],
            "missing_snapshots": cover["snapshots_with_missing_feeds"],
            "failed_snapshots": cover["snapshots_with_failed_feeds"],
            "gaps": cover["missing"],
            "modes": list(MODES),
            "attribution": ATTRIBUTION,
        },
        "frames": frame_rows,
        "texts": texts,
        "stations": stations,
        "episodes": episodes,
    }


def main():
    data = build_data()
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    temporary = OUT.with_suffix(".json.tmp")
    temporary.write_text(payload, encoding="utf-8")
    temporary.replace(OUT)
    print(
        f"docs/data.json: {len(data['frames'])} frames, "
        f"{len(data['stations'])} stations, "
        f"{len(data['episodes'])} conflict episodes, "
        f"{len(payload):,} bytes"
    )


if __name__ == "__main__":
    main()
