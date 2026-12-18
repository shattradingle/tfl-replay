const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const MODE_NAMES = {
  "dlr": "DLR",
  "elizabeth-line": "Elizabeth line",
  "national-rail": "National Rail",
  "overground": "Overground",
  "tube": "Tube",
};

const state = {
  data: null,
  station: null,
  index: 0,
  timer: null,
};

const $ = (id) => document.getElementById(id);

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function fmtShort(iso) {
  const date = new Date(iso);
  const hours = String(date.getUTCHours()).padStart(2, "0");
  const minutes = String(date.getUTCMinutes()).padStart(2, "0");
  return `${date.getUTCDate()} ${MONTHS[date.getUTCMonth()]} ${hours}:${minutes}`;
}

function fmtLong(iso) {
  const date = new Date(iso);
  const hours = String(date.getUTCHours()).padStart(2, "0");
  const minutes = String(date.getUTCMinutes()).padStart(2, "0");
  return `${date.getUTCDate()} ${MONTHS[date.getUTCMonth()]} ${date.getUTCFullYear()}, ${hours}:${minutes} UTC`;
}

function modeName(mode) {
  return MODE_NAMES[mode] || mode;
}

function stopPlayback() {
  if (state.timer !== null) {
    window.clearInterval(state.timer);
    state.timer = null;
  }
  $("play-btn").textContent = "Play";
}

function setIndex(index) {
  const last = state.data.frames.length - 1;
  state.index = Math.max(0, Math.min(last, index));
  $("time-slider").value = String(state.index);
  update();
}

function renderCoverage() {
  const track = $("coverage");
  track.replaceChildren();
  track.style.gridTemplateColumns = `repeat(${state.data.frames.length}, minmax(0, 1fr))`;
  state.data.frames.forEach((frame) => {
    let status = "complete";
    if (frame.failed.length) status = "failed";
    else if (frame.missing.length) status = "missing";
    const details = [];
    if (frame.missing.length) details.push(`missing ${frame.missing.map(modeName).join(", ")}`);
    if (frame.failed.length) details.push(`failed ${frame.failed.map(modeName).join(", ")}`);
    const cell = node("span", `cov-cell ${status}`);
    cell.title = `${fmtLong(frame.at)} — ${details.length ? details.join("; ") : "all five feeds captured"}`;
    track.append(cell);
  });
  track.onclick = (event) => {
    const rect = track.getBoundingClientRect();
    if (!rect.width) return;
    const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
    const last = state.data.frames.length - 1;
    stopPlayback();
    setIndex(Math.min(last, Math.floor(ratio * state.data.frames.length)));
  };
}

function renderStations() {
  const select = $("station-select");
  select.replaceChildren();
  for (const station of state.data.stations) {
    const option = node("option", null, station.name);
    option.value = station.name;
    select.append(option);
  }
}

function renderEpisodes() {
  const list = $("episodes");
  list.replaceChildren();
  const count = state.data.episodes.length;
  $("findings-meta").textContent = count
    ? `${count} conflict windows · ${state.data.meta.missing_snapshots} snapshots with a missing feed`
    : "No conflicts found";

  state.data.episodes.forEach((episode, index) => {
    const card = node("article", "episode");
    const head = node("div", "episode-head");
    head.append(node("h3", null, `${episode.replay_station || "Station"}: ${episode.places.join(", ")}`));
    head.append(node("span", "episode-number", String(index + 1).padStart(2, "0")));
    card.append(head);

    const stats = `${episode.samples} consecutive samples · ${fmtShort(episode.first_observed)} → ${fmtShort(episode.last_observed)} UTC · ${episode.incomplete_samples} incomplete`;
    card.append(node("p", "episode-stats", stats));
    for (const notice of episode.notices) {
      card.append(node("blockquote", null, notice));
    }
    card.append(node("p", "notice-meta", `Labels: ${episode.stations.join(" · ")}`));

    const open = node("button", "episode-open", "Replay this window");
    open.type = "button";
    open.addEventListener("click", () => {
      const station = state.data.stations.find((item) => item.name === episode.replay_station);
      if (!station) return;
      stopPlayback();
      state.station = station;
      $("station-select").value = station.name;
      renderTimeline();
      setIndex(episode.from_index);
      $("replay-title").scrollIntoView({ behavior: "smooth", block: "start" });
    });
    card.append(open);
    list.append(card);
  });
}

