"use strict";
// Wanted > Unlabeled Audio: tracks that don't say which language they are, with a suggestion. Uses the helpers from app.js.

const LABEL_FILTERS = [["", "All", "all"], ["likely", "Suggested", "likely"], ["guess", "Check First", "guess"], ["none", "No Suggestion", "none"]];
const LISTEN_PARTS = [.3, .5, .7, .15, .85];
let labelTouched = 0; // when a language was last chosen in the list
let labelState = { picks: new Map(), given: new Map() }; // group id -> group, group id -> languages chosen on this page

const percent = (share) => (share * 100).toFixed(0) + "%";
const trackText = (t) => [t.codec, channels(t.channels), t.title].filter(Boolean).join(", ");
// What was heard in a track: the languages that scored well, best first. Each is a button that chooses it.
const heardOptions = (x, current, choose) => {
  const button = (lang, ...more) => h("button", { type: "button", class: "btn small", "aria-pressed": String(current === lang), title: L`Choose ${langName(lang)}`, onclick: () => choose(lang) }, langName(lang), ...more);
  return x?.options.length ? x.options.map((o) => button(o.lang, " ", h("span", { class: "num" }, percent(o.share)))) : [h("span", {}, "No clear speech found"), button(NO_LANGUAGE)];
};
const detectActive = (d) => d.files.length + d.waiting.length > 0;
const detectNotices = (d) => [
  d.error && h("div", { class: "notice" }, L`A file could not be listened to: ${d.error}`),
  detectActive(d) && h("div", { class: "notice about" }, h("div", {}, L`Listening to parts of each file. ${d.done} done, ${d.waiting.length + d.files.length} to go.`), bar(d.done / (d.done + d.waiting.length + d.files.length)))];
const detectStop = () => tool("x", "Stop Detecting", async () => { await api("unlabeled/detect/stop", "POST", {}); await poll(); render(true); });
const detectState = (d, ids) => (ids.some((i) => d.files.includes(i)) ? h("div", { class: "row tight" }, h("span", { class: "spin" }), "Listening to parts of the file")
  : ids.some((i) => d.waiting.includes(i)) ? h("div", { class: "dim" }, "Waiting to be listened to") : null);
async function detectStarted(n) {
  toast(n ? L`Listening to ${plural(n, "file")}` : "These are already in line to be listened to.", "info");
  document.activeElement?.blur(); // so that the list can refresh itself
  await poll();
  render(true);
}
const languagePick = (value, label, change) => h("select", { "aria-label": label, onchange: (e) => change(e.target.value) }, h("option", { value: "", selected: !value }, "Choose"), languageOptions(value));

