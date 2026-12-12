"use strict";
const $ = (id) => document.getElementById(id);
const state = { tab: "discover", shelf: "", artist: "", seed: 1 + Math.floor(Math.random() * 1e6), offset: 0, run: 0,
  work: null, ids: [], at: 0, fromGrid: false, opening: 0, layout: "mat", mat: localStorage.getItem("mat") || "ivory", pos: 0.5 };
const TV_TEXT = { art: "TV in art mode", tv: "TV is being watched", on: "TV on", standby: "TV in standby",
  off: "TV off", unreachable: "Can't reach the TV", unpaired: "TV not paired", unknown: "Checking TV…" };

async function api(path, options = {}) {
  if (options.body) {
    options.body = JSON.stringify(options.body);
    options.headers = { "Content-Type": "application/json" };
  }
  const r = await fetch(path, options);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = Array.isArray(data.detail) ? data.detail[0]?.msg?.replace(/^Value error, /, "") : data.detail;
    throw new Error(typeof d === "string" ? d : "Something went wrong.");
  }
  return data;
}

// Museum metadata is untrusted: always textContent, never innerHTML.
function card(w) {
  const li = document.createElement("li"), btn = document.createElement("button");
  const box = document.createElement("div"), img = document.createElement("img");
  box.className = "thumb";
  img.loading = "lazy";
  img.src = `/img/thumb/${encodeURIComponent(w.id)}`;
  img.alt = "";
  box.append(img);
  const title = document.createElement("strong"), sub = document.createElement("small");
  title.textContent = w.title;
  sub.textContent = [w.artist, w.date_text].filter(Boolean).join(", ") || w.type;
  btn.append(box, title, sub);
  li.dataset.id = w.id;
  btn.onclick = () => browse(li);
  li.append(btn);
  return li;
}

async function load(reset = true) {
  const run = ++state.run;
  if (reset) state.offset = 0;
  const discover = state.tab === "discover";
  $("controls").hidden = !discover;
  $("schedule").hidden = state.tab !== "schedule";
  $("grid").hidden = state.tab === "schedule" || state.tab === "playlists";
  $("playlists").hidden = state.tab !== "playlists";
  $("plhead").hidden = state.tab !== "playlist";
  if (state.tab === "playlists") {
    $("more").hidden = true;
    $("note").textContent = "";
    return renderPlaylists();
  }
  if (state.tab === "playlist") renderPlaylistHead();
  if (state.tab === "schedule") {
    $("more").hidden = true;
    $("note").textContent = "";
    return renderSchedule();
  }
  $("artist").hidden = !state.artist;
  $("artist").textContent = `${state.artist} ×`;
  $("artist").setAttribute("aria-label", `Stop showing only ${state.artist}`);
  let data;
  try {
    if (discover) {
      const p = new URLSearchParams({ q: $("q").value, shelf: state.shelf, type: $("type").value,
        source: $("source").value, full_only: $("full").checked, seed: state.seed, offset: state.offset, artist: state.artist });
      data = await api(`/api/works?${p}`);
    } else if (state.tab === "playlist") {
      data = await api(`/api/playlists/${state.playlistId}/works`);
    } else {
      data = await api(`/api/${state.tab}`);
    }
  } catch (e) {
    $("note").textContent = e.message;
    return;
  }
  if (run !== state.run) return; // a newer search replaced this one
  if (reset) $("grid").replaceChildren();
  $("grid").append(...data.works.map(card));
  state.offset += data.works.length;
  const total = data.total ?? data.works.length;
  $("more").hidden = !discover || state.offset >= total || !data.works.length;
  $("note").textContent = total ? `${total.toLocaleString()} works` : {
    discover: "Nothing found. The catalog may still be loading.",
    favorites: "No favorites yet. Open a work and tap Favorite.",
    playlist: "Nothing here yet. Open a work and use + Playlist.",
    history: "Nothing has been shown yet." }[state.tab];
}

// ---- Schedule tab ----
const WHEN = new Intl.DateTimeFormat(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" });
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const LAYOUT_TEXT = { mat: "On a mat", fill: "Fill screen" };

const make = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
};

function hours(h) {
  if (h < 1) return `${Math.round(h * 60)} min`;
  if (h % 24 === 0) return h === 24 ? "1 day" : `${h / 24} days`;
  return `${+h.toFixed(2)} h`;
}

function relative(t) {
  const m = Math.round((t * 1000 - Date.now()) / 60000);
  if (m < 1) return "in under a minute";
  if (m < 60) return `in ${m} min`;
  if (m < 48 * 60) return `in ${Math.floor(m / 60)} h ${m % 60} min`;
  return `in ${Math.round(m / 1440)} days`;
}

function at(t, s) {
  if (!t) return "";
  if (t * 1000 >= Date.now()) return `${WHEN.format(new Date(t * 1000))} (${relative(t)})`;
  return s.tv === "art" ? "any moment now" : "as soon as the TV is in art mode";
}

function headline(s) {
  const c = s.config;
  if (!c.enabled) return "Rotation is off. Turn it on under Rules.";
  if (!s.playlist) return s.next_at ? `On hold: nothing changes until ${at(s.next_at, s)}.` : "On hold: nothing changes.";
  if (!s.favorites) return `${s.playlist.name} has no works to rotate through yet. Open a work and use + Playlist.`;
  if (!s.upcoming.length) return `${s.playlist.name} has nothing new to change to: its only work is already showing.`;
  if (!s.next_at) return "No change is planned. Check the day plan.";
  let text = `Next change: ${at(s.next_at, s)}.`;
  if (s.later && s.later.at === s.next_at) text = `Next change: ${at(s.next_at, s)}, when ${s.later.playlist?.name} starts.`;
  if (s.due && s.tv !== "art") text += ` It's due, but the TV isn't in art mode (${TV_TEXT[s.tv] || s.tv}).`;
  else if (s.due && s.waiting) text += " Another request is still waiting to be shown.";
  return text;
}

