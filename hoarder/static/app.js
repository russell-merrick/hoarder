const $ = (id) => document.getElementById(id);

const MIME = {
  ".wav": "audio/wav",
  ".aif": "audio/aiff",
  ".aiff": "audio/aiff",
  ".flac": "audio/flac",
  ".mp3": "audio/mpeg",
  ".ogg": "audio/ogg",
  ".opus": "audio/ogg",
};

const PAGE = 1000;
let sortBy = "shuffle";
let sortDir = "asc";
const sessionSeed = Math.floor(Math.random() * 2147483646) + 1;
const LEN_MAX = 1000;
const SEC_HI = 120;
const ROOTS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
const BPM_MIN = 40;
const BPM_MAX = 250;
const FLAT = { Db: "C#", Eb: "D#", Gb: "F#", Ab: "G#", Bb: "A#" };

const ROLE_GROUPS = [
  [
    ["kick", "Kick"],
    ["hat", "Hat"],
    ["snare", "Snare"],
    ["clap", "Clap"],
    ["shaker", "Shaker"],
    ["tom", "Tom"],
    ["cymbal", "Cymbal"],
    ["perc", "Perc"],
  ],
  [
    ["bass", "Bass"],
    ["808", "808"],
    ["lead", "Lead"],
    ["pluck", "Pluck"],
    ["pad", "Pad"],
    ["stab", "Stab"],
    ["arp", "Arp"],
    ["synth", "Synth"],
    ["keys", "Keys"],
    ["guitar", "Guitar"],
  ],
  [
    ["vocals", "Vocals"],
    ["chops", "Chops"],
  ],
  [
    ["fx", "FX"],
    ["riser", "Riser"],
    ["build", "Build"],
    ["noise", "White noise"],
  ],
  [["loop", "Loop"]],
];

const ROLE_LABEL = Object.fromEntries(ROLE_GROUPS.flat());
const selectedRoles = new Set();
const excludedRoles = new Set();

const GENRE_GROUPS = [
  [
    ["techno", "Techno"],
    ["trance", "Trance"],
    ["house", "House"],
    ["dnb", "Drum & Bass"],
    ["dubstep", "Dubstep"],
    ["phonk", "Phonk"],
    ["eurodance", "Eurodance"],
    ["hardstyle", "Hardstyle"],
    ["garage", "Garage"],
  ],
  [
    ["trap", "Trap"],
    ["pop", "Pop"],
    ["hiphop", "Hip hop"],
    ["ambient", "Ambient"],
    ["disco", "Disco"],
  ],
];

const GENRE_LABEL = Object.fromEntries(GENRE_GROUPS.flat());
const selectedGenres = new Set();
let favoritesOnly = false;
let currentKind = "";
let cratesList = [];
let activeCrateId = null;
let crateItemIds = new Set();
let crateItems = [];
let currentStretch = 1;
let decodeCtx = null;

const audio = $("audio");
const wave = $("wave");
let offset = 0;
let total = 0;
let catalogTotal = 0;
let matchTotal = null;
let pageItems = [];
let scanning = false;
let current = null;
let peaks = null;
let listToken = 0;
let blobUrl = null;
let loadToken = 0;
const fileCache = new Map();
const inflight = new Map();

function mimeFor(ext) {
  return MIME[ext] || "application/octet-stream";
}