async function unlabeledView(p) {
  if (!view?.labels) labelState = { picks: new Map(), given: new Map() };
  const { picks, given } = labelState;
  const r = await firstPage("unlabeled", p), c = r.counts, rows = h("tbody", {});
  const chosen = (g) => given.get(g.id) || g.suggest;
  const files = () => [...picks.values()].reduce((n, g) => n + g.ids.length, 0);
  const all = h("input", { type: "checkbox", "aria-label": "Select all that are shown", onchange: () => { const on = all.checked; rows.querySelectorAll(".pick").forEach((b) => b.checked !== on && b.click()); } });
  const count = h("span", { class: "grow", role: "status" });
  const many = h("select", { class: "medium", "aria-label": "Language for everything that is selected", onchange: () => { for (const g of picks.values()) given.set(g.id, g.suggest.map(() => many.value)); render(true); } }, h("option", { value: "" }, "Change language to"), languageOptions());
  const set = h("button", { class: "btn primary", onclick: act(async () => {
    const list = [...picks.values()].filter((g) => chosen(g).some(Boolean));
    if (!list.length) throw new Error("Choose a language for the selected files first.");
    await write(list.reduce((n, g) => n + g.ids.length, 0), async () => {
      const same = new Map(); // one request per choice, not per title
      for (const g of list) { const k = chosen(g).join("/"); same.set(k, { languages: chosen(g), ids: [...(same.get(k)?.ids || []), ...g.ids] }); }
      let n = 0;
      for (const x of same.values()) n += (await bulk("language", x.ids, { languages: x.languages })).count;
      return n;
    });
  }) }, "Set Language");
  const listenTo = r.detect.available ? h("button", { class: "btn", onclick: act(() => detect([...picks.values()])) }, icon("wave"), "Detect") : "";
  const update = () => {
    if (listenTo) listenTo.hidden = !picks.size;
    const n = picks.size, boxes = rows.querySelectorAll(".pick").length;
    count.textContent = n ? L`${plural(files(), "file")} selected` : tr("Select files to set their language.");
    count.classList.toggle("dim", !n);
    many.hidden = set.hidden = !n;
    all.checked = n > 0 && n >= boxes;
    all.indeterminate = n > 0 && !all.checked;
  };
  const write = async (n, run) => {
    if (!await confirmDialog(L`Set Language of ${plural(n, "File")}`, L`The language is written into each file. Usually only a few bytes change, so it takes a moment per file. Files whose audio is also in the wrong order, and files shared with a torrent, get a new copy instead, which takes longer.${status.dry_run ? " This happens even though dry run is on." : ""}`, "Set Language")) return;
    const done = await run();
    picks.clear();
    toast(L`${plural(done, "file")} queued`, "info");
    await poll();
    render(true);
  };
  const d = r.detect, active = detectActive(d);
  const detect = async (groups) => {
    const n = (await api("unlabeled/detect", "POST", groups ? { groups: groups.map((g) => g.id) } : {})).count;
    for (const g of groups || []) given.delete(g.id);
    await detectStarted(n);
  };
  const heardText = (g, choose) => {
    const busy = detectState(d, g.ids);
    if (busy || !g.listened) return busy;
    return h("div", { class: "stack heard" }, g.heard.map((x, i) => h("div", {},
      h("div", { class: "row tight" }, g.tracks.length > 1 && h("span", { class: "dim" }, L`Track ${g.tracks[i].nth + 1}`), heardOptions(x, chosen(g)[i], (lang) => choose(i, lang))),
      x && h("div", { class: "help" }, L`Heard speech in ${x.sections} of ${x.of} parts${g.ids.length > 1 ? L`, from ${g.listened} of ${plural(g.ids.length, "file")}` : ""}`, x.differ && h("div", {}, "These files seem to be in different languages. Open the title to set them one by one.")))));
  };
  const row = (g) => {
    const box = h("input", { type: "checkbox", class: "pick", checked: picks.has(g.id), "aria-label": L`Select ${g.title}`, onchange: () => { if (box.checked) picks.set(g.id, g); else picks.delete(g.id); tr.classList.toggle("picked", box.checked); update(); } });
    const choose = (i, v) => { const next = [...chosen(g)]; next[i] = v; given.set(g.id, next); labelTouched = Date.now(); if (v && !box.checked) box.click(); };
    // For choices made elsewhere, such as while listening. The list may have been drawn again since, so this row can be an old one.
    const chooseAnew = (i, v) => { selects[i].value = v; choose(i, v); if (v) picks.set(g.id, g); tr.querySelectorAll(".heard button").forEach((b) => b.blur()); render(true); };
    const heard = heardText(g, chooseAnew);
    const selects = g.tracks.map((t, i) => languagePick(chosen(g)[i], L`Language of ${trackText(t)} in ${g.title}`, (v) => choose(i, v)));
    const tr = h("tr", { class: picks.has(g.id) ? "picked" : "" }, h("td", { class: "markcell" }, box),
      h("td", { class: "issue-art" }, poster({ id: g.title_id, name: "", art: g.art })),
      h("td", {}, h("a", { class: "name", href: `#/title/${g.title_id}` }, txt(g.title)), " ", h("span", { class: "dim num" }, g.year || ""), h("div", { class: "help num" }, plural(g.ids.length, "file"))),
      h("td", {}, h("div", { class: "stack" }, g.tracks.map((t, i) => h("div", { class: "row tight" }, selects[i], h("span", { class: "dim" }, trackText(t)))))),
      h("td", {}, h("span", { class: "st " + { likely: "good", guess: "todo", none: "wait" }[g.level] }, { likely: "Suggested", guess: "Check first", none: "No suggestion" }[g.level]), heard, g.why ? h("div", { class: "help" }, g.why) : !heard && h("div", { class: "help" }, d.available ? "Press Detect, or listen to it yourself" : "Listen to it, then choose the language")),
      h("td", { class: "right" }, h("div", { class: "row tight end" }, d.available && h("button", { class: "btn", "aria-label": L`Detect the language of ${g.title}`, disabled: g.ids.some((i) => d.files.includes(i)), onclick: act(() => detect([g])) }, icon("wave"), "Detect"), h("button", { class: "btn", "aria-label": L`Listen to ${g.title}`, onclick: () => listenDialog({ title: g.title, ids: g.ids, tracks: g.tracks, languages: chosen(g), choose: chooseAnew }) }, icon("play"), "Listen"))));
    return tr;
  };
  const nothing = p.filter ? "Nothing here" : "Every audio track says which language it is";
  const result = {
    labels: true, live: () => {
      const at = document.activeElement;
      if (!rows.contains(at) || at.type === "checkbox") return true;
      return at.matches("select") && CSS.supports("selector(select:open)") && !at.matches(":open") && Date.now() - labelTouched > 4000; // not while choosing
    }, title: "Unlabeled Audio", tools: [
      c.likely > 0 && tool("tag", L`Set ${c.likely.toLocaleString(locale)} Suggested`, () => write(c.likely, async () => (await api("unlabeled/apply", "POST", {})).count)),
      d.available && (active ? detectStop()
        : d.left > 0 && tool("wave", "Detect All", () => detect())),
      tool("scan", "Refresh", () => render(true))],
    nodes: [
      h("p", { class: "dim" }, "Plex shows these tracks as Unknown, and can't choose them by language. Nothing is written until you set it."),
      ...detectNotices(d),
      h("div", { class: "filters" }, LABEL_FILTERS.map(([k, l, n]) => h("button", { "aria-pressed": String((p.filter || "") === k), onclick: () => { location.hash = url("wanted/unlabeled", { filter: k }); } }, l, h("span", { class: "num" }, ` ${c[n].toLocaleString(locale)}`)))),
      ...(r.items.length ? [h("div", { class: "pickbar steady" }, count, many, listenTo, set),
        h("div", { class: "scroll" }, h("table", { class: "dense" }, h("thead", {}, h("tr", {}, h("th", { class: "markcell" }, all), ["", "Title", "Language", "Why", ""].map((x) => h("th", {}, x)))), rows)),
        endless(r, { path: "unlabeled", params: p, box: rows, draw: row, end: (x) => L`${plural(x.files, "file")} in ${plural(x.total, "row")}` })]
        : [h("div", { class: "empty" }, h("h2", {}, nothing))])],
  };
  update();
  return result;
}

