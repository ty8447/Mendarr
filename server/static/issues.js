"use strict";
// The Issues page: what people reported in Seerr, and what is being done about it. Uses the helpers from app.js.

const ISSUE_STATUS = { // status: [label, color, mark]
  approval: ["Needs Approval", "todo", "warning"], rejected: ["Rejected", "wait", "info"],
  new: ["Waiting", "wait", "info"], blocked: ["Needs You", "todo", "warning"], gave_up: ["Needs You", "todo", "warning"], searching: ["Finding a Copy", "wait", "info"],
  fixing: ["Fixing Audio", "wait", "info"], imported: ["Replaced", "good", "ok"], resolved: ["Resolved", "good", "ok"], closed: ["Closed in Seerr", "wait", "info"],
};
const ISSUE_FILTERS = [["", "Open"], ["approval", "Approvals"], ["working", "Working On"], ["attention", "Needs You"], ["done", "Done"]];
const ISSUE_TYPES = { video: "Video", audio: "Audio", subtitles: "Subtitles", other: "Other" };
const isWorking = (i) => ["searching", "fixing", "imported"].includes(i.status);
const isDone = (i) => ["resolved", "closed", "rejected"].includes(i.status);
const issueMark = (kind) => (kind === "warning" ? h("span", { class: "status-mark warning" }, icon("warn")) : statusMark(kind));

function issueState(i) {
  const label = i.status === "searching" && i.progress ? "Downloading" : i.status === "fixing" && i.progress ? "Fixing Audio" : ISSUE_STATUS[i.status][0];
  return h("div", { class: "stack issue-state" }, h("span", { class: "st " + ISSUE_STATUS[i.status][1] }, label),
    i.progress && h("div", { class: "row" }, bar(i.progress.part, true), h("span", { class: "num dim nowrap" }, `${Math.round(i.progress.part * 100)}%${i.progress.left ? L`, ${i.progress.left} left` : ""}`)));
}

const approvalPicks = new Set(); // issue ids, kept while the list redraws itself

async function decideIssues(ids, what, options = {}) {
  const n = (await api("issues/decide", "POST", { ids, what, ...options })).count;
  approvalPicks.clear();
  toast(what === "approve" ? L`${plural(n, "issue")} approved` : L`Rejecting ${plural(n, "issue")}`, "info");
  setTimeout(async () => { await poll(); render(true); }, 800);
}

// items: the issues, or only their number. A whole show is only approved one at a time, after asking.
async function approveIssues(ids, one) {
  const ask = one ? (one.whole_show ? ["Replace Whole Show", L`Every episode of ${one.label} is downloaded again, which can take a lot of time and data.`, "Approve", true] : null)
    : [L`Approve ${plural(ids.length, "Issue")}`, "Each one is repaired: its audio tracks are put in order if that solves it, and otherwise Sonarr or Radarr downloads a different release. Issues about a whole show move to Needs You, so that you can decide about each of them.", "Approve"];
  if (ask && !await confirmDialog(...ask)) return false;
  await decideIssues(ids, "approve", { whole_show: !!one?.whole_show });
  return true;
}

function rejectIssues(ids, done) {
  const reason = h("textarea", { id: "reject-reason", rows: 4, maxlength: 1000 });
  const d = modal(ids.length > 1 ? L`Reject ${plural(ids.length, "Issue")}` : "Reject Issue", [h("p", {}, "The file stays as it is, and the issue is closed in Seerr. The person who reported it may get a message."),
    h("div", { class: "field" }, h("label", { for: "reject-reason" }, "Reason (optional)"), h("div", { class: "stack full" }, reason, h("span", { class: "help" }, "Added to the issue in Seerr as a comment, so the person who reported it can read it.")))],
  [h("button", { class: "btn", onclick: () => d.close() }, "Cancel"), h("button", { class: "btn danger", onclick: act(async () => { await decideIssues(ids, "reject", { reason: reason.value }); d.close(); done?.(); }) }, "Reject")]);
  reason.focus();
}