function summary(c) {
  if (!c.enabled) return "· off";
  const parts = [c.mode === "times" ? `at ${c.times.join(", ")}` : `every ${hours(c.every)}`,
    { sequence: "in order", shuffle: "shuffled", stale: "longest since shown first" }[c.order]];
  return `· ${parts.join(" · ")}`;
}

const ORDER_TEXT = { sequence: "in order", shuffle: "shuffled", stale: "longest since shown first" };
const ruleText = (p) => [p.every && `every ${hours(p.every)}`, p.ordering && ORDER_TEXT[p.ordering]].filter(Boolean).join(" · ")
  || "follows the schedule";

function lookText(w) {
  const { layout, mat } = w.shows;
  const parts = [layout === "fill" ? LAYOUT_TEXT.fill : `${LAYOUT_TEXT.mat}, ${mat}`];
  if (w.hold_hours) parts.push(`stays ${hours(w.hold_hours)}`);
  return parts.join(" · ");
}

// A playlist chooser. `hold` adds "Hold (no changes)", which the day plan stores as null.
function fillSelect(sel, value, { hold = false, placeholder = "" } = {}) {
  const opts = state.playlists.map((p) => new Option(p.name, String(p.id)));
  if (hold) opts.push(new Option("Hold (no changes)", "hold"));
  if (placeholder) opts.unshift(new Option(placeholder, ""));
  sel.replaceChildren(...opts);
  sel.value = value === null ? "hold" : value === "" ? "" : String(value);
  return sel;
}
const planValue = (sel) => (sel.value === "hold" ? null : Number(sel.value));

function fillRules(c) {
  state.cfg = c;
  $("sch-on").checked = c.enabled;
  $("sch-mode").value = c.mode;
  const unit = c.every < 1 ? 1 : c.every % 24 === 0 ? 1440 : 60;
  $("sch-unit").value = String(unit);
  $("sch-every").value = +(c.every * 60 / unit).toFixed(2);
  const preset = [...$("sch-preset").options].find((o) => Number(o.value) === c.every);
  $("sch-preset").value = preset && !state.customEvery ? preset.value : "custom";
  $("sch-order").value = c.order;
  $("sch-timelist").replaceChildren(...c.times.map((t) => {
    const b = make("button", "", `${t} ×`);
    b.setAttribute("aria-label", `Remove ${t}`);
    b.onclick = () => saveRules({ times: c.times.filter((x) => x !== t) });
    return b;
  }));
  showRuleParts();
  fillPlan(c);
}

// Show only the controls that matter for the chosen mode. Driven by the form itself, so it is right
// the moment something is changed, even while the form is being edited and is not redrawn.
function showRuleParts() {
  $("sch-interval").hidden = $("sch-mode").value !== "interval";
  $("sch-times").hidden = $("sch-mode").value !== "times";
  $("sch-custom").hidden = $("sch-preset").value !== "custom";
}

function fillPlan(c) {
  fillSelect($("otherwise"), c.otherwise, { hold: true });
  $("plan-summary").textContent = c.scenes.length ? `· ${c.scenes.length} scene${c.scenes.length > 1 ? "s" : ""}` : "· none";
  $("scenes").replaceChildren(...c.scenes.map((sc, i) => {
    const row = make("div", "scene line");
    const edit = (patch) => saveRules({ scenes: c.scenes.map((x, j) => (j === i ? { ...x, ...patch } : x)) });
    const days = make("span", "chips");
    DAYS.forEach((name, d) => {
      const b = make("button", "", name.slice(0, 2));
      b.title = name;
      b.setAttribute("aria-label", name);
      b.setAttribute("aria-pressed", sc.days.includes(d));
      b.onclick = () => edit({ days: sc.days.includes(d) ? sc.days.filter((x) => x !== d) : [...sc.days, d] });
      days.append(b);
    });
    const time = (key, label) => {
      const input = make("input");
      input.type = "time";
      input.value = sc[key];
      input.setAttribute("aria-label", label);
      input.onchange = () => input.value && edit({ [key]: input.value });
      return input;
    };
    const who = fillSelect(make("select"), sc.playlist, { hold: true });
    who.setAttribute("aria-label", "Plays");
    who.onchange = () => edit({ playlist: planValue(who) });
    const del = make("button", "", "Remove");
    del.onclick = () => saveRules({ scenes: c.scenes.filter((_, j) => j !== i) });
    row.append(days, time("start", "From"), make("span", "", "to"), time("end", "Until"), make("span", "", "plays"), who, del);
    return row;
  }));
}

async function saveRules(change = {}) {
  const c = { ...state.cfg, ...change,
    enabled: $("sch-on").checked, mode: $("sch-mode").value, order: $("sch-order").value,
    every: $("sch-preset").value === "custom"
      ? Number($("sch-every").value) * Number($("sch-unit").value) / 60 : Number($("sch-preset").value),
    otherwise: planValue($("otherwise")),
    tz: Intl.DateTimeFormat().resolvedOptions().timeZone };
  try {
    await api("/api/schedule/settings", { method: "PUT", body: c });
    $("sch-msg").textContent = "Saved.";
  } catch (e) {
    $("sch-msg").textContent = e.message;
  }
  await renderSchedule();
}

async function queueCall(path, options = { method: "POST" }) {
  const join = path.includes("?") ? "&" : "?";
  try { await api(`${path}${state.playing ? `${join}playlist=${state.playing}` : ""}`, options); }
  catch (e) { $("nowmsg").textContent = e.message; }
  await renderSchedule();
}

const queueRows = () => Array.from($("queue").querySelectorAll(".qrow"));
const queueIds = () => queueRows().map((r) => r.dataset.id);
const saveOrder = () => queueCall("/api/schedule/order", { method: "PUT", body: { ids: queueIds() } });

