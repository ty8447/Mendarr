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