function renderTimeline() {
  const timeline = $("timeline");
  timeline.replaceChildren();
  const total = state.data.frames.length;
  const conflictEpisodes = state.station.conflict_ids.map((id) => state.data.episodes[id]);

  for (const event of state.station.events) {
    const block = node("button", "tl-event");
    block.type = "button";
    block.style.left = `${(event.from / total) * 100}%`;
    block.style.width = `${((event.to - event.from + 1) / total) * 100}%`;
    block.classList.toggle("has-notice", event.notices.length > 0);
    block.classList.toggle("is-incomplete", event.missing.length > 0 || event.failed.length > 0);
    block.classList.toggle("has-gap", event.gap_before === true);
    block.classList.toggle(
      "is-conflict",
      conflictEpisodes.some((episode) => event.from <= episode.to_index && event.to >= episode.from_index),
    );
    const uniqueNotices = new Set(event.notices.map((notice) => notice[2])).size;
    const stateLabel = uniqueNotices
      ? `${uniqueNotices} active notice${uniqueNotices === 1 ? "" : "s"}`
      : "no active notices";
    block.title = `${fmtShort(state.data.frames[event.from].at)} – ${fmtShort(state.data.frames[event.to].at)} · ${stateLabel} · ${event.samples} sample${event.samples === 1 ? "" : "s"}`;
    block.setAttribute("aria-label", block.title);
    block.addEventListener("click", () => {
      stopPlayback();
      setIndex(event.from);
    });
    timeline.append(block);
  }

  const marker = node("div", "tl-marker");
  marker.id = "tl-marker";
  timeline.append(marker);
}

function renderFeeds(frame) {
  const box = $("feed-status");
  box.replaceChildren();
  for (const mode of state.data.meta.modes) {
    let status = "ok";
    if (frame.failed.includes(mode)) status = "failed";
    else if (frame.missing.includes(mode)) status = "missing";
    const chip = node("span", `feed feed-${status}`, modeName(mode));
    chip.title = status === "ok"
      ? `${modeName(mode)} captured`
      : `${modeName(mode)} ${status} in this snapshot`;
    box.append(chip);
  }
  const notes = [];
  if (frame.missing.length) notes.push(`missing: ${frame.missing.map(modeName).join(", ")}`);
  if (frame.failed.length) notes.push(`failed: ${frame.failed.map(modeName).join(", ")}`);
  box.append(node("span", "feed-note", notes.length ? notes.join(" · ") : "all five feeds captured"));
}

function eventAt(station, index) {
  return station.events.find((event) => event.from <= index && index <= event.to) || null;
}

function renderNotices(event) {
  const box = $("notices");
  box.replaceChildren();
  if (!event || !event.notices.length) {
    box.append(node("p", "empty", "No active notices on this station label at this snapshot."));
    return;
  }

  const groups = new Map();
  for (const [mode, label, textId] of event.notices) {
    if (!groups.has(textId)) {
      groups.set(textId, { modes: new Set(), labels: new Set() });
    }
    const group = groups.get(textId);
    group.modes.add(mode);
    group.labels.add(label);
  }

  for (const [textId, group] of groups) {
    const card = node("article", "notice");
    card.append(node("p", "notice-body", state.data.texts[textId]));
    const modes = [...group.modes].sort().map(modeName).join(" · ");
    const labels = [...group.labels].sort().join(" · ");
    card.append(node("p", "notice-meta", `${modes} — ${labels}`));
    box.append(card);
  }
}