function queueRow(w, i, count) {
  const row = make("div", "qrow");
  row.draggable = true;
  row.dataset.id = w.id;
  const img = make("img");
  img.src = `/img/thumb/${encodeURIComponent(w.id)}`;
  img.alt = "";
  img.loading = "lazy";
  img.draggable = false;
  const text = make("div", "qtext");
  text.append(make("strong", "", w.title), make("small", "", [w.artist, lookText(w)].filter(Boolean).join(" · ")));
  const when = make("span", "qwhen", w.at ? WHEN.format(new Date(w.at * 1000)) : "");
  if (w.at && w.at * 1000 < Date.now()) when.textContent = "due";
  const menu = make("details", "menu"), items = make("div", "menuitems");
  menu.append(make("summary", "", "⋯"), items);
  menu.firstChild.setAttribute("aria-label", `Options for ${w.title}`);
  const btn = (label, fn, disabled) => {
    const b = make("button", "", label);
    b.disabled = !!disabled;
    b.onclick = () => { menu.open = false; fn(); };
    items.append(b);
  };
  const move = (by) => () => {
    const other = by < 0 ? row.previousElementSibling : row.nextElementSibling;
    if (by < 0) $("queue").insertBefore(row, other); else $("queue").insertBefore(other, row);
    saveOrder();
  };
  btn("Show next", () => queueCall(`/api/schedule/next/${encodeURIComponent(w.id)}`), i === 0);
  btn("Skip to the back", () => queueCall(`/api/schedule/skip/${encodeURIComponent(w.id)}`));
  btn("Move up", move(-1), i === 0);
  btn("Move down", move(1), i === count - 1);
  btn("Look and timing…", () => openLook(w));
  btn("Leave out of this playlist",
    () => queueCall(`/api/schedule/leave-out/${encodeURIComponent(w.id)}`, { method: "PUT" }));
  row.append(img, text, when, menu);
  return row;
}

function showPlaying(s) {
  const p = s.playlist;
  state.playing = p?.id ?? null;
  const why = { override: " · picked by you, until the day plan moves on", scene: " · from the day plan", default: "" }[s.why];
  $("playingname").textContent = p ? `Playing: ${p.name}${why}` : "On hold: nothing changes right now";
  fillSelect($("switchto"), "", { placeholder: "Play a playlist now…" });
  $("backtoplan").hidden = s.why !== "override";
  $("laternote").hidden = !s.later;
  if (s.later) $("laternote").textContent = `At ${WHEN.format(new Date(s.later.at * 1000))}, ${s.later.playlist?.name ?? "another playlist"} takes over.`;
  $("queuehead").textContent = p ? `Up next from ${p.name}` : "Up next";
}

async function renderSchedule() {
  const run = ++state.run;
  let s;
  try { s = await api("/api/schedule"); } catch (e) { $("note").textContent = e.message; return; }
  if (run !== state.run) return;
  state.shownId = s.now?.id;
  state.playlists = s.playlists;
  const typing = document.activeElement?.matches?.("#schedule input[type=number], #schedule input[type=time]");
  if (typing) state.cfg = s.config; else fillRules(s.config);
  showPlaying(s);
  $("next").textContent = headline(s);
  $("sch-summary").textContent = summary(s.config);
  $("nowshowing").textContent = s.now ? `On the TV now: ${s.now.title}${s.now.artist ? `, ${s.now.artist}` : ""}` : "";
  $("changenow").disabled = !s.upcoming.length;
  $("queue").replaceChildren(...s.upcoming.map((w, i) => queueRow(w, i, s.upcoming.length)));
  if (s.total > s.upcoming.length) $("queue").append(make("p", "dim", `…and ${s.total - s.upcoming.length} more after these.`));
  const out = s.left_out;
  $("leftout").hidden = !out.length;
  $("leftoutcount").textContent = `Left out of ${s.playlist?.name ?? "this playlist"} (${out.length})`;
  $("leftoutlist").replaceChildren(...out.map((w) => {
    const row = make("div", "qrow");
    const text = make("div", "qtext");
    text.append(make("strong", "", w.title), make("small", "", w.artist));
    const b = make("button", "", "Add back");
    b.onclick = () => queueCall(`/api/schedule/leave-out/${encodeURIComponent(w.id)}`, { method: "DELETE" });
    row.append(text, b);
    return row;
  }));
}

$("switchto").onchange = async () => {
  if (!$("switchto").value) return;
  try { await api("/api/schedule/override", { method: "PUT", body: { playlist: Number($("switchto").value) } }); }
  catch (e) { $("nowmsg").textContent = e.message; }
  renderSchedule();
};
$("backtoplan").onclick = async () => { await api("/api/schedule/override", { method: "DELETE" }); renderSchedule(); };
$("addscene").onclick = () => {
  const other = state.playlists.find((p) => p.id !== 1) || state.playlists[0];
  saveRules({ scenes: [...state.cfg.scenes, { days: [0, 1, 2, 3, 4, 5, 6], start: "18:00", end: "23:00", playlist: other.id }] });
};
$("otherwise").onchange = () => saveRules();

// ---- Addresses: every view has a URL, so back, forward and reload land where you were ----
const TABS = ["discover", "favorites", "playlists", "playlist", "schedule", "history"];
let navigating = false, skipClose = false, scrollTimer;

function listParams() {
  const p = new URLSearchParams();
  if (state.tab !== "discover") p.set("tab", state.tab);
  if (state.tab === "playlist") p.set("playlist", state.playlistId);
  if (state.tab === "discover") {
    if ($("q").value) p.set("q", $("q").value);
    if (state.shelf) p.set("shelf", state.shelf);
    if ($("type").value) p.set("type", $("type").value);
    if ($("source").value) p.set("source", $("source").value);
    if ($("full").checked) p.set("full", "1");
    if (state.artist) p.set("artist", state.artist);
    p.set("seed", state.seed);
  }
  return p;
}

function toUrl() {
  const p = listParams();
  if ($("detail").open && state.work) p.set("work", state.work.id);
  const s = p.toString();
  return location.pathname + (s ? `?${s}` : "");
}

// Where the page is scrolled and how many works were loaded, kept with the history entry.
function remember() {
  history.replaceState({ ...history.state, y: window.scrollY, n: state.offset }, "");
}

