"use strict";
// No framework and no build step. File names are untrusted: they only ever reach the page as text nodes, never as HTML.

// ---- small helpers ----

function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "value") el.value = v;
    else if (k === "style") Object.assign(el.style, v);
    else if (k in el && typeof v !== "string") el[k] = v;
    else el.setAttribute(k, v);
  }
  el.append(...children.flat(Infinity).filter((c) => c != null && c !== false));
  return el;
}

const ICONS = {
  library: "M4 4h4v16H4zM10 4h4v16h-4zM17 4l4 15-3 1-4-15z", activity: "M3 12h4l3-8 4 16 3-8h4",
  settings: "M4 7h10M18 7h2M4 17h2M10 17h10M16 5v4M8 15v4", system: "M3 5h18v11H3zM8 20h8M12 16v4",
  search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM16 16l5 5", scan: "M20 11a8 8 0 0 0-14-4L3 10M3 4v6h6M4 13a8 8 0 0 0 14 4l3-3M21 20v-6h-6",
  x: "M6 6l12 12M18 6L6 18", menu: "M4 6h16M4 12h16M4 18h16", chevron: "M9 6l6 6-6 6", left: "M15 6l-6 6 6 6",
  pause: "M8 5v14M16 5v14", play: "M7 4l13 8-13 8z", out: "M10 4H4v16h6M15 8l4 4-4 4M19 12H9",
  grid: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z", list: "M4 6h16M4 12h16M4 18h16",
};
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "i");
  svg.setAttribute("aria-hidden", "true");
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
  p.setAttribute("d", ICONS[name]);
  svg.append(p);
  return svg;
}

