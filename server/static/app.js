"use strict";
// No framework and no build step. File names are untrusted: they only ever reach the page as text nodes, never as HTML.

// ---- language of the interface ----
// English is written in the code, and a file in static/lang gives its translation. Anything it lacks stays in English.

let words = {}, locale;
const tr = (text) => (typeof text === "string" && words[text]) || text;
// L`${n} files in ${place}` looks up "{} files in {}". A translation can also use {1} and {2}, to change their order.
function L(parts, ...values) {
  let i = 0;
  return tr(parts.join("{}")).replace(/\{(\d?)\}/g, (_, n) => String(tr(values[n ? n - 1 : i++])));
}
const txt = (data) => document.createTextNode(data ?? ""); // names of titles, files and people are never translated

async function loadLanguage(choice) {
  localStorage.language = choice;
  const wanted = choice === "auto" ? navigator.language.slice(0, 2).toLowerCase() : choice;
  locale = choice === "auto" ? undefined : choice;
  words = {};
  if (wanted !== "en" && (choice !== "auto" || (localStorage.languages || "").split(",").includes(wanted))) {
    words = await fetch(`static/lang/${encodeURIComponent(wanted)}.json`).then((r) => (r.ok ? r.json() : {})).catch(() => ({}));
  }
  document.documentElement.lang = words._name ? wanted : "en";
}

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
    else el.setAttribute(k, k === "title" || k === "aria-label" || k === "placeholder" ? tr(v) : v);
  }
  el.append(...children.flat(Infinity).filter((c) => c != null && c !== false).map(tr));
  return el;
}

