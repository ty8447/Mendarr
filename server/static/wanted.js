"use strict";
// The Wanted pages: single files with one problem, with checkboxes to act on many at once. Uses the helpers from app.js.

const WANTED_PAGES = {
  needs_fix: ["Needs Fixing", "Every file is in the order of your ranking"],
  hardlinked: ["Waiting for Torrent", "No file is waiting for a torrent"],
  no_preferred: ["Language Not Found", "Every file has a language from your ranking"],
  error: ["Errors", "Every file can be read"],
};
let chosen = { page: null, files: new Map() }; // file id -> file, kept while the list redraws itself

const unknownTracks = (f) => f.tracks.filter((t) => t.type === "audio" && t.lang === "und");
const bulk = (action, ids, more) => api("files/bulk", "POST", { action, ids, ...more });

async function wantedView(page) {
  if (!(page in WANTED_PAGES)) page = "needs_fix";
  if (chosen.page !== page) chosen = { page, files: new Map() };
  const [title, nothing] = WANTED_PAGES[page], params = { filter: page };
  const r = await firstPage("files", params), rows = h("tbody", {}), picks = chosen.files;
  const present = new Set(r.ids);
  for (const id of picks.keys()) if (!present.has(id)) picks.delete(id);
  const all = h("input", { type: "checkbox", "aria-label": "Select all that are shown", onchange: () => { const on = all.checked; rows.querySelectorAll(".pick").forEach((b) => b.checked !== on && b.click()); } });
  const buttons = [];
  const update = () => {
    buttons.forEach(([b, label, needsPick]) => { b.lastChild.textContent = tr(needsPick ? label : `${label} ${picks.size ? "Selected" : "All"}`); b.disabled = !r.total || (needsPick && !picks.size); });
    const boxes = rows.querySelectorAll(".pick");
    all.checked = boxes.length > 0 && picks.size >= boxes.length;
    all.indeterminate = picks.size > 0 && !all.checked;
  };
  // needsPick: only for selected files. Otherwise it works on all of them when nothing is selected.
  const button = (ic, label, run, needsPick) => {
    const b = tool(ic, label, async () => {
      if (needsPick && !picks.size) throw new Error("Select some files first.");
      await run(picks.size ? [...picks.keys()] : r.ids);
    });
    buttons.push([b, label, needsPick]);
    return b;
  };
  const done = async (said) => { picks.clear(); toast(said, "info"); await poll(); render(true); };
  const fix = async (ids) => {
    const extra = page === "hardlinked" ? " These files share their data with torrents that are still seeding, so each one gets its own copy and uses extra disk space." : "";
    if (await confirmDialog(L`Fix ${plural(ids.length, "File")}`, L`The audio tracks will be put in the order of your language ranking, one file at a time. Each copy is checked before it replaces the original.${extra}${status.dry_run ? " This happens even though dry run is on." : ""}`, "Fix")) {
      await done(L`${plural((await bulk("fix", ids)).count, "file")} queued`);
    }
  };
  const d = r.detect, hears = page === "no_preferred" && d.available;
  const detect = async (ids) => detectStarted((await bulk("detect", ids)).count);
  // Listened to every track: choosing a language opens the file with it filled in, to check and apply.
  const heard = (f) => {
    const busy = detectState(d, [f.id]), audio = f.tracks.filter((t) => t.type === "audio");
    if (busy || !Object.keys(f.heard).length) return busy;
    return h("div", { class: "stack heard" }, audio.map((t, i) => f.heard[i] && h("div", { class: "row tight" }, h("span", { class: "dim" }, L`Track ${i + 1}`), heardOptions(f.heard[i], t.lang, (lang) => fileDialog(f.id, { [t.id]: lang })))));
  };
  const draw = (f) => {
    const box = h("input", { type: "checkbox", class: "pick", checked: picks.has(f.id), "aria-label": L`Select ${f.name}`, onchange: () => { if (box.checked) picks.set(f.id, f); else picks.delete(f.id); tr.classList.toggle("picked", box.checked); update(); } });
    const place = f.episode != null ? `${f.season ?? 0}x${String(f.episode).padStart(2, "0")}` : "";
    const tr = h("tr", { class: picks.has(f.id) ? "picked" : "" }, h("td", { class: "markcell" }, box),
      h("td", { class: "markcell" }, bookmark(f.monitored && f.title_monitored, f.name, async () => { await api(`files/${f.id}`, "PATCH", { monitored: !f.monitored }); render(true); })),
      h("td", {}, h("a", { class: "name", href: `#/title/${f.title_id}` }, txt(f.title)), " ", h("span", { class: "dim num" }, place || f.year || "")),
      h("td", {}, page === "error" ? h("span", { class: "dim" }, f.detail) : lane(f.tracks, f.ranking), hears && heard(f)),
      h("td", { class: "num nowrap right" }, bytes(f.size)),
      h("td", { class: "right" }, h("div", { class: "row tight end" }, hears && h("button", { class: "btn", "aria-label": L`Detect the language of ${f.name}`, disabled: d.files.includes(f.id), onclick: act(() => detect([f.id])) }, icon("wave"), "Detect"), h("button", { class: "btn plain", title: "Details", "aria-label": L`Details of ${f.name}`, onclick: () => fileDialog(f.id) }, icon("details")))));
    return tr;
  };
  const view = { live: true, title, tools: [
    page === "needs_fix" && button("wrench", "Fix", fix),
    page === "hardlinked" && button("wrench", "Fix Selected", fix, true),
    page === "error" && button("search", "Check", async (ids) => done(L`Checking ${plural((await bulk("check", ids)).count, "file")}`)),
    page === "no_preferred" && button("tag", "Set Language", () => languageDialog([...picks.values()], "the selected files", () => picks.clear()), true),
    hears && (detectActive(d) ? detectStop() : button("wave", "Detect", detect)),
    button("bookmark", "Unmonitor Selected", async (ids) => done(L`${plural((await bulk("unmonitor", ids)).count, "file")} no longer monitored`), true),
    tool("scan", "Refresh", () => render(true))], nodes: [
    ...(hears ? detectNotices(d) : []),
    r.total ? h("div", { class: "scroll" }, h("table", { class: "dense" }, h("thead", {}, h("tr", {}, h("th", { class: "markcell" }, all), h("th", { class: "markcell" }), ["Title", page === "error" ? "Problem" : "Audio, in playing order"].map((x) => h("th", {}, x)), h("th", { class: "right" }, "Size"), h("th", {}))), rows))
      : h("div", { class: "empty" }, h("h2", {}, nothing)),
    page === "no_preferred" && r.total > 0 && h("p", { class: "dim" }, "These files have no track in a language from your ranking. Add their language under Settings > Profiles, or press Detect to hear whether a track is labeled wrong or not at all."),
    r.total > 0 && endless(r, { path: "files", params, box: rows, draw, end: (x) => L`Total records: ${x.total.toLocaleString(locale)}` })] };
  update();
  return view;
}