// Write the current view to the address bar: `push` adds a history entry, otherwise it replaces the current one.
function go(push = false) {
  if (navigating) return;
  const url = toUrl();
  if (push && url !== location.pathname + location.search) {
    clearTimeout(scrollTimer); // a pending save belongs to the page being left
    remember();
    history.pushState(push === "dialog" ? { dialog: true } : {}, "", url);
  } else history.replaceState(history.state, "", url);
}

function markTab() {
  for (const b of $("tabs").children) b.setAttribute("aria-pressed", b.dataset.tab === (state.tab === "playlist" ? "playlists" : state.tab));
}

// Put the address's list view into state and the controls. Returns the work to show, if any.
function readUrl() {
  const p = new URLSearchParams(location.search);
  state.tab = TABS.includes(p.get("tab")) ? p.get("tab") : "discover";
  state.playlistId = Number(p.get("playlist")) || undefined;
  if (state.tab === "playlist" && !state.playlistId) state.tab = "playlists";
  state.shelf = p.get("shelf") || "";
  state.artist = p.get("artist") || "";
  state.seed = Number(p.get("seed")) || state.seed;
  $("q").value = p.get("q") || "";
  $("type").value = p.get("type") || "";
  $("source").value = p.get("source") || "";
  $("full").checked = p.get("full") === "1";
  for (const b of $("shelves").children) b.setAttribute("aria-pressed", !!state.shelf && b.dataset.shelf === state.shelf);
  markTab();
  return p.get("work");
}

// Draw the list from the top, then load as many pages as were showing and scroll back to the same spot.
async function showList(saved) {
  $("grid").replaceChildren();
  await load();
  for (let pages = 0; state.offset < (saved?.n || 0) && !$("more").hidden && pages < 20; pages++) {
    const before = state.offset;
    await load(false);
    if (state.offset === before) break;
  }
  window.scrollTo(0, saved?.y || 0);
}

function closeDetail() {
  if (!$("detail").open) return;
  skipClose = true; // closed by the address changing, not by the person: leave history alone
  $("detail").close();
}

async function openFromUrl(id) {
  const li = $("grid").querySelector(`[data-id="${CSS.escape(id)}"]`);
  Object.assign(state, li ? { ids: idsIn($("grid")), at: Array.prototype.indexOf.call($("grid").children, li), fromGrid: true }
    : { ids: [id], at: 0, fromGrid: false });
  try { await open(id); }
  catch { closeDetail(); history.replaceState(history.state, "", toUrl()); } // a stale or mistyped work: drop it from the address
}

window.onpopstate = async () => {
  const before = listParams().toString();
  navigating = true;
  try {
    const work = readUrl();
    if (listParams().toString() !== before) await showList(history.state);
    if (work) { if (!$("detail").open || state.work?.id !== work) await openFromUrl(work); }
    else closeDetail();
  } finally { navigating = false; }
};

history.scrollRestoration = "manual"; // we restore it ourselves, once the list is back
addEventListener("scroll", () => {
  clearTimeout(scrollTimer);
  scrollTimer = setTimeout(() => { if (!navigating && !$("detail").open) remember(); }, 150);
}, { passive: true });
addEventListener("pagehide", () => { if (!$("detail").open) remember(); });

// ---- Playlists ----
function setTab(tab) {
  state.tab = tab;
  go(true);
  markTab();
  $("grid").replaceChildren();
  window.scrollTo(0, 0);
  load();
}

async function renderPlaylists() {
  const { playlists } = await api("/api/playlists");
  state.playlists = playlists;
  $("pllist").replaceChildren(...playlists.map((p) => {
    const row = make("div", "qrow");
    const text = make("div", "qtext");
    text.append(make("strong", "", p.name), make("small", "", `${p.count} work${p.count === 1 ? "" : "s"} · ${ruleText(p)}`));
    const open = make("button", "", "Open");
    open.onclick = () => { state.playlistId = p.id; setTab(p.id === 1 ? "favorites" : "playlist"); };
    const play = make("button", "", "Play now");
    play.title = "Play this until the day plan moves on";
    play.onclick = async () => {
      try { await api("/api/schedule/override", { method: "PUT", body: { playlist: p.id } }); setTab("schedule"); }
      catch (e) { $("plmsg").textContent = e.message; }
    };
    const set = make("button", "", "Settings");
    set.onclick = () => openPlaylistSettings(p);
    row.append(text, open, play, set);
    return row;
  }));
}

$("addpl").onclick = async () => {
  const name = $("newpl").value.trim();
  if (!name) return;
  try {
    await api("/api/playlists", { method: "POST", body: { name } });
    $("newpl").value = "";
    $("plmsg").textContent = "";
    renderPlaylists();
  } catch (e) { $("plmsg").textContent = e.message; }
};
$("newpl").onkeydown = (e) => { if (e.key === "Enter") $("addpl").click(); };
$("plback").onclick = () => setTab("playlists");
$("plsettings").onclick = () => openPlaylistSettings(state.playlists.find((p) => p.id === state.playlistId));