const ICONS = {
  library: "M4 4h4v16H4zM10 4h4v16h-4zM17 4l4 15-3 1-4-15z", activity: "M3 12h4l3-8 4 16 3-8h4",
  settings: "M4 7h10M18 7h2M4 17h2M10 17h10M16 5v4M8 15v4", system: "M3 5h18v11H3zM8 20h8M12 16v4",
  search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM16 16l5 5", scan: "M20 11a8 8 0 0 0-14-4L3 10M3 4v6h6M4 13a8 8 0 0 0 14 4l3-3M21 20v-6h-6",
  check: "M5 12.5l4.5 4.5L19 7.5", info: "M12 11v6M12 7h.01",
  details: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 11v6M12 7.5h.01",
  wave: "M4 10v4M8 6v12M12 3v18M16 7v10M20 10v4", x: "M6 6l12 12M18 6L6 18", menu: "M4 6h16M4 12h16M4 18h16", chevron: "M9 6l6 6-6 6", left: "M15 6l-6 6 6 6",
  pause: "M8 5v14M16 5v14", play: "M7 4l13 8-13 8z", out: "M10 4H4v16h6M15 8l4 4-4 4M19 12H9",
  save: "M5 3h11l3 3v15H5zM8 3v5h7V3M8 21v-7h8v7", plus: "M12 5v14M5 12h14", folder: "M3 6h6l2 2h10v11H3z", copy: "M9 9h11v11H9zM5 15H4V4h11v1",
  download: "M12 4v11M7 11l5 5 5-5M4 20h16", wrench: "M14 6a4 4 0 0 0-5 5l-6 6 3 3 6-6a4 4 0 0 0 5-5l-3 3-3-3z",
  warn: "M12 3l10 18H2zM12 10v5M12 18h.01", eye: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z", link: "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6",
  "eye-off": "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM4 3l16 18",
  issues: "M4 5h16v11H10l-4 4v-4H4zM12 8v3M12 13.5h.01",
  right: "M9 6l6 6-6 6", disk: "M4 5h16v14H4zM4 14h16M16 17h.01", user: "M12 4a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM4 21c0-5 4-7 8-7s8 2 8 7", globe: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18", history: "M4 5v5h5M4 10a8 8 0 1 1 1 6M12 8v5l3 2",
  bookmark: "M6 3h12v18l-6-5-6 5z", select: "M4 4h16v16H4zM8 12l3 3 5-6",
  tag: "M4 4h8l9 9-8 8-9-9zM8 8h.01", grip: "M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01",
  totop: "M5 4h14M12 20V9M7 13l5-5 5 5", tobottom: "M5 20h14M12 4v11M7 11l5 5 5-5",
  translate: "M3 5h10M8 3v2M11 5c-1 4-4 7-8 8M5 8c1 2 4 4 7 5M12 21l4.5-10L21 21M13.500 18h6", sort: "M8 4v16M4 8l4-4 4 4M16 20V4M12 16l4 4 4-4", filter: "M3 5h18l-7 8v6l-4 2v-8z",
  layers: "M12 3l9 5-9 5-9-5zM3 12l9 5 9-5M3 16l9 5 9-5", caret: "M7 10l5 5 5-5", trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5", keyboard: "M3 6h18v12H3zM7 10h.01M11 10h.01M15 10h.01M8 14h8",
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
  if (s < 60) return L`${s} s`;
  if (s < 3600) return L`${Math.floor(s / 60)} min`;
  return L`${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
}
function ago(t) {
  if (!t) return tr("never");
  if (!prefs.relative) return when(t);
  const s = Date.now() / 1000 - t;
  if (s < 45) return tr("just now");
  return s < 86400 ? L`${duration(Math.max(s, 60))} ago` : dateText(new Date(t * 1000), prefs.shortDate);
}
function dateText(d, pattern) {
  const name = (options) => d.toLocaleDateString(locale, options), two = (n) => String(n).padStart(2, "0");
  return pattern.replace(/dddd|MMMM|MMM|MM|DD|D|YYYY/g, (x) => ({ dddd: () => name({ weekday: "long" }), MMMM: () => name({ month: "long" }), MMM: () => name({ month: "short" }),
    MM: () => two(d.getMonth() + 1), DD: () => two(d.getDate()), D: () => d.getDate(), YYYY: () => d.getFullYear() })[x]());
}
const timeText = (t, pattern) => { const d = new Date(t * 1000); return `${dateText(d, pattern)} ${d.toLocaleTimeString(locale, { hour: "numeric", minute: "2-digit", hour12: prefs.hour12 })}`; };
const when = (t) => (t ? timeText(t, prefs.shortDate) : "");
const full = (t) => (t ? timeText(t, prefs.longDate) : ""); // for the text that shows when you point at a date
const plural = (n, word) => tr(`{} ${word}${n === 1 ? "" : "s"}`).replace("{}", () => n.toLocaleString(locale));

// A round status mark: green check, red cross or blue i.
const MARKS = { ok: "check", bad: "x", info: "info" };
const statusMark = (kind) => h("span", { class: `status-mark ${kind}` }, icon(MARKS[kind]));

// A popup in the corner. kind: "ok" (done), "info" (started, still going) or "bad" (also true). Pointing at it keeps it open.
function toast(text, kind = "ok", title) {
  if (kind === true) kind = "bad";
  const box = document.getElementById("toasts");
  const close = () => { el.remove(); if (!box.childElementCount) box.hidePopover(); };
  const el = h("div", { class: `toast ${kind}` }, statusMark(kind), h("div", { class: "toast-text" }, title && h("b", {}, title), h("span", {}, text)),
    h("button", { type: "button", class: "btn plain", "aria-label": "Dismiss", onclick: close }, icon("x")),
    h("i", { class: "toast-time", onanimationend: close }));
  for (const old of [...box.children]) if (old.querySelector(".toast-text").textContent === el.querySelector(".toast-text").textContent) old.remove(); // the same again
  while (box.childElementCount > 3) box.firstElementChild.remove();
  box.append(el);
  if (box.matches(":popover-open")) box.hidePopover(); // opening it again puts it above a window that was opened since
  box.showPopover();
}

async function api(path, method = "GET", data) {
  let res;
  try {
    res = await fetch("api/" + path, {
      method, headers: { "X-Requested-With": "mendarr", ...(data ? { "Content-Type": "application/json" } : {}) },
      body: data ? JSON.stringify(data) : undefined,
    });
  } catch {
    throw new Error("Can't reach Mendarr. Is the container running?");
  }
  const out = await res.json().catch(() => ({}));
  if (res.status === 401 && user) {
    user = null;
    boot();
  }
  if (out.confirm) { // something a stolen session must not be able to do
    await (typing ||= typePassword().finally(() => { typing = null; }));
    return api(path, method, data);
  }
  if (!res.ok) throw Object.assign(new Error(out.error || L`Request failed (${res.status}).`), { fields: out.fields, status: res.status });
  return out;
}

let typing = null; // the question for the password, if it is on screen
function typePassword() {
  return new Promise((resolve, reject) => {
    let good = false;
    const pass = h("input", { type: "password", autocomplete: "current-password", required: true, "aria-label": "Password", autofocus: true });
    const error = h("p", { class: "error-text", role: "alert", hidden: true }), go = h("button", { class: "btn primary" }, "Continue");
    const d = dialog([h("h2", {}, "Enter Your Password"), h("p", {}, "This protects your server if someone else gets hold of your session. You won't be asked again for 15 minutes."),
      h("form", { class: "stack full", style: { gap: "14px" }, onsubmit: async (e) => {
        e.preventDefault();
        go.disabled = true;
        try { await api("confirm", "POST", { password: pass.value }); good = true; d.close(); } catch (err) { error.textContent = tr(err.message); error.hidden = false; go.disabled = false; pass.select(); }
      } }, h("input", { type: "text", autocomplete: "username", value: user || "", hidden: true }), pass, error, h("div", { class: "row" }, go, h("button", { type: "button", class: "btn", onclick: () => d.close() }, "Cancel")))]);
    d.addEventListener("close", () => (good ? resolve() : reject(new Error(tr("That needs your password.")))));
    pass.focus();
  });
}

// Runs an action from a button: disables it meanwhile and reports problems.
// A film leader that counts down while a page or a window is being loaded. It only shows up when that takes a moment.
const loader = () => h("div", { class: "leader", role: "status" }, h("div", { class: "film", "aria-hidden": "true" }, h("div", { class: "frame" }, h("i"), ["3", "2", "1"].map((n) => h("b", {}, n)))), h("span", {}, "Loading"));
async function waiting(promise) {
  const box = h("div", { class: "curtain", popover: "manual" }, loader()), timer = setTimeout(() => { document.body.append(box); box.showPopover(); }, 300);
  try { return await promise; } finally { clearTimeout(timer); box.remove(); }
}

const act = (fn) => async (e) => {
  const b = e.currentTarget;
  e.stopPropagation();
  b.disabled = true;
  b.classList.add("busy");
  try {
    await fn(e);
  } catch (err) {
    toast(err.message, true);
  } finally {
    b.disabled = false;
    b.classList.remove("busy");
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

// A dialog with a title bar and a button row, like the ones in Sonarr.
function modal(title, body, buttons) {
  const d = dialog([h("h2", {}, title), h("div", { class: "modal-body" }, body), h("div", { class: "modal-foot" }, buttons)]);
  return d;
}

// A toolbar button that opens a list. items: { label, on, down, count, pick } or null for a line between two groups.
// down: true or false shows the direction of the chosen order.
function menuTool(ic, label, items, { active, plain } = {}) {
  const list = h("div", { class: "menu-list", popover: "auto", role: "menu" }, items.map((x) => (x ? h("button", { type: "button", role: "menuitemradio", "aria-checked": String(!!x.on), onclick: () => { list.hidePopover(); x.pick(); } },
    h("span", { class: "grow" }, x.label), x.count != null && h("span", { class: "dim num" }, x.count.toLocaleString(locale)),
    h("span", { class: "menu-mark" }, x.on && (x.down == null ? icon("check") : h("span", { class: "arrow" + (x.down ? " down" : "") }, icon("chevron"))))) : h("hr", {}))));
  const button = h("button", { type: "button", class: (plain ? "btn plain" : "tool") + (active ? " on" : ""), title: plain ? label : null, "aria-label": plain ? label : null, "aria-haspopup": "menu" }, icon(ic), !plain && h("span", {}, label, icon("caret")));
  button.popoverTargetElement = list;
  list.addEventListener("toggle", (e) => {
    if (e.newState !== "open") return;
    const at = button.getBoundingClientRect();
    list.style.top = `${at.bottom + 2}px`;
    list.style.maxHeight = `${innerHeight - at.bottom - 12}px`;
    list.style.left = `${Math.max(8, Math.min(at.left, innerWidth - list.offsetWidth - 12))}px`;
    (list.querySelector("[aria-checked=true]") || list.querySelector("button")).focus();
  });
  list.addEventListener("keydown", (e) => {
    const all = [...list.querySelectorAll("button")], to = all.indexOf(document.activeElement) + ({ ArrowDown: 1, ArrowUp: -1 }[e.key] || 0);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); all[(to + all.length) % all.length].focus(); }
  });
  return h("span", { class: "menu-tool" }, button, list);
}

// A toolbar button: icon above a short label.
const tool = (ic, label, onclick, props) => h("button", { class: "tool", onclick: act(onclick), ...props }, icon(ic), h("span", {}, label));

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

const prefs = { relative: true, hour12: true, shortDate: "MMM D YYYY", longDate: "dddd, MMMM D YYYY", instance: "Mendarr" };
let categories = [];
let user = null, status = null, view = null, languages = {}, pollTimer = null, signature = "", renderId = 0, shownHash = "";
const root = document.getElementById("app");
const openSeasons = new Set();

const STATUS = {
  ok: ["good", "In order"], single_audio: ["good", "One audio track"], no_audio: ["", "No audio"], needs_fix: ["todo", "Needs fixing"],
  hardlinked: ["wait", "Waiting for torrent"], no_preferred: ["tag", "Language not found"], manual: ["good", "Set by you"],
  error: ["bad", "Error"], new: ["", "Not read yet"],
};
const EXPLAIN = {
  ok: "The audio tracks are already in the right order.", single_audio: "There is only one audio track, so there is nothing to reorder.",
  no_audio: "This file has no audio tracks.", needs_fix: "The audio tracks aren't in the order of your language ranking.",
  hardlinked: "This file shares its data with a torrent that is still seeding. It will be fixed once the torrent is removed. Fixing it now makes a separate copy, which uses more disk space.",
  no_preferred: "None of the audio tracks is tagged with a language in your ranking. If you know which track is right, pick it below and set its language.",
  manual: "You chose this track order, so automatic fixing leaves the file alone.", new: "This file will be read during the next scan.",
};
const NO_LANGUAGE = "zxx"; // a track nobody speaks in, such as an isolated score
const langCode = (code) => (code === NO_LANGUAGE ? langName(code) : code).toUpperCase();
let langNames = null; // in the language of the interface, as far as the browser knows them
function langName(code) {
  if (code === "und") return tr("Unknown");
  if (code === NO_LANGUAGE) return tr("No Language");
  if (code === "original") return tr("Original Language");
  if (!words._name || !languages[code]) return languages[code] || code;
  try {
    langNames ||= new Intl.DisplayNames(document.documentElement.lang, { type: "language", fallback: "none" });
    const name = langNames.of({ ger: "de", fre: "fr", dut: "nl", chi: "zh", cze: "cs", gre: "el", ice: "is", may: "ms", per: "fa", rum: "ro", slo: "sk" }[code] || code);
    return name ? name[0].toUpperCase() + name.slice(1) : languages[code];
  } catch { return languages[code]; }
}
const channels = (n) => ({ 1: "mono", 2: "2.0", 6: "5.1", 7: "6.1", 8: "7.1" }[n] || (n ? L`${n} ch` : ""));

function statusTag(f) {
  if (f.job === "running") return h("span", { class: "st todo" }, "Fixing now");
  if (f.job === "queued") return h("span", { class: "st todo" }, "Queued");
  const [cls, label] = STATUS[f.status] || ["", f.status];
  return h("span", { class: "st " + cls, title: f.detail || EXPLAIN[f.status] || "" }, f.status === "ok" && f.fixed_at ? "Fixed" : label,
    !f.monitored && h("span", { class: "dim" }, "(not monitored)"));
}
function lane(tracks, ranking) {
  const audio = tracks.filter((t) => t.type === "audio");
  const want = ranking.find((l) => audio.some((t) => t.lang === l));
  return h("span", { class: "lane" }, audio.map((t) => h("span", { class: "trk" + (t.lang === want && !t.commentary ? " want" : ""), title: [langName(t.lang), t.title].filter(Boolean).join(", ") },
    h("b", {}, langCode(t.lang)), [t.codec, channels(t.channels)].filter(Boolean).join(" "))));
}
const order = (s) => h("span", { class: "lane" }, (s || "").split("/").filter(Boolean).map((l) => h("span", { class: "trk" }, h("b", {}, langCode(l)))));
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
  const fail = (m) => { error.textContent = tr(m); error.hidden = false; };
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
  h("div", { class: "brand" }, h("img", { src: "static/icon.svg", alt: "" }), txt("Mendarr")),
  setup && h("p", {}, "Create the account that protects this page. There is only one, so do it now rather than leaving it open."),
  h("label", {}, "Username", name),
  h("label", {}, "Password", pass, setup && h("span", { class: "dim" }, L`At least ${minPassword} characters`)),
  setup && h("label", {}, "Password again", again),
  !setup && h("label", { class: "check" }, remember, "Keep me signed in"),
  error, button)));
  name.focus();
}

// ---- frame ----

const NAV = [
  ["library", "Library", "library", [["library?kind=movie", "Movies"], ["library?kind=show", "TV Shows"]]],
  ["wanted/needs_fix", "Wanted", "warn", [["wanted/needs_fix", "Needs Fixing"], ["wanted/hardlinked", "Waiting for Torrent"], ["wanted/no_preferred", "Language Not Found"], ["wanted/language", "Primary Language"], ["wanted/unlabeled", "Unlabeled Audio"], ["wanted/error", "Errors"]]],
  ["issues", "Issues", "issues", [["issues", "Open"], ["issues?filter=approval", "Approvals"], ["issues?filter=attention", "Needs You"], ["issues?filter=done", "Done"]]],
  ["queue", "Activity", "activity", [["queue", "Queue"], ["history", "History"]]],
  ["settings", "Settings", "settings", [["settings/mediamanagement", "Media Management"], ["settings/profiles", "Profiles"], ["settings/issues", "Issues"], ["settings/connect", "Connect"], ["settings/general", "General"], ["settings/ui", "UI"]]],
  ["system/status", "System", "system", [["system/status", "Status"], ["system/tasks", "Tasks"], ["system/backup", "Backup"], ["system/updates", "Updates"], ["system/events", "Events"], ["system/logs", "Log Files"]]],
];
const SECTION = { library: 0, title: 0, wanted: 1, issues: 2, queue: 3, history: 3, settings: 4, system: 5 };
let side, nowPanel, main, toolbar, queueBadge, healthBadges, issueBadge, approvalBadge;

const navLink = (to, name, extra) => h("a", { href: "#/" + to, class: "sub" }, name, extra);
function drawNav() { // the categories may have changed
  side.querySelector(".subs").replaceChildren(...categories.map((c) => navLink(c.kind ? `library?kind=${c.kind}` : `library?category=${c.id}`, c.kind ? c.name : txt(c.name))));
}
const userMenu = () => menuTool("user", `${user}`, [
  { label: "Username and Password", pick: () => accountDialog() },
  { label: "Keyboard Shortcuts", pick: () => shortcutsDialog() }, null,
  { label: "Sign Out", pick: async () => { try { await api("logout", "POST", {}); } catch (e) { return toast(e.message, true); } user = null; boot(); } }], { plain: true });

function frame() {
  nowPanel = h("div", { class: "now" });
  queueBadge = h("span", { class: "badge num", hidden: true });
  issueBadge = h("span", { class: "badge num", hidden: true });
  approvalBadge = h("span", { class: "badge alert num", hidden: true });
  healthBadges = [0, 1].map(() => h("span", { class: "badge alert num", hidden: true })); // on System, and on Status once that is unfolded
  side = h("aside", { class: "side", onclick: (e) => e.target.closest("a") && side.classList.remove("open") },
    h("a", { class: "brand", href: "#/library" }, h("img", { src: "static/logo.svg", alt: "Mendarr" })),
    h("nav", { "aria-label": "Main" }, NAV.map(([to, label, ic, subs]) => h("div", { class: "group" }, h("a", { href: "#/" + to }, icon(ic), label, ic === "activity" && queueBadge, ic === "issues" && issueBadge, ic === "system" && healthBadges[0]),
      h("div", { class: "subs" }, subs.map(([sub, name]) => navLink(sub, name, sub === "system/status" ? healthBadges[1] : sub === "issues?filter=approval" && approvalBadge)))))),
    nowPanel);
  main = h("main", {});
  toolbar = h("div", { class: "toolbar", role: "toolbar", "aria-label": "Page actions" });
  root.replaceChildren(side, h("header", { class: "head" },
    h("button", { class: "btn plain menu", "aria-label": "Menu", onclick: (e) => { e.stopPropagation(); side.classList.toggle("open"); } }, icon("menu")),
    searchBox(), h("span", { class: "grow" }),
    h("button", { class: "btn plain", title: "Language", "aria-label": "Language", onclick: act(uiLanguageDialog) }, icon("translate")), userMenu()), toolbar, main);
  main.addEventListener("click", () => side.classList.remove("open"));
}

function searchBox() {
  let timer, seq = 0, at = -1;
  const results = h("div", { class: "results", hidden: true });
  const close = () => { results.hidden = true; at = -1; };
  const input = h("input", {
    type: "search", placeholder: "Search", "aria-label": "Search titles and files",
    oninput: () => {
      clearTimeout(timer);
      const q = input.value.trim(), mine = ++seq;
      if (!q) return close();
      timer = setTimeout(async () => {
        const r = await api(`titles?size=8&q=${encodeURIComponent(q)}`).catch(() => null);
        if (!r || mine !== seq) return;
        at = -1;
        results.replaceChildren(...(r.items.length ? r.items.map((t) => h("a", { href: `#/title/${t.id}`, onclick: () => { close(); input.value = ""; } }, poster(t),
          h("span", { class: "grow" }, txt(t.name), " ", h("span", { class: "dim" }, t.year || "")), h("span", { class: "dim" }, t.kind === "show" ? plural(t.files, "episode") : "Movie")))
          : [h("p", { class: "dim" }, L`Nothing matches "${q}".`)]));
        if (r.total > 8) results.append(h("a", { href: `#/library?q=${encodeURIComponent(q)}`, onclick: close }, L`Show all ${r.total.toLocaleString(locale)} matches`));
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
      const s = JSON.stringify([status.counts, status.posters, status.queued, status.current?.id, status.paused, status.scan.running, status.checking > 0, status.issues, status.hearing, status.unlabeled, status.language]);
      const live = typeof view?.live === "function" ? view.live() : view?.live;
      // Redraw lists when something changed, but never under an open dialog.
      if (signature && s !== signature && live && !document.querySelector("dialog, .menu-list:popover-open") && resume <= 5 && (places.get(location.hash)?.pages || 1) <= 5) render(true); // far down a long list, stay put
      if (!document.querySelector("dialog") && (live || typeof view?.live !== "function")) signature = s; // a list that is being used right now is redrawn later
    } catch { /* the next poll tries again */ }
  }
  if (user) pollTimer = setTimeout(poll, status?.current || status?.scan.running || status?.checking || status?.hearing.busy ? 1200 : 5000);
}
document.addEventListener("visibilitychange", () => !document.hidden && poll());