// ---- files without the language that comes first in their ranking ----

const HUNT_STATUS = { queued: ["Waiting", "wait"], searching: ["Finding a Copy", "wait"], not_found: ["Nothing Found", "todo"], problem: ["Needs You", "todo"], stopped: ["Stopped", "wait"], done: ["Replaced", "good"] };
const LANGUAGE_FILTERS = [["", "All"], ["working", "Working On"], ["failed", "Not Found"], ["done", "Replaced"]];
const seasonLabel = (i) => (i.kind !== "show" || i.season == null ? "" : i.season === 0 ? tr("Specials") : L`Season ${i.season}`);
const huntActive = (i) => ["queued", "searching"].includes(i.hunt?.status);
const languagePicks = new Set(); // "title/season", kept while the list redraws itself

// keys: [[title id, season]]; r: an answer of api/language, for its limits
async function findLanguage(keys, r) {
  const days = Math.ceil(keys.length / r.per_day);
  if (!await confirmDialog(L`Find ${plural(keys.length, "Title")}`, [
    "Sonarr and Radarr look for a release with your primary language and download it. It then takes the place of the file you have, which stays until the new one is imported.", " ",
    "A release is only used if its quality is at least as good, and Mendarr checks that the new file really has the language.", " ",
    days > 1 && L`With your limit of ${r.per_day} searches a day this takes at least ${days} days, and the downloads can take a lot of data.`], "Find")) return;
  const n = (await api("language/find", "POST", { items: keys })).count;
  languagePicks.clear();
  toast(L`Looking for ${plural(n, "title")}`, "info");
  await poll();
  render(true);
}