function renderConflict(index) {
  const box = $("conflict-box");
  box.replaceChildren();
  box.hidden = true;

  for (const id of state.station.conflict_ids) {
    const episode = state.data.episodes[id];
    if (index < episode.from_index || index > episode.to_index) continue;
    box.hidden = false;
    box.append(node("p", "eyebrow", "Conflict window"));
    box.append(node("h3", null, `Step-free notices disagree at ${episode.places.join(", ")}`));
    const stats = `${episode.samples} consecutive samples · ${fmtShort(episode.first_observed)} – ${fmtShort(episode.last_observed)} UTC · ${episode.incomplete_samples} incomplete`;
    box.append(node("p", "conflict-meta", stats));
    for (const notice of episode.notices) {
      box.append(node("blockquote", "conflict-quote", notice));
    }
    box.append(node("p", "notice-meta", `Labels: ${episode.stations.join(" · ")}`));
    box.append(node("p", "conflict-note", "Regex lead from the captured feeds, not travel advice."));
    break;
  }
}

function update() {
  const frames = state.data.frames;
  const frame = frames[state.index];
  $("time-label").textContent = `${fmtShort(frame.at)} UTC · ${state.index + 1}/${frames.length}`;
  $("state-heading").textContent = `${state.station.name} — ${fmtLong(frame.at)}`;
  renderFeeds(frame);
  renderNotices(eventAt(state.station, state.index));
  renderConflict(state.index);
  const marker = $("tl-marker");
  if (marker) {
    marker.style.left = `${((state.index + 0.5) / frames.length) * 100}%`;
  }
}

function togglePlayback() {
  if (state.timer !== null) {
    stopPlayback();
    return;
  }
  if (state.index === state.data.frames.length - 1) {
    setIndex(0);
  }
  $("play-btn").textContent = "Pause";
  state.timer = window.setInterval(() => {
    if (state.index >= state.data.frames.length - 1) {
      stopPlayback();
      return;
    }
    setIndex(state.index + 1);
  }, 450);
}

function wireControls() {
  $("time-slider").max = String(state.data.frames.length - 1);
  $("station-select").addEventListener("change", (event) => {
    const station = state.data.stations.find((item) => item.name === event.target.value);
    if (!station) return;
    stopPlayback();
    state.station = station;
    renderTimeline();
    update();
  });
  $("time-slider").addEventListener("input", (event) => {
    stopPlayback();
    setIndex(Number(event.target.value));
  });
  $("prev-btn").addEventListener("click", () => {
    stopPlayback();
    setIndex(state.index - 1);
  });
  $("next-btn").addEventListener("click", () => {
    stopPlayback();
    setIndex(state.index + 1);
  });
  $("play-btn").addEventListener("click", togglePlayback);
}

async function boot() {
  const response = await fetch("./data.json");
  if (!response.ok) throw new Error(`data.json: HTTP ${response.status}`);
  state.data = await response.json();

  const meta = state.data.meta;
  $("meta-line").textContent = `${meta.snapshots} snapshots · ${fmtShort(meta.first)} → ${fmtShort(meta.last)} UTC · ${meta.missing_snapshots} incomplete`;
  $("coverage").setAttribute(
    "aria-label",
    `Archive snapshot coverage: ${meta.snapshots} snapshots from ${fmtLong(meta.first)} to ${fmtLong(meta.last)}; ${meta.missing_snapshots} with a missing or failed feed`,
  );
  renderCoverage();
  renderStations();
  renderEpisodes();

  state.station = state.data.stations.find((item) => item.name === "Liverpool Street") || state.data.stations[0];
  $("station-select").value = state.station.name;
  const initial = Math.min(94, state.data.frames.length - 1);
  state.index = initial;
  $("time-slider").value = String(initial);
  renderTimeline();
  wireControls();
  update();
}

boot().catch((error) => {
  console.error(error);
  $("meta-line").textContent = "Could not load docs/data.json";
  $("notices").replaceChildren(node("p", "empty", "Serve this folder over HTTP, or open the hosted page on GitHub Pages."));
});