function bytes(n) {
  if (!n) return "0 B";
  const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), 4);
  return `${(n / 1024 ** i).toFixed(i > 2 ? 1 : 0)} ${["B", "KB", "MB", "GB", "TB"][i]}`;
}
function duration(s) {
  s = Math.round(s);
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
}
function ago(t) {
  if (!t) return "never";
  const s = Date.now() / 1000 - t;
  if (s < 45) return "just now";
  return s < 86400 ? `${duration(Math.max(s, 60))} ago` : new Date(t * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}
const when = (t) => (t ? new Date(t * 1000).toLocaleString() : "");
const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`;

function toast(text, bad) {
  const el = h("div", { class: "toast" + (bad ? " bad" : "") }, text);
  document.getElementById("toasts").append(el);
  setTimeout(() => el.remove(), bad ? 8000 : 4000);
}

async function api(path, method = "GET", data) {
  let res;
  try {
    res = await fetch("api/" + path, {
      method, headers: { "X-Requested-With": "audiofix", ...(data ? { "Content-Type": "application/json" } : {}) },
      body: data ? JSON.stringify(data) : undefined,
    });
  } catch {
    throw new Error("Can't reach plex-audiofix. Is the container running?");
  }
  const out = await res.json().catch(() => ({}));
  if (res.status === 401 && user) {
    user = null;
    boot();
  }
  if (!res.ok) throw Object.assign(new Error(out.error || `Request failed (${res.status}).`), { fields: out.fields, status: res.status });
  return out;
}

// Runs an action from a button: disables it meanwhile and reports problems.
const act = (fn) => async (e) => {
  const b = e.currentTarget;
  e.stopPropagation();
  b.disabled = true;
  try {
    await fn(e);
  } catch (err) {
    toast(err.message, true);
  } finally {
    b.disabled = false;
  }
};

function dialog(content) {
  const close = () => d.close();
  const d = h("dialog", { onclose: () => d.remove(), onclick: (e) => e.target === d && close() },
    h("div", {}, h("button", { class: "btn plain x", "aria-label": "Close", onclick: close }, icon("x")), content));
  document.body.append(d);
  d.showModal();
  return d;
}

function confirmDialog(title, text, action, danger) {
  return new Promise((resolve) => {
    let answer = false;
    const d = dialog([h("h2", {}, title), h("p", {}, text), h("div", { class: "row" },
      h("button", { class: "btn " + (danger ? "danger" : "primary"), onclick: () => { answer = true; d.close(); } }, action),
      h("button", { class: "btn", onclick: () => d.close() }, "Cancel"))]);
    d.addEventListener("close", () => resolve(answer));
  });
}

// ---- state ----

let user = null, status = null, view = null, languages = {}, pollTimer = null, signature = "", renderId = 0;
const root = document.getElementById("app");
const openSeasons = new Set();

const STATUS = {
  ok: ["good", "In order"], single_audio: ["good", "One audio track"], no_audio: ["", "No audio"], needs_fix: ["todo", "Needs fixing"],
  hardlinked: ["wait", "Waiting for torrent"], no_preferred: ["tag", "Language not found"], manual: ["good", "Set by you"],
  error: ["bad", "Error"], new: ["", "Not read yet"],
};
const EXPLAIN = {
  ok: "The right language is already first.", single_audio: "There is only one audio track, so there is nothing to reorder.",
  no_audio: "This file has no audio tracks.", needs_fix: "The wrong audio track comes first.",
  hardlinked: "This file shares its data with a torrent that is still seeding. It will be fixed once the torrent is removed. Fixing it now makes a separate copy, which uses more disk space.",
  no_preferred: "None of the audio tracks is tagged with a language you prefer. If you know which track is right, pick it below and set its language.",
  manual: "You chose this track order, so automatic fixing leaves the file alone.", new: "This file will be read during the next scan.",
};
const langName = (code) => (code === "und" ? "Unknown" : languages[code] || code);
const channels = (n) => ({ 1: "mono", 2: "2.0", 6: "5.1", 7: "6.1", 8: "7.1" }[n] || (n ? `${n} ch` : ""));

function statusTag(f) {
  if (f.job === "running") return h("span", { class: "st todo" }, "Fixing now");
  if (f.job === "queued") return h("span", { class: "st todo" }, "Queued");
  const [cls, label] = STATUS[f.status] || ["", f.status];
  return h("span", { class: "st " + cls, title: f.detail || EXPLAIN[f.status] || "" }, f.status === "ok" && f.fixed_at ? "Fixed" : label,
    !f.monitored && h("span", { class: "dim" }, "(not monitored)"));
}
function lane(tracks, preferred) {
  const audio = tracks.filter((t) => t.type === "audio");
  const want = preferred.find((l) => audio.some((t) => t.lang === l));
  return h("span", { class: "lane" }, audio.map((t) => h("span", { class: "trk" + (t.lang === want && !t.commentary ? " want" : ""), title: [langName(t.lang), t.title].filter(Boolean).join(", ") },
    h("b", {}, t.lang.toUpperCase()), [t.codec, channels(t.channels)].filter(Boolean).join(" "))));
}
const order = (s) => h("span", { class: "lane" }, (s || "").split("/").filter(Boolean).map((l) => h("span", { class: "trk" }, h("b", {}, l.toUpperCase()))));
const bar = (f, big) => h("div", { class: "bar" + (big ? " big" : "") }, h("i", { style: { transform: `scaleX(${f})` } }));
const fraction = (c) => (c.total ? Math.min(c.done / c.total, 1) : 0);

// ---- signing in ----

function gate(setup, minPassword) {
  const error = h("p", { class: "error-text", role: "alert", hidden: true });
  const name = h("input", { name: "username", autocomplete: "username", required: true, autocapitalize: "none", autofocus: true });
  const pass = h("input", { name: "password", type: "password", autocomplete: setup ? "new-password" : "current-password", required: true });
  const again = setup && h("input", { type: "password", autocomplete: "new-password", required: true });
  const remember = h("input", { type: "checkbox" });
  const button = h("button", { class: "btn primary" }, setup ? "Create account" : "Sign in");
  const fail = (m) => { error.textContent = m; error.hidden = false; };
  root.replaceChildren(h("div", { class: "gate" }, h("form", {
    onsubmit: async (e) => {
      e.preventDefault();
      if (setup && pass.value !== again.value) return fail("The two passwords don't match.");
      button.disabled = true;
      try {
        await api(setup ? "setup" : "login", "POST", { username: name.value, password: pass.value, remember: remember.checked });
        await boot();
      } catch (err) {
        fail(err.message);
        button.disabled = false;
        pass.select();
      }
    },
  },
  h("div", { class: "brand" }, h("img", { src: "static/icon.svg", alt: "" }), "plex-audiofix"),
  setup && h("p", {}, "Create the account that protects this page. There is only one, so do it now rather than leaving it open."),
  h("label", {}, "Username", name),
  h("label", {}, "Password", pass, setup && h("span", { class: "dim" }, `At least ${minPassword} characters`)),
  setup && h("label", {}, "Password again", again),
  !setup && h("label", { class: "check" }, remember, "Keep me signed in"),
  error, button)));
  name.focus();
}

// ---- frame ----

const NAV = [
  ["library", "Library", "library"], ["library?kind=movie", "Movies"], ["library?kind=show", "TV shows"],
  ["queue", "Activity", "activity"], ["queue", "Queue"], ["history", "History"],
  ["settings", "Settings", "settings"], ["system", "System", "system"], ["system", "Status"], ["logs", "Logs"],
];
let side, nowPanel, main, queueBadge, healthBadge;

function frame() {
  nowPanel = h("div", { class: "now" });
  queueBadge = h("span", { class: "badge num", hidden: true });
  healthBadge = h("span", { class: "badge alert num", hidden: true });
  side = h("aside", { class: "side", onclick: (e) => e.target.closest("a") && side.classList.remove("open") },
    h("a", { class: "brand", href: "#/library" }, h("img", { src: "static/icon.svg", alt: "" }), "plex-audiofix"),
    h("nav", { "aria-label": "Main" }, NAV.map(([to, label, ic]) => h("a", { href: "#/" + to, class: ic ? "" : "sub" }, ic && icon(ic), label,
      to === "queue" && ic && queueBadge, to === "system" && ic && healthBadge))),
    nowPanel);
  main = h("main", {});
  root.replaceChildren(side, h("header", { class: "head" },
    h("button", { class: "btn plain menu", "aria-label": "Menu", onclick: (e) => { e.stopPropagation(); side.classList.toggle("open"); } }, icon("menu")),
    searchBox(), h("span", { class: "grow" }),
    h("button", { class: "btn plain", title: "Look for new and changed files", onclick: act(async () => { await api("scan", "POST", {}); toast("Scan started"); poll(); }) }, icon("scan"), h("span", {}, "Scan library")),
    h("button", { class: "btn plain", title: `Signed in as ${user}`, "aria-label": "Sign out", onclick: act(async () => { await api("logout", "POST", {}); user = null; boot(); }) }, icon("out"))), main);
  main.addEventListener("click", () => side.classList.remove("open"));
}

function searchBox() {
  let timer, seq = 0, at = -1;
  const results = h("div", { class: "results", hidden: true });
  const close = () => { results.hidden = true; at = -1; };
  const input = h("input", {
    type: "search", placeholder: "Search titles and files", "aria-label": "Search titles and files",
    oninput: () => {
      clearTimeout(timer);
      const q = input.value.trim(), mine = ++seq;
      if (!q) return close();
      timer = setTimeout(async () => {
        const r = await api(`titles?size=8&q=${encodeURIComponent(q)}`).catch(() => null);
        if (!r || mine !== seq) return;
        at = -1;
        results.replaceChildren(...(r.items.length ? r.items.map((t) => h("a", { href: `#/title/${t.id}`, onclick: () => { close(); input.value = ""; } },
          h("span", { class: "grow" }, t.name, " ", h("span", { class: "dim" }, t.year || "")), h("span", { class: "dim" }, t.kind === "show" ? plural(t.files, "episode") : "Movie")))
          : [h("p", { class: "dim" }, `Nothing matches "${q}".`)]));
        if (r.total > 8) results.append(h("a", { href: `#/library?q=${encodeURIComponent(q)}`, onclick: close }, `Show all ${r.total.toLocaleString()} matches`));
        results.hidden = false;
      }, 180);
    },
    onkeydown: (e) => {
      const links = [...results.querySelectorAll("a")];
      if (e.key === "Escape") close();
      else if (e.key === "Enter") {
        if (links[at]) links[at].click();
        else if (input.value.trim()) location.hash = `#/library?q=${encodeURIComponent(input.value.trim())}`;
        seq++;
        clearTimeout(timer);
        close();
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        at = Math.max(-1, Math.min(links.length - 1, at + (e.key === "ArrowDown" ? 1 : -1)));
        links.forEach((l, i) => l.classList.toggle("on", i === at));
      }
    },
  });
  return h("div", { class: "search", onfocusout: (e) => !e.currentTarget.contains(e.relatedTarget) && setTimeout(close, 150) }, icon("search"), input, results);
}