function rootName(key) {
  const match = /^([A-G])([#b])?/.exec(key || "");
  if (!match) return "";
  if (match[2] === "b") return FLAT[match[1] + "b"] || "";
  return match[1] + (match[2] || "");
}

function isMinor(key) {
  return /m$/.test(key || "");
}

function semitonesBetween(from, to) {
  let start = ROOTS.indexOf(rootName(from));
  const end = ROOTS.indexOf(rootName(to));
  if (start < 0 || end < 0) return 0;
  // Relative keys share their notes: an A minor loop in C major does not move.
  // A key with no mode counts as major.
  if (isMinor(from) && !isMinor(to)) start += 3;
  else if (isMinor(to) && !isMinor(from)) start -= 3;
  let delta = (end - start) % 12;
  if (delta < 0) delta += 12;
  if (delta > 6) delta -= 12;
  return delta;
}

function targetKey() {
  return $("target-key").value;
}

function fillKeys(select) {
  for (const [label, suffix] of [["Major", ""], ["Minor", "m"]]) {
    const group = document.createElement("optgroup");
    group.label = label;
    for (const root of ROOTS) {
      const option = document.createElement("option");
      option.value = `${root}${suffix}`;
      option.textContent = `${root}${suffix}`;
      group.append(option);
    }
    select.append(group);
  }
}

function shiftOf(sample) {
  if (!sample || !sample.key || !targetKey()) return 0;
  return semitonesBetween(sample.key, targetKey());
}

let project = { running: false, bpm: null, name: "" };
let link = { connected: false, armed: false, bpm: null, host: "" };
let linkedOn = false;
let linkLoop = false;
let linkClip = { loop: false, beats: 0, bpm: 0, repeat: "" };
let linkFreeAt = 0;
let linkCoast = null;
let linkedAudible = false;
let sawTransport = false;
let pausedByHost = false;
let linkWatching = false;
let hostFix = { ppq: 0, bpm: 0, playing: false, meter: [4, 4], at: 0, age: 0 };

function isPlaying() {
  if (linkedOn) return linkedAudible;
  return !audio.paused;
}

function meterNum() {
  const meter = link.meter || hostFix.meter;
  const num = Array.isArray(meter) ? Number(meter[0]) : 4;
  return num >= 1 && num <= 32 ? num : 4;
}

function renderBody(sample) {
  return {
    semitones: shiftOf(sample) || 0,
    bpm: project.bpm,
    stretch: currentStretch,
    repeat: $("repeat").value || null,
    meter: meterNum(),
  };
}

function paintLink() {
  const button = $("link");
  const on = Boolean(link.connected);
  button.classList.toggle("on", on);
  button.disabled = !on;
  button.title = on ? "Plugin connected" : "No plugin connected";
}

function matchQuery(sample) {
  const params = new URLSearchParams();
  const shift = shiftOf(sample);
  if (shift) params.set("semitones", String(shift));
  if (project.bpm && sample.bpm) params.set("bpm", String(project.bpm));
  if (currentStretch !== 1) params.set("stretch", String(currentStretch));
  const text = params.toString();
  return text ? `?${text}` : "";
}

function pitchedLabel(sample) {
  if (!sample) return "No sample selected";
  let label = sample.name;
  const target = targetKey();
  if (target && sample.key) {
    const shift = semitonesBetween(sample.key, target);
    if (!shift) label = `${label} → ${target}`;
    else {
      const sign = shift > 0 ? `+${shift}` : String(shift);
      label = `${label} → ${target} (${sign})`;
    }
  }
  if (project.bpm && sample.bpm) label = `${label} · ${Math.round(project.bpm)} BPM`;
  if (currentStretch === 0.5) label = `${label} · ½×`;
  else if (currentStretch === 2) label = `${label} · 2×`;
  return label;
}

function applyPitch() {
  audio.preservesPitch = true;
  audio.mozPreservesPitch = true;
  audio.playbackRate = 1;
}

function safeName(name) {
  return (name || "sample").replace(/[:\\/\r\n"]/g, " ").trim() || "sample";
}

function fmtDur(seconds) {
  if (seconds == null || Number.isNaN(seconds)) return "—";
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const mins = Math.floor(seconds / 60);
  const secs = Math.floor(seconds % 60);
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

function fmtClock(seconds) {
  if (!Number.isFinite(seconds)) return "0:00";
  const mins = Math.floor(seconds / 60);
  const secs = Math.floor(seconds % 60);
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

function folderText(sample) {
  const folder = (sample.folder || sample.pack || "").replace(/[\\/]/g, " / ");
  return folder;
}

function roleChip(id) {
  return document.querySelector(`#roles .chip[data-id="${CSS.escape(id)}"]`);
}

function paintRole(id) {
  const button = roleChip(id);
  if (!button) return;
  const on = selectedRoles.has(id);
  const exc = excludedRoles.has(id);
  button.classList.toggle("on", on);
  button.classList.toggle("exclude", exc);
  button.setAttribute("aria-pressed", on || exc ? "true" : "false");
  const wrap = button.closest(".chip-wrap");
  if (wrap) {
    wrap.classList.toggle("excluded", exc);
    const minus = wrap.querySelector(".chip-minus");
    if (minus) {
      minus.classList.toggle("on", exc);
      minus.setAttribute("aria-pressed", exc ? "true" : "false");
      minus.title = exc ? `Stop excluding ${ROLE_LABEL[id] || id}` : `Exclude ${ROLE_LABEL[id] || id}`;
    }
  }
}

function toggleRole(id) {
  if (excludedRoles.has(id)) {
    excludedRoles.delete(id);
  } else if (selectedRoles.has(id)) {
    selectedRoles.delete(id);
  } else {
    selectedRoles.add(id);
  }
  paintRole(id);
  offset = 0;
  refreshList();
}

function toggleExcludeRole(id) {
  if (excludedRoles.has(id)) {
    excludedRoles.delete(id);
  } else {
    selectedRoles.delete(id);
    excludedRoles.add(id);
  }
  paintRole(id);
  offset = 0;
  refreshList();
}

function toggleGenreTag(id) {
  if (selectedGenres.has(id)) selectedGenres.delete(id);
  else selectedGenres.add(id);
  paintGenreChecks();
  paintGenreButton();
  offset = 0;
  refreshList();
}

function filterTag(id, label, kind) {
  const tag = document.createElement("button");
  tag.type = "button";
  tag.className = kind === "genre" ? "tag genre" : "tag";
  tag.textContent = label;
  const on = kind === "genre" ? selectedGenres.has(id) : selectedRoles.has(id);
  tag.classList.toggle("on", on);
  tag.addEventListener("click", (event) => {
    event.stopPropagation();
    if (kind === "genre") toggleGenreTag(id);
    else toggleRole(id);
  });
  return tag;
}

function fillMeta(meta, sample) {
  meta.replaceChildren();
  const tags = document.createElement("span");
  tags.className = "meta-tags";
  paintTags(tags, sample);
  const add = document.createElement("button");
  add.type = "button";
  add.className = "tag-add";
  add.textContent = "+";
  add.setAttribute("aria-label", "Edit tags");
  add.addEventListener("click", (event) => {
    event.stopPropagation();
    openTagEditor(sample, add);
  });
  const path = document.createElement("span");
  path.className = "meta-path";
  path.textContent = folderText(sample);
  meta.append(tags, add, path);
}

function paintTags(tags, sample) {
  tags.replaceChildren();
  for (const id of Array.isArray(sample.roles) ? sample.roles : []) {
    if (ROLE_LABEL[id]) tags.append(filterTag(id, ROLE_LABEL[id], "role"));
  }
  for (const id of Array.isArray(sample.genres) ? sample.genres : []) {
    if (GENRE_LABEL[id]) tags.append(filterTag(id, GENRE_LABEL[id], "genre"));
  }
}

function paintRowTags(sample) {
  const li = document.querySelector(`.hit[data-id="${CSS.escape(String(sample.id))}"]`);
  const tags = li && li.querySelector(".meta-tags");
  if (tags) paintTags(tags, sample);
}

let tagSample = null;
let tagWrite = Promise.resolve();
let tagGen = 0;

const picks = [];

function closePicks() {
  for (const pick of picks) {
    pick.panel.hidden = true;
    pick.button.setAttribute("aria-expanded", "false");
  }
}

function mountPick(select) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn ghost pick-btn";
  button.id = `${select.id}-btn`;
  button.setAttribute("aria-haspopup", "listbox");
  button.setAttribute("aria-expanded", "false");
  const panel = document.createElement("div");
  panel.className = "menu-panel pick-panel";
  panel.id = `${select.id}-panel`;
  panel.hidden = true;
  panel.setAttribute("role", "listbox");
  select.classList.add("pick-native");
  select.hidden = true;
  const wrap = document.createElement("span");
  wrap.className = "pick";
  select.before(wrap);
  wrap.append(button, panel, select);
  const insideSettings = Boolean(select.closest("#settings-menu"));

  function paint() {
    const chosen = select.selectedOptions[0];
    button.textContent = chosen ? chosen.textContent : "";
    panel.replaceChildren();
    const addOption = (option) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "pick-item";
      row.textContent = option.textContent;
      row.setAttribute("role", "option");
      if (option.selected) row.classList.add("on");
      row.addEventListener("click", (event) => {
        event.stopPropagation();
        select.value = option.value;
        select.dispatchEvent(new Event("change", { bubbles: true }));
        panel.hidden = true;
        button.setAttribute("aria-expanded", "false");
        paint();
      });
      panel.append(row);
    };
    for (const child of select.children) {
      if (child.tagName === "OPTGROUP") {
        const head = document.createElement("div");
        head.className = "pick-group";
        head.textContent = child.label;
        panel.append(head);
        for (const option of child.children) addOption(option);
      } else if (child.tagName === "OPTION") {
        addOption(child);
      }
    }
  }

  button.addEventListener("click", (event) => {
    event.stopPropagation();
    const willOpen = panel.hidden;
    closePicks();
    if (!insideSettings) {
      for (const id of ["settings-menu", "help-menu", "genre-panel"]) {
        const other = $(id);
        if (other) other.hidden = true;
      }
      for (const id of ["settings", "help", "genre-btn"]) {
        const other = $(id);
        if (other) other.setAttribute("aria-expanded", "false");
      }
      closeFileMenu();
      closeTagEditor();
    }
    if (!willOpen) return;
    panel.hidden = false;
    button.setAttribute("aria-expanded", "true");
    panel.style.top = "";
    panel.style.bottom = "";
    const rect = panel.getBoundingClientRect();
    if (rect.bottom > window.innerHeight - 8) {
      panel.style.top = "auto";
      panel.style.bottom = "calc(100% + 6px)";
    }
  });
  panel.addEventListener("click", (event) => event.stopPropagation());
  picks.push({ button, panel });
  paint();
}

function hideMenus() {
  for (const id of ["settings-menu", "help-menu", "genre-panel", "file-menu"]) {
    const panel = $(id);
    if (panel) panel.hidden = true;
  }
  for (const id of ["settings", "help", "genre-btn"]) {
    const button = $(id);
    if (button) button.setAttribute("aria-expanded", "false");
  }
  closePicks();
  menuSample = null;
  menuFolder = null;
}

function openTagEditor(sample, anchor) {
  const editor = $("tag-editor");
  const same = tagSample && tagSample.id === sample.id && !editor.hidden;
  hideMenus();
  if (same) {
    closeTagEditor();
    return;
  }
  tagSample = sample;
  for (const input of editor.querySelectorAll("input")) {
    const list = input.dataset.kind === "genre" ? sample.genres : sample.roles;
    input.checked = Array.isArray(list) && list.includes(input.value);
  }
  editor.hidden = false;
  anchor.classList.add("on");
  const rect = anchor.getBoundingClientRect();
  editor.style.left = `${Math.max(8, rect.left)}px`;
  editor.style.top = `${rect.bottom + 6}px`;
  const box = editor.getBoundingClientRect();
  if (box.right > window.innerWidth - 8) {
    editor.style.left = `${Math.max(8, window.innerWidth - box.width - 8)}px`;
  }
  if (box.bottom > window.innerHeight - 8) {
    editor.style.top = `${Math.max(8, rect.top - box.height - 6)}px`;
  }
}

function closeTagEditor() {
  tagSample = null;
  $("tag-editor").hidden = true;
  for (const button of document.querySelectorAll(".tag-add.on")) button.classList.remove("on");
}

function stillMatches(sample) {
  for (const id of selectedRoles) {
    if (!sample.roles.includes(id)) return false;
  }
  for (const id of excludedRoles) {
    if (sample.roles.includes(id)) return false;
  }
  for (const id of selectedGenres) {
    if (!sample.genres.includes(id)) return false;
  }
  return true;
}

function onTagChange() {
  const sample = tagSample;
  if (!sample) return;
  const gen = ++tagGen;
  const roles = [...$("tag-editor").querySelectorAll('input[data-kind="role"]:checked')].map((input) => input.value);
  const genres = [...$("tag-editor").querySelectorAll('input[data-kind="genre"]:checked')].map((input) => input.value);
  sample.roles = roles;
  sample.genres = genres;
  paintRowTags(sample);
  const id = sample.id;
  tagWrite = tagWrite.then(async () => {
    const response = await fetch(`/api/samples/${id}/tags`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ roles, genres }),
    });
    if (gen !== tagGen) return;
    if (!response.ok) {
      closeTagEditor();
      refreshList();
      return;
    }
    const body = await response.json();
    if (gen !== tagGen) return;
    sample.roles = body.roles;
    sample.genres = body.genres;
    const li = document.querySelector(`.hit[data-id="${CSS.escape(String(id))}"]`);
    if (li) li.dataset.savedTags = `${body.roles.join(",")}|${body.genres.join(",")}`;
    if (tagSample && tagSample.id === id) {
      paintRowTags(sample);
      if (!stillMatches(sample)) {
        closeTagEditor();
        offset = 0;
        refreshList();
      }
    }
  }).catch(() => {
    closeTagEditor();
    refreshList();
  });
}

function tagCheck(id, label, kind) {
  const row = document.createElement("label");
  row.className = kind === "genre" ? "check genre" : "check role";
  const input = document.createElement("input");
  input.type = "checkbox";
  input.value = id;
  input.dataset.kind = kind;
  input.addEventListener("change", () => onTagChange());
  row.append(input, document.createTextNode(label));
  return row;
}

function fillTagEditor() {
  const roles = $("tag-editor-roles");
  const genres = $("tag-editor-genres");
  roles.replaceChildren();
  genres.replaceChildren();
  for (const [id, label] of ROLE_GROUPS.flat()) roles.append(tagCheck(id, label, "role"));
  for (const [id, label] of GENRE_GROUPS.flat()) genres.append(tagCheck(id, label, "genre"));
}

function filterParams() {
  const query = new URLSearchParams();
  const q = $("q").value.trim();
  if (q) query.set("q", q);
  const roles = ROLE_GROUPS.flat()
    .map(([id]) => id)
    .filter((id) => selectedRoles.has(id));
  if (roles.length) query.set("roles", roles.join(","));
  const exRoles = ROLE_GROUPS.flat()
    .map(([id]) => id)
    .filter((id) => excludedRoles.has(id));
  if (exRoles.length) query.set("exclude_roles", exRoles.join(","));
  const genres = GENRE_GROUPS.flat()
    .map(([id]) => id)
    .filter((id) => selectedGenres.has(id));
  if (genres.length) query.set("genres", genres.join(","));
  const bounds = lengthBounds();
  if (bounds.min != null) query.set("min_sec", String(bounds.min));
  if (bounds.max != null) query.set("max_sec", String(bounds.max));
  const tempo = tempoBounds();
  if (tempo.min != null) query.set("min_bpm", String(tempo.min));
  if (tempo.max != null) query.set("max_bpm", String(tempo.max));
  if ($("key-filter").value) query.set("key", $("key-filter").value);
  if ($("hide-dupes").checked) query.set("unique", "1");
  if (favoritesOnly) query.set("favorite", "1");
  if (currentKind) query.set("kind", currentKind);
  return query;
}

function params() {
  const query = filterParams();
  query.set("sort", sortBy);
  query.set("direction", sortDir);
  if (sortBy === "shuffle") query.set("seed", String(sessionSeed));
  query.set("limit", String(PAGE));
  query.set("offset", String(offset));
  return query;
}

function posToSec(pos) {
  if (pos <= 0) return 0;
  const t = pos / LEN_MAX;
  return 0.05 * Math.pow(SEC_HI / 0.05, t);
}

function roundSec(seconds) {
  if (seconds < 1) return Math.round(seconds * 100) / 100;
  if (seconds < 10) return Math.round(seconds * 10) / 10;
  return Math.round(seconds);
}

function fmtLen(seconds) {
  if (seconds < 10) return `${seconds.toFixed(1)}s`;
  return `${Math.round(seconds)}s`;
}

function lengthBounds() {
  const minPos = Number($("len-min").value);
  const maxPos = Number($("len-max").value);
  return {
    min: minPos <= 0 ? null : roundSec(posToSec(minPos)),
    max: maxPos >= LEN_MAX ? null : roundSec(posToSec(maxPos)),
  };
}

function paintLength() {
  const minPos = Number($("len-min").value);
  const maxPos = Number($("len-max").value);
  const fill = $("length-fill");
  const span = Math.max(0, maxPos - minPos) / LEN_MAX;
  fill.style.left = `calc(6px + (100% - 12px) * ${minPos / LEN_MAX})`;
  fill.style.width = `calc((100% - 12px) * ${span})`;
  const { min, max } = lengthBounds();
  const label = $("length-label");
  if (min == null && max == null) label.textContent = "Any length";
  else if (min == null) label.textContent = `≤ ${fmtLen(max)}`;
  else if (max == null) label.textContent = `≥ ${fmtLen(min)}`;
  else label.textContent = `${fmtLen(min)} – ${fmtLen(max)}`;
}

// The last 5% of the bar is the open end: no minimum, or no maximum.
const LEN_SNAP = 0.05;

function snapLength(pos) {
  if (pos <= LEN_MAX * LEN_SNAP) return 0;
  if (pos >= LEN_MAX * (1 - LEN_SNAP)) return LEN_MAX;
  return pos;
}

function onLengthInput(which) {
  const minEl = $("len-min");
  const maxEl = $("len-max");
  let min = Number(minEl.value);
  let max = Number(maxEl.value);
  if (which === "min") min = snapLength(min);
  else max = snapLength(max);
  minEl.value = String(min);
  maxEl.value = String(max);
  if (max - min < 1) {
    if (which === "min") minEl.value = String(Math.max(0, max - 1));
    else maxEl.value = String(Math.min(LEN_MAX, min + 1));
  }
  paintLength();
  scheduleList();
}

function lengthPos(event, range) {
  const rect = range.getBoundingClientRect();
  const ratio = (event.clientX - rect.left - 6) / Math.max(1, rect.width - 12);
  return snapLength(Math.round(Math.min(LEN_MAX, Math.max(0, ratio * LEN_MAX))));
}

function lengthTarget(pos) {
  const min = Number($("len-min").value);
  const max = Number($("len-max").value);
  if (pos <= min) return "min";
  if (pos >= max) return "max";
  return pos - min <= max - pos ? "min" : "max";
}

function setLength(which, pos) {
  $(which === "min" ? "len-min" : "len-max").value = String(pos);
  $("len-min").style.zIndex = which === "min" ? "2" : "1";
  $("len-max").style.zIndex = which === "max" ? "2" : "1";
  onLengthInput(which);
}

const BPM_SPAN = BPM_MAX - BPM_MIN;

function tempoBounds() {
  const min = Number($("bpm-min").value);
  const max = Number($("bpm-max").value);
  return {
    min: min <= BPM_MIN && max > BPM_MIN ? null : min,
    max: max >= BPM_MAX && min < BPM_MAX ? null : max,
  };
}

function paintTempo() {
  const min = Number($("bpm-min").value);
  const max = Number($("bpm-max").value);
  const fill = $("tempo-fill");
  const span = Math.max(0, max - min) / BPM_SPAN;
  fill.style.left = `calc(6px + (100% - 12px) * ${(min - BPM_MIN) / BPM_SPAN})`;
  fill.style.width = `calc((100% - 12px) * ${span})`;
  const bounds = tempoBounds();
  const label = $("tempo-label");
  if (bounds.min == null && bounds.max == null) label.textContent = "Any tempo";
  else if (bounds.min == null) label.textContent = `≤ ${bounds.max}`;
  else if (bounds.max == null) label.textContent = `≥ ${bounds.min}`;
  else if (bounds.min === bounds.max) label.textContent = `${bounds.min} BPM`;
  else label.textContent = `${bounds.min} – ${bounds.max}`;
  const exact = $("tempo-exact");
  if (document.activeElement !== exact) {
    exact.value = bounds.min != null && bounds.min === bounds.max ? String(bounds.min) : "";
  }
}

function applyExactTempo() {
  const exact = $("tempo-exact");
  const raw = exact.value.trim();
  if (!raw) {
    const bounds = tempoBounds();
    if (bounds.min != null && bounds.min === bounds.max) {
      $("bpm-min").value = String(BPM_MIN);
      $("bpm-max").value = String(BPM_MAX);
      paintTempo();
      scheduleList();
    }
    return;
  }
  const value = Math.round(Number(raw));
  if (!Number.isFinite(value)) return;
  const bpm = Math.min(BPM_MAX, Math.max(BPM_MIN, value));
  $("bpm-min").value = String(bpm);
  $("bpm-max").value = String(bpm);
  exact.value = String(bpm);
  paintTempo();
  scheduleList();
}

function onTempoInput(which) {
  const minEl = $("bpm-min");
  const maxEl = $("bpm-max");
  const min = Number(minEl.value);
  const max = Number(maxEl.value);
  if (min > max) {
    if (which === "min") maxEl.value = String(min);
    else minEl.value = String(max);
  }
  paintTempo();
  scheduleList();
}

function tempoPos(event, range) {
  const rect = range.getBoundingClientRect();
  const ratio = (event.clientX - rect.left - 6) / Math.max(1, rect.width - 12);
  return Math.round(Math.min(BPM_MAX, Math.max(BPM_MIN, BPM_MIN + ratio * BPM_SPAN)));
}

function tempoTarget(pos) {
  const min = Number($("bpm-min").value);
  const max = Number($("bpm-max").value);
  if (pos <= min) return "min";
  if (pos >= max) return "max";
  return pos - min <= max - pos ? "min" : "max";
}

function setTempo(which, pos) {
  $(which === "min" ? "bpm-min" : "bpm-max").value = String(pos);
  $("bpm-min").style.zIndex = which === "min" ? "2" : "1";
  $("bpm-max").style.zIndex = which === "max" ? "2" : "1";
  onTempoInput(which);
}

function bindRange(id, posOf, targetOf, apply) {
  const range = $(id);
  range.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || event.target.closest("input")) return;
    const which = targetOf(posOf(event, range));
    const move = (ev) => apply(which, posOf(ev, range));
    move(event);
    range.setPointerCapture(event.pointerId);
    const end = () => {
      range.removeEventListener("pointermove", move);
      range.removeEventListener("pointerup", end);
      range.removeEventListener("pointercancel", end);
    };
    range.addEventListener("pointermove", move);
    range.addEventListener("pointerup", end);
    range.addEventListener("pointercancel", end);
  });
}

function renderRoles() {
  const box = $("roles");
  box.replaceChildren();
  for (const group of ROLE_GROUPS) {
    const wrap = document.createElement("div");
    wrap.className = "sounds-group";
    for (const [id, label] of group) {
      const holder = document.createElement("span");
      holder.className = "chip-wrap";

      const minus = document.createElement("button");
      minus.type = "button";
      minus.className = "chip-minus";
      minus.textContent = "−";
      minus.title = `Exclude ${label}`;
      minus.setAttribute("aria-label", `Exclude ${label}`);
      minus.setAttribute("aria-pressed", "false");
      minus.addEventListener("click", (event) => {
        event.stopPropagation();
        toggleExcludeRole(id);
      });

      const button = document.createElement("button");
      button.type = "button";
      button.className = "chip";
      button.dataset.id = id;
      button.textContent = label;
      button.setAttribute("aria-pressed", "false");
      button.addEventListener("click", () => toggleRole(id));

      holder.append(minus, button);
      wrap.append(holder);
    }
    box.append(wrap);
  }
}

function paintGenreButton() {
  const button = $("genre-btn");
  const picked = GENRE_GROUPS.flat()
    .map(([id]) => id)
    .filter((id) => selectedGenres.has(id));
  button.classList.toggle("on", picked.length > 0);
  if (picked.length === 0) button.textContent = "Any";
  else if (picked.length === 1) button.textContent = GENRE_LABEL[picked[0]] || picked[0];
  else button.textContent = `${picked.length} selected`;
}

function paintGenreChecks() {
  for (const input of document.querySelectorAll("#genre-panel input")) {
    input.checked = selectedGenres.has(input.value);
  }
}