function showNow() {
  const { current: c, scan, queued, paused } = status;
  queueBadge.hidden = !queued && !c;
  queueBadge.textContent = queued + (c ? 1 : 0);
  const { open, attention, approval } = status.issues; // what waits for approval goes before the number of open issues
  issueBadge.hidden = !open;
  issueBadge.textContent = approval || open;
  issueBadge.classList.toggle("alert", attention + approval > 0);
  approvalBadge.hidden = !approval;
  approvalBadge.textContent = approval;
  for (const b of healthBadges) { b.hidden = !status.health; b.textContent = status.health; }
  nowPanel.replaceChildren(...(c ? [
    h("span", { class: "dim" }, c.phase), h("a", { class: "what", href: "#/queue", title: c.path }, txt(c.label)), bar(fraction(c)),
    h("span", { class: "dim num" }, `${Math.round(fraction(c) * 100)}%`, c.eta != null && c.phase === "Remuxing" ? L`, ${duration(c.eta)} left` : "")]
    : scan.running ? [h("span", { class: "what" }, "Scanning library"), bar(scan.total ? scan.done / scan.total : 0), h("span", { class: "dim num" }, scan.total ? L`${scan.done.toLocaleString(locale)} of ${scan.total.toLocaleString(locale)} files` : "Finding files")]
      : [h("span", { class: "what" }, paused ? "Queue paused" : "Idle"), h("span", { class: "dim" }, L`Last scan ${ago(scan.last)}`)]));
}

// ---- library ----

// The bookmark that Sonarr and Radarr use: filled means it is fixed automatically.
const bookmark = (on, what, toggle) => h("button", { type: "button", class: "mark" + (on ? " on" : ""), "aria-pressed": String(!!on), title: on ? L`${what} is monitored. Click to stop.` : L`${what} isn't monitored. Click to monitor it.`,
  "aria-label": L`Monitor ${what}`, onclick: act(toggle) }, icon("bookmark"));
let picked = null; // ids chosen in select mode, or null

// [key, label, 1 = high to low unless reversed, what to show for a title]
const SORTS = [["monitored", "Monitored/Status", 1, (t) => (t.monitored ? "Monitored" : "Not monitored")], ["name", "Title"], ["year", "Year", 0, (t) => t.year], ["kind", "Type", 0, (t) => (t.kind === "show" ? "TV show" : "Movie")],
  ["added", "Added", 1, (t) => ago(t.added)], ["changed", "File Date", 1, (t) => ago(t.changed)], ["fixed", "Last Fixed", 1, (t) => (t.fixed ? ago(t.fixed) : "")], ["path", "Path", 0, (t) => txt(t.path)], ["size", "Size on Disk", 1, (t) => bytes(t.size)],
  ["files", "Files", 1, (t) => plural(t.files, "file")], ["runtime", "Runtime", 1, (t) => (t.runtime ? duration(t.runtime) : "")], ["bitrate", "Average Bitrate", 1, (t) => (t.runtime ? L`${(t.size * 8 / t.runtime / 1e6).toFixed(1)} Mbit/s` : "")],
  ["original", "Original Language", 0, (t) => (t.original ? langName(t.original) : "")], ["requested", "Requested By", 0, (t) => txt(t.requested_by)], ["unlabeled", "Unlabeled Tracks", 1, (t) => t.unlabeled || ""], ["attention", "Needs Attention", 1]];
const posterOptions = () => ({ size: "medium", title: true, status: true, sorted: true, ...JSON.parse(localStorage.posters || "{}") });
function optionsDialog() {
  const o = posterOptions();
  const set = (k, v) => { o[k] = v; localStorage.posters = JSON.stringify(o); render(true); };
  const check = (k, label) => h("div", { class: "field" }, h("span", { class: "flabel" }, label), h("label", { class: "check" }, h("input", { type: "checkbox", checked: o[k], onchange: (e) => set(k, e.target.checked) }), h("span", { class: "help" }, "Under the poster")));
  const d = modal("Poster Options", [h("div", { class: "field" }, h("label", { for: "o-size" }, "Poster Size"), h("select", { id: "o-size", class: "medium", onchange: (e) => set("size", e.target.value) }, [["small", "Small"], ["medium", "Medium"], ["large", "Large"]].map(([v, l]) => h("option", { value: v, selected: o.size === v }, l)))),
    check("title", "Show Title"), check("status", "Show Status"), check("sorted", "Show Sorted Value")], [h("button", { class: "btn", onclick: () => d.close() }, "Close")]);
}

// Go to a letter: load the list up to its first title, then scroll there.
async function jumpTo(index, box) {
  if (box.children.length <= index) {
    const at = places.get(location.hash);
    places.set(location.hash, { ...at, pages: Math.max(Math.ceil((index + 1) / PAGE), at?.pages || 1) });
    await render(true);
    box = main.querySelector("[data-rows]");
  }
  box?.children[index]?.scrollIntoView({ block: "start" });
}

const FILTERS = [["", "All"], ["needs_fix", "Needs fixing"], ["hardlinked", "Waiting for torrent"], ["no_preferred", "Language not found"], ["error", "Errors"], ["fixed", "Fixed"], ["manual", "Set by you"], ["unmonitored", "Not monitored"]];