function huntState(i) {
  if (!i.hunt) return i.files ? h("span", { class: "dim" }, "Not searched yet") : h("span", { class: "st todo" }, "Check First");
  const { status: s, progress: p } = i.hunt;
  return h("div", { class: "stack issue-state" }, h("span", { class: "st " + HUNT_STATUS[s][1] }, p ? "Downloading" : HUNT_STATUS[s][0]),
    p && h("div", { class: "row" }, bar(p.part, true), h("span", { class: "num dim nowrap" }, `${Math.round(p.part * 100)}%${p.left ? L`, ${p.left} left` : ""}`)));
}

function huntDialog(i) {
  const d = modal([i.name, seasonLabel(i)].filter(Boolean).join(", "), [huntState(i), h("h3", {}, "What happened"),
    i.hunt.log.length ? h("ol", { class: "timeline" }, i.hunt.log.map((l) => h("li", {}, issueMark({ info: "info", warning: "warning", error: "bad" }[l.level]), h("div", {}, h("span", {}, l.message), h("span", { class: "help" }, when(l.time)))))) : h("p", { class: "dim" }, "Nothing yet.")],
  [h("button", { class: "btn primary", onclick: () => d.close() }, "Close")]);
}

async function languageView(p) {
  const r = await firstPage("language", p), rows = h("tbody", {}), keyOf = (i) => `${i.title_id}/${i.season}`;
  const byKey = new Map(r.keys.map((k) => [`${k[0]}/${k[1]}`, k]));
  for (const k of languagePicks) if (!byKey.has(k)) languagePicks.delete(k);
  const boxes = () => rows.querySelectorAll(".pick");
  const all = h("input", { type: "checkbox", "aria-label": "Select all that are shown", onchange: () => { const on = all.checked; boxes().forEach((b) => b.checked !== on && b.click()); } });
  const find = tool("search", "Find All", () => findLanguage(languagePicks.size ? [...languagePicks].map((k) => byKey.get(k)) : r.keys, r));
  const update = () => {
    find.lastChild.textContent = tr(languagePicks.size ? "Find Selected" : "Find All");
    find.disabled = !r.keys.length || !r.connected.length;
    all.checked = boxes().length > 0 && languagePicks.size >= boxes().length;
    all.indeterminate = languagePicks.size > 0 && !all.checked;
  };
  const stop = async (items) => { const n = (await api("language/stop", "POST", items ? { items } : {})).count; toast(n ? "Stopping" : "Nothing is being worked on", "info"); setTimeout(async () => { await poll(); render(true); }, 800); };
  const draw = (i) => {
    const k = keyOf(i), can = byKey.has(k), name = [i.name, seasonLabel(i)].filter(Boolean).join(", ");
    const box = can && h("input", { type: "checkbox", class: "pick", checked: languagePicks.has(k), "aria-label": L`Select ${name}`, onchange: () => { languagePicks[box.checked ? "add" : "delete"](k); update(); } });
    return h("tr", {}, h("td", { class: "markcell" }, box),
      h("td", { class: "roomy" }, h("a", { class: "name", href: `#/title/${i.title_id}` }, txt(i.name)), " ", h("span", { class: "dim num" }, seasonLabel(i) || i.year || ""),
        i.kind === "show" && i.files > 0 && h("div", { class: "help" }, plural(i.files, "file"))),
      h("td", {}, i.has.map((l) => (l === "und" ? tr("Unlabeled") : langName(l))).join(", "), h("div", { class: "dim nowrap" }, L`Wanted: ${langName(i.lang)}`)),
      h("td", {}, huntState(i)),
      h("td", { class: i.hunt?.level === "error" ? "error-text" : "dim" }, i.hunt ? i.hunt.detail || "" : "", i.unsure > 0 && h("div", {}, h("a", { class: "link", href: "#/wanted/unlabeled" }, L`${plural(i.unsure, "file")} with unlabeled audio`))),
      h("td", { class: "right" }, h("div", { class: "row tight end" },
        huntActive(i) ? h("button", { class: "btn", "aria-label": L`Stop looking for ${name}`, onclick: act(() => stop([[i.title_id, i.season]])) }, "Stop")
          : can && r.connected.length > 0 && h("button", { class: "btn", "aria-label": L`Find a copy of ${name}`, onclick: act(() => findLanguage([byKey.get(k)], r)) }, icon("search"), "Find"),
        i.hunt && h("button", { class: "btn plain", title: "Details", "aria-label": L`Details of ${name}`, onclick: () => huntDialog(i) }, icon("details")))));
  };
  const view = { live: true, title: "Primary Language", tools: [find, r.counts.working > 0 && tool("x", "Stop All", () => stop()), tool("scan", "Refresh", () => render(true)),
    h("span", { class: "grow" }), tool("settings", "Options", () => { location.hash = "#/settings/profiles"; })], nodes: [
    h("p", { class: "dim" }, "Files without a track in the language that comes first in their ranking. Sonarr and Radarr can look for a release that has it and replace them. Unlabeled audio may already be that language, so check it first."),
    !r.connected.length && h("div", { class: "notice" }, h("span", { class: "grow" }, "Connect Sonarr or Radarr to find other copies."), h("a", { class: "btn", href: "#/settings/connect" }, "Open Connect")),
    r.auto && r.dry_run && h("div", { class: "notice" }, h("span", { class: "grow" }, "Dry run is on, so nothing is searched automatically. Find still works.")),
    r.counts.working > 0 && r.left === 0 && h("div", { class: "notice" }, h("span", { class: "grow" }, L`Today's limit of ${r.per_day} searches is used up. The rest follows by itself.`)),
    h("div", { class: "filters" }, LANGUAGE_FILTERS.map(([k, l]) => h("button", { "aria-pressed": String((p.filter || "") === k), onclick: () => { location.hash = url("wanted/language", { filter: k }); } }, l, h("span", { class: "num" }, ` ${r.counts[k].toLocaleString(locale)}`)))),
    r.total ? h("div", { class: "scroll" }, h("table", { class: "dense" }, h("thead", {}, h("tr", {}, h("th", { class: "markcell" }, all), ["Title", "Audio Now", "Status", "What's Happening", ""].map((x) => h("th", {}, x)))), rows))
      : h("div", { class: "empty" }, h("h2", {}, p.filter ? "Nothing here" : "Every file has your primary language")),
    r.total > 0 && endless(r, { path: "language", params: p, box: rows, draw, end: (x) => L`Total records: ${x.total.toLocaleString(locale)}` })] };
  update();
  return view;
}