function renderGenres() {
  const box = $("genre-panel");
  box.replaceChildren();
  for (const [id, label] of GENRE_GROUPS.flat()) {
    const row = document.createElement("label");
    row.className = "check";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = id;
    input.checked = selectedGenres.has(id);
    input.addEventListener("change", () => {
      if (input.checked) selectedGenres.add(id);
      else selectedGenres.delete(id);
      paintGenreButton();
      offset = 0;
      refreshList();
    });
    row.append(input, document.createTextNode(label));
    box.append(row);
  }
}

async function refreshProject() {
  try {
    const response = await fetch("/api/project");
    if (!response.ok) return;
    const body = await response.json();
    if (body.link) noteHost(body.link);
    if (link.connected && !link.armed) {
      fetch("/api/link/arm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ on: true }),
      }).catch(() => {});
    }
    paintLink();
    const next = body.bpm ? Math.round(body.bpm) : null;
    const prev = project.bpm ? Math.round(project.bpm) : null;
    project = body;
    const label = $("project-bpm");
    if (body.running && next) {
      label.hidden = false;
      label.textContent = `Live ${next}`;
      label.title = body.name || "";
    } else {
      label.hidden = true;
      label.textContent = "";
    }
    if (next !== prev && current && isPlaying()) play(current);
  } catch (_) {}
}

async function refreshStatus() {
  const response = await fetch("/api/status");
  if (!response.ok) return;
  const body = await response.json();
  scanning = Boolean(body.scanning);
  catalogTotal = ($("hide-dupes").checked ? body.active : body.samples) || 0;
  paintCounts();
  renderHoardTier(body.samples || 0);
  const offline = (body.roots || []).filter((root) => !root.online).map((root) => root.label);
  $("scan-note").textContent = scanning
    ? `Scanning… ${body.seen.toLocaleString()} files`
    : offline.length
      ? `${offline.join(", ")} offline`
      : "";
  $("scan-note").classList.toggle("warn", !scanning && offline.length > 0);
  $("rescan").disabled = scanning;
  const catalogBtn = $("catalog-btn");
  if (catalogBtn) {
    const excludedCount = Number(body.excluded_folders) || 0;
    catalogBtn.classList.toggle("has-excluded", excludedCount > 0);
    catalogBtn.title = excludedCount > 0
      ? `Hoard (${excludedCount} folder${excludedCount === 1 ? "" : "s"} excluded)`
      : "Hoard";
  }
  syncResultsBar();
}

async function refreshList() {
  const token = ++listToken;
  const response = await fetch(`/api/samples?${params()}`);
  if (token !== listToken) return;
  if (!response.ok) {
    $("result-count").textContent = "Couldn't load the catalog";
    $("pager").hidden = true;
    syncResultsBar();
    return;
  }
  const body = await response.json();
  if (token !== listToken) return;
  total = body.total;
  drawList(body);
}

function paintSortArrows() {
  for (const button of document.querySelectorAll("#hit-head .col-sort")) {
    const on = button.dataset.sort === sortBy;
    const dir = on ? sortDir : "asc";
    button.classList.toggle("on", on);
    button.classList.toggle("up", dir === "asc");
    button.classList.toggle("down", dir !== "asc");
    button.setAttribute("aria-pressed", on ? "true" : "false");
  }
}

function applySort(sort, direction) {
  if (sortBy === sort && sortDir === direction) return;
  sortBy = sort;
  sortDir = direction;
  offset = 0;
  paintSortArrows();
  refreshList();
}

function drawList(body) {
  closeTagEditor();
  pageItems = body.items;
  const hits = $("hits");
  const pager = $("pager");
  hits.replaceChildren($("hit-head"));
  if (!body.items.length) {
    const empty = document.createElement("li");
    empty.className = "hit-empty";
    empty.textContent = scanning ? "Scanning the library…" : "No samples match these filters.";
    hits.appendChild(empty);
  }
  for (const sample of body.items) {
    hits.appendChild(renderHit(sample));
  }
  hits.appendChild(pager);
  hits.scrollTop = 0;
  const pages = Math.max(1, Math.ceil(body.total / PAGE));
  const onePage = pages <= 1;
  matchTotal = body.total;
  paintCounts();
  $("result-count").textContent = "";
  const page = Math.floor(body.offset / PAGE) + 1;
  $("page").textContent = body.total && !onePage ? `Page ${page} of ${pages}` : "";
  $("pager").hidden = onePage;
  $("prev").disabled = body.offset <= 0;
  $("next").disabled = body.offset + PAGE >= body.total;
  syncResultsBar();
}

function paintCounts() {
  const catalog = catalogTotal.toLocaleString();
  $("counts").textContent = matchTotal == null ? catalog : `${matchTotal.toLocaleString()}/${catalog}`;
}

function syncResultsBar() {
  const hasCount = $("result-count").textContent.trim().length > 0;
  const hasNote = $("scan-note").textContent.trim().length > 0;
  $("results-bar").hidden = !hasCount && !hasNote;
}

function paintRowFavorite(id, on) {
  const li = document.querySelector(`.hit[data-id="${CSS.escape(String(id))}"]`);
  const btn = li && li.querySelector(".hit-fav");
  if (!btn) return;
  btn.classList.toggle("on", Boolean(on));
  btn.textContent = on ? "★" : "☆";
  btn.setAttribute("aria-pressed", on ? "true" : "false");
  btn.title = on ? "Remove favorite (F)" : "Favorite (F)";
}

async function toggleFavorite(sample) {
  if (!sample) return;
  const prev = Boolean(sample.favorite);
  const next = !prev;
  sample.favorite = next;
  if (current && current.id === sample.id) current.favorite = next;
  const listed = pageItems.find((item) => item.id === sample.id);
  if (listed) listed.favorite = next;
  paintRowFavorite(sample.id, next);
  try {
    const response = await fetch(`/api/samples/${sample.id}/favorite`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ favorite: next }),
    });
    if (!response.ok) throw new Error("failed");
    const body = await response.json();
    const saved = Boolean(body.favorite);
    sample.favorite = saved;
    if (current && current.id === sample.id) current.favorite = saved;
    if (listed) listed.favorite = saved;
    paintRowFavorite(sample.id, saved);
    if (favoritesOnly && !saved) {
      offset = 0;
      refreshList();
    }
  } catch (_) {
    sample.favorite = prev;
    if (current && current.id === sample.id) current.favorite = prev;
    if (listed) listed.favorite = prev;
    paintRowFavorite(sample.id, prev);
  }
}

function renderHit(sample) {
  const li = document.createElement("li");
  li.className = "hit" + (current && current.id === sample.id ? " on" : "");
  li.draggable = !nativeDrag;
  li.dataset.id = String(sample.id);
  li.title = sample.path || "";

  const play = document.createElement("button");
  play.type = "button";
  play.className = "hit-play";
  play.textContent = current && current.id === sample.id && isPlaying() ? "■" : "▶";
  play.addEventListener("click", (event) => {
    event.stopPropagation();
    toggle(sample);
  });

  const fav = document.createElement("button");
  fav.type = "button";
  fav.className = "hit-fav" + (sample.favorite ? " on" : "");
  fav.textContent = sample.favorite ? "★" : "☆";
  fav.setAttribute("aria-label", "Favorite");
  fav.setAttribute("aria-pressed", sample.favorite ? "true" : "false");
  fav.title = sample.favorite ? "Remove favorite (F)" : "Favorite (F)";
  fav.addEventListener("click", (event) => {
    event.stopPropagation();
    toggleFavorite(sample);
  });

  const body = document.createElement("div");
  body.className = "hit-body";
  const name = document.createElement("div");
  name.className = "name";
  name.textContent = sample.name;
  if (sample.is_preset) {
    const badge = document.createElement("span");
    badge.className = "preset-badge";
    badge.textContent = "VST";
    name.append(badge);
  }
  const meta = document.createElement("div");
  meta.className = "meta";
  fillMeta(meta, sample);
  body.append(name, meta);

  const bpm = document.createElement("span");
  bpm.className = sample.bpm ? "key" : "key empty";
  bpm.textContent = sample.bpm ? String(Math.round(sample.bpm)) : "—";

  const key = document.createElement("span");
  key.className = sample.key ? "key" : "key empty";
  key.textContent = sample.key || "—";

  const dur = document.createElement("span");
  dur.className = "dur";
  dur.textContent = fmtDur(sample.duration);

  li.append(play, fav, body, bpm, key, dur);
  li.addEventListener("click", () => {
    if (li.dataset.dragged) {
      delete li.dataset.dragged;
      return;
    }
    toggle(sample);
  });
  li.addEventListener("contextmenu", (event) => {
    event.preventDefault();
    event.stopPropagation();
    openFileMenu(sample, event.clientX, event.clientY);
  });
  bindDrag(li, () => sample);
  return li;
}

const isMac = /Mac|Macintosh/i.test(navigator.userAgent);
let menuSample = null;
let menuFolder = null;

function positionFileMenu(x, y) {
  const menu = $("file-menu");
  menu.hidden = false;
  menu.style.left = `${x}px`;
  menu.style.top = `${y}px`;
  const rect = menu.getBoundingClientRect();
  if (rect.right > window.innerWidth - 8) menu.style.left = `${Math.max(8, x - rect.width)}px`;
  if (rect.bottom > window.innerHeight - 8) menu.style.top = `${Math.max(8, y - rect.height)}px`;
}

function openFileMenu(sample, x, y) {
  menuSample = sample;
  menuFolder = null;
  $("open-explorer").textContent = isMac ? "Show in Finder" : "Open in Explorer";
  $("copy-modified").hidden = false;
  const crateMenu = $("menu-crate");
  if (crateMenu) {
    crateMenu.hidden = false;
    crateMenu.textContent = crateItemIds.has(sample.id) ? "Remove from bundle" : "Add to bundle";
  }
  const rerollMenu = $("menu-reroll");
  if (rerollMenu) {
    rerollMenu.hidden = Boolean(sample.is_preset && !sample.is_serum);
  }
  const resampleMenu = $("menu-resample");
  if (resampleMenu) {
    resampleMenu.hidden = Boolean(sample.is_preset && !sample.has_preview);
  }
  positionFileMenu(x, y);
}

function openFolderMenu(rootId, folder, x, y) {
  menuSample = null;
  menuFolder = { root: rootId, folder: folder || "" };
  $("open-explorer").textContent = isMac ? "Open in Finder" : "Open in Explorer";
  $("copy-modified").hidden = true;
  const crateMenu = $("menu-crate");
  if (crateMenu) crateMenu.hidden = true;
  const rerollMenu = $("menu-reroll");
  if (rerollMenu) rerollMenu.hidden = true;
  const resampleMenu = $("menu-resample");
  if (resampleMenu) resampleMenu.hidden = true;
  positionFileMenu(x, y);
}

function closeFileMenu() {
  menuSample = null;
  menuFolder = null;
  $("file-menu").hidden = true;
}

function reveal(sample) {
  fetch(`/api/samples/${sample.id}/reveal`, { method: "POST" }).then((response) => {
    if (!response.ok) $("now-path").textContent = "Couldn't open the folder.";
  }).catch(() => {
    $("now-path").textContent = "Couldn't open the folder.";
  });
}

function revealFolder(rootId, folder) {
  fetch("/api/catalog/reveal", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ root: rootId, folder: folder || "" }),
  }).then((response) => {
    if (!response.ok) $("now-path").textContent = "Couldn't open the folder.";
  }).catch(() => {
    $("now-path").textContent = "Couldn't open the folder.";
  });
}

function copyModified(sample) {
  fetch(`/api/samples/${sample.id}/copy`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(renderBody(sample)),
  }).then((response) => {
    $("now-path").textContent = response.ok
      ? "Copied the modified sample."
      : "Couldn't copy the modified sample.";
  }).catch(() => {
    $("now-path").textContent = "Couldn't copy the modified sample.";
  });
}

function remember(id, file) {
  if (fileCache.has(id)) fileCache.delete(id);
  fileCache.set(id, file);
  while (fileCache.size > 6) fileCache.delete(fileCache.keys().next().value);
}

function warm(sample) {
  if (!sample || fileCache.has(sample.id) || inflight.has(sample.id)) return;
  const pending = fetch(`/api/samples/${sample.id}/file`)
    .then((response) => {
      if (!response.ok) throw new Error("missing file");
      return response.blob();
    })
    .then((blob) => {
      remember(sample.id, new File([blob], safeName(sample.name), { type: mimeFor(sample.ext) }));
    })
    .catch(() => {})
    .finally(() => inflight.delete(sample.id));
  inflight.set(sample.id, pending);
}

const REPEAT_NAME = {
  "1/16": "16th",
  "1/8": "8th",
  "1/4": "quarter",
  "1/2": "half-note",
  "1bar": "1bar",
  "2bar": "2bar",
  "4bar": "4bar",
};

function dragFile(sample) {
  if (sample.kind === "preset") {
    return {
      name: safeName(sample.name),
      url: `${location.origin}/api/samples/${sample.id}/file`,
    };
  }
  const body = renderBody(sample);
  const params = new URLSearchParams();
  if (body.semitones) params.set("semitones", String(body.semitones));
  const useBpm = body.bpm && (sample.bpm || body.repeat);
  if (useBpm) params.set("bpm", String(body.bpm));
  if (body.stretch !== 1) params.set("stretch", String(body.stretch));
  if (body.repeat) {
    params.set("repeat", body.repeat);
    if (body.meter && body.meter !== 4) params.set("meter", String(body.meter));
  }
  const query = params.toString();
  if (query) {
    const stem = safeName(sample.name).replace(/\.[^.]+$/i, "");
    const bits = [stem];
    if (body.semitones && targetKey()) bits.push(targetKey());
    if (body.bpm && sample.bpm) bits.push(`${Math.round(body.bpm)}bpm`);
    if (body.repeat && REPEAT_NAME[body.repeat]) bits.push(REPEAT_NAME[body.repeat]);
    if (body.stretch === 0.5) bits.push("half");
    else if (body.stretch === 2) bits.push("2x");
    return {
      name: safeName(`${bits.join(" ")}.wav`),
      url: `${location.origin}/api/samples/${sample.id}/file?${query}`,
    };
  }
  return {
    name: safeName(sample.name),
    url: `${location.origin}/api/samples/${sample.id}/file`,
  };
}