const noPoster = new Set(); // addresses that had no image, so redraws during a scan don't ask again
function poster(t) {
  const art = h("div", { class: "art" }, h("span", {}, txt(t.name)));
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
  if (t.todo) return t.kind === "movie" && t.files === 1 ? tr("Needs fixing") : L`${t.todo} of ${t.files} need fixing`;
  if (t.untagged) return t.files === 1 ? tr("Language not found") : L`${t.untagged} with no match`;
  return t.kind === "show" ? plural(t.files, "episode") : tr("In order");
}
const url = (path, params) => {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v && v !== 1));
  return `#/${path}${q.size ? "?" + q : ""}`;
};
// Long lists load more as you scroll. How far each was scrolled is remembered, so a redraw, or coming back from a
// title, shows the same place again.
const PAGE = 60, places = new Map();
let resume = 1; // pages to load at once for the view being drawn
const firstPage = (path, params) => api(`${path}?${new URLSearchParams({ ...params, size: PAGE * resume })}`);
function endless(first, { path, params, box, draw, end }) {
  const hash = location.hash, seen = new Set(first.items.map((x) => x.id));
  let page = resume, loading = false;
  places.set(hash, { ...places.get(hash), pages: page });
  box.append(...first.items.map(draw));
  const foot = h("div", { class: "list-end num", role: "status" });
  const more = () => page * PAGE < first.total;
  const note = () => foot.replaceChildren(...(more() ? [h("span", { class: "spin" }), tr("Loading more")] : [end(first)]));
  const next = async () => {
    if (loading || !more()) return;
    loading = true;
    try {
      const r = await api(`${path}?${new URLSearchParams({ ...params, size: PAGE, page: page + 1 })}`);
      if (!foot.isConnected) return;
      page += 1;
      first.total = r.total;
      box.append(...r.items.filter((x) => !seen.has(x.id) && seen.add(x.id)).map(draw)); // the list may have shifted meanwhile
      places.set(hash, { ...places.get(hash), pages: page });
      note();
      watch.unobserve(foot); // look again: the new rows may not fill the screen yet
      watch.observe(foot);
    } catch (e) {
      foot.replaceChildren(`${e.message} `, h("button", { class: "btn", onclick: () => { note(); next(); } }, "Try again"));
    } finally { loading = false; }
  };
  const watch = new IntersectionObserver(([x]) => x.isIntersecting && next(), { rootMargin: "1000px" });
  note();
  watch.observe(foot);
  return foot;
}

// Choose audio languages: titles with a file in any of them are shown.
function audioDialog(found, chosen, pick) {
  const codes = [...new Set([...Object.keys(found), ...chosen])].map((c) => [c, langName(c)]).sort((a, b) => a[1].localeCompare(b[1]));
  const boxes = codes.map(([c]) => h("input", { type: "checkbox", value: c, checked: chosen.includes(c) }));
  const done = (list) => { d.close(); pick(list); };
  const d = modal("Audio Language", [h("p", { class: "dim" }, "Show titles with an audio track in any of these languages."),
    h("div", { class: "ticks" }, codes.map(([c, name], i) => h("label", { class: "check" }, boxes[i], h("span", { class: "grow" }, name), h("span", { class: "dim num" }, (found[c] || 0).toLocaleString(locale)))))],
  [chosen.length > 0 && h("button", { class: "btn left", onclick: () => done([]) }, "All Languages"), h("button", { class: "btn", onclick: () => d.close() }, "Cancel"),
    h("button", { class: "btn primary", onclick: () => done(boxes.filter((b) => b.checked).map((b) => b.value)) }, "Apply")]);
}

async function libraryView(_, p) {
  const r = await firstPage("titles", p);
  const go = (change) => { location.hash = url("library", { ...p, ...change }); };
  const c = status.counts, asTable = localStorage.view === "table";
  const spoken = (p.audio || "").split(",").filter(Boolean), speak = (list) => go({ audio: list.join(",") });
  const category = p.category && categories.find((x) => String(x.id) === p.category);
  const heading = p.q ? L`Results for "${p.q}"` : category ? category.name : p.kind === "movie" ? "Movies" : p.kind === "show" ? "TV Shows" : "Library";
  const shown = FILTERS.filter(([k]) => !k || k === p.filter || k === "needs_fix" || k === "fixed" || r.filters[k].titles);
  const o = posterOptions(), sort = SORTS.find(([k]) => k === p.sort) || SORTS[1], down = p.dir === "desc";
  const sortBy = (k, natural) => go({ sort: k === "name" ? "" : k, dir: (k === sort[0] ? !down : natural) ? "desc" : "" });
  const arrow = () => h("span", { class: "arrow" + (down ? " down" : "") }, icon("chevron"));
  const head = (label, k) => { const natural = SORTS.find(([x]) => x === k)?.[2]; return h("th", { "aria-sort": k === sort[0] ? (down ? "descending" : "ascending") : null }, k ? h("button", { class: "sorter", onclick: () => sortBy(k, natural) }, label, k === sort[0] && arrow()) : label); };
  const extra = sort[3] && !["year", "size", "files", "added", "kind"].includes(sort[0]); // a column of its own for what it is sorted by
  const rows = asTable ? h("tbody", { "data-rows": "" }) : h("div", { class: `posters size-${o.size}`, "data-rows": "" });
  const body = !r.items.length ? emptyLibrary(p, go) : asTable ? h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, head("Title", "name"), head("Year", "year"), head("Type", "kind"), head("Files", "files"), head("Size", "size"), head("Added", "added"), extra && head(sort[1], sort[0]), head("Status", "attention"))),
    rows)) : rows;
  const draw = asTable ? (t) => h("tr", { class: "link", onclick: () => { location.hash = `#/title/${t.id}`; } },
      h("td", {}, h("a", { class: "name", href: `#/title/${t.id}` }, txt(t.name))), h("td", { class: "num" }, t.year || ""), h("td", {}, t.kind === "show" ? "TV show" : "Movie"),
      h("td", { class: "num" }, t.files), h("td", { class: "num nowrap" }, bytes(t.size)), h("td", { class: "nowrap", title: full(t.added) }, ago(t.added)), extra && h("td", {}, sort[3](t)), h("td", {}, h("span", { class: "st " + (t.errors ? "bad" : t.todo ? "todo" : t.untagged ? "tag" : "good") }, titleSummary(t))))
    : (t) => h("a", { class: "poster" + (t.monitored ? "" : " off"), href: `#/title/${t.id}` }, poster(t), split(t),
      (o.title || o.status) && h("div", { class: "meta" }, o.title && h("div", { class: "name", title: t.name }, txt(t.name)), o.status && h("div", { class: "sub" }, [t.year, titleSummary(t)].filter(Boolean).join(", ")), o.sorted && sort[3] && sort[0] !== "year" && h("div", { class: "sub" }, sort[3](t))));
  const count = h("b", { class: "num" }), recount = () => { count.textContent = L`${plural(picked.size, "title")} selected`; };
  const item = (t) => {
    const el = draw(t);
    if (picked) {
      el.classList.toggle("picked", picked.has(t.id));
      el.addEventListener("click", (e) => { e.preventDefault(); e.stopImmediatePropagation(); picked[picked.has(t.id) ? "delete" : "add"](t.id); el.classList.toggle("picked", picked.has(t.id)); recount(); }, true);
    }
    return el;
  };
  const setPicked = (on) => act(async () => {
    if (!picked.size) throw new Error("Select some titles first.");
    const x = await api("titles", "PATCH", { ids: [...picked], monitored: on });
    toast(`${plural(picked.size, "title")} ${on ? "monitored" : "no longer monitored"}.${x.queued ? L` ${plural(x.queued, "file")} queued.` : ""}`);
    picked = null;
    render(true);
  });
  if (picked) recount();
  const size = (k) => r.filters[k || "all"] || { titles: r.total, files: 0 }, files = size(p.filter in r.filters ? p.filter : "").files;
  return {
    live: !picked, title: heading, tools: [
      p.filter === "error" && c.error > 0 && tool("wrench", "Check All Errors", async () => { const r = await api("errors/check", "POST", {}); toast(L`Checking ${plural(r.checking, "file")}`, "info"); poll(); }),
      tool("scan", "Scan Library", async () => { await api("tasks/scan", "POST", {}); toast("Scan started", "info"); poll(); }),
      c.needs_fix > 0 && status.dry_run && tool("wrench", L`Fix All (${c.needs_fix})`, () => turnOffDryRun()), h("span", { class: "grow" }),
      r.items.length > 0 && tool("select", picked ? "Stop Selecting" : "Select Titles", () => { picked = picked ? null : new Set(); render(true); }),
      tool("layers", "Tabs", () => tabsDialog()),
      !asTable && tool("eye", "Options", () => optionsDialog()),
      h("i", { class: "tool-line" }),
      menuTool(asTable ? "list" : "grid", "View", [["posters", "Posters"], ["table", "Table"]].map(([k, label]) => ({ label, on: (k === "table") === asTable, pick: () => { localStorage.view = k; render(true); } }))),
      menuTool("sort", "Sort", SORTS.map(([k, label, natural]) => ({ label, on: k === sort[0], down, pick: () => sortBy(k, natural) }))),
      menuTool("filter", "Filter", [...shown.map(([k, label]) => ({ label, on: (p.filter || "") === k, count: size(k).titles, pick: () => go({ filter: k }) })), null,
        { label: "Audio Language", on: spoken.length > 0, pick: () => audioDialog(r.audio, spoken, speak) }], { active: !!p.filter || spoken.length > 0 })],
    nodes: [
      status.dry_run && c.total > 0 && h("div", { class: "notice" }, h("span", { class: "grow" },
        c.needs_fix ? L`Dry run is on. ${plural(c.needs_fix, "file")} would be fixed; nothing is changed until you turn it off or fix a file yourself.` : "Dry run is on, so new files won't be fixed automatically."),
      h("button", { class: "btn", onclick: act(() => turnOffDryRun()) }, "Turn off dry run")),
      p.q && h("h1", {}, txt(heading)),
      picked && h("div", { class: "pickbar" }, count, h("span", { class: "grow" }), h("button", { class: "btn", onclick: setPicked(true) }, "Monitor"), h("button", { class: "btn", onclick: setPicked(false) }, "Stop Monitoring"),
        h("button", { class: "btn plain", onclick: () => { picked = null; render(true); } }, "Cancel")),
      (p.filter || spoken.length > 0) && h("div", { class: "filters" }, p.filter && h("button", { "aria-pressed": "true", title: "Show all", onclick: () => go({ filter: "" }) }, FILTERS.find(([k]) => k === p.filter)?.[1] || p.filter, h("span", { class: "num" }, ` ${size(p.filter).titles.toLocaleString(locale)}`), icon("x")),
        spoken.map((l) => h("button", { "aria-pressed": "true", title: "Show all", onclick: () => speak(spoken.filter((x) => x !== l)) }, langName(l), h("span", { class: "num" }, ` ${(r.audio[l] || 0).toLocaleString(locale)}`), icon("x")))),
      body, r.items.length > 0 && endless(r, { path: "titles", params: p, box: rows, draw: item, end: (x) => `${plural(x.total, "title")}, ${plural(files, "file")}` }),
      r.items.length > 0 && h("div", { class: "legend" }, h("div", {}, [["s-good", "In order"], ["s-todo", "Needs fixing, or waiting for a torrent"], ["s-tag", "Language not found"], ["s-bad", "Error"]].map(([cl, l]) => h("span", {}, h("i", { class: cl }), l))),
        h("dl", { class: "num" }, [["Titles", size("").titles], ["Files", size("").files], ["Needs Fixing", size("needs_fix").files], ["Errors", size("error").files], ["Fixed", size("fixed").files], ["Not Monitored", size("unmonitored").files], ["Total File Size", bytes(r.size)]].map(([l, v]) => [h("dt", {}, l), h("dd", {}, v.toLocaleString(locale))]))),
      sort[0] === "name" && r.total > 30 && h("nav", { class: "jump", "aria-label": "Jump to a letter" }, (down ? [..."ZYXWVUTSRQPONMLKJIHGFEDCBA#"] : [..."#ABCDEFGHIJKLMNOPQRSTUVWXYZ"]).map((l) => h("button", { disabled: !(l in r.letters), onclick: () => jumpTo(r.letters[l], rows) }, l)))],
  };
}
function emptyLibrary(p, go) {
  if (p.q || p.filter || p.kind || p.category || p.audio) {
    return h("div", { class: "empty" }, h("h2", {}, p.filter === "needs_fix" ? "Nothing needs fixing" : "Nothing here"),
      h("button", { class: "btn", onclick: () => go({ q: "", filter: "", kind: "", category: "", audio: "" }) }, "Show the whole library"));
  }
  return status.scan.running ? h("div", { class: "empty" }, h("h2", {}, "Reading your library"), h("p", {}, "Titles appear here as they are found."))
    : h("div", { class: "empty" }, h("h2", {}, "No media found"), h("p", {}, "Check that a root folder points at your library inside the container, then scan again."), h("a", { class: "btn primary", href: "#/settings/mediamanagement" }, "Open settings"));
}
// ---- the tabs of the library ----