let editing = null, confirmDelete = false;
function openPlaylistSettings(p) {
  editing = p;
  confirmDelete = false;
  $("plset-title").textContent = p.name;
  $("plset-name").value = p.name;
  $("plset-name").disabled = p.id === 1;
  const every = [...$("sch-preset").options].filter((o) => o.value !== "custom").map((o) => new Option(`Every ${o.text}`, o.value));
  if (p.every && !every.some((o) => Number(o.value) === p.every)) every.push(new Option(`Every ${hours(p.every)}`, String(p.every)));
  $("plset-every").replaceChildren(new Option("Same as the schedule", ""), ...every);
  $("plset-every").value = p.every ? String(p.every) : "";
  $("plset-order").value = p.ordering || "";
  $("plset-delete").hidden = p.id === 1;
  $("plset-delete").textContent = "Delete playlist";
  $("plset-msg").textContent = "";
  $("plset").showModal();
}
$("plset-close").onclick = () => $("plset").close();
$("plset-save").onclick = async () => {
  const body = { every: $("plset-every").value ? Number($("plset-every").value) : null, ordering: $("plset-order").value || null };
  if (editing.id !== 1) body.name = $("plset-name").value.trim();
  try {
    const p = await api(`/api/playlists/${editing.id}`, { method: "PUT", body });
    $("plset").close();
    if (state.tab === "playlist") { $("pltitle").textContent = p.name; await renderPlaylistHead(); }
    else if (state.tab === "playlists") renderPlaylists();
    else if (state.tab === "schedule") renderSchedule();
  } catch (e) { $("plset-msg").textContent = e.message; }
};
$("plset-delete").onclick = async () => {
  if (!confirmDelete) {
    confirmDelete = true;
    $("plset-delete").textContent = "Really delete it? Its works stay in the catalog.";
    return;
  }
  try {
    await api(`/api/playlists/${editing.id}`, { method: "DELETE" });
    $("plset").close();
    setTab("playlists");
  } catch (e) { $("plset-msg").textContent = e.message; }
};
async function renderPlaylistHead() {
  state.playlists = (await api("/api/playlists")).playlists;
  const p = state.playlists.find((x) => x.id === state.playlistId);
  $("pltitle").textContent = p ? `${p.name} · ${ruleText(p)}` : "";
}

// "+ Playlist" in the artwork dialog: tick the playlists this work belongs to.
function buildPlaylistMenu() {
  const w = state.work;
  const others = state.playlists.filter((p) => p.id !== 1);
  const rows = others.map((p) => {
    const inside = w.playlists.includes(p.id);
    const b = make("button", "", `${inside ? "✓ " : ""}${p.name}`);
    b.onclick = async () => {
      await api(`/api/playlists/${p.id}/works/${encodeURIComponent(w.id)}`, { method: inside ? "DELETE" : "PUT" });
      w.playlists = inside ? w.playlists.filter((x) => x !== p.id) : [...w.playlists, p.id];
      buildPlaylistMenu();
      if (state.tab === "playlist" && state.playlistId === p.id) load();
    };
    return b;
  });
  const input = make("input");
  input.type = "text";
  input.placeholder = "New playlist…";
  input.maxLength = 60;
  input.setAttribute("aria-label", "New playlist name");
  const add = make("button", "", "Create and add");
  add.onclick = async () => {
    if (!input.value.trim()) return;
    const p = await api("/api/playlists", { method: "POST", body: { name: input.value.trim() } });
    await api(`/api/playlists/${p.id}/works/${encodeURIComponent(w.id)}`, { method: "PUT" });
    state.playlists.push(p);
    w.playlists = [...w.playlists, p.id];
    buildPlaylistMenu();
  };
  $("plmenuitems").replaceChildren(...rows, input, add);
}

// One menu open at a time; a click elsewhere closes it.
document.addEventListener("click", (e) => {
  for (const m of document.querySelectorAll(".menu[open]")) if (!m.contains(e.target)) m.open = false;
});

// Dragging rows reorders them as you go; the order is saved when you let go.
let dragged = null, dragFrom = "";
$("queue").ondragstart = (e) => {
  dragged = e.target.closest?.(".qrow") || null;
  if (!dragged) return;
  dragFrom = queueIds().join();
  dragged.classList.add("dragging");
  e.dataTransfer.effectAllowed = "move";
  e.dataTransfer.setData("text/plain", dragged.dataset.id);
};
$("queue").ondragover = (e) => {
  const over = e.target.closest?.(".qrow");
  if (!dragged || !over) return;
  e.preventDefault();
  if (over === dragged) return;
  const r = over.getBoundingClientRect();
  $("queue").insertBefore(dragged, e.clientY < r.top + r.height / 2 ? over : over.nextSibling);
};
$("queue").ondragend = () => {
  if (!dragged) return;
  dragged.classList.remove("dragging");
  dragged = null;
  if (queueIds().join() !== dragFrom) saveOrder();
};

$("rules").onchange = (e) => {
  if (e.target.id === "sch-preset") state.customEvery = e.target.value === "custom"; // stay on Custom until another is picked
  showRuleParts();
  saveRules();
};
$("sch-addtime").onclick = () => {
  const t = $("sch-newtime").value;
  if (t) saveRules({ times: [...state.cfg.times, t] });
};
$("changenow").onclick = async () => {
  $("changenow").disabled = true;
  try {
    $("nowmsg").textContent = (await api("/api/schedule/now", { method: "POST" })).message;
    for (const wait of [2000, 5000, 9000, 15000]) setTimeout(poll, wait);
  } catch (e) { $("nowmsg").textContent = e.message; }
  $("changenow").disabled = false;
};

// One work's look and hold time for rotation.
const lookState = { w: null, layout: "", mat: null };
function openLook(w) {
  Object.assign(lookState, { w, layout: w.look.layout || "", mat: w.look.mat });
  $("look-title").textContent = w.title;
  $("look-title").classList.toggle("long", w.title.length > 120);
  $("look-pos").value = w.look.pos ?? 0.5;
  $("look-hold").value = w.hold_hours ?? "";
  $("look-holdnote").textContent = state.cfg.mode === "times" ? "Ignored while changing at set times." : "";
  $("look-layouts").querySelector("[data-layout=fill]").disabled = !w.can_fill;
  $("look-msg").textContent = "";
  updateLook();
  $("look").showModal();
}

function updateLook() {
  const { w, layout, mat } = lookState;
  const shown = layout || (w.fit === "full" ? "fill" : "mat");
  const fill = shown === "fill" && w.can_fill;
  const p = new URLSearchParams({ layout: fill ? "fill" : "mat", mat: mat || "ivory", pos: $("look-pos").value });
  $("look-preview").src = `/img/preview/${encodeURIComponent(w.id)}?${p}`;
  for (const b of $("look-layouts").querySelectorAll("button")) b.setAttribute("aria-pressed", b.dataset.layout === layout);
  for (const b of $("look-mats").children) b.setAttribute("aria-pressed", b.dataset.mat === (mat || "ivory"));
  $("look-mats").hidden = fill;
  $("look-posrow").hidden = !(fill && w.crop_loss >= 0.01);
}