const nativeDrag = /Windows/.test(navigator.userAgent);
let dragInFlight = false;
let draggingSample = null;

function isPointInEl(el, x, y) {
  if (!el || el.hidden) return false;
  const rect = el.getBoundingClientRect();
  return x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom;
}

function crateDropTargetAt(x, y) {
  const sidebar = $("crate-sidebar");
  if (isPointInEl(sidebar, x, y)) return sidebar;
  const btn = $("crate-btn");
  if (sidebar && sidebar.hidden && isPointInEl(btn, x, y)) return btn;
  return null;
}

function setCrateDropHighlight(target) {
  $("crate-sidebar").classList.toggle("drop-target", target === $("crate-sidebar"));
  $("crate-btn").classList.toggle("drop-target", target === $("crate-btn"));
}

function showDragGhost(sample, x, y, overCrate) {
  const ghost = $("drag-ghost");
  if (!ghost) return;
  ghost.textContent = overCrate ? `+ Bundle: ${sample.name}` : sample.name;
  ghost.classList.toggle("over-crate", Boolean(overCrate));
  ghost.style.transform = `translate(${Math.round(x + 14)}px, ${Math.round(y + 12)}px)`;
  ghost.hidden = false;
}

function hideDragGhost() {
  const ghost = $("drag-ghost");
  if (ghost) ghost.hidden = true;
}

function startNativeDrag(el, sample) {
  dragInFlight = true;
  el.dataset.dragged = "1";
  $("now-path").textContent = "Hold the drag until the sample is ready…";
  fetch(`/api/samples/${sample.id}/drag`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(renderBody(sample)),
  }).then((response) => response.json().then((body) => ({ ok: response.ok, body }))).then((result) => {
    if (!result.ok) {
      $("now-path").textContent = "Couldn't drag the sample.";
      return;
    }
    $("now-path").textContent = result.body.effect ? "Dropped the sample." : "Drag cancelled.";
  }).catch(() => {
    $("now-path").textContent = "Couldn't drag the sample.";
  }).finally(() => {
    dragInFlight = false;
    setTimeout(() => {
      delete el.dataset.dragged;
    }, 100);
  });
}

function bindDrag(el, getSample) {
  let start = null;
  const finishInWindowDrag = (event, allowDrop) => {
    if (!start) return;
    const active = start;
    start = null;
    if (el.hasPointerCapture(active.pointer)) {
      try { el.releasePointerCapture(active.pointer); } catch (_err) {}
    }
    hideDragGhost();
    setCrateDropHighlight(null);
    if (active.active) {
      setTimeout(() => {
        delete el.dataset.dragged;
      }, 100);
      if (allowDrop && event) {
        const target = crateDropTargetAt(event.clientX, event.clientY);
        if (target) {
          addSampleToCrate(active.sample, target === $("crate-btn"));
        }
      }
    }
  };
  el.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || !nativeDrag || dragInFlight) return;
    if (event.target.closest("button")) return;
    const sample = getSample();
    if (!sample) return;
    start = { x: event.clientX, y: event.clientY, sample, pointer: event.pointerId, active: false, sent: false };
    window.addEventListener("pointercancel", () => finishInWindowDrag(null, false), { once: true });
    window.addEventListener("blur", () => finishInWindowDrag(null, false), { once: true });
  });
  el.addEventListener("pointermove", (event) => {
    if (!start || start.sent || dragInFlight || start.pointer !== event.pointerId) return;
    if ((event.buttons & 1) === 0) {
      finishInWindowDrag(event, false);
      return;
    }
    if (!start.active) {
      const dx = event.clientX - start.x;
      const dy = event.clientY - start.y;
      if (dx * dx + dy * dy < 16) return;
      start.active = true;
      el.dataset.dragged = "1";
      try { el.setPointerCapture(event.pointerId); } catch (_err) {}
      const sel = window.getSelection();
      if (sel) sel.removeAllRanges();
    }
    const outside =
      event.clientX <= 2 ||
      event.clientY <= 2 ||
      event.clientX >= window.innerWidth - 2 ||
      event.clientY >= window.innerHeight - 2;
    if (outside) {
      const sample = start.sample;
      start.sent = true;
      if (el.hasPointerCapture(event.pointerId)) {
        try { el.releasePointerCapture(event.pointerId); } catch (_err) {}
      }
      hideDragGhost();
      setCrateDropHighlight(null);
      start = null;
      startNativeDrag(el, sample);
      return;
    }
    const target = crateDropTargetAt(event.clientX, event.clientY);
    setCrateDropHighlight(target);
    showDragGhost(start.sample, event.clientX, event.clientY, Boolean(target));
  });
  el.addEventListener("pointerup", (event) => finishInWindowDrag(event, true));
  el.addEventListener("pointercancel", () => finishInWindowDrag(null, false));
  el.addEventListener("dragstart", (event) => {
    if (nativeDrag) {
      event.preventDefault();
      return;
    }
    const sample = getSample();
    if (!sample) {
      event.preventDefault();
      return;
    }
    draggingSample = sample;
    const drop = dragFile(sample);
    const transfer = event.dataTransfer;
    transfer.clearData();
    transfer.effectAllowed = "copy";
    transfer.setData("application/x-hoarder-sample-id", String(sample.id));
    // Live rejects an in-memory file and a web link. DownloadURL is the file drop it accepts.
    transfer.setData("DownloadURL", `application/octet-stream:${drop.name}:${drop.url}`);
  });
  el.addEventListener("dragend", () => {
    draggingSample = null;
    setCrateDropHighlight(null);
  });
}

function showCurrent(sample) {
  current = sample;
  $("now-name").textContent = pitchedLabel(sample);
  $("now-path").textContent = sample ? sample.path : "";
  $("play").disabled = !sample;
  $("play").textContent = isPlaying() ? "Stop" : "Play";
  const nowResample = $("now-resample");
  if (nowResample) nowResample.disabled = !sample || Boolean(sample.is_preset);
  $("play").classList.toggle("on", isPlaying());
  for (const row of $("hits").querySelectorAll(".hit")) {
    const on = sample && row.title === sample.path;
    row.classList.toggle("on", on);
    const button = row.querySelector(".hit-play");
    if (button) button.textContent = on && isPlaying() ? "■" : "▶";
  }
  for (const row of document.querySelectorAll("#crate-items .crate-row")) {
    const on = sample && row.title === sample.path;
    row.classList.toggle("on", on);
    const button = row.querySelector(".hit-play");
    if (button) button.textContent = on && isPlaying() ? "■" : "▶";
  }
  for (const row of document.querySelectorAll("#catalog-files .catalog-entry.sample")) {
    const on = Boolean(sample && row.dataset.id === String(sample.id));
    row.classList.toggle("playing", on && isPlaying());
    const icon = row.querySelector(".catalog-entry-icon");
    if (icon) icon.textContent = on && isPlaying() ? "■" : "▶";
  }
}

function getDecodeContext() {
  if (!decodeCtx || decodeCtx.state === "closed") {
    decodeCtx = new AudioContext();
  }
  return decodeCtx;
}

async function showWaveform(sample, token) {
  const response = await fetch(`/api/samples/${sample.id}/preview${matchQuery(sample)}`);
  if (token !== loadToken) return false;
  if (!response.ok) {
    $("now-path").textContent = "Can't preview this file. Drag still drops the original.";
    audio.removeAttribute("src");
    peaks = null;
    drawWave();
    placePlayhead();
    return false;
  }
  const type = response.headers.get("content-type") || "audio/wav";
  const bytes = await response.arrayBuffer();
  if (token !== loadToken) return false;
  if (blobUrl) URL.revokeObjectURL(blobUrl);
  blobUrl = URL.createObjectURL(new Blob([bytes], { type }));
  audio.src = blobUrl;
  applyPitch(sample);
  try {
    const decoded = await getDecodeContext().decodeAudioData(bytes.slice(0));
    if (token !== loadToken) return false;
    peaks = peaksFrom(decoded, Math.max(80, Math.floor(wave.clientWidth || 600)));
  } catch (_) {
    peaks = null;
  }
  drawWave();
  placePlayhead();
  return true;
}

async function play(sample) {
  const token = ++loadToken;
  const linked = Boolean(link.connected);
  pausedByHost = false;
  linkedOn = linked;
  if (linked) linkedAudible = true;
  if (linked) {
    audio.pause();
    stopWave();
    watchLink();
  }
  showCurrent(sample);
  warm(sample);
  const sent = linked ? playLinked(sample, token) : Promise.resolve(true);
  const drawn = showWaveform(sample, token);
  const ok = await sent;
  if (token !== loadToken) return;
  if (!ok) {
    linkedOn = false;
    linkedAudible = false;
    showCurrent(sample);
    $("now-path").textContent = "Plugin link didn't take the preview.";
    return;
  }
  const hasWave = await drawn;
  if (token !== loadToken) return;
  if (!hasWave && !linked) return;
  audio.muted = linked;
  audio.loop = false;
  if (linked) {
    armLinkClock();
    startWave();
  } else {
    try {
      await audio.play();
    } catch (_) {
      return;
    }
  }
  showCurrent(sample);
}

async function playLinked(sample, token) {
  const response = await fetch("/api/link/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      id: sample.id,
      semitones: shiftOf(sample) || 0,
      bpm: project.bpm,
      stretch: currentStretch,
      repeat: $("repeat").value || null,
    }),
  });
  if (token !== loadToken) return false;
  if (!response.ok) return false;
  const body = await response.json();
  linkLoop = Boolean(body.loop);
  linkClip = {
    loop: linkLoop,
    beats: Number(body.beats) || 0,
    bpm: Number(body.bpm) || 0,
    repeat: body.repeat || "",
  };
  return true;
}

function stop() {
  if (linkedOn) fetch("/api/link/stop", { method: "POST" }).catch(() => {});
  linkedOn = false;
  linkedAudible = false;
  pausedByHost = false;
  linkLoop = false;
  linkCoast = null;
  audio.loop = false;
  audio.muted = false;
  audio.pause();
  stopWave();
  $("play").textContent = "Play";
  $("play").classList.remove("on");
  showCurrent(current);
}

function noteHost(snap) {
  const playing = Boolean(snap.playing);
  if (linkedOn && linkedAudible && sawTransport && !playing) {
    linkedAudible = false;
    pausedByHost = true;
    linkCoast = null;
    stopWave();
    showCurrent(current);
  } else if (linkedOn && pausedByHost && !sawTransport && playing) {
    pausedByHost = false;
    armLinkClock();
    startWave();
    showCurrent(current);
  }
  sawTransport = playing;
  hostFix = {
    ppq: Number(snap.ppq) || 0,
    bpm: Number(snap.bpm) || 0,
    playing,
    meter: Array.isArray(snap.meter) ? snap.meter : [4, 4],
    at: performance.now(),
    age: Number(snap.age_ms) || 0,
  };
  link = snap;
  paintLink();
  if (window.HoarderStudio) window.HoarderStudio.syncAll();
}

function watchLink() {
  if (linkWatching) return;
  linkWatching = true;
  const tick = async () => {
    if (!linkedOn) {
      linkWatching = false;
      return;
    }
    try {
      const response = await fetch("/api/link");
      if (response.ok && linkedOn) noteHost(await response.json());
    } catch (_) {}
    if (linkedOn) setTimeout(tick, 50);
    else linkWatching = false;
  };
  tick();
}

function armLinkClock() {
  linkedAudible = true;
  linkCoast = null;
  linkFreeAt = performance.now();
  sawTransport = hostFix.playing;
}

function wrapPhase(value, length) {
  if (length <= 0) return 0;
  let phase = value % length;
  if (phase < 0) phase += length;
  return phase;
}

function repeatInterval(rate, meterNum) {
  if (rate === "1/16") return 0.25;
  if (rate === "1/8") return 0.5;
  if (rate === "1/4") return 1;
  if (rate === "1/2") return 2;
  const bars = Math.max(1, Number(meterNum) || 4);
  if (rate === "1bar") return bars;
  if (rate === "2bar") return 2 * bars;
  if (rate === "4bar") return 4 * bars;
  return 0;
}

function linkFileSeconds() {
  if (Number.isFinite(audio.duration) && audio.duration > 0) return audio.duration;
  const bpm = linkClip.bpm || hostFix.bpm;
  if (linkClip.beats > 0 && bpm > 0) return linkClip.beats * 60 / bpm;
  return 0;
}

function hostNow(now) {
  const extra = hostFix.playing && hostFix.bpm
    ? ((hostFix.age + (now - hostFix.at)) / 1000) * hostFix.bpm / 60
    : 0;
  return {
    ppq: hostFix.ppq + extra,
    bpm: hostFix.bpm,
    playing: hostFix.playing,
    meter: hostFix.meter,
  };
}

function linkedRatio(now) {
  if (!linkedAudible) return null;
  const host = hostNow(now);
  const seconds = linkFileSeconds();
  const beats = linkClip.beats;
  const bpm = host.bpm;
  const rendered = linkClip.bpm;
  const tempoHolds = rendered <= 0 || bpm <= 0 || Math.abs(bpm - rendered) < 0.51;
  const interval = repeatInterval(linkClip.repeat, host.meter[0]);
  const repeating = interval > 0 && bpm > 0;
  if (host.playing && repeating) {
    const at = wrapPhase(host.ppq, interval) * 60 / bpm;
    if (seconds <= 0 || at >= seconds) return null;
    return at / seconds;
  }
  if (!host.playing && repeating && seconds > 0) {
    const beatsIn = ((now - linkFreeAt) / 1000) * bpm / 60;
    const at = wrapPhase(beatsIn, interval) * 60 / bpm;
    if (at >= seconds) return null;
    return at / seconds;
  }
  const gridLoop = host.playing && linkClip.loop && beats > 0;
  if (gridLoop && !tempoHolds) {
    if (!linkCoast) {
      linkCoast = { ratio: wrapPhase(host.ppq, beats) / beats, at: now };
    }
    if (seconds <= 0) return linkCoast.ratio;
    return wrapPhase(linkCoast.ratio + (now - linkCoast.at) / 1000 / seconds, 1);
  }
  linkCoast = null;
  if (gridLoop) return wrapPhase(host.ppq, beats) / beats;
  if (seconds <= 0) return 0;
  const elapsed = (now - linkFreeAt) / 1000;
  if (linkClip.loop) return wrapPhase(elapsed / seconds, 1);
  if (elapsed >= seconds) return 1;
  return elapsed / seconds;
}