async function poll() {
  clearTimeout(pollTimer);
  if (!user) return;
  if (!document.hidden) {
    try {
      status = await api("status");
      showNow();
      view?.onStatus?.(status);
      const s = JSON.stringify([status.counts, status.posters, status.queued, status.current?.id, status.paused, status.scan.running, status.checking > 0]);
      // Redraw lists when something changed, but never under an open dialog.
      if (signature && s !== signature && view?.live && !document.querySelector("dialog")) render(true);
      if (!document.querySelector("dialog")) signature = s;
    } catch { /* the next poll tries again */ }
  }
  if (user) pollTimer = setTimeout(poll, status?.current || status?.scan.running || status?.checking ? 1200 : 5000);
}
document.addEventListener("visibilitychange", () => !document.hidden && poll());

function showNow() {
  const { current: c, scan, queued, paused } = status;
  queueBadge.hidden = !queued && !c;
  queueBadge.textContent = queued + (c ? 1 : 0);
  healthBadge.hidden = !status.health;
  healthBadge.textContent = status.health;
  nowPanel.replaceChildren(...(c ? [
    h("span", { class: "dim" }, c.phase), h("a", { class: "label", href: "#/queue", title: c.path }, c.label), bar(fraction(c)),
    h("span", { class: "dim num" }, `${Math.round(fraction(c) * 100)}%`, c.eta != null && c.phase === "Remuxing" ? `, ${duration(c.eta)} left` : "")]
    : scan.running ? [h("span", { class: "label" }, "Scanning library"), bar(scan.total ? scan.done / scan.total : 0), h("span", { class: "dim num" }, scan.total ? `${scan.done.toLocaleString()} of ${scan.total.toLocaleString()} files` : "Finding files")]
      : [h("span", { class: "label" }, paused ? "Queue paused" : "Idle"), h("span", { class: "dim" }, `Last scan ${ago(scan.last)}`)]));
}

// ---- library ----

const FILTERS = [["", "All"], ["needs_fix", "Needs fixing"], ["hardlinked", "Waiting for torrent"], ["no_preferred", "Language not found"], ["error", "Errors"], ["fixed", "Fixed"], ["manual", "Set by you"], ["unmonitored", "Not monitored"]];

const noPoster = new Set(); // addresses that had no image, so redraws during a scan don't ask again
function poster(t) {
  const art = h("div", { class: "art" }, h("span", {}, t.name));
  const src = `api/titles/${t.id}/poster?v=${encodeURIComponent(t.art || "")}`; // changes when Plex finds or replaces the poster
  if (!noPoster.has(src)) {
    const img = h("img", { alt: "", loading: "lazy", onerror: () => { noPoster.add(src); img.remove(); } });
    img.src = src;
    art.append(img);
  }
  return art;
}
function split(t) {
  return h("div", { class: "split" }, [["s-good", t.good], ["s-todo", t.todo], ["s-tag", t.untagged], ["s-bad", t.errors]].map(([c, n]) => n > 0 && h("i", { class: c, style: { flex: n } })));
}
function titleSummary(t) {
  if (t.errors) return plural(t.errors, "error");
  if (t.todo) return t.kind === "movie" && t.files === 1 ? "Needs fixing" : `${t.todo} of ${t.files} need fixing`;
  if (t.untagged) return t.files === 1 ? "Language not found" : `${t.untagged} with no match`;
  return t.kind === "show" ? plural(t.files, "episode") : "In order";
}
const url = (path, params) => {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v && v !== 1));
  return `#/${path}${q.size ? "?" + q : ""}`;
};
function pager(r, go) {
  return r.pages > 1 && h("div", { class: "row" },
    h("button", { class: "btn", disabled: r.page <= 1, onclick: () => go(r.page - 1) }, icon("left"), "Previous"),
    h("span", { class: "dim num" }, `Page ${r.page} of ${r.pages}`),
    h("button", { class: "btn", disabled: r.page >= r.pages, onclick: () => go(r.page + 1) }, "Next", icon("chevron")));
}