$("look-layouts").onclick = (e) => {
  if (e.target.dataset.layout === undefined) return;
  lookState.layout = e.target.dataset.layout;
  updateLook();
};
$("look-pos").onchange = updateLook;
$("look-close").onclick = () => $("look").close();
async function saveLook(body) {
  try {
    await api(`/api/schedule/look/${encodeURIComponent(lookState.w.id)}`, { method: "PUT", body });
    $("look").close();
    renderSchedule();
  } catch (e) { $("look-msg").textContent = e.message; }
}
$("look-save").onclick = () => {
  const { w, layout, mat } = lookState;
  const fill = (layout || (w.fit === "full" ? "fill" : "mat")) === "fill";
  saveLook({ layout: layout || null, mat: !fill && mat ? mat : null,
    pos: fill && !$("look-posrow").hidden ? Number($("look-pos").value) : null,
    hold_hours: $("look-hold").value ? Number($("look-hold").value) : null });
};
$("look-reset").onclick = () => saveLook({ layout: null, mat: null, pos: null, hold_hours: null });

function updatePreview() {
  const w = state.work;
  const p = new URLSearchParams({ layout: state.layout, mat: state.mat, pos: state.pos });
  $("preview").src = `/img/preview/${encodeURIComponent(w.id)}?${p}`;
  for (const b of $("layouts").querySelectorAll("button")) b.setAttribute("aria-pressed", b.dataset.layout === state.layout);
  for (const b of $("mats").children) b.setAttribute("aria-pressed", b.dataset.mat === state.mat);
  $("mats").hidden = state.layout !== "mat";
  $("posrow").hidden = state.layout !== "fill" || w.crop_loss < 0.01;
  const pct = Math.round(w.crop_loss * 100);
  $("loss").textContent = !w.can_fill ? "Too different a shape or too small to fill the screen"
    : state.layout === "fill" && pct ? `Crops ${pct}% of the work` : "";
}

function clearFilters() {
  state.shelf = ""; $("q").value = ""; $("type").value = ""; $("source").value = ""; $("full").checked = false;
  for (const b of $("shelves").children) b.setAttribute("aria-pressed", false);
}

// Everything by one artist, across all museums.
function showArtist(name) {
  closeDetail();
  clearFilters();
  state.artist = name;
  state.tab = "discover";
  go(true);
  markTab();
  $("grid").replaceChildren();
  window.scrollTo(0, 0);
  load();
}

const idsIn = (list) => Array.from(list.children, (li) => li.dataset.id);

// Open a card, remembering its neighbours for the arrow keys. They are copied now because
// "More like this" is replaced by each work, and Favorites reloads when one is removed.
function browse(li) {
  const list = li.parentElement;
  Object.assign(state, { ids: idsIn(list), at: Array.prototype.indexOf.call(list.children, li), fromGrid: list === $("grid") });
  open(li.dataset.id);
}

async function step(by) {
  const at = state.at + by;
  if (at < 0) return;
  if (at >= state.ids.length) {
    // Past the last loaded card: fetch the next page of the grid, if there is one.
    if (!state.fromGrid || $("more").hidden || $("more").disabled) return;
    const ids = state.ids;
    $("more").disabled = true;
    await load(false);
    $("more").disabled = false;
    if (state.ids !== ids || !$("detail").open) return; // moved on while it loaded
    state.ids = idsIn($("grid"));
    if (at >= state.ids.length) return;
  }
  state.at = at;
  open(state.ids[at]);
}

async function open(id) {
  const opening = ++state.opening;
  const w = await api(`/api/works/${encodeURIComponent(id)}`);
  if (opening !== state.opening) return; // another work was picked, or the dialog was closed
  Object.assign(state, { work: w, layout: w.fit === "full" ? "fill" : "mat", pos: 0.5 });
  $("pos").value = 0.5;
  $("title").textContent = w.title;
  $("title").classList.toggle("long", w.title.length > 120);
  $("preview").alt = w.title;
  const rest = [w.date_text, w.medium, w.source_label].filter(Boolean).join(" · ");
  let who = w.artist;
  if (w.artist_searchable) {
    who = document.createElement("button");
    who.className = "link";
    who.textContent = w.artist;
    who.title = "See everything by this artist";
    who.onclick = () => showArtist(w.artist);
  }
  $("byline").replaceChildren(...(who ? [who, rest ? " · " : ""] : []), rest);
  const upload = w.source === "upload";
  $("page").href = /^https?:\/\//.test(w.page_url || "") ? w.page_url : "#";
  $("page").hidden = upload && !w.page_url;
  $("page").textContent = upload ? "Source page" : "Museum page";
  $("delete").hidden = !upload;
  $("delete").textContent = "Delete upload";
  delete $("delete").dataset.armed;
  $("layouts").querySelector("[data-layout=fill]").disabled = !w.can_fill;
  $("fav").textContent = w.favorite ? "♥ Favorited" : "♡ Favorite";
  $("keep").hidden = !w.favorite;
  $("plmenu").open = false;
  buildPlaylistMenu();
  $("jobmsg").textContent = "";
  $("similar").replaceChildren(...w.similar.map(card));
  $("morehead").hidden = !w.similar.length;
  updatePreview();
  const wasOpen = $("detail").open;
  if (!wasOpen) $("detail").showModal();
  go(wasOpen ? false : "dialog"); // closing it with Back returns to the list; stepping through works doesn't pile up entries
  $("detail").scrollTop = 0;
}

async function poll() {
  try {
    const s = await api("/api/status");
    let text = TV_TEXT[s.tv] || s.tv;
    if (s.index.running) text += ` · indexing (${s.index.count.toLocaleString()} works)`;
    for (const c of Object.values(s.index.crawls || {}))
      text += ` · adding ${c.label} ${Math.floor((100 * c.done) / (c.total || 1))}%${c.paused ? " (paused)" : ""}`;
    if (s.last_shown) text += ` · last: ${s.last_shown.title}`; // last, as a long title is cut off
    $("tvstatus").textContent = text;
    $("pair").hidden = s.paired;
    if (state.work && s.job.work_id === state.work.id) $("jobmsg").textContent = s.job.message;
    if (state.tab === "schedule" && !dragged && !$("look").open && (s.last_shown?.id ?? null) !== (state.shownId ?? null)) renderSchedule();
    if (state.tab === "discover" && !$("grid").children.length && s.index.count && !$("q").value) load();
  } catch { $("tvstatus").textContent = "Server unreachable"; }
}