function scrollToSample(id) {
  const row = document.querySelector(`.hit[data-id="${id}"]`);
  if (row) row.scrollIntoView({ block: "nearest" });
}

async function playNext() {
  if (!pageItems.length) return;
  const index = current ? pageItems.findIndex((sample) => sample.id === current.id) : -1;
  if (index >= 0 && index < pageItems.length - 1) {
    const next = pageItems[index + 1];
    scrollToSample(next.id);
    await play(next);
    return;
  }
  if (index === pageItems.length - 1 && offset + PAGE < total) {
    offset += PAGE;
    await refreshList();
    if (!pageItems.length) return;
    scrollToSample(pageItems[0].id);
    await play(pageItems[0]);
    return;
  }
  if (index === -1) {
    scrollToSample(pageItems[0].id);
    await play(pageItems[0]);
  }
}

async function playPrevious() {
  if (!pageItems.length || !current) return;
  const index = pageItems.findIndex((sample) => sample.id === current.id);
  if (index > 0) {
    const previous = pageItems[index - 1];
    scrollToSample(previous.id);
    await play(previous);
    return;
  }
  if (index === 0 && offset > 0) {
    offset = Math.max(0, offset - PAGE);
    await refreshList();
    if (!pageItems.length) return;
    const previous = pageItems[pageItems.length - 1];
    scrollToSample(previous.id);
    await play(previous);
  }
}

async function playRandom() {
  const query = filterParams();
  if (current) query.set("exclude", String(current.id));
  const response = await fetch(`/api/samples/random?${query}`);
  if (!response.ok) return;
  const body = await response.json();
  if (!body.item) return;
  scrollToSample(body.item.id);
  await play(body.item);
}

function toggle(sample) {
  if (!sample) return;
  if (current && current.id === sample.id && isPlaying()) {
    stop();
    return;
  }
  play(sample).catch((err) => {
    $("now-path").textContent = String(err);
  });
}

function peaksFrom(buffer, bars) {
  const left = buffer.getChannelData(0);
  const right = buffer.numberOfChannels > 1 ? buffer.getChannelData(1) : null;
  const out = new Float32Array(bars);
  const step = Math.max(1, Math.floor(left.length / bars));
  const stride = step > 400 ? 4 : 1;
  for (let i = 0; i < bars; i++) {
    let peak = 0;
    const start = i * step;
    const end = Math.min(left.length, start + step);
    for (let j = start; j < end; j += stride) {
      const value = Math.max(Math.abs(left[j]), right ? Math.abs(right[j]) : 0);
      if (value > peak) peak = value;
    }
    out[i] = peak;
  }
  return out;
}

function drawWave() {
  const ctx = wave.getContext("2d");
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const width = wave.clientWidth || 600;
  const height = wave.clientHeight || 72;
  const bitmapW = Math.floor(width * dpr);
  const bitmapH = Math.floor(height * dpr);
  if (wave.width !== bitmapW || wave.height !== bitmapH) {
    wave.width = bitmapW;
    wave.height = bitmapH;
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const styles = getComputedStyle(document.documentElement);
  ctx.fillStyle = styles.getPropertyValue("--bg-muted").trim() || "#12141a";
  ctx.fillRect(0, 0, width, height);
  ctx.fillStyle = styles.getPropertyValue("--accent").trim() || "#6ee7b7";
  const data = peaks;
  if (data && data.length) {
    const barWidth = width / data.length;
    for (let i = 0; i < data.length; i++) {
      const h = Math.max(1, data[i] * (height - 8));
      ctx.globalAlpha = 0.9;
      ctx.fillRect(i * barWidth, (height - h) / 2, Math.max(1, barWidth - 0.5), h);
    }
  }
  ctx.globalAlpha = 1;
}

let waveRaf = 0;

function placePlayhead() {
  const head = $("playhead");
  if (linkedOn) {
    const ratio = linkedRatio(performance.now());
    const seconds = linkFileSeconds();
    if (ratio == null) {
      head.hidden = true;
      return;
    }
    head.hidden = false;
    const x = Math.round(Math.min(1, Math.max(0, ratio)) * (wave.clientWidth || 0));
    head.style.transform = `translate3d(${x}px,0,0)`;
    if (seconds) {
      const label = `${fmtClock(ratio * seconds)} / ${fmtClock(seconds)}`;
      if ($("now-time").textContent !== label) $("now-time").textContent = label;
    }
    return;
  }
  const ratio = audio.duration ? Math.min(1, Math.max(0, audio.currentTime / audio.duration)) : 0;
  const playing = !audio.paused && !audio.ended;
  if (!playing && ratio <= 0) {
    head.hidden = true;
    return;
  }
  head.hidden = false;
  const x = Math.round(ratio * (wave.clientWidth || 0));
  head.style.transform = `translate3d(${x}px,0,0)`;
  if (audio.duration) {
    const label = `${fmtClock(audio.currentTime)} / ${fmtClock(audio.duration)}`;
    if ($("now-time").textContent !== label) $("now-time").textContent = label;
  }
}

function waveFrame() {
  placePlayhead();
  const running = linkedOn ? linkedAudible : !audio.paused && !audio.ended;
  if (running) waveRaf = requestAnimationFrame(waveFrame);
  else waveRaf = 0;
}

function startWave() {
  if (waveRaf) return;
  waveRaf = requestAnimationFrame(waveFrame);
}

function stopWave() {
  if (waveRaf) cancelAnimationFrame(waveRaf);
  waveRaf = 0;
  placePlayhead();
}

function scheduleList() {
  clearTimeout(scheduleList.timer);
  scheduleList.timer = setTimeout(() => {
    offset = 0;
    refreshList();
  }, 180);
}

function poll() {
  const timer = setInterval(async () => {
    await refreshStatus();
    if (!scanning) {
      clearInterval(timer);
      await refreshList();
    }
  }, 700);
}

const FONT_MIN = 0.8;
const FONT_MAX = 1.6;
const FONT_STEP = 0.1;

function currentFontScale() {
  const raw = Number(getComputedStyle(document.documentElement).getPropertyValue("--font-scale"));
  if (!Number.isFinite(raw)) return 1;
  const stepped = Math.round(raw * 10) / 10;
  return Math.min(FONT_MAX, Math.max(FONT_MIN, stepped));
}

function applyFontScale(scale) {
  const next = Math.min(FONT_MAX, Math.max(FONT_MIN, Math.round(scale * 10) / 10));
  document.documentElement.style.setProperty("--font-scale", String(next));
  try {
    localStorage.setItem("hoarder-font-scale", String(next));
  } catch (_) {}
  $("font-size-label").textContent = `${Math.round(next * 100)}%`;
  $("font-down").disabled = next <= FONT_MIN;
  $("font-up").disabled = next >= FONT_MAX;
  if (window.HoarderStudio) window.HoarderStudio.syncAll();
}

const VOL_KEY = "hoarder-volume";
let lastVolume = 1;

function applyVolume(raw, persist = true) {
  const vol = Math.min(1, Math.max(0, Number.isFinite(raw) ? raw : 1));
  if (vol > 0) lastVolume = vol;
  audio.volume = vol;
  const slider = $("volume");
  if (slider) slider.value = String(vol);
  const mute = $("vol-mute");
  if (mute) {
    const muted = vol <= 0;
    mute.classList.toggle("muted", muted);
    mute.setAttribute("aria-pressed", muted ? "true" : "false");
    mute.title = muted ? "Unmute" : "Mute";
  }
  if (persist) {
    try {
      localStorage.setItem(VOL_KEY, String(vol));
    } catch (_) {}
  }
}

function bind() {
  try {
    $("hide-dupes").checked = localStorage.getItem("hoarder-hide-dupes") !== "0";
  } catch (_) {}

  let savedVol = 1;
  try {
    const raw = localStorage.getItem(VOL_KEY);
    if (raw !== null) {
      const parsed = Number(raw);
      if (Number.isFinite(parsed) && parsed >= 0 && parsed <= 1) savedVol = parsed;
    }
  } catch (_) {}
  applyVolume(savedVol, false);
  $("volume").addEventListener("input", () => applyVolume(Number($("volume").value)));
  $("vol-mute").addEventListener("click", () => {
    if (audio.volume > 0) applyVolume(0);
    else applyVolume(lastVolume > 0 ? lastVolume : 0.8);
  });

  $("fav-filter").addEventListener("click", () => {
    favoritesOnly = !favoritesOnly;
    const btn = $("fav-filter");
    btn.classList.toggle("on", favoritesOnly);
    btn.setAttribute("aria-pressed", favoritesOnly ? "true" : "false");
    offset = 0;
    refreshList();
  });

  $("kind-filter").addEventListener("click", (event) => {
    const btn = event.target.closest("button[data-kind]");
    if (!btn) return;
    currentKind = btn.dataset.kind || "";
    for (const el of $("kind-filter").querySelectorAll("button[data-kind]")) {
      const on = (el.dataset.kind || "") === currentKind;
      el.classList.toggle("on", on);
      el.setAttribute("aria-pressed", on ? "true" : "false");
    }
    offset = 0;
    refreshList();
  });

  $("crate-btn").addEventListener("click", () => setCrateSidebarOpen($("crate-sidebar").hidden));
  $("menu-crate").addEventListener("click", () => {
    const sample = menuSample;
    closeFileMenu();
    if (sample) toggleCrateItem(sample);
  });
  $("menu-reroll").addEventListener("click", () => {
    const sample = menuSample;
    closeFileMenu();
    if (sample && window.HoarderStudio) window.HoarderStudio.sendSampleToReroll(sample);
  });
  $("menu-resample").addEventListener("click", () => {
    const sample = menuSample;
    closeFileMenu();
    if (sample && window.HoarderStudio) window.HoarderStudio.openInResampler(sample);
  });
  $("crate-open-reroll").addEventListener("click", () => {
    if (activeCrateId && window.HoarderStudio) {
      window.HoarderStudio.openBundleInReroll(activeCrateId);
    }
  });
  $("crate-close").addEventListener("click", () => setCrateSidebarOpen(false));
  $("crate-select").addEventListener("change", async () => {
    activeCrateId = Number($("crate-select").value) || null;
    await loadActiveCrateItems();
    renderCrateSidebar();
  });
  $("crate-create").addEventListener("click", () => createNewCrate());
  $("crate-new-name").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      createNewCrate();
    }
  });
  $("crate-delete").addEventListener("click", () => confirmDeleteActiveCrate());
  $("confirm-yes").addEventListener("click", () => resolveConfirm(true));
  $("confirm-no").addEventListener("click", () => resolveConfirm(false));
  $("confirm-modal").addEventListener("click", (event) => {
    if (event.target === $("confirm-modal")) resolveConfirm(false);
  });
  for (const dropEl of [$("crate-sidebar"), $("crate-btn")]) {
    dropEl.addEventListener("dragover", (event) => {
      if (!draggingSample) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
      setCrateDropHighlight(dropEl);
    });
    dropEl.addEventListener("dragleave", (event) => {
      if (!dropEl.contains(event.relatedTarget)) {
        dropEl.classList.remove("drop-target");
      }
    });
    dropEl.addEventListener("drop", (event) => {
      if (!draggingSample) return;
      event.preventDefault();
      const sample = draggingSample;
      draggingSample = null;
      setCrateDropHighlight(null);
      addSampleToCrate(sample, dropEl === $("crate-btn"));
    });
  }
  initCrateSidebar();
  loadCrates();

  $("stretch").addEventListener("click", (event) => {
    const btn = event.target.closest("button[data-stretch]");
    if (!btn) return;
    const next = Number(btn.dataset.stretch);
    if (![0.5, 1, 2].includes(next) || next === currentStretch) return;
    currentStretch = next;
    for (const item of $("stretch").querySelectorAll("button[data-stretch]")) {
      const on = Number(item.dataset.stretch) === currentStretch;
      item.classList.toggle("on", on);
      item.setAttribute("aria-pressed", on ? "true" : "false");
    }
    if (!current) return;
    $("now-name").textContent = pitchedLabel(current);
    if (isPlaying()) play(current);
  });

  applyFontScale(currentFontScale());
  $("font-down").addEventListener("click", () => applyFontScale(currentFontScale() - FONT_STEP));
  $("font-up").addEventListener("click", () => applyFontScale(currentFontScale() + FONT_STEP));

  $("theme").value = document.documentElement.dataset.theme || "dark";
  $("theme").addEventListener("change", () => {
    document.documentElement.dataset.theme = $("theme").value;
    localStorage.setItem("hoarder-theme", $("theme").value);
    drawWave();
    if (window.HoarderStudio) window.HoarderStudio.syncAll();
  });

  paintLength();
  paintTempo();
  bindRange("length-range", lengthPos, lengthTarget, setLength);
  bindRange("tempo-range", tempoPos, tempoTarget, setTempo);
  for (const id of ["len-min", "len-max"]) {
    const which = id === "len-min" ? "min" : "max";
    $(id).addEventListener("pointerdown", () => {
      $("len-min").style.zIndex = which === "min" ? "2" : "1";
      $("len-max").style.zIndex = which === "max" ? "2" : "1";
    });
    $(id).addEventListener("input", () => onLengthInput(which));
  }
  for (const id of ["bpm-min", "bpm-max"]) {
    const which = id === "bpm-min" ? "min" : "max";
    $(id).addEventListener("pointerdown", () => {
      $("bpm-min").style.zIndex = which === "min" ? "2" : "1";
      $("bpm-max").style.zIndex = which === "max" ? "2" : "1";
    });
    $(id).addEventListener("input", () => onTempoInput(which));
  }
  const tempoExact = $("tempo-exact");
  tempoExact.addEventListener("change", () => applyExactTempo());
  tempoExact.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    applyExactTempo();
  });

  renderRoles();
  renderGenres();
  fillTagEditor();
  $("tag-editor").addEventListener("click", (event) => event.stopPropagation());
  $("q").addEventListener("input", () => scheduleList());
  fillKeys($("target-key"));
  fillKeys($("key-filter"));
  mountPick($("repeat"));
  mountPick($("target-key"));
  mountPick($("key-filter"));
  mountPick($("theme"));
  $("key-filter").addEventListener("change", () => {
    offset = 0;
    refreshList();
  });
  paintSortArrows();
  $("hit-head").addEventListener("click", (event) => {
    const button = event.target.closest(".col-sort");
    if (!button) return;
    const next = sortBy === button.dataset.sort && sortDir === "asc" ? "desc" : "asc";
    applySort(button.dataset.sort, next);
  });

  $("target-key").addEventListener("change", () => {
    if (!current) return;
    $("now-name").textContent = pitchedLabel(current);
    if (isPlaying()) play(current);
  });

  const settings = $("settings");
  const menu = $("settings-menu");
  const helpBtn = $("help");
  const helpMenu = $("help-menu");
  const genreBtn = $("genre-btn");
  const genrePanel = $("genre-panel");
  function setMenu(button, panel, open) {
    panel.hidden = !open;
    button.setAttribute("aria-expanded", open ? "true" : "false");
  }
  function closePopups() {
    setMenu(settings, menu, false);
    setMenu(helpBtn, helpMenu, false);
    setMenu(genreBtn, genrePanel, false);
    closePicks();
    closeFileMenu();
    closeTagEditor();
  }
  settings.addEventListener("click", (event) => {
    event.stopPropagation();
    closePicks();
    const open = menu.hidden;
    setMenu(helpBtn, helpMenu, false);
    setMenu(genreBtn, genrePanel, false);
    setMenu(settings, menu, open);
  });
  helpBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    if (event.shiftKey) {
      closePicks();
      setMenu(settings, menu, false);
      setMenu(genreBtn, genrePanel, false);
      setMenu(helpBtn, helpMenu, false);
      $("support").hidden = false;
      return;
    }
    closePicks();
    const open = helpMenu.hidden;
    setMenu(settings, menu, false);
    setMenu(genreBtn, genrePanel, false);
    setMenu(helpBtn, helpMenu, open);
  });
  genreBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    closePicks();
    const open = genrePanel.hidden;
    setMenu(settings, menu, false);
    setMenu(helpBtn, helpMenu, false);
    setMenu(genreBtn, genrePanel, open);
  });
  menu.addEventListener("click", (event) => event.stopPropagation());
  helpMenu.addEventListener("click", (event) => event.stopPropagation());
  genrePanel.addEventListener("click", (event) => event.stopPropagation());
  document.addEventListener("click", () => closePopups());
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    closePopups();
  });
  $("hits").addEventListener("scroll", () => {
    closeFileMenu();
    closeTagEditor();
  });
  $("open-explorer").addEventListener("click", (event) => {
    event.stopPropagation();
    const sample = menuSample;
    const folder = menuFolder;
    closeFileMenu();
    if (sample) reveal(sample);
    else if (folder) revealFolder(folder.root, folder.folder);
  });
  $("copy-modified").addEventListener("click", (event) => {
    event.stopPropagation();
    const sample = menuSample;
    closeFileMenu();
    if (sample) copyModified(sample);
  });
  $("hide-dupes").addEventListener("change", () => {
    try {
      localStorage.setItem("hoarder-hide-dupes", $("hide-dupes").checked ? "1" : "0");
    } catch (_) {}
    offset = 0;
    refreshStatus();
    refreshList();
  });

  $("prev").addEventListener("click", () => {
    offset = Math.max(0, offset - PAGE);
    refreshList();
  });
  $("next").addEventListener("click", () => {
    if (offset + PAGE < total) {
      offset += PAGE;
      refreshList();
    }
  });
  $("rescan").addEventListener("click", async () => {
    const response = await fetch("/api/rescan", { method: "POST" });
    if (response.ok || response.status === 409) {
      scanning = true;
      $("rescan").disabled = true;
      poll();
    }
  });
  $("play").addEventListener("click", () => {
    if (!current) return;
    if (isPlaying()) stop();
    else play(current);
  });
  $("now-resample")?.addEventListener("click", () => {
    if (current && !current.is_preset && window.HoarderStudio) {
      window.HoarderStudio.openInResampler(current);
    }
  });
  $("repeat").addEventListener("change", () => {
    if (link.connected && current && linkedOn) play(current);
  });
  audio.addEventListener("loadedmetadata", () => applyPitch(current));
  audio.addEventListener("playing", () => {
    applyPitch(current);
    startWave();
  });
  audio.addEventListener("pause", () => {
    if (linkedOn) return;
    stopWave();
  });
  audio.addEventListener("ended", () => {
    if (linkedOn) return;
    stop();
  });
  if (typeof ResizeObserver !== "undefined") {
    new ResizeObserver(() => {
      drawWave();
      placePlayhead();
    }).observe(wave.parentElement);
  }

  $("catalog-btn").addEventListener("click", (event) => {
    event.stopPropagation();
    closePopups();
    openCatalog();
  });
  $("catalog-close").addEventListener("click", closeCatalog);
  const addRootBtn = $("catalog-add-root");
  if (addRootBtn) {
    addRootBtn.addEventListener("click", async () => {
      addRootBtn.disabled = true;
      try {
        const pickResp = await fetch("/api/roots/pick", { method: "POST" });
        const pick = await pickResp.json();
        if (!pick.ok || !pick.path) return;
        const addResp = await fetch("/api/roots", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: pick.path }),
        });
        if (!addResp.ok) {
          const err = await addResp.json().catch(() => ({}));
          $("catalog-summary").textContent = err.detail || "Could not add folder";
          return;
        }
        await loadCatalogTree(false);
        refreshStatus();
        refreshList();
      } catch (_) {
        $("catalog-summary").textContent = "Could not open folder picker";
      } finally {
        addRootBtn.disabled = false;
      }
    });
  }
  $("catalog-modal").addEventListener("click", (event) => {
    if (event.target === $("catalog-modal")) closeCatalog();
    else closeFileMenu();
  });
  $("catalog-modal").querySelector(".catalog-dialog").addEventListener("contextmenu", (event) => {
    if (event.target.closest("input, textarea")) return;
    if (!catalogSelected) return;
    event.preventDefault();
    event.stopPropagation();
    openFolderMenu(catalogSelected.root, catalogSelected.folder, event.clientX, event.clientY);
  });
  $("catalog-tree").addEventListener("scroll", closeFileMenu);
  $("catalog-files").addEventListener("scroll", closeFileMenu);
  $("catalog-filter").addEventListener("input", () => {
    catalogFilterText = $("catalog-filter").value.trim();
    clearTimeout(catalogFilterTimer);
    catalogFilterTimer = setTimeout(() => {
      loadCatalogTree();
    }, 180);
  });

  document.addEventListener("keydown", (event) => {
    if (window.HoarderStudio && window.HoarderStudio.activeTab() !== "browse") return;
    if (!$("confirm-modal").hidden) {
      const k = event.key.toLowerCase();
      if (k === "y" || event.key === "Enter") {
        event.preventDefault();
        resolveConfirm(true);
      } else if (k === "n" || event.key === "Escape") {
        event.preventDefault();
        resolveConfirm(false);
      }
      return;
    }
    if (!$("support").hidden) {
      if (event.key === "Escape") {
        event.preventDefault();
        closeSupport();
      }
      return;
    }
    if (!$("catalog-modal").hidden) {
      if (event.key === "Escape") {
        event.preventDefault();
        closeCatalog();
      }
      return;
    }
    const tag = event.target && event.target.tagName;
    const typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
    if (!typing && event.key === "/") {
      event.preventDefault();
      $("q").focus();
      return;
    }
    if (typing) return;
    if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "z") {
      if (crateUndoStack.length) {
        event.preventDefault();
        undoCrateDelete().catch(() => {});
      }
      return;
    }
    if (event.code === "Space") {
      event.preventDefault();
      if (!current || event.repeat) return;
      if (isPlaying()) stop();
      else play(current);
    }
    if (event.code === "ArrowDown" || event.code === "ArrowUp") {
      event.preventDefault();
      if (event.repeat) return;
      const move = event.code === "ArrowDown" ? playNext : playPrevious;
      move().catch((err) => {
        $("now-path").textContent = String(err);
      });
    }
    if (!event.ctrlKey && !event.metaKey && !event.altKey && !event.repeat) {
      if (event.key === "f" || event.key === "F") {
        if (!current) return;
        event.preventDefault();
        toggleFavorite(current);
      } else if (event.key === "r" || event.key === "R") {
        event.preventDefault();
        playRandom().catch((err) => {
          $("now-path").textContent = String(err);
        });
      }
    }
  });
}

