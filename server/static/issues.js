"use strict";
// The Issues page: what people reported in Seerr, and what is being done about it. Uses the helpers from app.js.

const ISSUE_STATUS = { // status: [label, color, mark]
  new: ["Waiting", "wait", "info"], blocked: ["Needs You", "todo", "warning"], gave_up: ["Needs You", "todo", "warning"], searching: ["Finding a Copy", "wait", "info"],
  fixing: ["Fixing Audio", "wait", "info"], imported: ["Replaced", "good", "ok"], resolved: ["Resolved", "good", "ok"], closed: ["Closed in Seerr", "wait", "info"],
};
const ISSUE_FILTERS = [["", "Open"], ["working", "Working On"], ["attention", "Needs You"], ["done", "Done"]];
const ISSUE_TYPES = { video: "Video", audio: "Audio", subtitles: "Subtitles", other: "Other" };
const isWorking = (i) => ["searching", "fixing", "imported"].includes(i.status);
const isDone = (i) => ["resolved", "closed"].includes(i.status);
const issueMark = (kind) => (kind === "warning" ? h("span", { class: "status-mark warning" }, icon("warn")) : statusMark(kind));

function issueState(i) {
  const label = i.status === "searching" && i.progress ? "Downloading" : i.status === "fixing" && i.progress ? "Fixing Audio" : ISSUE_STATUS[i.status][0];
  return h("div", { class: "stack issue-state" }, h("span", { class: "st " + ISSUE_STATUS[i.status][1] }, label),
    i.progress && h("div", { class: "row" }, bar(i.progress.part, true), h("span", { class: "num dim nowrap" }, `${Math.round(i.progress.part * 100)}%${i.progress.left ? L`, ${i.progress.left} left` : ""}`)));
}

async function issuesView(_, p) {
  const r = await firstPage("issues", p), rows = h("tbody", {}), c = r.counts;
  const size = { "": c.open, working: c.working, attention: c.attention, done: c.done };
  const empty = !r.connected ? h("div", { class: "empty" }, h("h2", {}, "Seerr isn't connected"), h("p", {}, "Issues that people report in Seerr, Jellyseerr or Overseerr show up here once it is."), h("a", { class: "btn primary", href: "#/settings/connect" }, "Open Connect"))
    : h("div", { class: "empty" }, h("h2", {}, { "": "No open issues", working: "Nothing is being worked on", attention: "Nothing needs you", done: "Nothing is done yet" }[p.filter || ""] || "No issues"),
      h("p", {}, r.last_check ? L`Last checked ${ago(r.last_check)}.` : "Seerr hasn't been checked yet."));
  return {
    live: true, title: "Issues", tools: [
      r.connected && tool("scan", "Check Now", async () => { await api("issues/check", "POST", {}); toast("Asking Seerr for open issues", "info"); setTimeout(() => poll(), 1500); }),
      h("span", { class: "grow" }), tool("settings", "Options", () => { location.hash = "#/settings/issues"; })],
    nodes: [
      r.errors.map((e) => h("div", { class: "notice" }, h("span", { class: "grow" }, L`Issues can't be read. ${e}.`))),
      r.connected && !r.auto && h("div", { class: "notice" }, h("span", { class: "grow" }, "Automatic repair is off. Issues are only listed, and nothing happens until you open one and choose what to do."),
        h("button", { class: "btn", onclick: act(() => turnOnRepairs(c.open)) }, "Turn on automatic repair")),
      h("div", { class: "filters" }, ISSUE_FILTERS.map(([k, l]) => h("button", { "aria-pressed": String((p.filter || "") === k), onclick: () => { location.hash = url("issues", { filter: k }); } }, l, h("span", { class: "num" }, ` ${size[k]}`)))),
      r.items.length ? h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["", "Title", "Problem", "Status", "What's Happening", "Reported"].map((x) => h("th", {}, x)))), rows)) : empty,
      r.items.length > 0 && endless(r, { path: "issues", params: p, box: rows, end: (x) => plural(x.total, "issue"), draw: (i) => h("tr", { class: "link", onclick: () => issueDialog(i.id) },
        h("td", { class: "issue-art" }, i.title_id ? poster({ id: i.title_id, name: "", art: i.art }) : h("div", { class: "art" })),
        h("td", {}, h("button", { class: "btn plain name textual", onclick: (e) => { e.stopPropagation(); issueDialog(i.id); } }, txt(i.label)), i.who && h("div", { class: "help" }, L`Reported by ${i.who}`)),
        h("td", {}, h("span", { class: "label" }, ISSUE_TYPES[i.type]), i.text && h("div", { class: "help clip", title: i.text }, i.text)),
        h("td", {}, issueState(i)), h("td", { class: i.level === "error" ? "error-text" : "dim" }, i.detail || (r.auto ? "Up next" : "Nothing yet")),
        h("td", { class: "nowrap", title: full(i.opened) }, ago(i.opened))) })],
  };
}