async function libraryView(_, p) {
  const r = await api("titles?" + new URLSearchParams(p));
  const go = (change) => { location.hash = url("library", { ...p, page: "", ...change }); };
  const c = status.counts, asTable = localStorage.view === "table";
  const heading = p.q ? `Results for "${p.q}"` : p.kind === "movie" ? "Movies" : p.kind === "show" ? "TV shows" : "Library";
  const shown = FILTERS.filter(([k]) => !k || k === p.filter || k === "needs_fix" || k === "fixed" || (k === "unmonitored" ? false : c[k]));
  const body = !r.items.length ? emptyLibrary(p, go) : asTable ? h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, ["Title", "Year", "Type", "Files", "Status"].map((x) => h("th", {}, x)))),
    h("tbody", {}, r.items.map((t) => h("tr", { class: "link", onclick: () => { location.hash = `#/title/${t.id}`; } },
      h("td", {}, h("a", { class: "name", href: `#/title/${t.id}` }, t.name)), h("td", { class: "num" }, t.year || ""), h("td", {}, t.kind === "show" ? "TV show" : "Movie"),
      h("td", { class: "num" }, t.files), h("td", {}, h("span", { class: "st " + (t.errors ? "bad" : t.todo ? "todo" : t.untagged ? "tag" : "good") }, titleSummary(t))))))))
    : h("div", { class: "posters" }, r.items.map((t) => h("a", { class: "poster" + (t.monitored ? "" : " off"), href: `#/title/${t.id}` }, poster(t), split(t),
      h("div", { class: "meta" }, h("div", { class: "name", title: t.name }, t.name), h("div", { class: "sub" }, [t.year, titleSummary(t)].filter(Boolean).join(", "))))));
  return {
    live: true, nodes: [
      status.dry_run && c.total > 0 && h("div", { class: "notice" }, h("span", { class: "grow" },
        c.needs_fix ? `Dry run is on. ${plural(c.needs_fix, "file")} would be fixed; nothing is changed until you turn it off or fix a file yourself.` : "Dry run is on, so new files won't be fixed automatically."),
      h("button", { class: "btn", onclick: act(() => turnOffDryRun()) }, "Turn off dry run")),
      h("div", { class: "row" }, h("h1", { class: "grow" }, heading),
        h("select", { "aria-label": "Sort by", onchange: (e) => go({ sort: e.target.value }) }, [["name", "Name"], ["added", "Recently added"], ["attention", "Needs attention"]].map(([v, l]) => h("option", { value: v, selected: (p.sort || "name") === v }, l))),
        h("button", { class: "btn", "aria-label": asTable ? "Show posters" : "Show table", title: asTable ? "Show posters" : "Show table", onclick: () => { localStorage.view = asTable ? "posters" : "table"; render(); } }, icon(asTable ? "grid" : "list"))),
      h("div", { class: "filters" }, shown.map(([k, l]) => h("button", { "aria-pressed": String((p.filter || "") === k), onclick: () => go({ filter: k }) }, l, k && k !== "unmonitored" && h("span", { class: "num" }, ` ${c[k].toLocaleString()}`)))),
      body, pager(r, (page) => { go({ page }); scrollTo(0, 0); })],
  };
}
function emptyLibrary(p, go) {
  if (p.q || p.filter || p.kind) {
    return h("div", { class: "empty" }, h("h2", {}, p.filter === "needs_fix" ? "Nothing needs fixing" : "Nothing here"),
      h("button", { class: "btn", onclick: () => go({ q: "", filter: "", kind: "" }) }, "Show the whole library"));
  }
  return status.scan.running ? h("div", { class: "empty" }, h("h2", {}, "Reading your library"), h("p", {}, "Titles appear here as they are found."))
    : h("div", { class: "empty" }, h("h2", {}, "No media found"), h("p", {}, "Check that Media folders points at your library inside the container, then scan again."), h("a", { class: "btn primary", href: "#/settings" }, "Open settings"));
}
async function turnOffDryRun() {
  const n = status.counts.needs_fix;
  const text = n ? `${plural(n, "file")} will be queued and rewritten one at a time. Nothing is re-encoded, and each copy is checked before it replaces the original, but a large library can take hours. You can pause at any time.`
    : "New files that need it will be fixed as they arrive.";
  if (!await confirmDialog("Turn off dry run?", text, n ? `Fix ${plural(n, "file")}` : "Turn off dry run")) return false;
  const r = await api("settings", "PUT", { changes: { dry_run: false } });
  toast(r.queued ? `${plural(r.queued, "file")} queued` : "Dry run is off");
  await poll();
  return true;
}

// ---- one title ----

async function titleView(id) {
  const t = await api(`titles/${id}`);
  const preferred = t.languages || t.default_languages;
  const seasons = new Map();
  for (const f of t.files) {
    const key = t.kind === "show" ? f.season : "files";
    seasons.set(key, [...(seasons.get(key) || []), f]);
  }
  const todo = t.files.filter((f) => f.status === "needs_fix" && !f.job).length;
  const patch = async (change, said) => { const r = await api(`titles/${id}`, "PATCH", change); toast(r.queued ? `${said}. ${plural(r.queued, "file")} queued.` : said); render(true); };
  const table = (files) => h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["File", "Audio, in playing order", "Status", "Size"].map((x, i) => h("th", { class: i === 3 ? "right" : "" }, x)))),
    h("tbody", {}, files.map((f) => h("tr", { class: "link", onclick: () => fileDialog(f.id) },
      h("td", {}, h("button", { class: "btn plain name", style: { whiteSpace: "normal", textAlign: "left", padding: "0", minHeight: "0" }, onclick: (e) => { e.stopPropagation(); fileDialog(f.id); } }, f.episode != null ? h("b", { class: "num" }, `${f.episode}.`) : null, f.name)),
      h("td", {}, lane(f.tracks, preferred)), h("td", {}, statusTag(f)), h("td", { class: "right num nowrap" }, bytes(f.size)))))));
  return {
    live: true, title: t.name, nodes: [
      h("div", { class: "hero" }, poster(t), h("div", { class: "info" },
        h("div", {}, h("h1", {}, t.name, " ", h("span", { class: "dim" }, t.year || "")), h("p", { class: "path" }, t.path)),
        h("label", { class: "toggle" }, h("input", { type: "checkbox", checked: !!t.monitored, onchange: act((e) => patch({ monitored: e.target.checked }, e.target.checked ? "Monitoring on" : "Monitoring off")) }), "Monitored: fix files here automatically"),
        h("div", { class: "langs" }, h("span", { class: "dim" }, "Preferred audio"), languagePicker(preferred, (l) => patch({ languages: l }, "Language saved").catch((e) => toast(e.message, true))),
          t.languages ? h("button", { class: "btn plain", onclick: act(() => patch({ languages: null }, "Using the library default")) }, "Use library default") : h("span", { class: "dim" }, "(library default)")),
        h("div", { class: "row" },
          todo > 0 && h("button", { class: "btn primary", onclick: act(async () => {
            if (await confirmDialog(`Fix ${plural(todo, "file")}?`, `The preferred audio track will be moved to the front. Each copy is checked before it replaces the original.${status.dry_run ? " This happens even though dry run is on." : ""}`, "Fix")) { const r = await api(`titles/${id}/fix`, "POST", {}); toast(`${plural(r.queued, "file")} queued`); await poll(); render(true); }
          }) }, `Fix ${plural(todo, "file")}`),
          h("button", { class: "btn", onclick: act(async () => { await api(`titles/${id}/scan`, "POST", {}); toast("Reading files again"); poll(); }) }, icon("scan"), "Scan again")))),
      ...[...seasons].map(([s, files]) => {
        if (t.kind !== "show") return table(files);
        const key = `${id}/${s}`, good = files.filter((f) => ["ok", "single_audio", "manual"].includes(f.status)).length;
        if (seasons.size === 1) openSeasons.add(key);
        return h("details", { class: "season", open: openSeasons.has(key), ontoggle: (e) => openSeasons[e.target.open ? "add" : "delete"](key) },
          h("summary", {}, icon("chevron"), h("h2", {}, s === 0 ? "Specials" : s == null ? "Other files" : `Season ${s}`), h("span", { class: "st num " + (good === files.length ? "good" : "todo") }, `${good} of ${files.length} in order`)), table(files));
      })],
  };
}