const USE_KEY = "hoarder-use-ms";
const SUPPORT_SHOWN_KEY = "hoarder-support-shown";
const SUPPORT_MARKS = [15, 30, 60];
let useMs = 0;
let useMark = performance.now();
let supportShown = new Set();

bind();
watchUse();
refreshProject();
setInterval(() => {
  if (!document.hidden) refreshProject();
}, 2000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refreshProject();
});
refreshStatus()
  .then(() => refreshList())
  .then(() => {
    if (scanning) poll();
  });
drawWave();

function watchUse() {
  try {
    const saved = Number(localStorage.getItem(USE_KEY));
    if (Number.isFinite(saved) && saved > 0) useMs = saved;
    supportShown = new Set(
      String(localStorage.getItem(SUPPORT_SHOWN_KEY) || "")
        .split(",")
        .map((part) => Number(part))
        .filter((mark) => SUPPORT_MARKS.includes(mark))
    );
  } catch (_) {}
  $("support-close").addEventListener("click", closeSupport);
  $("support").addEventListener("click", (event) => {
    if (event.target === $("support")) closeSupport();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) flushUse();
    else useMark = performance.now();
  });
  window.addEventListener("pagehide", flushUse);
  setInterval(flushUse, 1000);
}

function accrueUse() {
  const now = performance.now();
  const delta = now - useMark;
  useMark = now;
  if (document.hidden || delta <= 0 || delta >= 60000) return;
  useMs += delta;
}

function rememberUse() {
  try {
    localStorage.setItem(USE_KEY, String(Math.round(useMs)));
    localStorage.setItem(SUPPORT_SHOWN_KEY, [...supportShown].join(","));
  } catch (_) {}
}

function maybeSupport() {
  if (!$("support").hidden) return;
  const minutes = useMs / 60000;
  for (const mark of SUPPORT_MARKS) {
    if (minutes < mark || supportShown.has(mark)) continue;
    supportShown.add(mark);
    rememberUse();
    $("support").hidden = false;
    return;
  }
}

function flushUse() {
  accrueUse();
  rememberUse();
  maybeSupport();
}

function closeSupport() {
  $("support").hidden = true;
  maybeSupport();
}

function noteUse(ms, shown) {
  useMs = ms;
  useMark = performance.now();
  supportShown = new Set(shown || []);
  rememberUse();
  maybeSupport();
}

let catalogData = null;
let catalogExpanded = new Set();
let catalogSelected = null;
let catalogFilterText = "";
let catalogFilterTimer = 0;
let catalogTreeToken = 0;
let catalogSamplesToken = 0;

function catalogKey(rootId, folder) {
  return `${rootId}\0${folder || ""}`;
}

function findCatalogNode(roots, rootId, folder) {
  for (const root of roots || []) {
    if (root.root !== rootId) continue;
    if (!folder) return root;
    const stack = [...(root.children || [])];
    while (stack.length) {
      const node = stack.pop();
      if (node.folder === folder) return node;
      if (node.children && node.children.length) stack.push(...node.children);
    }
  }
  return null;
}

function expandAncestors(rootId, folder) {
  catalogExpanded.add(catalogKey(rootId, ""));
  if (!folder) return;
  const parts = folder.split("/");
  for (let i = 1; i < parts.length; i++) {
    catalogExpanded.add(catalogKey(rootId, parts.slice(0, i).join("/")));
  }
}

async function openCatalog() {
  $("catalog-modal").hidden = false;
  await loadCatalogTree();
}

function closeCatalog() {
  closeFileMenu();
  $("catalog-modal").hidden = true;
}

async function loadCatalogTree() {
  const token = ++catalogTreeToken;
  const query = catalogFilterText ? `?${new URLSearchParams({ q: catalogFilterText })}` : "";
  let response;
  try {
    response = await fetch(`/api/catalog/tree${query}`);
  } catch (_) {
    if (token !== catalogTreeToken) return;
    $("catalog-summary").textContent = "Couldn't load hoard";
    return;
  }
  if (token !== catalogTreeToken) return;
  if (!response.ok) {
    $("catalog-summary").textContent = response.status === 404
      ? "Couldn't load hoard — restart Hoarder server"
      : "Couldn't load hoard";
    return;
  }
  catalogData = await response.json();
  if (token !== catalogTreeToken) return;
  paintCatalogSummary();
  let selectedNode = catalogSelected
    ? findCatalogNode(catalogData.roots, catalogSelected.root, catalogSelected.folder)
    : null;
  if (!selectedNode && catalogData.roots && catalogData.roots.length) {
    selectedNode = catalogData.roots[0];
    catalogSelected = { root: selectedNode.root, folder: selectedNode.folder };
  }
  renderCatalogTree();
  if (selectedNode) {
    await renderCatalogFiles(selectedNode);
  } else {
    $("catalog-crumb").textContent = catalogFilterText ? "No matches" : "No folders in hoard";
    $("catalog-dir-count").textContent = "";
    $("catalog-files").replaceChildren();
  }
}

function paintCatalogSummary() {
  if (!catalogData) return;
  const inc = (catalogData.included_samples || 0).toLocaleString();
  const exc = (catalogData.excluded_samples || 0).toLocaleString();
  $("catalog-summary").textContent = catalogData.excluded_samples > 0
    ? `${inc} included · ${exc} excluded`
    : `${inc} samples · all folders included`;
}