let tabsList; // the list on screen, in the dialog or in the settings
const inLibrary = () => /^#\/library\b/.test(location.hash || "#/library");

async function categoriesChanged() {
  categories = await api("categories");
  drawNav();
  tabsList?.();
  if (inLibrary()) await render(true); // and not on a settings page, which could lose changes
}

// Every tab with its folders, to edit and to put in order. before: called before another dialog opens.
function tabsEditor(before = () => {}) {
  const list = h("div", {});
  tabsList = () => list.replaceChildren(rankList(categories, { key: (c) => c.id, name: (c) => c.name, row: (c) => h("div", { class: "row tight" }, h("div", { class: "grow" }, h("b", {}, c.kind ? c.name : txt(c.name)), h("div", { class: "path" }, c.folders.length ? txt(c.folders.join(", ")) : c.kind === "movie" ? "Every movie" : "Every TV show")),
    h("button", { type: "button", class: "btn", onclick: () => { before(); categoryDialog(c); } }, "Edit")),
  change: async (next) => { categories = next; try { await api("categories/order", "POST", { ids: next.map((c) => c.id) }); drawNav(); } catch (e) { toast(e.message, true); } } }));
  tabsList();
  return [h("p", { class: "dim" }, "The tabs under Library. Link each one to the folders it should show, and drag to change their order."), list];
}
const addTabButton = (before = () => {}) => h("button", { type: "button", class: "btn primary", onclick: () => { before(); categoryDialog(); } }, icon("plus"), "Add Tab");

function tabsDialog() {
  const close = () => d.close();
  const d = modal("Library Tabs", tabsEditor(close), [h("button", { class: "btn", onclick: close }, "Close"), addTabButton(close)]);
}

async function categoryDialog(item) {
  let folders;
  try { folders = await waiting(api("categories/folders")); } catch (e) { return toast(e.message, true); }
  const chosenFolders = new Set(item?.folders || []);
  for (const path of chosenFolders) if (!folders.some((f) => f.path === path)) folders.push({ path, titles: 0 });
  let typed = !!item;
  const name = h("input", { value: item?.name || "", maxlength: "40", oninput: () => { typed = true; } });
  const separate = h("input", { type: "checkbox", checked: !!item?.separate });
  const list = h("div", { class: "folders" }), find = h("input", { type: "search", placeholder: "Search folders", "aria-label": "Search folders", spellcheck: "false", oninput: () => draw() });
  const draw = () => {
    const q = find.value.trim().toLowerCase(), shown = folders.filter((f) => !q || f.path.toLowerCase().includes(q)).slice(0, 300);
    list.replaceChildren(...shown.map((f) => {
      const covered = [...chosenFolders].some((c) => c !== f.path && f.path.startsWith(`${c}/`));
      const box = h("input", { type: "checkbox", checked: covered || chosenFolders.has(f.path), disabled: covered, onchange: () => {
        chosenFolders[box.checked ? "add" : "delete"](f.path);
        for (const c of [...chosenFolders]) if (box.checked && c.startsWith(`${f.path}/`)) chosenFolders.delete(c);
        if (!typed) { const first = [...chosenFolders][0]?.split("/").pop() || ""; name.value = (first[0] || "").toUpperCase() + first.slice(1, 40); }
        draw();
        list.querySelectorAll("input")[shown.indexOf(f)]?.focus({ preventScroll: true });
      } });
      return h("label", { class: "folder-row" }, box, icon("folder"), h("span", { class: "grow path" }, txt(f.path)), h("span", { class: "dim num nowrap" }, plural(f.titles, "title")));
    }));
    if (!shown.length) list.replaceChildren(h("p", { class: "dim" }, "Nothing here"));
  };
  draw();
  const path = item ? `categories/${item.id}` : "categories";
  const d = modal(item?.kind ? item.name : item ? "Edit Tab" : "Add Tab", [!item?.kind && plainField("Name", name),
    h("div", { class: "field" }, h("span", { class: "flabel" }, "Folders"), h("div", { class: "stack full" }, folders.length > 8 && find, list, h("span", { class: "help" }, item?.kind === "movie" ? "Tick the folders this tab shows, as many as you want. With none ticked it shows every movie." : item?.kind ? "Tick the folders this tab shows, as many as you want. With none ticked it shows every TV show." : "Tick the folders this tab shows, as many as you want. New titles in them are included automatically."))),
    !item?.kind && plainField("Keep Separate", separate, "Leave these titles out of Movies and TV Shows. They stay in Library, which shows everything.")], [
    item && !item.kind && h("button", { class: "btn danger left", onclick: act(async () => { if (await confirmDialog("Delete Tab", L`Delete the tab ${item.name}? Its titles and files stay.`, "Delete", true)) { await api(path, "DELETE"); d.close(); if (location.hash.includes(`category=${item.id}`)) location.hash = "#/library"; await categoriesChanged(); } }) }, "Delete"),
    h("button", { class: "btn", onclick: () => d.close() }, "Cancel"),
    h("button", { class: "btn primary", onclick: act(async () => {
      const r = await api(path, item ? "PUT" : "POST", { name: name.value, folders: [...chosenFolders], separate: separate.checked });
      toast("Saved");
      d.close();
      await categoriesChanged();
      if (!item && inLibrary()) location.hash = `#/library?category=${r.id}`;
    }) }, "Save")]);
}

async function turnOffDryRun() {
  const n = status.counts.needs_fix;
  const text = n ? L`${plural(n, "file")} will be queued and rewritten one at a time. Nothing is re-encoded, and each copy is checked before it replaces the original, but a large library can take hours. You can pause at any time.`
    : "New files that need it will be fixed as they arrive.";
  if (!await confirmDialog("Turn off dry run?", text, n ? L`Fix ${plural(n, "file")}` : "Turn off dry run")) return false;
  const r = await api("settings", "PUT", { changes: { dry_run: false } });
  toast(r.queued ? L`${plural(r.queued, "file")} queued` : "Dry run is off");
  await poll();
  return true;
}

// ---- one title ----