let timer;
$("q").oninput = () => { clearTimeout(timer); timer = setTimeout(() => { go(); load(); }, 250); };
$("type").onchange = $("source").onchange = $("full").onchange = () => { go(true); load(); };
$("shuffle").onclick = () => {
  state.seed = 1 + Math.floor(Math.random() * 1e6);
  state.shelf = ""; state.artist = ""; $("q").value = "";
  for (const b of $("shelves").children) b.setAttribute("aria-pressed", false);
  go(true);
  load();
};
$("artist").onclick = () => { state.artist = ""; go(true); load(); };
$("more").onclick = () => load(false);
$("tabs").onclick = (e) => { if (e.target.dataset.tab) setTab(e.target.dataset.tab); };
$("close").onclick = () => $("detail").close();
$("detail").onclose = () => {
  state.opening++;
  if (skipClose) { skipClose = false; return; }
  if (history.state?.dialog) history.back(); // undo the entry opening it pushed
  else go(); // arrived straight at a work's address: just drop it from the URL
};
// A click on the backdrop targets the dialog itself, as does one on its padding, so check where it was.
// The press must start outside too, or releasing a drag there would close it.
const outside = (e) => {
  const r = $("detail").getBoundingClientRect();
  return e.target === $("detail") && (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom);
};
let pressedOutside = false;
$("detail").onpointerdown = (e) => { pressedOutside = outside(e); };
$("detail").onclick = (e) => { if (pressedOutside && outside(e)) $("detail").close(); };
$("detail").onkeydown = (e) => {
  const by = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
  if (!by || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.target === $("pos")) return; // the slider needs its arrows
  e.preventDefault();
  step(by);
};
$("layouts").onclick = (e) => { if (e.target.dataset.layout) { state.layout = e.target.dataset.layout; updatePreview(); } };
$("pos").onchange = () => { state.pos = Number($("pos").value); updatePreview(); };
$("show").onclick = async () => {
  $("show").disabled = true;
  try {
    const job = await api("/api/show", { method: "POST",
      body: { id: state.work.id, layout: state.layout, mat: state.mat, pos: state.pos } });
    $("jobmsg").textContent = job.message;
    for (const wait of [2000, 5000, 9000, 15000]) setTimeout(poll, wait);
  } catch (e) { $("jobmsg").textContent = e.message; }
  $("show").disabled = false;
};
$("fav").onclick = async () => {
  const w = state.work;
  const r = await api(`/api/favorites/${encodeURIComponent(w.id)}`, { method: w.favorite ? "DELETE" : "PUT" });
  w.favorite = r.favorite;
  $("fav").textContent = r.favorite ? "♥ Favorited" : "♡ Favorite";
  $("keep").hidden = !r.favorite;
  if (state.tab === "favorites") load();
};
$("keep").onclick = async () => {
  const fill = state.layout === "fill";
  try {
    await api(`/api/schedule/look/${encodeURIComponent(state.work.id)}`, { method: "PUT",
      body: { layout: state.layout, mat: fill ? null : state.mat, pos: fill ? state.pos : null } });
    $("jobmsg").textContent = "Saved. Rotation will show it this way.";
  } catch (e) { $("jobmsg").textContent = e.message; }
};
$("pair").onclick = async () => {
  $("tvstatus").textContent = "Press Allow on the TV…";
  $("pair").disabled = true;
  try { await api("/api/tv/pair", { method: "POST" }); await poll(); }
  catch (e) { $("tvstatus").textContent = e.message; }
  $("pair").disabled = false;
};

// ---- Adding your own art ----
const adding = { staged: null, run: 0 };

function openAdd() {
  adding.run++;  // a fetch still running from before belongs to that visit, not this one
  adding.staged = null;
  $("add-result").hidden = true;
  $("add-msg").textContent = "";
  $("add-url").value = "";
  $("add").showModal();
}

async function stage(request) {
  const run = ++adding.run;
  $("add-result").hidden = true;
  $("add-msg").textContent = "Checking how it fits…";
  $("add-pick").disabled = $("add-fetch").disabled = true;
  try {
    const r = await request();
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Something went wrong.");
    if (run !== adding.run) return;
    adding.staged = data;
    $("add-msg").textContent = "";
    showStaged(data);
  } catch (e) {
    if (run === adding.run) $("add-msg").textContent = e.message;
  } finally {
    $("add-pick").disabled = $("add-fetch").disabled = false;
  }
}

const stageFile = (file) => {
  if (!file) return;
  if (file.size > 80 * 1024 * 1024) { $("add-msg").textContent = "That file is too large (over 80 MB)."; return; }
  stage(() => fetch(`/api/uploads/file?${new URLSearchParams({ name: file.name || "" })}`,
    { method: "POST", body: file, headers: { "Content-Type": "application/octet-stream" } }));
};
const stageLink = (url) => stage(() => fetch("/api/uploads/link",
  { method: "POST", body: JSON.stringify({ url }), headers: { "Content-Type": "application/json" } }));