function renderCatalogTree() {
  const list = $("catalog-tree");
  list.replaceChildren();
  if (!catalogData || !catalogData.roots || !catalogData.roots.length) {
    const empty = document.createElement("li");
    empty.className = "catalog-empty";
    empty.textContent = catalogFilterText ? "No folders or files match that filter." : "No folders indexed yet.";
    list.append(empty);
    return;
  }
  const filtering = Boolean(catalogFilterText);
  const appendNode = (node, depth) => {
    const key = catalogKey(node.root, node.folder);
    const hasChildren = Boolean(node.children && node.children.length);
    const isExpanded = filtering || catalogExpanded.has(key);
    const isSelected = Boolean(
      catalogSelected && catalogSelected.root === node.root && catalogSelected.folder === node.folder
    );

    const li = document.createElement("li");
    li.setAttribute("role", "treeitem");
    li.setAttribute("aria-expanded", hasChildren ? String(isExpanded) : "false");

    const row = document.createElement("div");
    row.className = "tree-row" + (node.excluded ? " excluded" : "") + (isSelected ? " selected" : "");
    row.style.paddingLeft = `${8 + depth * 16}px`;

    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = "tree-toggle" + (hasChildren ? "" : " leaf");
    toggleBtn.textContent = isExpanded ? "▾" : "▸";
    toggleBtn.setAttribute("aria-label", isExpanded ? "Collapse" : "Expand");
    toggleBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      if (catalogExpanded.has(key)) catalogExpanded.delete(key);
      else catalogExpanded.add(key);
      renderCatalogTree();
    });

    const check = document.createElement("input");
    check.type = "checkbox";
    check.className = "tree-check";
    check.checked = !node.excluded;
    check.indeterminate = Boolean(node.partial);
    check.title = node.excluded ? "Include folder in Hoard" : "Exclude folder from Hoard";
    check.addEventListener("click", (event) => event.stopPropagation());
    check.addEventListener("change", () => {
      toggleFolderExclude(node.root, node.folder, !check.checked);
    });

    const name = document.createElement("span");
    name.className = "tree-name";
    name.textContent = node.name;
    name.title = node.folder ? `${node.root}: ${node.folder}` : (node.path || node.name);

    const count = document.createElement("span");
    count.className = "tree-count";
    count.textContent = node.count.toLocaleString();

    row.append(toggleBtn, check, name, count);
    row.addEventListener("click", () => {
      catalogSelected = { root: node.root, folder: node.folder };
      renderCatalogTree();
      renderCatalogFiles(node);
    });
    row.addEventListener("contextmenu", (event) => {
      event.preventDefault();
      event.stopPropagation();
      openFolderMenu(node.root, node.folder, event.clientX, event.clientY);
    });
    li.append(row);
    list.append(li);

    if (hasChildren && isExpanded) {
      for (const child of node.children) appendNode(child, depth + 1);
    }
  };
  for (const root of catalogData.roots) appendNode(root, 0);
  if (!list.children.length) {
    const empty = document.createElement("li");
    empty.className = "catalog-empty";
    empty.textContent = "No folders match that filter.";
    list.append(empty);
  }
}

async function toggleFolderExclude(rootId, folder, excluded) {
  const response = await fetch("/api/catalog/exclude", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ root: rootId, folder: folder || "", excluded: Boolean(excluded) }),
  });
  if (!response.ok) return;
  await loadCatalogTree(false);
  offset = 0;
  refreshStatus();
  refreshList();
}

async function renderCatalogFiles(node) {
  const token = ++catalogSamplesToken;
  const rootNode = (catalogData && catalogData.roots || []).find((r) => r.root === node.root);
  const rootLabel = rootNode ? rootNode.name : node.root;
  $("catalog-crumb").textContent = node.folder ? `${rootLabel} / ${node.folder.replace(/\//g, " / ")}` : rootLabel;
  $("catalog-dir-count").textContent = `${node.count.toLocaleString()} sample${node.count === 1 ? "" : "s"}${node.excluded ? " · excluded" : ""}`;

  const list = $("catalog-files");
  list.replaceChildren();

  for (const child of node.children || []) {
    const li = document.createElement("li");
    li.className = "catalog-entry folder" + (child.excluded ? " excluded" : "");
    const check = document.createElement("input");
    check.type = "checkbox";
    check.className = "tree-check";
    check.checked = !child.excluded;
    check.indeterminate = Boolean(child.partial);
    check.title = child.excluded ? "Include folder in Hoard" : "Exclude folder from Hoard";
    check.addEventListener("click", (event) => event.stopPropagation());
    check.addEventListener("change", () => {
      toggleFolderExclude(child.root, child.folder, !check.checked);
    });
    const icon = document.createElement("span");
    icon.className = "catalog-entry-icon";
    icon.textContent = "▸";
    const name = document.createElement("span");
    name.className = "catalog-entry-name";
    name.textContent = child.name;
    const meta = document.createElement("span");
    meta.className = "catalog-entry-meta";
    meta.textContent = `${child.count.toLocaleString()} files`;
    li.append(check, icon, name, meta);
    li.addEventListener("click", () => {
      expandAncestors(child.root, child.folder);
      catalogExpanded.add(catalogKey(node.root, node.folder));
      catalogSelected = { root: child.root, folder: child.folder };
      renderCatalogTree();
      renderCatalogFiles(child);
    });
    li.addEventListener("contextmenu", (event) => {
      event.preventDefault();
      event.stopPropagation();
      openFolderMenu(child.root, child.folder, event.clientX, event.clientY);
    });
    list.append(li);
  }

  if (node.direct_count > 0) {
    const params = { root: node.root, folder: node.folder || "" };
    if (catalogFilterText) params.q = catalogFilterText;
    const query = new URLSearchParams(params);
    const response = await fetch(`/api/catalog/samples?${query}`);
    if (token !== catalogSamplesToken || !response.ok) return;
    const body = await response.json();
    if (token !== catalogSamplesToken) return;
    for (const sample of body.items || []) {
      const li = document.createElement("li");
      const playing = Boolean(current && current.id === sample.id && isPlaying());
      li.className = "catalog-entry sample" + (node.excluded ? " excluded" : "") + (playing ? " playing" : "");
      li.dataset.id = String(sample.id);
      li.title = sample.path || "";
      const icon = document.createElement("span");
      icon.className = "catalog-entry-icon";
      icon.textContent = playing ? "■" : "▶";
      const name = document.createElement("span");
      name.className = "catalog-entry-name";
      name.textContent = sample.name;
      const meta = document.createElement("span");
      meta.className = "catalog-entry-meta";
      const bits = [];
      if (sample.bpm) bits.push(`${Math.round(sample.bpm)} BPM`);
      if (sample.key) bits.push(sample.key);
      bits.push(fmtDur(sample.duration));
      meta.textContent = bits.join(" · ");
      li.append(icon, name, meta);
      li.addEventListener("click", () => toggle(sample));
      li.addEventListener("contextmenu", (event) => {
        event.preventDefault();
        event.stopPropagation();
        openFileMenu(sample, event.clientX, event.clientY);
      });
      list.append(li);
    }
  }

  if (!list.children.length) {
    const empty = document.createElement("li");
    empty.className = "catalog-empty";
    empty.textContent = "This folder has no samples.";
    list.append(empty);
  }
}


/* ── Crates (enABLEr palettes) ─────────────────────────────────────────── */

function paintCrateButtons() {
  const el = $("crate-count");
  if (el) el.textContent = String(crateItemIds.size);
}

const CRATE_OPEN_KEY = "hoarder-crate-open";
const crateUndoStack = [];
let confirmResolver = null;

function askConfirm(title, message) {
  return new Promise((resolve) => {
    confirmResolver = resolve;
    $("confirm-title").textContent = title;
    $("confirm-message").textContent = message;
    $("confirm-modal").hidden = false;
    $("confirm-no").focus();
  });
}

function resolveConfirm(answer) {
  $("confirm-modal").hidden = true;
  const resolve = confirmResolver;
  confirmResolver = null;
  if (resolve) resolve(Boolean(answer));
}

function initCrateSidebar() {
  let open = true;
  try {
    const saved = localStorage.getItem(CRATE_OPEN_KEY);
    if (saved === "0") open = false;
  } catch (_err) {}
  setCrateSidebarOpen(open, false);
}

function setCrateSidebarOpen(open, persist = true) {
  const sidebar = $("crate-sidebar");
  const btn = $("crate-btn");
  sidebar.hidden = !open;
  btn.classList.toggle("on", open);
  btn.setAttribute("aria-pressed", open ? "true" : "false");
  if (persist) {
    try { localStorage.setItem(CRATE_OPEN_KEY, open ? "1" : "0"); } catch (_err) {}
  }
  if (open) renderCrateSidebar();
}

async function loadCrates() {
  try {
    const res = await fetch("/api/crates");
    if (!res.ok) return;
    const body = await res.json();
    cratesList = Array.isArray(body.crates) ? body.crates : [];
    if (!cratesList.length) {
      activeCrateId = null;
      crateItems = [];
      crateItemIds = new Set();
      paintCrateButtons();
      renderCrateSidebar();
      return;
    }
    if (!activeCrateId || !cratesList.some((c) => c.id === activeCrateId)) {
      activeCrateId = cratesList[0].id;
    }
    await loadActiveCrateItems();
    renderCrateSidebar();
  } catch (_err) {}
}

async function loadActiveCrateItems() {
  if (!activeCrateId) {
    crateItems = [];
    crateItemIds = new Set();
    paintCrateButtons();
    renderCrateSidebar();
    return;
  }
  const res = await fetch(`/api/crates/${activeCrateId}/items`);
  if (!res.ok) return;
  const body = await res.json();
  crateItems = Array.isArray(body.items) ? body.items : [];
  crateItemIds = new Set(crateItems.map((i) => i.id));
  paintCrateButtons();
  renderCrateSidebar();
}

async function ensureActiveCrate() {
  if (activeCrateId) return activeCrateId;
  const res = await fetch("/api/crates", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: "Active Bundle" }),
  });
  if (!res.ok) return null;
  const created = await res.json();
  activeCrateId = created.id;
  await loadCrates();
  return activeCrateId;
}

async function addSampleToCrate(sample, openSidebar = false) {
  if (!sample) return;
  const crateId = await ensureActiveCrate();
  if (!crateId) return;
  if (!crateItemIds.has(sample.id)) {
    const res = await fetch(`/api/crates/${crateId}/items`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sample_id: sample.id }),
    });
    if (res.ok) {
      crateUndoStack.push({ type: "add-item", crateId, sample });
      await loadActiveCrateItems();
      const undoKey = isMac ? "⌘Z" : "Ctrl+Z";
      $("now-path").textContent = `Added "${sample.name}" to bundle. Press ${undoKey} to undo.`;
    }
  } else {
    $("now-path").textContent = `"${sample.name}" is already in this bundle.`;
  }
  if (openSidebar) setCrateSidebarOpen(true);
}

async function toggleCrateItem(sample) {
  const crateId = await ensureActiveCrate();
  if (!crateId) return;
  const inCrate = crateItemIds.has(sample.id);
  const undoKey = isMac ? "⌘Z" : "Ctrl+Z";
  if (inCrate) {
    const res = await fetch(`/api/crates/${crateId}/items/${sample.id}`, { method: "DELETE" });
    if (res.ok) {
      crateUndoStack.push({ type: "remove-item", crateId, sample });
      $("now-path").textContent = `Removed "${sample.name}" from bundle. Press ${undoKey} to undo.`;
    }
  } else {
    const res = await fetch(`/api/crates/${crateId}/items`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sample_id: sample.id }),
    });
    if (res.ok) {
      crateUndoStack.push({ type: "add-item", crateId, sample });
      $("now-path").textContent = `Added "${sample.name}" to bundle. Press ${undoKey} to undo.`;
    }
  }
  await loadActiveCrateItems();
}

function renderCrateSidebar() {
  const sel = $("crate-select");
  sel.replaceChildren();
  for (const c of cratesList) {
    const opt = document.createElement("option");
    opt.value = String(c.id);
    const n = c.id === activeCrateId ? crateItems.length : c.count;
    const tag = c.has_session ? " · 🎲" : "";
    opt.textContent = `${c.name} (${n})${tag}`;
    opt.selected = c.id === activeCrateId;
    sel.append(opt);
  }
  const active = cratesList.find((c) => c.id === activeCrateId) || null;
  $("crate-delete").disabled = !active;
  const openRerollBtn = $("crate-open-reroll");
  if (openRerollBtn) {
    openRerollBtn.disabled = !active;
    openRerollBtn.textContent = active && active.has_session ? "🎲 Resume in Reroll" : "🎲 Open in Reroll";
  }

  const list = $("crate-items");
  list.replaceChildren();
  if (!crateItems.length) {
    const empty = document.createElement("li");
    empty.className = "catalog-empty crate-empty-art";
    const img = document.createElement("img");
    img.src = "/static/pixel/tier-box.jpg";
    img.alt = "";
    const text = document.createElement("span");
    text.textContent = active
      ? "Bundle is empty. Drag a sample or preset here, or right-click a row."
      : "No bundles yet. Enter a name above and click New.";
    empty.append(img, text);
    list.append(empty);
    return;
  }
  for (const item of crateItems) {
    const li = document.createElement("li");
    li.className = "crate-row";
    li.title = item.path;
    li.draggable = !nativeDrag;
    const on = current && current.path === item.path;
    if (on) li.classList.add("on");
    const playBtn = document.createElement("button");
    playBtn.type = "button";
    playBtn.className = "hit-play";
    playBtn.textContent = on && isPlaying() ? "■" : "▶";
    playBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      toggle(item);
    });
    const body = document.createElement("div");
    body.className = "crate-row-body";
    const name = document.createElement("span");
    name.className = "crate-row-name";
    name.textContent = item.name;
    if (item.is_preset) {
      const badge = document.createElement("span");
      badge.className = "preset-badge";
      badge.textContent = "VST";
      name.append(badge);
    }
    const bits = [];
    if (item.bpm) bits.push(`${Math.round(item.bpm)} BPM`);
    if (item.key) bits.push(item.key);
    const rolesText = (item.roles || []).join(", ");
    if (rolesText) bits.push(rolesText);
    const meta = document.createElement("span");
    meta.className = "crate-row-meta";
    meta.textContent = bits.join(" · ") || (item.is_preset ? "preset" : "sample");
    body.append(name, meta);
    const rm = document.createElement("button");
    rm.type = "button";
    rm.className = "btn ghost crate-rm";
    rm.textContent = "×";
    rm.title = "Remove from bundle";
    rm.addEventListener("click", async (event) => {
      event.stopPropagation();
      const crateId = activeCrateId;
      await fetch(`/api/crates/${crateId}/items/${item.id}`, { method: "DELETE" });
      crateUndoStack.push({ type: "remove-item", crateId, sample: item });
      await loadActiveCrateItems();
      const undoKey = isMac ? "⌘Z" : "Ctrl+Z";
      $("now-path").textContent = `Removed "${item.name}" from bundle. Press ${undoKey} to undo.`;
    });
    li.addEventListener("click", () => {
      if (li.dataset.dragged) {
        delete li.dataset.dragged;
        return;
      }
      toggle(item);
    });
    li.addEventListener("contextmenu", (event) => {
      event.preventDefault();
      openFileMenu(item, event.clientX, event.clientY);
    });
    bindDrag(li, () => item);
    li.append(playBtn, body, rm);
    list.append(li);
  }
}