function languagePicker(list, change) {
  const add = h("select", { "aria-label": "Add a language", onchange: () => add.value && change([...list, add.value]) }, h("option", { value: "" }, "Add"),
    Object.entries(languages).filter(([c]) => !list.includes(c)).sort((a, b) => a[1].localeCompare(b[1])).map(([c, n]) => h("option", { value: c }, n)));
  return h("span", { class: "langs" }, list.map((l, i) => h("span", { class: "chip" }, langName(l),
    i > 0 && h("button", { type: "button", "aria-label": `Move ${langName(l)} earlier`, title: "Move earlier", onclick: () => change([...list.slice(0, i - 1), l, list[i - 1], ...list.slice(i + 1)]) }, icon("left")),
    list.length > 1 ? h("button", { type: "button", "aria-label": `Remove ${langName(l)}`, title: "Remove", onclick: () => change(list.filter((x) => x !== l)) }, icon("x")) : h("span", { style: { width: "10px" } }))), add);
}

async function fileDialog(id) {
  let f;
  try { f = await api(`files/${id}`); } catch (e) { return toast(e.message, true); }
  const audio = f.tracks.filter((t) => t.type === "audio"), others = f.tracks.filter((t) => t.type !== "audio" && t.type !== "other");
  const retag = {};
  let first = f.proposed ? f.proposed[0] : audio[0]?.id;
  const apply = h("button", { class: "btn primary", onclick: act(async () => {
    const custom = Object.keys(retag).length || first !== f.proposed?.[0];
    await api(`files/${id}/fix`, "POST", custom ? { order: [first, ...audio.map((t) => t.id).filter((i) => i !== first)], languages: retag } : {});
    toast("Queued");
    d.close();
    await poll();
    render(true);
  }) }, "Apply");
  const update = () => {
    const proposal = f.proposed && first === f.proposed[0] && !Object.keys(retag).length;
    const tidy = audio[0]?.id === first && audio[0].default && !audio.slice(1).some((t) => t.default) && !Object.keys(retag).length;
    apply.textContent = proposal ? "Fix this file" : "Apply to file";
    apply.disabled = tidy || !!f.job;
  };
  const row = (t) => h("label", {}, h("input", { type: "radio", name: "first", checked: t.id === first, "aria-label": `Play ${langName(t.lang)} first`, onchange: () => { first = t.id; update(); } }),
    h("span", {}, h("b", {}, langName(t.lang)), " ", [t.codec, channels(t.channels)].filter(Boolean).join(" "),
      h("div", { class: "t2" }, [t.title, t.default && "default", t.commentary && "commentary"].filter(Boolean).join(", "))),
    h("select", { "aria-label": "Language", onchange: (e) => { if (e.target.value === t.lang) delete retag[t.id]; else retag[t.id] = e.target.value; update(); } },
      !languages[t.lang] && h("option", { value: t.lang, selected: true }, langName(t.lang)),
      Object.entries(languages).sort((a, b) => a[1].localeCompare(b[1])).map(([c, n]) => h("option", { value: c, selected: c === t.lang }, n))));
  const then = (fn, said) => act(async () => { await fn(); if (said) toast(said); d.close(); await poll(); render(true); });
  const d = dialog([
    h("div", {}, h("h2", {}, f.name), h("p", { class: "path" }, f.path)),
    h("div", {}, statusTag(f), h("p", { class: f.status === "error" ? "error-text" : "dim" }, f.status === "error" ? f.detail : EXPLAIN[f.status])),
    audio.length > 0 && h("div", { class: "tracks" }, h("h2", {}, audio.length > 1 ? "Which track should play first?" : "Audio"), audio.map(row)),
    others.length > 0 && h("p", { class: "dim" }, others.map((t) => (t.type === "video" ? `Video ${t.codec}` : `${langName(t.lang)} subtitles`)).join(", ")),
    h("p", { class: "dim num" }, [bytes(f.size), f.duration ? duration(f.duration) : "", `read ${ago(f.checked)}`, f.hardlinked ? "hardlinked" : ""].filter(Boolean).join(", ")),
    h("div", { class: "row" }, audio.length > 0 && apply,
      h("button", { class: "btn", onclick: then(() => api(`files/${id}/scan`, "POST", {}), "File read again") }, icon("scan"), "Scan again"),
      f.manual ? h("button", { class: "btn", onclick: then(() => api(`files/${id}`, "PATCH", { manual: false }), "Back to automatic") }, "Back to automatic") : null,
      h("button", { class: "btn", onclick: then(() => api(`files/${id}`, "PATCH", { monitored: !f.monitored }), f.monitored ? "File ignored" : "File monitored") }, f.monitored ? "Ignore this file" : "Monitor this file")),
    f.history.length > 0 && h("div", {}, h("h2", {}, "History"), f.history.map((j) => h("div", { class: "row" }, h("span", { class: "dim" }, when(j.finished)), jobResult(j)))),
  ]);
  update();
}

// ---- activity ----