async function titleView(id) {
  const t = await api(`titles/${id}`);
  const inherited = t.default_from ? L`the ranking for ${t.default_from}` : tr("the default ranking");
  const seasons = new Map();
  for (const f of t.files) {
    const key = t.kind === "show" ? f.season : "files";
    seasons.set(key, [...(seasons.get(key) || []), f]);
  }
  const chapter = (s) => t.chapters[s]; // the folder name of a course's chapter
  const seasonName = (s) => (chapter(s) ? chapter(s) : s === 0 ? tr("Specials") : s == null ? tr("Other files") : L`Season ${s}`);
  const todo = t.files.filter((f) => f.status === "needs_fix" && !f.job).length;
  const unknown = t.files.filter((f) => f.status !== "error" && f.tracks.filter((x) => x.type === "audio" && x.lang === "und").length > 0).length;
  const open = [...seasons.keys()].every((s) => openSeasons.has(`${id}/${s}`)), total = (files) => bytes(files.reduce((a, f) => a + (f.size || 0), 0));
  const chip = (ic, text, title) => h("span", { class: "info-chip", title }, icon(ic), text);
  const patch = async (change, said) => { const r = await api(`titles/${id}`, "PATCH", change); toast(r.queued ? L`${said}. ${plural(r.queued, "file")} queued.` : said); render(true); };
  const table = (files) => h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["", "File", "Audio, in playing order", "Status", "Size"].map((x, i) => h("th", { class: i === 4 ? "right" : "" }, x)))),
    h("tbody", {}, files.map((f) => h("tr", { class: "link", onclick: () => fileDialog(f.id) },
      h("td", { class: "markcell" }, bookmark(f.monitored, f.episode != null ? L`Episode ${f.episode}` : f.name, async () => { await api(`files/${f.id}`, "PATCH", { monitored: !f.monitored }); await poll(); render(true); })),
      h("td", {}, h("button", { class: "btn plain name", style: { whiteSpace: "normal", textAlign: "left", padding: "0", minHeight: "0" }, onclick: (e) => { e.stopPropagation(); fileDialog(f.id); } }, f.episode != null ? h("b", { class: "num" }, `${f.episode}.`) : null, txt(f.name))),
      h("td", {}, lane(f.tracks, t.ranking)), h("td", {}, statusTag(f)), h("td", { class: "right num nowrap" }, bytes(f.size)))))));
  return {
    live: true, title: t.name, tools: [
      tool("scan", "Scan Again", async () => { await api(`titles/${id}/scan`, "POST", {}); toast("Reading files again", "info"); poll(); }),
      t.kind === "show" && tool("bookmark", "Monitoring", () => monitoringDialog(t, patch)),
      unknown > 0 && tool("tag", "Set Language", () => languageDialog(t.files, t.name)),
      t.lacks_language && tool("search", L`Find ${langName(t.lacks_language)}`, async () => {
        const r = await api(`language?title=${id}`);
        if (!r.connected.length) throw new Error("Connect Sonarr or Radarr first, in Settings > Connect.");
        if (!r.keys.length) throw new Error(r.items.some((i) => ["queued", "searching"].includes(i.hunt?.status)) ? "Mendarr is already looking for it. See Wanted > Primary Language." : "These files have audio without a language label, which may be the one you want. Press Detect under Wanted > Unlabeled Audio first.");
        await findLanguage(r.keys, r);
      }),
      tool("history", "History", () => historyDialog(t)),
      todo > 0 && tool("wrench", L`Fix ${plural(todo, "File")}`, async () => {
        if (await confirmDialog(L`Fix ${plural(todo, "File")}`, L`The audio tracks will be put in the order of your language ranking. Each copy is checked before it replaces the original.${status.dry_run ? " This happens even though dry run is on." : ""}`, "Fix")) { const r = await api(`titles/${id}/fix`, "POST", {}); toast(L`${plural(r.queued, "file")} queued`, "info"); await poll(); render(true); }
      }), h("span", { class: "grow" }),
      t.kind === "show" && seasons.size > 1 && tool("list", open ? "Collapse All" : "Expand All", () => { for (const s of seasons.keys()) openSeasons[open ? "delete" : "add"](`${id}/${s}`); render(true); }),
      ...[["previous", "left", "Previous"], ["next", "right", "Next"]].map(([k, ic, l]) => tool(ic, l, () => { location.hash = `#/title/${t[k]}`; }, { "data-go": k, disabled: !t[k] }))],
    nodes: [
      h("div", { class: "hero" }, poster(t), h("div", { class: "info" },
        h("div", {}, h("h1", {}, bookmark(t.monitored, t.name, () => patch({ monitored: !t.monitored }, t.monitored ? "No longer monitored" : "Monitored")), txt(t.name), " ", h("span", { class: "dim" }, t.year || ""))),
        !t.monitored && h("p", { class: "dim" }, "This title isn't monitored, so its files are never fixed automatically."),
        h("div", { class: "info-chips" }, chip("folder", t.path, "Folder"), chip("disk", total(t.files), "Size on disk"), chip("bookmark", t.monitored ? "Monitored" : "Not monitored", "Monitoring"), t.original && chip("globe", langName(t.original), "Original language"), t.requested_by && chip("user", L`Requested by ${t.requested_by}`, "Seerr"),
          t.links.map(([name, to]) => h("a", { class: "info-chip", href: to, target: "_blank", rel: "noreferrer" }, icon("link"), name))),
        h("div", { class: "row" }, h("span", {}, h("span", { class: "dim" }, "Audio ranking: "), (t.languages || t.default_languages).map(langName).join(", "), h("span", { class: "dim" }, t.languages ? " (only for this title)" : ` (${inherited})`)),
          h("button", { class: "btn", onclick: () => rankingDialog(t, inherited, patch) }, "Change")))),
      ...[...seasons].map(([s, files]) => {
        if (t.kind !== "show") return table(files);
        const key = `${id}/${s}`, good = files.filter((f) => ["ok", "single_audio", "manual"].includes(f.status)).length;
        if (seasons.size === 1) openSeasons.add(key);
        return h("details", { class: "season", open: openSeasons.has(key), ontoggle: (e) => openSeasons[e.target.open ? "add" : "delete"](key) },
          h("summary", {}, icon("chevron"), bookmark(files.some((f) => f.monitored), seasonName(s), () => { const on = !files.some((f) => f.monitored); return patch({ season: s, season_monitored: on }, chapter(s) ? (on ? "Chapter monitored" : "Chapter no longer monitored") : on ? "Season monitored" : "Season no longer monitored"); }), h("h2", {}, txt(seasonName(s))), h("span", { class: "count num " + (good === files.length ? "good" : "todo"), title: L`${good} of ${files.length} in order` }, `${good} / ${files.length}`), h("span", { class: "dim num" }, total(files)), h("span", { class: "grow" }),
            files.some((f) => f.status === "needs_fix" && !f.job) && h("button", { class: "btn plain", title: chapter(s) ? "Fix this chapter" : "Fix this season", "aria-label": chapter(s) ? "Fix this chapter" : "Fix this season", onclick: act(async (e) => {
              e.preventDefault();
              const ids = files.filter((f) => f.status === "needs_fix" && !f.job).map((f) => f.id);
              if (await confirmDialog(L`Fix ${plural(ids.length, "File")}`, L`The audio tracks will be put in the order of your language ranking. Each copy is checked before it replaces the original.${status.dry_run ? " This happens even though dry run is on." : ""}`, "Fix")) { toast(L`${plural((await bulk("fix", ids)).count, "file")} queued`, "info"); await poll(); render(true); }
            }) }, icon("wrench"))), table(files));
      })],
  };
}

// A list to put in order: drag the handle with a mouse or finger, or focus it and use the arrow keys.
// items: anything; key(item): unique text; row(item): what to show; change(items): called after every change.
function rankList(items, { key = (x) => x, name = key, row = name, change, remove, empty }) {
  const list = h("ol", { class: "rank" });
  const commit = (next, focus) => {
    items = next;
    draw();
    if (focus) [...list.children].find((li) => li.dataset.key === focus)?.querySelector(".grip").focus();
    change(items);
  };
  function draw() {
    list.replaceChildren(...items.map((item, i) => {
      const k = String(key(item));
      const grip = h("button", { type: "button", class: "grip", title: "Drag to reorder", "aria-label": L`${name(item)}, place ${i + 1} of ${items.length}. Use the arrow keys to move it.`, onkeydown: (e) => {
        const to = i + ({ ArrowUp: -1, ArrowDown: 1 }[e.key] || 0);
        if (to === i || to < 0 || to >= items.length) return;
        e.preventDefault();
        const next = items.filter((x) => x !== item);
        next.splice(to, 0, item);
        commit(next, k);
      } }, icon("grip"));
      const li = h("li", { "data-key": k }, grip, h("span", { class: "place num" }, i + 1), h("div", { class: "grow" }, row(item)),
        remove && (empty || items.length > 1) && h("button", { type: "button", class: "btn plain", title: "Remove", "aria-label": L`Remove ${name(item)}`, onclick: () => commit(items.filter((x) => x !== item)) }, icon("x")));
      grip.addEventListener("pointerdown", (e) => {
        if (e.button) return;
        grip.setPointerCapture(e.pointerId);
        li.classList.add("dragging");
        const move = (ev) => {
          const others = [...list.children].filter((x) => x !== li);
          const before = others.find((x) => { const r = x.getBoundingClientRect(); return ev.clientY < r.top + r.height / 2; });
          if (before ? li.nextElementSibling !== before : list.lastElementChild !== li) {
            list.insertBefore(li, before || null);
            if (grip.hasPointerCapture && !grip.hasPointerCapture(e.pointerId)) grip.setPointerCapture(e.pointerId); // moving the element can release it
          }
        };
        const drop = () => {
          window.removeEventListener("pointermove", move);
          window.removeEventListener("pointerup", drop);
          window.removeEventListener("pointercancel", drop);
          const order = [...list.children].map((x) => x.dataset.key), next = order.map((o) => items.find((x) => String(key(x)) === o));
          li.classList.remove("dragging");
          if (next.some((x, n) => x !== items[n])) commit(next, k);
        };
        window.addEventListener("pointermove", move);
        window.addEventListener("pointerup", drop);
        window.addEventListener("pointercancel", drop);
      });
      return li;
    }));
  }
  draw();
  return list;
}

// Rank languages: reorder, remove and add.
function languageRank(ranked, change) {
  const box = h("div", { class: "stack" });
  const draw = () => {
    const add = h("select", { class: "medium", "aria-label": "Add a language", onchange: () => { if (add.value) { ranked = [...ranked, add.value]; change(ranked); draw(); } } }, h("option", { value: "" }, "Add a language"),
      !ranked.includes("original") && h("option", { value: "original" }, "Original Language"),
      languagesByName().filter(([c]) => !ranked.includes(c)).map(([c, n]) => h("option", { value: c }, n)));
    box.replaceChildren(rankList(ranked, { name: langName, row: langName, remove: true, change: (next) => { const removed = next.length < ranked.length; ranked = next; change(next); if (removed) draw(); } }), add);
  };
  draw();
  return box;
}