async function createNewCrate() {
  const input = $("crate-new-name");
  const name = input.value.trim();
  if (!name) return;
  const res = await fetch("/api/crates", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!res.ok) return;
  const created = await res.json();
  input.value = "";
  activeCrateId = created.id;
  await loadCrates();
}

async function confirmDeleteActiveCrate() {
  if (!activeCrateId) return;
  const active = cratesList.find((c) => c.id === activeCrateId);
  if (!active) return;
  const count = crateItems.length;
  const itemText = count === 1 ? "1 item" : `${count} items`;
  const ok = await askConfirm(
    `Delete bundle "${active.name}"?`,
    `This removes the bundle (${itemText}) from Hoarder. Audio files on disk are never deleted, and you can press ${isMac ? "⌘Z" : "Ctrl+Z"} to undo.`,
  );
  if (ok) await deleteActiveCrate();
}

async function deleteActiveCrate() {
  if (!activeCrateId) return;
  const active = cratesList.find((c) => c.id === activeCrateId);
  const snapshot = active ? { type: "delete-crate", name: active.name, items: crateItems.slice() } : null;
  const res = await fetch(`/api/crates/${activeCrateId}`, { method: "DELETE" });
  if (!res.ok) return;
  if (snapshot) crateUndoStack.push(snapshot);
  activeCrateId = null;
  await loadCrates();
  if (snapshot) {
    const undoKey = isMac ? "⌘Z" : "Ctrl+Z";
    $("now-path").textContent = `Deleted bundle "${snapshot.name}". Press ${undoKey} to undo.`;
  }
}

async function undoCrateDelete() {
  const entry = crateUndoStack.pop();
  if (!entry) return;
  if (entry.type === "delete-crate") {
    let name = entry.name;
    let res = await fetch("/api/crates", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    if (!res.ok) {
      name = `${entry.name} (restored)`;
      res = await fetch("/api/crates", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
    }
    if (!res.ok) return;
    const created = await res.json();
    for (const item of entry.items) {
      await fetch(`/api/crates/${created.id}/items`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sample_id: item.id }),
      });
    }
    activeCrateId = created.id;
    await loadCrates();
    setCrateSidebarOpen(true);
    const count = entry.items.length;
    const itemText = count === 1 ? "1 item" : `${count} items`;
    $("now-path").textContent = `Restored bundle "${created.name}" (${itemText}).`;
    return;
  }
  if (entry.type === "add-item") {
    const exists = cratesList.some((c) => c.id === entry.crateId);
    if (!exists) return;
    await fetch(`/api/crates/${entry.crateId}/items/${entry.sample.id}`, { method: "DELETE" });
    activeCrateId = entry.crateId;
    await loadCrates();
    $("now-path").textContent = `Undid adding "${entry.sample.name}" to bundle.`;
    return;
  }
  if (entry.type === "remove-item") {
    const exists = cratesList.some((c) => c.id === entry.crateId);
    if (!exists) return;
    await fetch(`/api/crates/${entry.crateId}/items`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sample_id: entry.sample.id }),
    });
    activeCrateId = entry.crateId;
    await loadCrates();
    setCrateSidebarOpen(true);
    $("now-path").textContent = `Restored "${entry.sample.name}" to bundle.`;
  }
}


/* ── Unified Studio Shell (Browse · Reroll · Resample) ──────────────────── */

(() => {
  let currentTab = "browse";
  const mounted = { reroll: false, resample: false };
  const handlers = { reroll: null, resample: null };
  const queues = { reroll: [], resample: [] };

  function frameEl(tab) {
    return $(tab === "reroll" ? "frame-reroll" : "frame-resample");
  }

  function stateSnapshot() {
    return {
      theme: document.documentElement.dataset.theme || "dark",
      fontScale: currentFontScale(),
      project: { ...project },
      link: { ...link },
      activeCrateId,
      crates: cratesList.slice(),
      targetKey: targetKey(),
      currentSample:
        current && !current.is_preset
          ? { id: current.id, path: current.path, name: current.name, bpm: current.bpm, key: current.key }
          : null,
    };
  }

  function ensureMounted(tab) {
    if (tab !== "reroll" && tab !== "resample") return;
    if (mounted[tab]) return;
    const el = frameEl(tab);
    if (!el) return;
    mounted[tab] = true;
    el.src = tab === "reroll" ? "/views/reroll?embed=1" : "/views/resample?embed=1";
  }

  function sendTo(tab, action, payload) {
    ensureMounted(tab);
    const fn = handlers[tab];
    if (typeof fn === "function") {
      try {
        fn(action, payload);
      } catch (err) {
        console.warn(`[studio] ${tab} handler error:`, err);
      }
    } else {
      queues[tab].push([action, payload]);
    }
  }

  function pauseTab(tab) {
    if (tab === "browse") {
      if (isPlaying()) stop();
      return;
    }
    if (mounted[tab] && typeof handlers[tab] === "function") {
      try {
        handlers[tab]("pause", {});
      } catch (_) {}
    }
  }

  function switchTab(tab) {
    if (!["browse", "reroll", "resample"].includes(tab)) return;
    if (tab !== currentTab) pauseTab(currentTab);
    currentTab = tab;
    for (const btn of document.querySelectorAll("#studio-tabs .studio-tab")) {
      const on = btn.dataset.tab === tab;
      btn.classList.toggle("on", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    }
    $("pane-browse").hidden = tab !== "browse";
    $("pane-reroll").hidden = tab !== "reroll";
    $("pane-resample").hidden = tab !== "resample";
    if (tab === "reroll" || tab === "resample") {
      ensureMounted(tab);
      sendTo(tab, "sync", stateSnapshot());
      sendTo(tab, "focus", {});
    } else {
      drawWave();
      placePlayhead();
    }
  }

  function syncAll() {
    const snap = stateSnapshot();
    for (const tab of ["reroll", "resample"]) {
      if (mounted[tab] && typeof handlers[tab] === "function") {
        try {
          handlers[tab]("sync", snap);
        } catch (_) {}
      }
    }
  }

  function registerChild(tab, handler) {
    handlers[tab] = handler;
    try {
      handler("sync", stateSnapshot());
    } catch (_) {}
    const pending = queues[tab].splice(0);
    for (const [action, payload] of pending) {
      try {
        handler(action, payload);
      } catch (err) {
        console.warn(`[studio] queued ${tab}:${action} error:`, err);
      }
    }
  }

  window.HoarderStudio = {
    activeTab: () => currentTab,
    switchTab,
    getState: stateSnapshot,
    syncAll,
    registerChild,
    openInResampler(sample, opts = {}) {
      if (!sample) return;
      switchTab("resample");
      sendTo("resample", "openSample", {
        sampleId: sample.id ?? null,
        path: sample.path || "",
        name: sample.name || "",
        bpm: project.bpm || sample.bpm || null,
        key: targetKey() || sample.key || "",
        returnTrackId: opts.returnTrackId || null,
      });
    },
    openBundleInReroll(crateId) {
      if (!crateId) return;
      switchTab("reroll");
      sendTo("reroll", "openBundle", { crateId: Number(crateId) });
    },
    sendSampleToReroll(sample) {
      if (!sample) return;
      switchTab("reroll");
      sendTo("reroll", "addSample", { sampleId: sample.id, sample });
    },
    sendBounceToReroll(bounce, targetTrackId = null) {
      if (!bounce) return;
      switchTab("reroll");
      sendTo("reroll", "applyBounce", { bounce, targetTrackId });
    },
    async notifyBundlesChanged(selectCrateId = null) {
      if (selectCrateId != null) activeCrateId = Number(selectCrateId);
      await loadCrates();
      syncAll();
    },
    async notifyCatalogChanged() {
      await refreshStatus();
      await refreshList();
      syncAll();
    },
  };

  const tabsEl = $("studio-tabs");
  if (tabsEl) {
    tabsEl.addEventListener("click", (event) => {
      const btn = event.target.closest(".studio-tab");
      if (!btn || !btn.dataset.tab) return;
      switchTab(btn.dataset.tab);
    });
  }

  // --- Auto-update check & apply (modeled on Nandland Studio) ---
  let latestUpdateInfo = null;
  const updatePill = $("update-pill");
  const checkUpdateBtn = $("check-update");
  const updateStatusEl = $("update-status");
  const appVersionEl = $("app-version");

  function renderUpdateState(info, showIdleMessage) {
    if (!info) return;
    if (appVersionEl && info.current_version) {
      appVersionEl.textContent = `v${info.current_version}`;
    }
    if (info.update_available && info.latest_version) {
      if (updatePill) {
        updatePill.textContent = `Update v${info.latest_version}`;
        updatePill.hidden = false;
      }
      if (checkUpdateBtn) {
        checkUpdateBtn.textContent = info.can_auto_install
          ? `Install v${info.latest_version}`
          : `Download v${info.latest_version}`;
      }
      if (updateStatusEl) {
        updateStatusEl.textContent = `Version v${info.latest_version} is available.`;
        updateStatusEl.hidden = false;
      }
    } else {
      if (updatePill) updatePill.hidden = true;
      if (checkUpdateBtn) checkUpdateBtn.textContent = "Check updates";
      if (updateStatusEl) {
        if (!info.ok && showIdleMessage) {
          updateStatusEl.textContent = info.error ? `Update check failed: ${info.error}` : "Could not check for updates.";
          updateStatusEl.hidden = false;
        } else if (showIdleMessage) {
          updateStatusEl.textContent = `Up to date (v${info.current_version || "0.1.0"}).`;
          updateStatusEl.hidden = false;
        } else {
          updateStatusEl.hidden = true;
        }
      }
    }
  }

  async function checkForUpdates(force = false) {
    if (checkUpdateBtn && force) checkUpdateBtn.disabled = true;
    try {
      const resp = await fetch(`/api/update/check${force ? "?force=1" : ""}`);
      if (!resp.ok) return;
      latestUpdateInfo = await resp.json();
      renderUpdateState(latestUpdateInfo, force);
    } catch (_) {
      if (force && updateStatusEl) {
        updateStatusEl.textContent = "Could not reach GitHub Releases.";
        updateStatusEl.hidden = false;
      }
    } finally {
      if (checkUpdateBtn) checkUpdateBtn.disabled = false;
    }
  }

  async function triggerUpdateInstall() {
    if (!latestUpdateInfo || !latestUpdateInfo.update_available) {
      await checkForUpdates(true);
      return;
    }
    if (!latestUpdateInfo.can_auto_install) {
      window.open(latestUpdateInfo.release_url || "https://github.com/russell-merrick/hoardr/releases", "_blank", "noopener");
      return;
    }
    if (updatePill) {
      updatePill.disabled = true;
      updatePill.textContent = "Updating…";
    }
    if (checkUpdateBtn) checkUpdateBtn.disabled = true;
    if (updateStatusEl) {
      updateStatusEl.textContent = "Downloading update…";
      updateStatusEl.hidden = false;
    }
    try {
      const resp = await fetch("/api/update/apply", { method: "POST" });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(data.detail || `HTTP ${resp.status}`);
      }
      if (data.installing) {
        if (updateStatusEl) {
          updateStatusEl.textContent = "Installing update — Hoardr will restart shortly…";
          updateStatusEl.hidden = false;
        }
        setTimeout(() => {
          try { window.close(); } catch (_) {}
        }, 1200);
        return;
      }
      if (data.release_url) {
        window.open(data.release_url, "_blank", "noopener");
      }
    } catch (err) {
      if (updateStatusEl) {
        updateStatusEl.textContent = `Update failed: ${err.message || err}`;
        updateStatusEl.hidden = false;
      }
      if (updatePill) {
        updatePill.disabled = false;
        updatePill.textContent = `Update v${latestUpdateInfo.latest_version}`;
      }
      if (checkUpdateBtn) checkUpdateBtn.disabled = false;
    }
  }

  if (updatePill) updatePill.addEventListener("click", triggerUpdateInstall);
  if (checkUpdateBtn) {
    checkUpdateBtn.addEventListener("click", () => {
      if (latestUpdateInfo && latestUpdateInfo.update_available) {
        triggerUpdateInstall();
      } else {
        checkForUpdates(true);
      }
    });
  }
  setTimeout(() => checkForUpdates(false), 3000);

  const optTelemetry = $("opt-telemetry");
  if (optTelemetry) {
    fetch("/api/telemetry")
      .then((r) => (r.ok ? r.json() : null))
      .then((res) => {
        if (res && typeof res.enabled === "boolean") optTelemetry.checked = res.enabled;
      })
      .catch(() => {});
    optTelemetry.addEventListener("change", () => {
      fetch("/api/telemetry", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: Boolean(optTelemetry.checked) }),
      }).catch(() => {});
    });
  }
})();

function renderHoardTier(totalSamples) {
  const img = $("hoard-tier-img");
  const badge = $("hoard-tier-badge");
  if (!img || !badge) return;
  const n = Number(totalSamples) || 0;
  let tier = { label: "Starter Box", src: "/static/pixel/tier-box.jpg" };
  if (n >= 50000) {
    tier = { label: "Full Hoard House", src: "/static/pixel/tier-house.jpg" };
  } else if (n >= 10000) {
    tier = { label: "Messy Studio", src: "/static/pixel/tier-studio.jpg" };
  } else if (n >= 1000) {
    tier = { label: "Overflowing Crate", src: "/static/pixel/tier-crate.jpg" };
  }
  badge.textContent = tier.label;
  if (img.getAttribute("src") !== tier.src) img.setAttribute("src", tier.src);
}