const SOURCE = { scan: "Scan", webhook: "Sonarr/Radarr", manual: "You" };
function jobResult(j) {
  if (j.state === "done") return h("span", { class: "lane" }, order(j.before), h("span", { class: "arrow" }, "→"), order(j.after));
  return h("span", { class: "st " + (j.state === "failed" ? "bad" : "") }, j.state === "failed" ? j.error : "Cancelled");
}

async function queueView(_, p) {
  const q = await api("queue?" + new URLSearchParams(p));
  const working = h("div", {});
  let shownId;
  const cancel = async (j) => {
    const auto = j.source !== "manual";
    if (await confirmDialog("Remove from queue?", `${j.label} stays as it is.${auto ? " The file will also be ignored from now on, so the next scan doesn't add it again. You can monitor it again from its details." : ""}`, "Remove", true)) {
      await api(`queue/${j.id}`, "DELETE");
      await poll();
      render(true);
    }
  };
  let parts;
  const draw = ({ current: c, paused, queued }) => {
    if (!c) {
      shownId = null;
      working.replaceChildren(h("div", { class: "card" }, h("h2", {}, paused ? "Paused" : queued ? "Starting" : "Nothing to fix right now"),
        h("p", { class: "dim" }, paused ? "Nothing new starts until you resume." : queued ? "The next file is about to start." : `Files show up here while they are being fixed. Last scan ${ago(status.scan.last)}.`)));
      return;
    }
    if (shownId !== c.id) { // build once per job, then only move the numbers, so the bar animates
      shownId = c.id;
      parts = { bar: bar(0, true), text: h("span", { class: "num grow" }), phase: h("span", { class: "dim" }) };
      working.replaceChildren(h("div", { class: "card working" },
        h("div", { class: "row" }, h("a", { class: "grow", href: `#/title/${c.title_id}` }, h("h2", {}, c.label)), parts.phase,
          h("button", { class: "btn danger", onclick: act(() => cancel(c)) }, "Cancel")),
        order(c.before), parts.bar, h("div", { class: "row" }, parts.text), h("p", { class: "path" }, c.path)));
    }
    parts.bar.firstChild.style.transform = `scaleX(${fraction(c)})`;
    parts.phase.textContent = c.phase;
    parts.text.textContent = `${bytes(c.done)} of ${bytes(c.total)}` + (c.rate ? `, ${bytes(c.rate)}/s` : "") + (c.eta != null && c.phase === "Remuxing" ? `, ${duration(c.eta)} left` : "");
  };
  draw(status);
  return {
    live: true, onStatus: draw, nodes: [
      h("div", { class: "row" }, h("h1", { class: "grow" }, "Queue"),
        h("button", { class: "btn", onclick: act(async () => { await api("queue/pause", "POST", { paused: !status.paused }); await poll(); render(true); }) }, icon(status.paused ? "play" : "pause"), status.paused ? "Resume" : "Pause after this file")),
      working,
      q.items.length > 0 && h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Up next", "Current order", "Added by", "Size", ""].map((x) => h("th", {}, x)))),
        h("tbody", {}, q.items.map((j) => h("tr", {}, h("td", {}, h("a", { href: `#/title/${j.title_id}`, class: "name" }, j.label), h("div", { class: "path" }, j.path.split("/").pop())), h("td", {}, order(j.before)),
          h("td", { class: "nowrap" }, SOURCE[j.source]), h("td", { class: "num nowrap" }, bytes(j.size)), h("td", { class: "right" }, h("button", { class: "btn plain", "aria-label": `Remove ${j.label}`, title: "Remove", onclick: act(() => cancel(j)) }, icon("x")))))))),
      pager(q, (page) => { location.hash = url("queue", { page }); })],
  };
}

async function historyView(_, p) {
  const r = await api("history?" + new URLSearchParams(p));
  const go = (c) => { location.hash = url("history", { ...p, page: "", ...c }); };
  return {
    live: true, nodes: [h("h1", {}, "History"),
      h("div", { class: "filters" }, [["", "All"], ["failed", "Failed"]].map(([k, l]) => h("button", { "aria-pressed": String((p.filter || "") === k), onclick: () => go({ filter: k }) }, l))),
      r.items.length ? h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["File", "Result", "Added by", "Took", "When"].map((x) => h("th", {}, x)))),
        h("tbody", {}, r.items.map((j) => h("tr", { class: "link", onclick: () => (j.media_id ? fileDialog(j.media_id) : null) }, h("td", {}, h("a", { href: `#/title/${j.title_id}`, onclick: (e) => e.stopPropagation() }, j.label), h("div", { class: "path" }, j.path.split("/").pop())),
          h("td", {}, jobResult(j)), h("td", { class: "nowrap" }, SOURCE[j.source]), h("td", { class: "num nowrap" }, j.started ? duration(j.finished - j.started) : ""), h("td", { class: "nowrap", title: when(j.finished) }, ago(j.finished)))))))
        : h("div", { class: "empty" }, h("h2", {}, p.filter ? "No failures" : "Nothing fixed yet"), h("p", {}, "Every file that gets rewritten is listed here with its audio order before and after.")),
      pager(r, (page) => go({ page }))],
  };
}

// ---- settings ----