const languagesByName = () => Object.keys(languages).map((c) => [c, langName(c)]).sort((a, b) => a[1].localeCompare(b[1]));
const languageOptions = (selected) => [[NO_LANGUAGE, tr("No Language (Music Only)")], ...languagesByName()].map(([c, n]) => h("option", { value: c, selected: c === selected }, n));

async function historyDialog(t) {
  const r = await waiting(api(`history?title=${t.id}&size=200`));
  const d = modal(L`History - ${t.name}`, r.items.length ? h("div", { class: "scroll" }, h("table", { class: "dense" }, h("thead", {}, h("tr", {}, ["", "File", "Result", "When"].map((x) => h("th", {}, x)))),
    h("tbody", {}, r.items.map((j) => h("tr", {}, h("td", { class: "markcell" }, statusMark(RESULT[j.state] || "info")), h("td", {}, j.path.split("/").pop()), h("td", {}, jobResult(j)), h("td", { class: "nowrap", title: full(j.finished) }, ago(j.finished))))))) : h("p", {}, "Nothing has been changed here yet."),
  [h("button", { class: "btn", onclick: () => d.close() }, "Close")]);
}

function monitoringDialog(t, patch) {
  const choices = [["all", "All Episodes", "Fix every episode, now and later"], ["future", "Future Episodes", "Leave the episodes you have now, and fix new ones"], ["none", "None", "Leave these episodes, and new ones in the seasons you have now"]];
  const d = modal(L`Monitoring - ${t.name}`, h("div", { class: "choices" }, choices.map(([id, label, text]) => h("button", { class: "choice", onclick: act(async () => { await patch({ episodes: id }, "Monitoring changed"); d.close(); }) }, h("b", {}, label), h("span", { class: "dim" }, text)))),
    [h("button", { class: "btn", onclick: () => d.close() }, "Cancel")]);
}

function rankingDialog(t, inherited, patch) {
  let ranked = t.languages || t.default_languages;
  const d = modal(L`Audio Ranking - ${t.name}`, [h("p", { class: "dim" }, "Only for this title. Languages that a file has are put in this order, the top one first."), languageRank(ranked, (l) => { ranked = l; })], [
    t.languages && h("button", { class: "btn left", onclick: act(async () => { d.close(); await patch({ languages: null }, L`Using ${inherited}`); }) }, L`Use ${inherited}`),
    h("button", { class: "btn", onclick: () => d.close() }, "Cancel"),
    h("button", { class: "btn primary", onclick: act(async () => { await patch({ languages: ranked }, "Ranking saved"); d.close(); }) }, "Save")]);
}

// What to do about a file with an error: look into it, and replace it if it is broken.
function trouble(f, close) {
  const box = h("div", { class: "stack" });
  const draw = () => {
    const c = f.check;
    if (c?.running) {
      box.replaceChildren(h("p", {}, "Checking the file. Reading all of it can take a few minutes; you can close this window."));
      return setTimeout(async () => { if (!box.isConnected) return; try { f = await api(`files/${f.id}`); } catch (e) { return toast(e.message, true); } if (f.status !== "error") { close(); toast("The file works. Its error was cleared."); return render(true); } draw(); }, 1500);
    }
    const start = h("button", { class: "btn", onclick: act(async () => { await api(`files/${f.id}/check`, "POST", {}); f.check = { running: true }; draw(); }) }, icon("search"), c ? "Check Again" : "Check File");
    const replace = c?.replaceable && f.has_arr && h("button", { class: "btn danger", onclick: act(async () => {
      if (!await confirmDialog("Download a New Copy", L`Sonarr or Radarr will delete ${f.name}, block the release it came from and search for another one. The old file only survives if they have a recycling bin set up.`, "Delete and Search", true)) return;
      const r = await api(`files/${f.id}/redownload`, "POST", {});
      close();
      toast(r.message, "info");
      await poll();
      render(true);
    }) }, icon("download"), "Download a New Copy");
    box.replaceChildren(...[c && h("p", {}, c.message), c?.replaceable && !f.has_arr && h("p", { class: "dim" }, "Connect Sonarr or Radarr in Settings > Connect to download a new copy from here."), h("div", { class: "row" }, start, replace)].filter(Boolean));
  };
  draw();
  return box;
}

async function fileDialog(id, given = {}) { // given: languages to fill in, {track id: code}
  let f;
  try { f = await waiting(api(`files/${id}`)); } catch (e) { return toast(e.message, true); }
  const audio = f.tracks.filter((t) => t.type === "audio"), others = f.tracks.filter((t) => t.type !== "audio" && t.type !== "other");
  const retag = {};
  const same = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
  const byId = new Map(audio.map((t) => [t.id, t])), proposed = f.proposed || audio.map((t) => t.id);
  let wanted = proposed, moved = false;
  const apply = h("button", { class: "btn primary", onclick: act(async () => {
    const custom = Object.keys(retag).length || !f.proposed || !same(wanted, proposed);
    await api(`files/${id}/fix`, "POST", custom ? { order: wanted, languages: retag } : {});
    toast("Added to the queue", "info");
    d.close();
    await poll();
    render(true);
  }) }, "Apply");
  const update = () => {
    const untouched = !Object.keys(retag).length;
    const proposal = f.proposed && same(wanted, proposed) && untouched;
    const tidy = same(wanted, audio.map((t) => t.id)) && audio[0]?.default && !audio.slice(1).some((t) => t.default) && untouched;
    apply.textContent = tr(proposal ? "Fix this file" : "Apply to file");
    apply.disabled = tidy || !!f.job;
  };
  const setLanguage = async (t, lang) => {
    if (lang === t.lang) delete retag[t.id]; else retag[t.id] = lang;
    try {
      if (!moved && audio.length > 1) wanted = (await api(`files/${id}/plan`, "POST", { languages: retag })).order; // follow the ranking until a track is dragged
    } catch (e) { toast(e.message, true); }
    showTracks();
    update();
  };
  const row = (t) => h("div", { class: "track" }, h("button", { type: "button", class: "btn plain", title: "Listen", "aria-label": L`Listen to track ${audio.indexOf(t) + 1}`, onclick: () => listenDialog({ title: f.name, ids: [f.id], tracks: [{ ...t, nth: audio.indexOf(t) }] }) }, icon("play")),
    h("span", {}, h("b", {}, langName(t.lang)), " ", [t.codec, channels(t.channels)].filter(Boolean).join(" "),
      h("div", { class: "t2" }, [t.title, t.default && tr("default"), t.commentary && tr("commentary")].filter(Boolean).join(", ")),
      f.heard[audio.indexOf(t)] && h("div", { class: "row tight heard" }, h("span", { class: "dim" }, "Heard:"), heardOptions(f.heard[audio.indexOf(t)], retag[t.id] || t.lang, (lang) => setLanguage(t, lang)))),
    h("select", { "aria-label": "Language", onchange: (e) => setLanguage(t, e.target.value) },
      !languages[t.lang] && t.lang !== NO_LANGUAGE && h("option", { value: t.lang, selected: true }, langName(t.lang)),
      languageOptions(retag[t.id] || t.lang)));
  const list = h("div", { class: "stack" });
  const showTracks = () => list.replaceChildren(...(audio.length > 1 ? [rankList(wanted, { name: (i) => langName(byId.get(i).lang), row: (i) => row(byId.get(i)), change: (o) => { wanted = o; moved = true; update(); } })] : audio.map(row)));
  showTracks();
  const then = (fn, said) => act(async () => { await fn(); if (said) toast(said); d.close(); await poll(); render(true); });
  const d = dialog([
    h("div", {}, h("h2", {}, txt(f.name)), h("p", { class: "path" }, txt(f.path))),
    h("div", {}, statusTag(f), h("p", { class: f.status === "error" ? "error-text" : "dim" }, f.status === "error" ? f.detail : EXPLAIN[f.status])),
    f.status === "error" && trouble(f, () => d.close()),
    audio.length > 0 && h("div", { class: "tracks" }, h("h2", {}, "Audio"), audio.length > 1 && h("p", { class: "dim" }, f.proposed ? "This is the order from your ranking. Drag to change it. The top track plays by default." : "Drag to change the order. The top track plays by default."),
      audio.some((t) => t.lang === "und") && h("p", {}, "A track doesn't say which language it is. If you know, choose it here and apply; the language is written into the file."), list),
    others.length > 0 && h("p", { class: "dim" }, others.map((t) => (t.type === "video" ? L`Video ${t.codec}` : L`${langName(t.lang)} subtitles`)).join(", ")),
    h("p", { class: "dim num" }, [bytes(f.size), f.duration ? duration(f.duration) : "", L`read ${ago(f.checked)}`, f.hardlinked ? tr("hardlinked") : ""].filter(Boolean).join(", ")),
    h("div", { class: "row" }, audio.length > 0 && apply,
      h("button", { class: "btn", onclick: then(() => api(`files/${id}/scan`, "POST", {}), "File read again") }, icon("scan"), "Scan again"),
      f.manual ? h("button", { class: "btn", onclick: then(() => api(`files/${id}`, "PATCH", { manual: false }), "Back to automatic") }, "Back to automatic") : null,
      h("button", { class: "btn", onclick: then(() => api(`files/${id}`, "PATCH", { monitored: !f.monitored }), f.monitored ? "File ignored" : "File monitored") }, f.monitored ? "Ignore this file" : "Monitor this file")),
    f.history.length > 0 && h("div", {}, h("h2", {}, "History"), f.history.map((j) => h("div", { class: "row" }, h("span", { class: "dim" }, when(j.finished)), jobResult(j)))),
  ]);
  update();
  for (const [track, lang] of Object.entries(given)) if (byId.has(+track)) await setLanguage(byId.get(+track), lang);
}