// The work on a black 16:9 screen. When filling would crop it, the part kept is outlined
// and the rest shaded, so "loses 23%" becomes something you can see.
function drawStaged(img, s) {
  const c = $("add-canvas"), g = c.getContext("2d"), W = c.width, H = c.height;
  g.fillStyle = "#000";
  g.fillRect(0, 0, W, H);
  const k = Math.min((W * 0.94) / img.width, (H * 0.94) / img.height);
  const w = img.width * k, h = img.height * k, x = (W - w) / 2, y = (H - h) / 2;
  g.drawImage(img, x, y, w, h);
  if (!s.ok || !s.can_fill || s.crop_loss < 0.01) return;
  const r = 16 / 9;
  const cw = w / h > r ? h * r : w, ch = w / h > r ? h : w / r;
  const cx = x + (w - cw) / 2, cy = y + (h - ch) / 2;
  g.fillStyle = "rgb(0 0 0 / .6)";
  g.fillRect(x, y, w, cy - y);
  g.fillRect(x, cy + ch, w, y + h - cy - ch);
  g.fillRect(x, cy, cx - x, ch);
  g.fillRect(cx + cw, cy, x + w - cx - cw, ch);
  g.setLineDash([8, 6]);
  g.strokeStyle = "#fff";
  g.lineWidth = 2;
  g.strokeRect(cx, cy, cw, ch);
}

function showStaged(s) {
  const img = new Image();
  img.onload = () => drawStaged(img, s);
  img.src = `/img/staged/${s.token}`;
  $("add-verdict").className = `verdict ${s.level}`;
  $("add-verdict").textContent = `${s.width} × ${s.height}. ${s.message}`;
  const cropNote = s.ok && s.can_fill && s.crop_loss >= 0.01 ? "The outline shows what stays if it fills the screen. " : "";
  $("add-note").textContent = cropNote + (s.note || "");
  $("add-title").value = s.title || "";
  $("add-artist").value = s.artist || "";
  $("add-date").value = s.date_text || "";
  $("add-save").disabled = !s.ok;
  $("add-save").textContent = s.level === "soft" ? "Add anyway" : "Add";
  $("add-existing").hidden = !s.existing;
  if (s.existing) $("add-note").textContent = "This image has already been added. Adding it again updates its details.";
  $("add-result").hidden = false;
}

$("addart").onclick = openAdd;
$("add-close").onclick = () => $("add").close();
$("add-pick").onclick = () => $("add-file").click();
$("add-file").onchange = () => { stageFile($("add-file").files[0]); $("add-file").value = ""; };
$("add-linkform").onsubmit = (e) => {
  e.preventDefault();
  const url = $("add-url").value.trim();
  if (url) stageLink(url);
};
$("add").ondragover = (e) => { e.preventDefault(); $("add").classList.add("dragover"); };
$("add").ondragleave = (e) => { if (e.target === $("add")) $("add").classList.remove("dragover"); };
$("add").ondrop = (e) => {
  e.preventDefault();
  $("add").classList.remove("dragover");
  const file = [...e.dataTransfer.files].find((f) => f.type.startsWith("image/") || /\.hei[cf]$/i.test(f.name));
  if (file) return stageFile(file);
  const url = e.dataTransfer.getData("text/uri-list") || e.dataTransfer.getData("text/plain");
  if (/^https?:\/\//.test(url.trim())) { $("add-url").value = url.trim(); stageLink(url.trim()); }
};
$("add").onpaste = (e) => {
  if (e.target.tagName === "INPUT") return; // typing or pasting into a field
  const file = [...e.clipboardData.files].find((f) => f.type.startsWith("image/"));
  if (file) { e.preventDefault(); stageFile(file); return; }
  const text = e.clipboardData.getData("text/plain").trim();
  if (/^https?:\/\//.test(text)) { e.preventDefault(); $("add-url").value = text; stageLink(text); }
};
$("add-save").onclick = async () => {
  $("add-save").disabled = true;
  try {
    const { id } = await api("/api/uploads", { method: "POST", body: { token: adding.staged.token,
      title: $("add-title").value, artist: $("add-artist").value, date_text: $("add-date").value } });
    $("add").close();
    if (state.tab === "discover") load();
    Object.assign(state, { ids: [id], at: 0, fromGrid: false });
    open(id);
  } catch (e) {
    $("add-msg").textContent = e.message;
    $("add-save").disabled = false;
  }
};
$("add-existing").onclick = () => {
  const id = adding.staged.existing;
  $("add").close();
  Object.assign(state, { ids: [id], at: 0, fromGrid: false });
  open(id);
};
// No alert box: the first press asks, the second deletes.
$("delete").onclick = async () => {
  const b = $("delete");
  if (!b.dataset.armed) { b.dataset.armed = "1"; b.textContent = "Press again to delete it for everyone"; return; }
  try {
    await api(`/api/uploads/${encodeURIComponent(state.work.id)}`, { method: "DELETE" });
    $("detail").close();
    if (state.tab !== "schedule" && state.tab !== "playlists") load();
  } catch (e) { $("jobmsg").textContent = e.message; }
};

(async () => {
  const meta = await api("/api/meta");
  for (const s of meta.sources) $("source").add(new Option(s.label, s.id));
  for (const s of meta.shelves) {
    const b = document.createElement("button");
    b.textContent = s.label;
    b.dataset.shelf = s.id;
    b.setAttribute("aria-pressed", false);
    b.onclick = () => {
      state.shelf = state.shelf === s.id ? "" : s.id;
      for (const other of $("shelves").children) other.setAttribute("aria-pressed", other === b && !!state.shelf);
      go(true);
      load();
    };
    $("shelves").append(b);
  }
  state.matColors = meta.mats;
  state.playlists = (await api("/api/playlists")).playlists;
  for (const [name, color] of Object.entries(meta.mats)) {
    const b = document.createElement("button");
    b.dataset.mat = name; b.title = name; b.setAttribute("aria-label", `${name} mat`);
    b.style.background = color;
    b.onclick = () => { state.mat = name; localStorage.setItem("mat", name); updatePreview(); };
    $("mats").append(b);
    const c = b.cloneNode();
    c.onclick = () => { lookState.mat = name; updateLook(); };
    $("look-mats").append(c);
  }
  navigating = true;
  const work = readUrl();
  await showList(history.state);
  navigating = false;
  go(); // fills in what the address was missing, such as the shuffle seed
  if (work) {
    navigating = true; // the entry already exists; opening it must not push another
    await openFromUrl(work);
    navigating = false;
  }
  poll();
  setInterval(poll, 10000);
})();