async function turnOnRepairs(open) {
  if (!await confirmDialog("Turn On Automatic Repair", L`The ${plural(open, "open issue")} and new ones are then worked on without asking: Sonarr or Radarr downloads a different release, and the issue is closed once it has replaced the old file. If you still run overseerr-redownload, stop that container first, or both download a copy.`, "Turn On")) return;
  await api("settings", "PUT", { changes: { issues_auto: true } });
  toast("Automatic repair is on");
  await poll();
  render(true);
}

async function issueDialog(id) {
  const i = await api(`issues/${id}`);
  const after = (say) => async () => { d.close(); toast(say, "info"); setTimeout(async () => { await poll(); render(true); }, 800); };
  const start = (options, say) => act(async () => { await api(`issues/${id}/start`, "POST", options); await after(say)(); });
  const whole = i.kind === "show" && i.whole_show;
  const d = modal(i.label, [
    h("div", { class: "info-chips" }, h("span", { class: "info-chip" }, icon("tag"), L`${ISSUE_TYPES[i.type]} issue`), i.who && h("span", { class: "info-chip" }, icon("user"), i.who), h("span", { class: "info-chip" }, icon("history"), when(i.opened)),
      i.title_id && h("a", { class: "info-chip", href: `#/title/${i.title_id}` }, icon("library"), "Open title"), i.url && h("a", { class: "info-chip", href: i.url, target: "_blank", rel: "noreferrer" }, icon("link"), "Open in Seerr")),
    i.text && h("blockquote", {}, i.text), issueState(i),
    h("h3", {}, "What happened"),
    i.log.length ? h("ol", { class: "timeline" }, i.log.map((l) => h("li", {}, issueMark({ info: "info", warning: "warning", error: "bad" }[l.level]), h("div", {}, h("span", {}, l.message), h("span", { class: "help" }, when(l.time)))))) : h("p", { class: "dim" }, "Nothing yet."),
    !isDone(i) && !isWorking(i) && h("p", { class: "dim" }, "Finding another copy never deletes the file you have. It stays until Sonarr or Radarr has imported the new one."),
  ], [
    !isDone(i) && h("button", { class: "btn left", onclick: act(async () => { if (await confirmDialog("Mark Resolved", "This closes the issue in Seerr. The person who reported it may get a message.", "Mark Resolved")) { await api(`issues/${id}/resolve`, "POST", {}); await after("Closing the issue")(); } }) }, "Mark Resolved"),
    isWorking(i) && h("button", { class: "btn danger", onclick: act(async () => { await api(`issues/${id}/stop`, "POST", {}); await after("Stopping")(); }) }, "Stop"),
    h("button", { class: "btn", onclick: () => d.close() }, "Close"),
    !isDone(i) && !isWorking(i) && i.reorder && h("button", { class: "btn primary", onclick: start({ how: "order" }, "Fixing the audio order") }, "Fix Audio Order"),
    !isDone(i) && !isWorking(i) && h("button", { class: "btn" + (i.reorder ? "" : " primary"), onclick: whole ? act(async () => {
      if (await confirmDialog("Replace Whole Show", L`Every episode of ${i.label} is downloaded again, which can take a lot of time and data.`, "Replace Whole Show", true)) { await api(`issues/${id}/start`, "POST", { how: "search", whole_show: true }); await after("Looking for new copies")(); }
    }) : start({ how: "search" }, "Looking for another copy") }, whole ? "Replace Whole Show" : "Find Another Copy")]);
}

// ---- settings ----

async function issuesPage(s, form) {
  const picked = new Set(s.issue_types.value);
  const types = h("div", { class: "stack" }, Object.entries(ISSUE_TYPES).map(([id, label]) => h("label", { class: "check" }, h("input", { type: "checkbox", checked: picked.has(id), onchange: (e) => {
    picked[e.target.checked ? "add" : "delete"](id);
    form.set("issue_types", Object.keys(ISSUE_TYPES).filter((t) => picked.has(t)));
  } }), label)));
  return { nodes: [
    fieldset("Repairs", h("p", { class: "dim" }, "Needs Seerr, and Sonarr or Radarr, under Connect. The file you have is never deleted; it stays until a different release has been imported in its place."),
      form.toggle("issues_auto", "Automatic Repair", "Work on reported issues without asking. Stop the overseerr-redownload container first if you still run it."),
      form.field("issue_types", "Issue Types", types, "Kinds of issues that are worked on automatically. Others are listed, and you can still start them yourself."),
      form.toggle("issues_close", "Close When Solved", "Mark the issue resolved in Seerr once the new file is in place"),
      form.toggle("issues_whole_show", "Allow Whole Shows", "When someone reports a whole show, download every episode again. Leave off to decide each time.")),
    fieldset("Searching",
      form.number("issues_poll_minutes", "Check Every", "Minutes between checks of Seerr and running downloads. The webhook reports new issues sooner."),
      form.number("issues_max_searches", "Searches", "How many times to search before leaving an issue to you"),
      form.number("issues_retry_hours", "Wait Between Searches", "Hours"))] };
}