// Write a language into tracks that don't have one. Files are grouped by how many such tracks they have.
function languageDialog(files, where, after) {
  const groups = new Map();
  for (const f of files) {
    const n = f.status === "error" ? 0 : unknownTracks(f).length;
    if (n) groups.set(n, [...(groups.get(n) || []), f]);
  }
  if (!groups.size) throw new Error("None of these files has an audio track without a language.");
  const parts = [...groups].map(([n, list]) => ({ list, picks: Array.from({ length: n }, (_, i) => h("select", { class: "medium", "aria-label": L`Unknown track ${i + 1}` }, h("option", { value: "" }, "Leave alone"), languageOptions())) }));
  const about = (f, i) => { const t = unknownTracks(f)[i]; return [t.codec, channels(t.channels), t.title].filter(Boolean).join(", "); };
  const d = modal("Set Language", [h("p", {}, L`Choose the language to write into audio tracks in ${where} that don't say which one they are.`),
    parts.map(({ list, picks }) => h("div", { class: "stack" }, h("b", {}, L`${plural(list.length, "file")} with ${picks.length === 1 ? "one unknown track" : L`${picks.length} unknown tracks`}`),
      picks.map((p, i) => h("div", { class: "row" }, p, h("span", { class: "dim" }, `${picks.length > 1 ? L`Track ${i + 1}: ` : ""}${about(list[0], i)}`))))),
    h("p", { class: "dim" }, "Not sure? Play one file and compare its audio tracks first. The tracks are also put in the order of your ranking, and each copy is checked before it replaces the original. This happens even while dry run is on, and files that are still seeding get a separate copy.")],
  [h("button", { class: "btn", onclick: () => d.close() }, "Cancel"), h("button", { class: "btn primary", onclick: act(async () => {
    const todo = parts.filter((x) => x.picks.some((p) => p.value));
    if (!todo.length) throw new Error("Choose a language first.");
    let n = 0;
    for (const x of todo) n += (await bulk("language", x.list.map((f) => f.id), { languages: x.picks.map((p) => p.value) })).count;
    after?.();
    d.close();
    toast(L`${plural(n, "file")} queued`, "info");
    await poll();
    render(true);
  }) }, "Write to Files")]);
}