async function settingsView() {
  const { settings: s, api_key } = await api("settings");
  const sessions = await api("sessions");
  const changes = {}, errors = {};
  const saveButton = h("button", { class: "btn primary", disabled: true, onclick: act(save) }, "Save changes");
  const set = (k, v) => {
    if (!(k in s) || JSON.stringify(v) === JSON.stringify(s[k].value)) delete changes[k]; else changes[k] = v;
    saveButton.disabled = !Object.keys(changes).length;
  };
  async function save() {
    if (changes.dry_run === false && !await confirmDialog("Turn off dry run?", `Files that need fixing (currently ${status.counts.needs_fix.toLocaleString()}) will be queued and rewritten one at a time. Each copy is checked before it replaces the original.`, "Save and start fixing")) return;
    Object.values(errors).forEach((e) => { e.hidden = true; });
    try {
      const r = await api("settings", "PUT", { changes });
      toast(r.queued ? `Saved. ${plural(r.queued, "file")} queued.` : "Saved");
      await poll();
      render();
    } catch (e) {
      for (const [k, m] of Object.entries(e.fields || {})) if (errors[k]) { errors[k].textContent = m; errors[k].hidden = false; }
      errors[Object.keys(e.fields || {})[0]]?.scrollIntoView({ block: "center" });
      throw e;
    }
  }
  const field = (k, label, control, help) => {
    errors[k] = h("span", { class: "error-text", role: "alert", hidden: true });
    control.id ||= "f-" + k;
    return h("div", { class: "field" }, h("label", { for: control.id }, label), h("div", { class: "stack" }, control, errors[k], help && h("span", { class: "help" }, help),
      s[k]?.differs && h("span", { class: "help" }, `This overrides the container variable ${s[k].variable}. `, h("button", { class: "btn plain", onclick: act(async () => { await api("settings", "PUT", { reset: [k] }); toast("Using the container value"); await poll(); render(); }) }, "Use container value"))));
  };
  const toggle = (k, label, help) => field(k, label, h("input", { type: "checkbox", checked: s[k].value, style: { marginTop: "10px" }, onchange: (e) => set(k, e.target.checked) }), help);
  const number = (k, label, help) => field(k, label, h("input", { type: "number", min: 0, value: String(s[k].value), style: { width: "120px" }, oninput: (e) => set(k, e.target.value === "" ? null : Number(e.target.value)) }), help);
  const lines = (k, label, help, ph) => field(k, label, h("textarea", { rows: 2, placeholder: ph || "", spellcheck: "false", value: s[k].value.join("\n"), oninput: (e) => set(k, e.target.value.split("\n").map((x) => x.trim()).filter(Boolean)) }), help);
  const secret = (k, label, help) => {
    const i = h("input", { type: "password", autocomplete: "off", placeholder: s[k].set ? "Saved. Type to replace it." : "", oninput: () => { delete changes[k]; if (i.value) changes[k] = i.value; saveButton.disabled = !Object.keys(changes).length; } });
    const f = field(k, label, i, help);
    if (s[k].set) f.lastChild.append(h("button", { class: "btn plain", onclick: act(async () => { await api("settings", "PUT", { changes: { [k]: "" } }); toast("Removed"); render(); }) }, "Remove"));
    return f;
  };
  const langBox = h("div", {});
  const drawLangs = (l) => langBox.replaceChildren(languagePicker(l, (n) => { set("preferred_languages", n); drawLangs(n); }));
  drawLangs(s.preferred_languages.value);
  const plexUrl = h("input", { type: "url", value: s.plex_url.value, placeholder: "http://192.168.1.10:32400", oninput: (e) => set("plex_url", e.target.value.trim().replace(/\/$/, "")) });
  const plexToken = secret("plex_token", "Token", "Lets plex-audiofix show posters and ask Plex to rescan fixed files. It is never shown again after saving.");
  const notifyUrl = secret("notify_url", "Send to", "A Discord webhook or ntfy topic address. You get one message when the queue finishes.");
  const test = (path, data) => h("button", { class: "btn", onclick: act(async () => toast((await api(`settings/test/${path}`, "POST", data())).message)) }, "Test");
  const hook = h("input", { readonly: "", value: `${location.origin}${location.pathname}api/webhook?apikey=${api_key}`, onfocus: (e) => e.target.select() });
  const copy = h("button", { class: "btn", onclick: () => { hook.select(); document.execCommand("copy"); toast("Copied"); } }, "Copy"); // navigator.clipboard needs https
  const section = (title, ...kids) => h("section", { class: "card narrow" }, h("h2", {}, title), kids);
  const pw = ["current", "new", "again"].map((n) => h("input", { type: "password", autocomplete: n === "current" ? "current-password" : "new-password", required: true }));
  return {
    title: "Settings", nodes: [
      h("h1", {}, "Settings"),
      section("Fixing",
        toggle("dry_run", "Dry run", "Only show what would be fixed. Fixing a file yourself still works."),
        field("preferred_languages", "Preferred audio", langBox, "The first of these found in a file becomes its first track. You can choose differently for a single title on its page."),
        toggle("skip_hardlinked", "Wait for torrents", "Leave files alone while they are hardlinked to a seeding torrent. Otherwise fixing them uses extra disk space.")),
      section("Library",
        lines("media_dirs", "Media folders", "One folder per line, as seen inside the container."),
        number("interval_minutes", "Scan every (minutes)"),
        number("min_file_age_minutes", "Minimum file age (minutes)", "Scans skip files changed more recently than this, in case they are still copying. Sonarr and Radarr imports are always checked at once.")),
      section("Sonarr and Radarr",
        h("div", { class: "field" }, h("label", { for: "hook" }, "Webhook address"), h("div", { class: "stack" }, Object.assign(hook, { id: "hook" }), h("div", { class: "row" }, copy,
          h("button", { class: "btn plain", onclick: act(async () => { if (await confirmDialog("Replace the API key?", "Sonarr, Radarr and anything else using the old key stop working until you give them the new address.", "Replace key", true)) { await api("apikey", "POST", {}); render(); } }) }, "Replace key")),
        h("span", { class: "help" }, "In Sonarr or Radarr, open Settings > Connect, add a Webhook, turn on On Import and On Upgrade, and paste this address. It contains your API key."))),
        toggle("webhook_require_key", "Require API key", "Turn this off only while older connections without a key still need to work."),
        lines("arr_path_map", "Path map", "Only needed if they see your media at a different path. One per line.", "/tv:/data/media/tv")),
      section("Plex", field("plex_url", "Address", plexUrl), plexToken,
        lines("plex_path_map", "Path map", "Only needed if Plex sees your media at a different path. Container path first, one per line.", "/data/media:/media"),
        h("div", {}, test("plex", () => ({ url: plexUrl.value, token: changes.plex_token || "" })))),
      section("Notifications", notifyUrl, h("div", {}, test("notify", () => ({ url: changes.notify_url || "" })))),
      h("div", { class: "savebar narrow" }, saveButton),
      section("Account", h("form", { class: "card", style: { padding: "0" }, onsubmit: async (e) => {
        e.preventDefault();
        if (pw[1].value !== pw[2].value) return toast("The two new passwords don't match.", true);
        try { await api("password", "POST", { current: pw[0].value, new: pw[1].value }); toast("Password changed. Other devices were signed out."); e.target.reset(); render(); } catch (err) { toast(err.message, true); }
      } }, ["Current password", "New password", "New password again"].map((l, i) => h("div", { class: "field" }, h("label", { for: "pw" + i }, l), Object.assign(pw[i], { id: "pw" + i }))), h("div", {}, h("button", { class: "btn" }, "Change password"))),
      h("h2", {}, "Signed-in devices"), sessions.map((x) => h("div", {}, h("div", {}, browser(x.agent), x.current ? " (this one)" : ""), h("div", { class: "dim" }, `${x.ip}, active ${ago(x.seen)}`))),
      sessions.length > 1 && h("div", {}, h("button", { class: "btn", onclick: act(async () => { await api("sessions/others", "DELETE"); toast("Other devices signed out"); render(); }) }, "Sign out other devices")))],
  };
}
function browser(agent) {
  const b = [["Edg/", "Edge"], ["Firefox/", "Firefox"], ["OPR/", "Opera"], ["Chrome/", "Chrome"], ["Safari/", "Safari"]].find(([k]) => agent.includes(k));
  const os = [["iPhone", "iPhone"], ["iPad", "iPad"], ["Android", "Android"], ["Windows", "Windows"], ["Mac OS", "Mac"], ["Linux", "Linux"]].find(([k]) => agent.includes(k));
  return b ? `${b[1]}${os ? " on " + os[1] : ""}` : agent.slice(0, 60) || "Unknown device";
}

