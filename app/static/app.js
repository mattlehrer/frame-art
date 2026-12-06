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
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Something went wrong.");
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
  $("rotation").hidden = state.tab !== "favorites";
  $("schedule").hidden = state.tab !== "schedule";
  $("artist").hidden = !state.artist;
  $("artist").textContent = `${state.artist} ×`;
  $("artist").setAttribute("aria-label", `Stop showing only ${state.artist}`);
  let data;
  try {
    if (discover) {
      const p = new URLSearchParams({ q: $("q").value, shelf: state.shelf, type: $("type").value,
        source: $("source").value, full_only: $("full").checked, seed: state.seed, offset: state.offset, artist: state.artist });
      data = await api(`/api/works?${p}`);
    } else {
      data = await api(`/api/${state.tab}`);
    }
    if (state.tab === "schedule") data = showSchedule(data);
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
  $("note").textContent = state.tab === "schedule" ? (total ? "Coming up" : "") : total ? `${total.toLocaleString()} works` : {
    discover: "Nothing found. The catalog may still be loading.",
    favorites: "No favorites yet. Open a work and tap Favorite.",
    schedule: "",
    history: "Nothing has been shown yet." }[state.tab];
}

const WHEN = new Intl.DateTimeFormat(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" });
const EVERY = (h) => (h === 1 ? "every hour" : h === 24 ? "every day" : h === 168 ? "every week" : `every ${h} hours`);

// The Schedule tab: when the next change is and the works lined up after it.
function showSchedule(s) {
  const at = (t) => (t * 1000 >= Date.now() ? WHEN.format(new Date(t * 1000))
    : s.tv === "art" ? "any moment now" : "as soon as the TV is in art mode");
  let next;
  if (!s.favorites) next = "Rotation has nothing to show. Add some favorites first.";
  else if (!s.enabled) next = "Rotation is off. Turn it on from the Favorites tab.";
  else if (!s.upcoming.length) next = "Rotation has nothing new to change to: the only favorite is already showing.";
  else {
    next = `Changing ${EVERY(s.hours)}. Next change: ${at(s.next_at)}.`;
    if (s.due && s.tv !== "art") next += ` It's due, but the TV isn't in art mode (${TV_TEXT[s.tv] || s.tv}).`;
    else if (s.due && s.waiting) next += " Another request is still waiting to be shown.";
  }
  $("next").textContent = next;
  $("nowshowing").textContent = s.now ? `On the TV now: ${s.now.title}${s.now.artist ? `, ${s.now.artist}` : ""}` : "";
  const works = s.upcoming.map((w) => ({ ...w, date_text: s.enabled ? at(w.at) : "", artist: "" }));
  return { works, total: works.length };
}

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
  $("detail").close();
  clearFilters();
  state.artist = name;
  state.tab = "discover";
  for (const b of $("tabs").children) b.setAttribute("aria-pressed", b.dataset.tab === "discover");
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
  $("page").href = /^https:\/\//.test(w.page_url || "") ? w.page_url : "#";
  $("layouts").querySelector("[data-layout=fill]").disabled = !w.can_fill;
  $("fav").textContent = w.favorite ? "♥ Favorited" : "♡ Favorite";
  $("jobmsg").textContent = "";
  $("similar").replaceChildren(...w.similar.map(card));
  $("morehead").hidden = !w.similar.length;
  updatePreview();
  if (!$("detail").open) $("detail").showModal();
  $("detail").scrollTop = 0;
}

async function poll() {
  try {
    const s = await api("/api/status");
    let text = TV_TEXT[s.tv] || s.tv;
    if (s.last_shown) text += ` · last: ${s.last_shown.title}`;
    if (s.index.running) text += ` · indexing (${s.index.count.toLocaleString()} works)`;
    for (const c of Object.values(s.index.crawls || {}))
      text += ` · adding ${c.label} ${Math.floor((100 * c.done) / (c.total || 1))}%${c.paused ? " (paused)" : ""}`;
    $("tvstatus").textContent = text;
    $("pair").hidden = s.paired;
    if (state.work && s.job.work_id === state.work.id) $("jobmsg").textContent = s.job.message;
    if (state.tab === "discover" && !$("grid").children.length && s.index.count && !$("q").value) load();
  } catch { $("tvstatus").textContent = "Server unreachable"; }
}

let timer;
$("q").oninput = () => { clearTimeout(timer); timer = setTimeout(load, 250); };
$("type").onchange = $("source").onchange = $("full").onchange = () => load();
$("shuffle").onclick = () => {
  state.seed = 1 + Math.floor(Math.random() * 1e6);
  state.shelf = ""; state.artist = ""; $("q").value = "";
  for (const b of $("shelves").children) b.setAttribute("aria-pressed", false);
  load();
};
$("artist").onclick = () => { state.artist = ""; load(); };
$("more").onclick = () => load(false);
$("tabs").onclick = (e) => {
  if (!e.target.dataset.tab) return;
  state.tab = e.target.dataset.tab;
  for (const b of $("tabs").children) b.setAttribute("aria-pressed", b === e.target);
  $("grid").replaceChildren();
  load();
};
$("close").onclick = () => $("detail").close();
$("detail").onclose = () => state.opening++;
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
  if (state.tab === "favorites") load();
};
$("pair").onclick = async () => {
  $("tvstatus").textContent = "Press Allow on the TV…";
  $("pair").disabled = true;
  try { await api("/api/tv/pair", { method: "POST" }); await poll(); }
  catch (e) { $("tvstatus").textContent = e.message; }
  $("pair").disabled = false;
};
$("rotate").onchange = () => api("/api/settings", { method: "PUT", body: { rotation_hours: Number($("rotate").value) } });

(async () => {
  const meta = await api("/api/meta");
  for (const s of meta.sources) $("source").add(new Option(s.label, s.id));
  for (const s of meta.shelves) {
    const b = document.createElement("button");
    b.textContent = s.label;
    b.setAttribute("aria-pressed", false);
    b.onclick = () => {
      state.shelf = state.shelf === s.id ? "" : s.id;
      for (const other of $("shelves").children) other.setAttribute("aria-pressed", other === b && !!state.shelf);
      load();
    };
    $("shelves").append(b);
  }
  for (const [name, color] of Object.entries(meta.mats)) {
    const b = document.createElement("button");
    b.dataset.mat = name; b.title = name; b.setAttribute("aria-label", `${name} mat`);
    b.style.background = color;
    b.onclick = () => { state.mat = name; localStorage.setItem("mat", name); updatePreview(); };
    $("mats").append(b);
  }
  $("rotate").value = String((await api("/api/settings")).rotation_hours);
  load();
  poll();
  setInterval(poll, 10000);
})();