async function issuesView(_, p) {
  const r = await firstPage("issues", p), rows = h("tbody", {}), c = r.counts, approving = p.filter === "approval";
  for (const id of approvalPicks) if (!approving || !r.ids.includes(id)) approvalPicks.delete(id);
  const picked = () => (approvalPicks.size ? [...approvalPicks] : r.ids), bulkTools = [];
  const all = h("input", { type: "checkbox", "aria-label": "Select all that are shown", onchange: () => { const on = all.checked; rows.querySelectorAll(".pick").forEach((b) => b.checked !== on && b.click()); } });
  const update = () => {
    bulkTools.forEach(([b, label]) => { b.lastChild.textContent = tr(`${label} ${approvalPicks.size ? "Selected" : "All"}`); });
    all.checked = approvalPicks.size > 0 && approvalPicks.size >= rows.querySelectorAll(".pick").length;
    all.indeterminate = approvalPicks.size > 0 && !all.checked;
  };
  const bulkTool = (ic, label, run) => { const b = tool(ic, label, run); bulkTools.push([b, label]); return b; };
  const pick = (i) => {
    const box = h("input", { type: "checkbox", class: "pick", checked: approvalPicks.has(i.id), "aria-label": L`Select ${i.label}`, onclick: (e) => e.stopPropagation(), onchange: () => { approvalPicks[box.checked ? "add" : "delete"](i.id); update(); } });
    return box;
  };
  const size = { approval: c.approval, "": c.open, working: c.working, attention: c.attention, done: c.done };
  const empty = !r.connected ? h("div", { class: "empty" }, h("h2", {}, "Seerr isn't connected"), h("p", {}, "Issues that people report in Seerr, Jellyseerr or Overseerr show up here once it is."), h("a", { class: "btn primary", href: "#/settings/connect" }, "Open Connect"))
    : h("div", { class: "empty" }, h("h2", {}, { "": "No open issues", approval: "Nothing waits for approval", working: "Nothing is being worked on", attention: "Nothing needs you", done: "Nothing is done yet" }[p.filter || ""] || "No issues"),
      h("p", {}, r.last_check ? L`Last checked ${ago(r.last_check)}.` : "Seerr hasn't been checked yet."));
  const result = {
    live: true, title: "Issues", tools: [
      approving && r.total > 0 && bulkTool("check", "Approve", () => approveIssues(picked())),
      approving && r.total > 0 && bulkTool("x", "Reject", () => rejectIssues(picked())),
      r.connected && tool("scan", "Check Now", async () => { await api("issues/check", "POST", {}); toast("Asking Seerr for open issues", "info"); setTimeout(() => poll(), 1500); }),
      h("span", { class: "grow" }), tool("settings", "Options", () => { location.hash = "#/settings/issues"; })],
    nodes: [
      r.errors.map((e) => h("div", { class: "notice" }, h("span", { class: "grow" }, L`Issues can't be read. ${e}.`))),
      r.connected && !r.auto && !r.approval && h("div", { class: "notice" }, h("span", { class: "grow" }, "Automatic repair is off. Issues are only listed, and nothing happens until you open one and choose what to do."),
        h("button", { class: "btn", onclick: act(() => turnOnRepairs(c.open)) }, "Turn on automatic repair")),
      h("div", { class: "filters" }, ISSUE_FILTERS.map(([k, l]) => h("button", { "aria-pressed": String((p.filter || "") === k), onclick: () => { location.hash = url("issues", { filter: k }); } }, l, h("span", { class: "num" }, ` ${size[k]}`)))),
      r.items.length ? h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, approving && h("th", { class: "markcell" }, all), ["", "Title", "Problem", ...(approving ? [] : ["Status"]), "What's Happening", "Reported", ...(approving ? [""] : [])].map((x) => h("th", {}, x)))), rows)) : empty,
      r.items.length > 0 && endless(r, { path: "issues", params: p, box: rows, end: (x) => plural(x.total, "issue"), draw: (i) => h("tr", { class: "link", onclick: () => issueDialog(i.id) },
        approving && h("td", { class: "markcell" }, pick(i)),
        h("td", { class: "issue-art" }, i.title_id ? poster({ id: i.title_id, name: "", art: i.art }) : h("div", { class: "art" })),
        h("td", {}, h("button", { class: "btn plain name textual", onclick: (e) => { e.stopPropagation(); issueDialog(i.id); } }, txt(i.label)), i.who && h("div", { class: "help" }, L`Reported by ${i.who}`)),
        h("td", {}, h("span", { class: "label" }, ISSUE_TYPES[i.type]), i.text && h("div", { class: "help clip", title: i.text }, i.text)),
        !approving && h("td", {}, issueState(i)), h("td", { class: i.level === "error" ? "error-text" : "dim" }, i.detail || (r.auto ? "Up next" : "Nothing yet")),
        h("td", { class: "nowrap", title: full(i.opened) }, ago(i.opened)),
        approving && h("td", { class: "right", onclick: (e) => e.stopPropagation() }, h("div", { class: "row tight end" }, h("button", { class: "btn", "aria-label": L`Reject ${i.label}`, onclick: () => rejectIssues([i.id]) }, "Reject"), h("button", { class: "btn primary", "aria-label": L`Approve ${i.label}`, onclick: act(() => approveIssues([i.id], i)) }, "Approve")))) })],
  };
  update();
  return result;
}