// ---- activity ----

const RESULT = { done: "ok", failed: "bad", cancelled: "info", replaced: "info" };
const SOURCE = { scan: "Scan", webhook: "Sonarr/Radarr", manual: "You" };
function jobResult(j) {
  if (j.state === "done") return h("span", { class: "lane" }, order(j.before), h("span", { class: "arrow" }, "→"), order(j.after));
  return h("span", { class: "st " + ({ failed: "bad", replaced: "wait" }[j.state] || "") }, j.state === "cancelled" ? "Cancelled" : j.error);
}

async function historyView(_, p) {
  const r = await firstPage("history", p), rows = h("tbody", {});
  const go = (c) => { location.hash = url("history", { ...p, ...c }); };
  return {
    live: true, tools: [tool("scan", "Refresh", () => render(true))], nodes: [
      h("div", { class: "filters" }, [["", "All"], ["done", "Fixed"], ["failed", "Failed"], ["replaced", "New Copy Requested"], ["cancelled", "Cancelled"]].map(([k, l]) => h("button", { "aria-pressed": String((p.filter || "") === k), onclick: () => go({ filter: k }) }, l))),
      r.items.length ? h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["", "File", "Result", "Added by", "Took", "When"].map((x) => h("th", {}, x)))),
        rows))
        : h("div", { class: "empty" }, h("h2", {}, p.filter ? "Nothing here" : "Nothing fixed yet"), h("p", {}, "Every file that gets rewritten is listed here with its audio order before and after.")),
      r.items.length > 0 && endless(r, { path: "history", params: p, box: rows, end: (x) => plural(x.total, "result"), draw: (j) => h("tr", { class: "link", onclick: () => (j.media_id ? fileDialog(j.media_id) : null) }, h("td", { class: "markcell" }, statusMark(RESULT[j.state] || "info")), h("td", {}, h("a", { href: `#/title/${j.title_id}`, onclick: (e) => e.stopPropagation() }, txt(j.label)), h("div", { class: "path" }, j.path.split("/").pop())),
          h("td", {}, jobResult(j)), h("td", { class: "nowrap" }, SOURCE[j.source]), h("td", { class: "num nowrap" }, j.started ? duration(j.finished - j.started) : ""), h("td", { class: "nowrap", title: full(j.finished) }, ago(j.finished))) })],
  };
}

function browser(agent) {
  const b = [["Edg/", "Edge"], ["Firefox/", "Firefox"], ["OPR/", "Opera"], ["Chrome/", "Chrome"], ["Safari/", "Safari"]].find(([k]) => agent.includes(k));
  const os = [["iPhone", "iPhone"], ["iPad", "iPad"], ["Android", "Android"], ["Windows", "Windows"], ["Mac OS", "Mac"], ["Linux", "Linux"]].find(([k]) => agent.includes(k));
  return b ? (os ? L`${b[1]} on ${os[1]}` : b[1]) : agent.slice(0, 60) || "Unknown device";
}

// ---- routing ----

const VIEWS = { library: libraryView, title: titleView, wanted: (page, p) => (page === "unlabeled" ? unlabeledView(p) : page === "language" ? languageView(p) : wantedView(page)), issues: (arg, p) => issuesView(arg, p), queue: (_, p) => queueView(_, p), history: historyView, settings: (page) => settingsView(page), system: (page) => systemView(page) };

async function render(quiet) {
  const [path, query] = location.hash.replace(/^#\/?/, "").split("?");
  const [name, arg] = path.split("/"), mine = ++renderId;
  const here = name in VIEWS ? name : "library";
  if (!quiet) document.querySelectorAll("dialog").forEach((d) => d.close());
  const back = !quiet && shownHash.startsWith("#/title/") && here === "library" ? places.get(location.hash) : null;
  if (!quiet && !back) places.delete(location.hash);
  if (here !== "library") picked = null;
  resume = places.get(location.hash)?.pages || 1;
  shownHash = location.hash;
  const kind = new URLSearchParams(query).get("kind"), category = new URLSearchParams(query).get("category"), issueFilter = ["approval", "attention", "done"].find((f) => new URLSearchParams(query).get("filter") === f), target = "#/" + (here === "library" && category ? `library?category=${category}` : here === "library" && kind ? `library?kind=${kind}` : here === "issues" && issueFilter ? `issues?filter=${issueFilter}` : here === "system" ? `system/${arg || "status"}` : here === "wanted" ? `wanted/${arg || "needs_fix"}` : arg && here === "settings" ? `settings/${arg}` : here);
  side.querySelectorAll(".group").forEach((g, i) => {
    g.classList.toggle("open", i === SECTION[here]);
    g.querySelectorAll("a").forEach((a) => (a.getAttribute("href") === target ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  });
  const curtain = quiet ? 0 : setTimeout(() => { if (mine === renderId) { toolbar.hidden = true; main.replaceChildren(loader()); } }, 250);
  try {
    const v = await VIEWS[here](arg, Object.fromEntries(new URLSearchParams(query)));
    if (mine !== renderId || !user) return;
    view = v;
    const tools = (v.tools || []).filter(Boolean);
    toolbar.hidden = !tools.length;
    toolbar.replaceChildren(...tools);
    main.replaceChildren(...v.nodes.flat().filter(Boolean));
    document.title = `${tr(v.title || here[0].toUpperCase() + here.slice(1))} - ${prefs.instance}`;
    if (!quiet) scrollTo(0, back?.y || 0);
  } catch (e) {
    if (mine !== renderId || !user || quiet) return;
    view = null;
    toolbar.hidden = true;
    main.replaceChildren(h("div", { class: "empty" }, h("h2", {}, e.message), h("button", { class: "btn", onclick: () => render() }, "Try again")));
  } finally { clearTimeout(curtain); }
}
let lastY = 0; // where the page was before the browser jumps for a new address
addEventListener("scroll", () => { if (location.hash === shownHash) lastY = scrollY; }, { passive: true });
history.scrollRestoration = "manual";
addEventListener("hashchange", async () => {
  if (!user || location.hash === shownHash) return;
  if (places.has(shownHash)) places.get(shownHash).y = lastY;
  if (view?.dirty?.()) { // put the address back while asking
    const wanted = location.hash;
    history.replaceState(null, "", shownHash);
    if (!await confirmDialog("Unsaved Changes", "You have unsaved changes. Leave this page and lose them?", "Discard Changes", true)) return;
    view = null;
    location.hash = wanted;
    return;
  }
  render();
});
addEventListener("beforeunload", (e) => view?.dirty?.() && e.preventDefault());

const SHORTCUTS = [["?", "Show this list"], ["S or /", "Search"], ["L", "Library"], ["W", "Wanted"], ["I", "Issues"], ["Q", "Queue"], ["Left and Right", "Previous and next title"], ["Esc", "Close a window"]];
function shortcutsDialog() {
  const d = modal("Keyboard Shortcuts", h("table", { class: "dense" }, h("tbody", {}, SHORTCUTS.map(([k, text]) => h("tr", {}, h("td", {}, h("kbd", {}, k)), h("td", {}, text))))), [h("button", { class: "btn", onclick: () => d.close() }, "Close")]);
}
addEventListener("keydown", (e) => {
  if (!user || e.ctrlKey || e.metaKey || e.altKey || e.target.closest?.("input:not([type=checkbox]), select, textarea, .rank") || document.querySelector("dialog, .menu-list:popover-open")) return;
  const key = e.key.toLowerCase(), go = { l: "#/library", w: "#/wanted/needs_fix", i: "#/issues", q: "#/queue" }[key];
  if (key === "?") shortcutsDialog();
  else if (key === "/" || key === "s") document.querySelector(".search input").focus();
  else if (go) location.hash = go;
  else if (key === "arrowleft" || key === "arrowright") document.querySelector(`[data-go=${key === "arrowleft" ? "previous" : "next"}]`)?.click();
  else return;
  e.preventDefault();
});

// Theme is remembered in the browser too, so the sign-in page matches.
function applyTheme() {
  const theme = localStorage.theme || "auto";
  document.documentElement.dataset.theme = theme === "auto" ? (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark") : theme;
  document.documentElement.classList.toggle("impaired", localStorage.impaired === "true");
}
matchMedia("(prefers-color-scheme: light)").addEventListener("change", applyTheme);
applyTheme();

async function loadPreferences() {
  const [r, own] = await Promise.all([api("settings"), api("categories")]), s = r.settings;
  languages = r.languages;
  categories = own;
  langNames = null;
  prefs.shortDate = s.ui_short_date.value;
  prefs.longDate = s.ui_long_date.value;
  prefs.instance = s.instance_name.value;
  localStorage.languages = Object.keys(r.ui_languages).join(",");
  if (s.ui_language.value !== localStorage.language || !loadPreferences.done) {
    await loadLanguage(s.ui_language.value);
    if (side) frame();
    loadPreferences.done = true;
  }
  prefs.relative = s.ui_relative_dates.value;
  prefs.hour12 = s.ui_time_format.value === "12h";
  localStorage.theme = s.ui_theme.value;
  localStorage.impaired = s.ui_color_impaired.value;
  applyTheme();
}

async function boot() {
  clearTimeout(pollTimer);
  document.querySelectorAll("dialog").forEach((d) => d.close());
  let s;
  root.replaceChildren(h("div", { class: "late" }, loader()));
  if (!loadPreferences.done) await loadLanguage(localStorage.language || "auto"); // so that the sign-in page has it too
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
  main.replaceChildren(h("div", { class: "late" }, loader()));
  [status] = await Promise.all([api("status"), loadPreferences()]);
  drawNav();
  showNow();
  await render();
  poll();
}