// Play short clips of audio tracks to hear which language they are. choose(i, language) is optional.
function listenDialog({ title, ids, tracks, languages: given = [], choose }) {
  let file = 0, track = 0, at = LISTEN_PARTS[0];
  const player = h("audio", { controls: true, autoplay: true, class: "player" }), note = h("p", { class: "dim", role: "status" });
  const tabs = tracks.length > 1 && h("div", { class: "filters" }, tracks.map((t, i) => h("button", { onclick: () => { track = i; at = LISTEN_PARTS[0]; load(); } }, L`Track ${t.nth + 1}: ${trackText(t)}`)));
  const place = h("input", { type: "range", min: 0, max: 99, "aria-label": "Place in the file", oninput: () => { percentText.textContent = `${place.value}%`; }, onchange: () => { at = place.value / 100; load(); } }), percentText = h("span", { class: "num dim" });
  const load = () => {
    place.value = Math.round(at * 100);
    percentText.textContent = `${place.value}%`;
    note.replaceChildren(h("span", { class: "row tight" }, h("span", { class: "spin" }), "Getting a clip"));
    if (tabs) [...tabs.children].forEach((b, i) => b.setAttribute("aria-pressed", String(i === track)));
    player.src = `api/files/${ids[file]}/listen?track=${tracks[track].nth}&part=${at}`;
  };
  player.addEventListener("loadeddata", () => { note.textContent = L`20 seconds from ${Math.round(at * 100)}% into the file${ids.length > 1 ? L`, file ${file + 1} of ${ids.length}` : ""}. Nobody talking? Try another part.`; });
  player.addEventListener("error", () => { if (player.getAttribute("src")) note.textContent = tr("This part can't be played. Try another one."); });
  const d = modal(title, [tabs, player, note,
    h("div", { class: "field" }, h("span", { class: "flabel" }, "Place in the file"), h("div", { class: "row tight" }, place, percentText)),
    h("div", { class: "row" }, h("button", { class: "btn", onclick: () => { at = LISTEN_PARTS[(LISTEN_PARTS.indexOf(at) + 1) % LISTEN_PARTS.length]; load(); } }, "Another Part"),
      ids.length > 1 && h("button", { class: "btn", onclick: () => { file = (file + 1) % ids.length; at = LISTEN_PARTS[0]; load(); } }, "Another File")),
    choose && tracks.map((t, i) => h("div", { class: "field" }, h("label", {}, tracks.length > 1 ? L`Track ${t.nth + 1}` : "Language"), languagePick(given[i], L`Language of track ${t.nth + 1}`, (v) => choose(i, v)))),
    choose && ids.length > 1 && h("p", { class: "dim" }, L`This applies to all ${ids.length} files in this row.`)],
  [h("button", { class: "btn primary", onclick: () => d.close() }, "Done")]);
  d.addEventListener("close", () => { player.removeAttribute("src"); player.load(); });
  load();
}