async function turnOnRepairs(open) {
  if (!await confirmDialog("Turn On Automatic Repair", L`The ${plural(open, "open issue")} and new ones are then worked on without asking: Sonarr or Radarr downloads a different release, and the issue is closed once it has replaced the old file. If you still run overseerr-redownload, stop that container first, or both download a copy.`, "Turn On")) return;
  await api("settings", "PUT", { changes: { issues_auto: true } });
  toast("Automatic repair is on");
  await poll();
  render(true);
}

async function issueDialog(id) {
  const i = await waiting(api(`issues/${id}`));
  const after = (say) => async () => { d.close(); toast(say, "info"); setTimeout(async () => { await poll(); render(true); }, 800); };
  const start = (options, say) => act(async () => { await api(`issues/${id}/start`, "POST", options); await after(say)(); });
  const whole = i.whole_show, open = !isDone(i) && !isWorking(i), undecided = ["approval", "new"].includes(i.status);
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
    undecided && h("button", { class: "btn danger", onclick: () => rejectIssues([id], () => d.close()) }, "Reject"),
    h("button", { class: "btn", onclick: () => d.close() }, "Close"),
    i.status === "approval" && h("button", { class: "btn primary", onclick: act(async () => { if (await approveIssues([id], i)) d.close(); }) }, "Approve"),
    open && i.reorder && h("button", { class: "btn" + (i.status === "approval" ? "" : " primary"), onclick: start({ how: "order" }, "Fixing the audio order") }, "Fix Audio Order"),
    open && h("button", { class: "btn" + (i.reorder || i.status === "approval" ? "" : " primary"), onclick: whole ? act(async () => {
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
  const mode = h("select", { class: "medium", onchange: () => { form.set("issues_approval", mode.value === "ask"); form.set("issues_auto", mode.value === "repair"); } },
    Object.entries(ISSUE_ACTIONS).filter(([a]) => a !== "reject").map(([a, label]) => h("option", { value: a, selected: a === (s.issues_approval.value ? "ask" : s.issues_auto.value ? "repair" : "list") }, label)));
  return { nodes: [
    fieldset("Repairs", h("p", { class: "dim" }, "Needs Seerr, and Sonarr or Radarr, under Connect. The file you have is never deleted; it stays until a different release has been imported in its place."),
      form.field("issues_approval", "When an Issue Comes In", mode, "What to do when none of your rules below fits. Stop the overseerr-redownload container before repairing automatically, if you still run it."),
      s.issues_auto.differs && form.field("issues_auto", "Automatic Repair", h("span", {}, settingText("issues_auto", s.issues_auto.value))),
      form.field("issue_types", "Issue Types", types, "Kinds of issues that Repair Automatically works on. Others are listed, and you can still start them yourself."),
      form.number("issues_auto_limit", "Daily Limit", "How many repairs may start on their own in 24 hours. After that, issues wait for your approval. 0 means no limit."),
      form.toggle("issues_close", "Close When Solved", "Mark the issue resolved in Seerr once the new file is in place"),
      form.toggle("issues_whole_show", "Allow Whole Shows", "When someone reports a whole show, download every episode again. Leave off to decide each time.")),
    fieldset("Rules", h("p", { class: "dim" }, "Decide per issue what happens, like the rules of a mailbox. They are tried from top to bottom, and the first one that fits decides. They apply to new issues, and to open ones that nothing was done about yet. An issue that already waits for approval keeps waiting until you decide."),
      form.field("issue_rules", "Rules", ruleList(s, form))),
    fieldset("Searching",
      form.number("issues_poll_minutes", "Check Every", "Minutes between checks of Seerr and running downloads. The webhook reports new issues sooner."),
      form.number("issues_max_searches", "Searches", "How many times to search before leaving an issue to you"),
      form.number("issues_retry_hours", "Wait Between Searches", "Hours"))] };
}

// ---- rules: what happens to which issues ----

const ISSUE_ACTIONS = { list: "Only List It", ask: "Ask for Approval", repair: "Repair Automatically", reject: "Reject" };
const RULE_OPS = { is: "is", not: "is not", has: "contains", lacks: "does not contain", over: "is more than", under: "is less than" };
const RULE_FIELDS = { // field: [label, the ways to compare it, its choices]
  scope: ["Reported", ["is", "not"], { movie: "A Movie", episode: "Single Episodes", season: "A Season", show: "A Whole Show" }],
  type: ["Issue Type", ["is", "not"], ISSUE_TYPES],
  kind: ["Content", ["is", "not"], { movie: "Movies", show: "TV Shows" }],
  folder: ["Root Folder", ["is", "not"], null],
  title: ["Title", ["has", "lacks"]], who: ["Reported By", ["has", "lacks"]], text: ["Description", ["has", "lacks"]],
  files: ["Number of Files", ["over", "under"]], size: ["Size in GB", ["over", "under"]],
};
const ruleChoices = (field, folders) => RULE_FIELDS[field][2] || Object.fromEntries(folders.map((f) => [f, f]));

function ruleText(rule, folders) {
  const one = (c) => {
    const choices = Array.isArray(c.value) && ruleChoices(c.field, folders);
    return L`${RULE_FIELDS[c.field][0]} ${RULE_OPS[c.op]} ${choices ? c.value.map((v) => tr(choices[v] || v)).join(` ${tr("or")} `) : typeof c.value === "number" ? c.value.toLocaleString(locale) : `“${c.value}”`}`;
  };
  return rule.conditions.length ? rule.conditions.map(one).join(` ${tr("and")} `) : tr("Every issue");
}

function ruleList(s, form) {
  let count = 0;
  const folders = s.media_dirs.value, box = h("div", { class: "stack full rules" });
  const keyed = (r) => ({ ...r, id: ++count }), plain = ({ id, ...r }) => r;
  let rules = s.issue_rules.value.map(keyed);
  const change = (next, redraw = true) => { rules = next; form.set("issue_rules", rules.map(plain)); if (redraw) draw(); };
  const edit = (rule) => ruleDialog(rule && plain(rule), folders, (done) => change(rule ? rules.map((r) => (r.id === rule.id ? { ...done, id: r.id } : r)) : [...rules, keyed(done)]));
  const row = (rule) => h("div", { class: "row tight rule" + (rule.on ? "" : " off") },
    h("input", { type: "checkbox", checked: rule.on, "aria-label": L`Use the rule ${rule.name}`, onchange: (e) => change(rules.map((r) => (r.id === rule.id ? { ...r, on: e.target.checked } : r))) }),
    h("div", { class: "grow" }, h("b", {}, txt(rule.name)), h("div", { class: "help" }, txt(ruleText(rule, folders)))),
    h("span", { class: "label" + ({ repair: " good", reject: " bad" }[rule.action] || "") }, ISSUE_ACTIONS[rule.action]),
    h("button", { type: "button", class: "btn", "aria-label": L`Edit ${rule.name}`, onclick: () => edit(rule) }, "Edit"));
  function draw() {
    box.replaceChildren(rules.length ? rankList(rules, { key: (r) => r.id, name: (r) => r.name, row, remove: true, empty: true, change: (next) => change(next, next.length < rules.length) }) : h("span", { class: "dim" }, "No rules yet."),
      h("div", { class: "row" }, h("button", { type: "button", class: "btn", onclick: () => edit() }, icon("plus"), "Add Rule"),
        h("button", { type: "button", class: "btn", onclick: act(() => previewRules(s, form)) }, icon("search"), "Try on Open Issues")));
  }
  draw();
  return box;
}

function ruleDialog(rule, folders, save) {
  const given = structuredClone(rule || { name: "", on: true, conditions: [{ field: "scope", op: "is", value: ["season", "show"] }], action: "ask", reason: "" });
  const name = h("input", { id: "rule-name", value: given.name, maxlength: 60, placeholder: tr("For example Big downloads") });
  const list = h("div", { class: "stack full" }), reason = h("textarea", { id: "rule-reason", rows: 3, maxlength: 1000, value: given.reason || "" });
  const fresh = (field) => ({ field, op: RULE_FIELDS[field][1][0], value: field === "files" ? 10 : field === "size" ? 50 : RULE_FIELDS[field][1][0] === "has" ? "" : [] });
  const valueOf = (c) => {
    if (Array.isArray(c.value)) return h("div", { class: "row checks" }, Object.entries(ruleChoices(c.field, folders)).map(([v, label]) => h("label", { class: "check" }, h("input", { type: "checkbox", checked: c.value.includes(v), onchange: (e) => { c.value = e.target.checked ? [...c.value, v] : c.value.filter((x) => x !== v); } }), label)));
    if (typeof c.value === "string") return h("input", { value: c.value, maxlength: 200, "aria-label": "Text", oninput: (e) => { c.value = e.target.value; } });
    return h("input", { type: "number", class: "short", min: 0, value: String(c.value ?? ""), "aria-label": "Number", oninput: (e) => { c.value = e.target.value === "" ? null : Number(e.target.value); } });
  };
  const draw = () => list.replaceChildren(...given.conditions.map((c, i) => h("div", { class: "condition" },
    h("div", { class: "row tight" }, h("select", { "aria-label": "What to look at", onchange: (e) => { given.conditions[i] = fresh(e.target.value); draw(); } }, Object.entries(RULE_FIELDS).map(([f, [label]]) => h("option", { value: f, selected: f === c.field }, label))),
      h("select", { "aria-label": "How to compare", onchange: (e) => { c.op = e.target.value; } }, RULE_FIELDS[c.field][1].map((o) => h("option", { value: o, selected: o === c.op }, RULE_OPS[o]))),
      h("span", { class: "grow" }), h("button", { type: "button", class: "btn plain", title: "Remove", "aria-label": "Remove this condition", onclick: () => { given.conditions.splice(i, 1); draw(); } }, icon("x"))),
    valueOf(c))), given.conditions.length ? "" : h("p", { class: "dim" }, "Without conditions, the rule fits every issue."),
    h("div", {}, h("button", { type: "button", class: "btn", onclick: () => { given.conditions.push(fresh("type")); draw(); } }, icon("plus"), "Add Condition")));
  const why = h("div", { class: "field" }, h("label", { for: "rule-reason" }, "Reason (optional)"), h("div", { class: "stack full" }, reason, h("span", { class: "help" }, "Added to the issue in Seerr as a comment, so the person who reported it can read it.")));
  const action = h("select", { id: "rule-action", class: "medium", onchange: () => { why.hidden = action.value !== "reject"; } }, ["ask", "repair", "reject", "list"].map((a) => h("option", { value: a, selected: a === given.action }, ISSUE_ACTIONS[a])));
  why.hidden = given.action !== "reject";
  const d = modal(rule ? "Edit Rule" : "Add Rule", [
    h("div", { class: "field" }, h("label", { for: "rule-name" }, "Name"), name),
    h("div", { class: "field" }, h("span", { class: "flabel" }, "When All of These Fit"), list),
    h("div", { class: "field" }, h("label", { for: "rule-action" }, "Then"), action), why,
    h("p", { class: "dim" }, "Folder, size and number of files come from your library. If a title isn't in it, conditions about them don't fit.")],
  [h("button", { class: "btn", onclick: () => d.close() }, "Cancel"), h("button", { class: "btn primary", onclick: act(async () => {
    const bad = given.conditions.find((c) => c.value === null || (typeof c.value !== "number" && !(typeof c.value === "string" ? c.value.trim() : c.value).length));
    if (bad) throw new Error(L`Fill in the condition ${RULE_FIELDS[bad.field][0]} first.`);
    save(structuredClone({ name: name.value.trim() || ruleText(given, folders).slice(0, 60), on: given.on, conditions: given.conditions, action: action.value, reason: action.value === "reject" ? reason.value.trim() : "" }));
    d.close();
  }) }, "OK")]);
  draw();
}

// What the settings on the page, saved or not, would do with the issues that are open now.
async function previewRules(s, form) {
  const now = (k) => (k in form.changes ? form.changes[k] : s[k].value);
  const { items } = await api("issues/preview", "POST", Object.fromEntries(["issue_rules", "issues_approval", "issues_auto", "issue_types"].map((k) => [k, now(k)])));
  const d = modal("Try on Open Issues", [h("p", { class: "dim" }, "This is what would happen if these issues came in now. Nothing is changed."),
    items.length ? h("div", { class: "scroll" }, h("table", { class: "dense" }, h("thead", {}, h("tr", {}, ["Title", "Problem", "What Happens", "Rule"].map((x) => h("th", {}, x)))),
      h("tbody", {}, items.map((i) => h("tr", {}, h("td", {}, txt(i.label)), h("td", {}, ISSUE_TYPES[i.type]), h("td", {}, ISSUE_ACTIONS[i.action]), h("td", { class: "dim" }, i.rule ? txt(i.rule) : "None")))))) : h("p", {}, "No open issues")],
  [h("button", { class: "btn primary", onclick: () => d.close() }, "Close")]);
}