// ---- system ----

async function systemView() {
  const s = await api("system"), c = status.counts;
  return {
    live: true, title: "System", nodes: [h("h1", {}, "System"),
      h("section", { class: "card narrow" }, h("h2", {}, "Health"), s.health.length ? s.health.map((x) => h("div", { class: "health" }, h("span", { class: "st " + ({ error: "bad", warning: "todo" }[x.level] || "wait") }), h("span", {}, x.message), h("span", { class: "dim" }, x.fix))) : h("span", { class: "st good" }, "No problems found")),
      h("section", { class: "card narrow" }, h("h2", {}, "Library"), h("div", { class: "stats num" }, [[c.titles, "titles"], [c.total, "files"], [c.fixed, "fixed"], [c.needs_fix, "need fixing"], [c.error, "errors"]].map(([n, l]) => h("span", {}, h("b", {}, n.toLocaleString()), l))),
        h("p", { class: "dim" }, s.scan.running ? "Scanning now." : `Last scan ${ago(s.scan.last)}.` + (s.scan.next ? ` Next one at ${new Date(s.scan.next * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}.` : ""))),
      h("section", { class: "card narrow" }, h("h2", {}, "Disk space"), s.disks.map((d) => h("div", {}, h("div", { class: "row" }, h("span", { class: "grow" }, d.path), h("span", { class: "dim num" }, `${bytes(d.free)} free of ${bytes(d.total)}`)), bar(1 - d.free / d.total)))),
      h("p", { class: "dim" }, `plex-audiofix ${s.version}`)],
  };
}

async function logsView() {
  const lines = await api("logs");
  return {
    title: "Logs", nodes: [h("div", { class: "row" }, h("h1", { class: "grow" }, "Logs"), h("button", { class: "btn", onclick: () => render() }, icon("scan"), "Refresh")),
      h("p", { class: "dim" }, "Newest first, since the container last started. The container log goes back further."),
      h("div", { class: "scroll log" }, lines.map((l) => h("div", { class: l.level }, h("span", { class: "dim" }, when(l.time)), h("span", {}, l.level), h("span", {}, l.message))))],
  };
}

// ---- routing ----

const VIEWS = { library: libraryView, title: titleView, queue: queueView, history: historyView, settings: settingsView, system: systemView, logs: logsView };

async function render(quiet) {
  const [path, query] = location.hash.replace(/^#\/?/, "").split("?");
  const [name, arg] = path.split("/"), mine = ++renderId;
  const here = name in VIEWS ? name : "library";
  if (!quiet) document.querySelectorAll("dialog").forEach((d) => d.close());
  side.querySelectorAll("nav a").forEach((a) => {
    const on = a.getAttribute("href") === (location.hash || "#/library") || (a.getAttribute("href") === `#/${here}` && !(here === "library" && /kind=/.test(query || "")));
    on ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
  });
  try {
    const v = await VIEWS[here](arg, Object.fromEntries(new URLSearchParams(query)));
    if (mine !== renderId || !user) return;
    view = v;
    main.replaceChildren(...v.nodes.flat().filter(Boolean));
    document.title = `${v.title || here[0].toUpperCase() + here.slice(1)} - plex-audiofix`;
    if (!quiet) scrollTo(0, 0);
  } catch (e) {
    if (mine !== renderId || !user || quiet) return;
    view = null;
    main.replaceChildren(h("div", { class: "empty" }, h("h2", {}, e.message), h("button", { class: "btn", onclick: () => render() }, "Try again")));
  }
}
addEventListener("hashchange", () => user && render());

async function boot() {
  clearTimeout(pollTimer);
  document.querySelectorAll("dialog").forEach((d) => d.close());
  let s;
  try {
    s = await api("session");
  } catch (e) {
    root.replaceChildren(h("div", { class: "empty" }, h("h2", {}, e.message), h("button", { class: "btn", onclick: boot }, "Try again")));
    return;
  }
  if (!s.user) return gate(s.setup_needed, s.min_password);
  user = s.user;
  view = null;
  signature = "";
  frame();
  [status, { languages }] = await Promise.all([api("status"), api("settings")]);
  showNow();
  await render();
  poll();
}
boot();
