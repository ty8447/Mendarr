"use strict";
// Settings and System pages, laid out the way Sonarr and Radarr do it. Uses the helpers from app.js.

const SETTINGS_PAGES = [
  ["mediamanagement", "Media Management", "File handling, scanning, permissions and root folders", mediaManagementPage],
  ["profiles", "Profiles", "Language ranking and track choice", profilesPage],
  ["issues", "Issues", "How reported issues are repaired", issuesPage],
  ["connect", "Connect", "Media servers, Sonarr, Radarr, Seerr and notifications", connectPage],
  ["general", "General", "Host, security, proxy, logging, updates and backups", generalPage],
  ["ui", "UI", "Language, dates, theme and color-impaired mode", uiPage],
];
const SYSTEM_PAGES = [["status", "Status", systemStatus], ["tasks", "Tasks", tasksPage], ["backup", "Backup", backupPage], ["updates", "Updates", updatesPage], ["events", "Events", eventsPage], ["logs", "Log Files", logFilesPage]];

const fieldset = (title, ...kids) => h("section", { class: "fieldset" }, h("h2", {}, title), kids);
const advancedOn = () => localStorage.advanced === "true";

// A setting's value as text.
function settingText(k, v) {
  const one = (x) => (/language(s|$)/.test(k) && !k.startsWith("ui") ? langName(x) : String(x));
  if (typeof v === "boolean") return tr(v ? "On" : "Off");
  if (v === "" || v == null || (typeof v === "object" && !Object.keys(v).length)) return tr("empty");
  if (Array.isArray(v)) return v.map((x) => (typeof x === "object" ? x.name : one(x))).join(", ");
  return typeof v === "object" ? Object.entries(v).map(([name, x]) => `${name}: ${[x].flat().map(one).join(", ")}`).join("; ") : one(v);
}

// One settings form: tracks edits, shows errors next to fields, and drives the Save button in the toolbar.
function settingsForm(s) {
  const changes = {}, errors = {}, controls = {}, resets = new Set(), origins = {}, saveButton = tool("save", "No Changes", save);
  saveButton.disabled = true;
  const refresh = () => {
    const dirty = Object.keys(changes).length + resets.size > 0;
    saveButton.disabled = !dirty;
    saveButton.lastChild.textContent = tr(dirty ? "Save Changes" : "No Changes");
  };
  const set = (k, v) => { if (resets.delete(k)) origins[k]?.(); if (JSON.stringify(v) === JSON.stringify(s[k].value)) delete changes[k]; else changes[k] = v; refresh(); };
  const unset = (k) => { delete changes[k]; refresh(); };
  async function save() {
    if ((changes.dry_run === false || (resets.has("dry_run") && !s.dry_run.container)) && !await confirmDialog("Turn Off Dry Run", L`Files that need fixing (currently ${status.counts.needs_fix.toLocaleString(locale)}) will be queued and rewritten one at a time. Each copy is checked before it replaces the original.`, "Save and Start Fixing")) return;
    Object.values(errors).forEach((e) => { e.hidden = true; });
    const ranking = ["preferred_languages", "folder_languages", "same_language", "commentary_last", "untagged_language"].some((k) => k in changes || resets.has(k));
    try {
      const r = await api("settings", "PUT", { changes, reset: [...resets] });
      resets.clear();
      Object.keys(changes).forEach((k) => delete changes[k]);
      toast(L`Saved.${r.queued ? L` ${plural(r.queued, "file")} queued.` : ranking ? L` ${plural(r.needs_fix, "file")} would be fixed.` : ""}`);
      await loadPreferences();
      await poll();
      render();
    } catch (e) {
      for (const [k, m] of Object.entries(e.fields || {})) if (errors[k]) { errors[k].textContent = tr(m); errors[k].hidden = false; }
      errors[Object.keys(e.fields || {})[0]]?.scrollIntoView({ block: "center" });
      throw e;
    }
  }
  const field = (k, label, control, help, { advanced, id } = {}) => {
    errors[k] = h("span", { class: "error-text", role: "alert", hidden: true });
    if (!control.id) control.id = id || "f-" + k;
    controls[k] = control;
    // Going back to the container's value is a change like any other: it only counts once it is saved.
    const origin = h("span", { class: "help" });
    const choose = (on) => { if (on) { delete changes[k]; resets.add(k); } else resets.delete(k); origins[k](); refresh(); };
    origins[k] = () => {
      const on = resets.has(k), c = s[k].container;
      control.inert = on;
      origin.replaceChildren(...(on ? [c === undefined ? tr("The container value is used once you save.") : L`The container value is used once you save: ${settingText(k, c)}.`] : [L`Overrides the container variable ${s[k].variable}.`]), " ",
        h("button", { type: "button", class: "link", onclick: () => choose(!on) }, on ? "Undo" : "Use container value"));
    };
    if (s[k]?.differs) origins[k]();
    return h("div", { class: "field" + (advanced ? " advanced" : ""), hidden: advanced && !advancedOn() }, h("label", { for: control.matches("input, select, textarea") ? control.id : null }, label),
      h("div", { class: "stack" }, control.type === "checkbox" ? h("label", { class: "check" }, control, h("span", { class: "help" }, help)) : [control, help && h("span", { class: "help" }, help)], errors[k],
        s[k]?.differs && origin));
  };
  const list = (text) => text.split(",").map((x) => x.trim()).filter(Boolean);
  return {
    changes, set, unset, field, saveButton,
    text: (k, label, help, o) => field(k, label, h("input", { value: s[k].value, spellcheck: "false", autocomplete: "off", placeholder: o?.placeholder, class: o?.short ? "medium" : "", oninput: (e) => set(k, e.target.value) }), help, o),
    list: (k, label, help, o) => field(k, label, h("input", { value: s[k].value.join(", "), spellcheck: "false", autocomplete: "off", placeholder: o?.placeholder, oninput: (e) => set(k, list(e.target.value)) }), help, o),
    // Settings that only matter while a checkbox is on.
    under: (k, ...kids) => {
      const box = h("div", { class: "under", hidden: !s[k].value }, kids);
      controls[k].addEventListener("change", (e) => { box.hidden = !e.target.checked; });
      return box;
    }, dirty: () => Object.keys(changes).length + resets.size > 0,
    toggle: (k, label, help, o) => field(k, label, h("input", { type: "checkbox", checked: s[k].value, onchange: (e) => set(k, e.target.checked) }), help, o),
    number: (k, label, help, o) => field(k, label, h("input", { type: "number", min: 0, class: "short", value: String(s[k].value), oninput: (e) => set(k, e.target.value === "" ? null : Number(e.target.value)) }), help, o),
    choice: (k, label, options, help, o) => field(k, label, h("select", { class: "medium", onchange: (e) => set(k, e.target.value) }, options.map(([v, l]) => h("option", { value: v, selected: s[k].value === v }, l))), help, o),
  };
}
const advancedButton = () => tool("settings", advancedOn() ? "Hide Advanced" : "Show Advanced", () => {
  localStorage.advanced = !advancedOn();
  document.querySelectorAll(".field.advanced").forEach((f) => { f.hidden = !advancedOn(); });
  document.querySelector("[data-advanced]").lastChild.textContent = tr(advancedOn() ? "Hide Advanced" : "Show Advanced");
}, { "data-advanced": "" });

async function settingsView(page) {
  const found = SETTINGS_PAGES.find(([id]) => id === page);
  if (!found) {
    return { title: "Settings", nodes: [h("div", { class: "index" }, SETTINGS_PAGES.map(([id, label, text]) => h("div", {}, h("a", { href: `#/settings/${id}` }, label), h("p", { class: "dim" }, text))))] };
  }
  const data = await api("settings"), form = settingsForm(data.settings);
  const { nodes, save = true, tools = [] } = await found[3](data.settings, form, data);
  return { title: L`${found[1]} Settings`, dirty: form.dirty, tools: [nodes.some((n) => n.querySelector(".advanced")) && advancedButton(), save && form.saveButton, ...tools], nodes };
}

// ---- media management ----

async function mediaManagementPage(s, form) {
  return { nodes: [
    fieldset("File Management",
      form.toggle("dry_run", "Dry Run", "Only show what would be fixed. Fixing a file yourself still works."),
      form.toggle("monitor_new", "Monitor New Titles", "Fix new titles automatically. When off, a new title waits until you click its bookmark."),
      form.toggle("skip_hardlinked", "Wait for Torrents", "Leave files alone while they are hardlinked to a seeding torrent. Fixing them sooner uses extra disk space."),
      form.number("min_free_space_gb", "Minimum Free Space", "Gigabytes. Don't fix a file if that would leave less free space on its disk while both copies exist.", { advanced: true })),
    fieldset("Library Scan",
      form.number("interval_minutes", "Scan Interval", "Minutes between scans. Sonarr and Radarr imports are checked right away."),
      form.number("min_file_age_minutes", "Minimum Age", "Minutes. Scans skip files changed more recently than this, in case they are still copying.", { advanced: true }),
      form.number("detect_at_once", "Detect at Once", "How many files Detect listens to next to each other. More is faster, but keeps the disks and the processor busier.", { advanced: true })),
    fieldset("Permissions",
      form.toggle("set_permissions", "Set Permissions", "Set the access rights of files that Mendarr writes. When off, they keep the rights and owner the original had."),
      form.under("set_permissions",
        form.choice("chmod_files", "chmod Files", [["664", "664 - Owner and group write, others read"], ["644", "644 - Owner writes, others read"], ["666", "666 - Everyone writes"], ["660", "660 - Owner and group write"], ["640", "640 - Owner writes, group reads"], ["600", "600 - Owner only"]], "Only for files that Mendarr rewrites. Folders and other files are left alone."),
        form.text("chown_group", "chown Group", "Group name or number. Empty keeps the group the file had. It has to be a group the container belongs to.", { short: true }))),
    fieldset("Root Folders", await rootFolders(s.media_dirs)),
    fieldset("Library Tabs", h("div", { class: "stack wide", style: { gap: "12px" } }, tabsEditor(), h("div", {}, addTabButton())))] };
}

async function rootFolders(setting) {
  const box = h("div", { class: "stack wide" });
  const saveList = async (list, said) => { await api("settings", "PUT", { changes: { media_dirs: list } }); toast(said); await draw(); await categoriesChanged(); poll(); };
  async function draw() {
    const folders = await api("rootfolders"), paths = folders.map((f) => f.path);
    box.replaceChildren(h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Path", "Free Space", "Files", ""].map((x) => h("th", {}, x)))),
      h("tbody", {}, folders.map((f) => h("tr", {}, h("td", { class: "name" }, f.path, f.free == null ? h("span", { class: "label bad" }, "Missing") : !f.writable && h("span", { class: "label bad" }, "Read-only")), h("td", { class: "num nowrap" }, f.free == null ? "" : bytes(f.free)), h("td", { class: "num" }, f.files.toLocaleString(locale)),
        h("td", { class: "right" }, h("button", { class: "btn plain", "aria-label": L`Remove ${f.path}`, title: folders.length > 1 ? "Remove" : "At least one folder is needed", disabled: folders.length < 2, onclick: act(async () => {
          if (await confirmDialog("Remove Root Folder", L`${f.path} will no longer be scanned and its files leave the library list. Nothing is deleted from disk.`, "Remove", true)) await saveList(paths.filter((p) => p !== f.path), "Root folder removed");
        }) }, icon("x")))))))),
    h("div", {}, h("button", { class: "btn primary", onclick: () => folderDialog(async (p) => { if (paths.includes(p)) throw new Error("That folder is already in the list."); await saveList([...paths, p], "Root folder added"); }, paths[0].replace(/\/[^/]+$/, "") || "/") }, icon("plus"), "Add Root Folder")),
    ...(setting.differs ? [h("p", { class: "dim" }, L`Set here instead of by the container variable ${setting.variable}.`)] : []));
  }
  await draw();
  return box;
}

function folderDialog(choose, start) {
  const input = h("input", { "aria-label": "Folder", spellcheck: "false", onkeydown: (e) => e.key === "Enter" && open(input.value) });
  const list = h("div", { class: "folders" });
  async function open(path) {
    try {
      const r = await api("folders?path=" + encodeURIComponent(path));
      input.value = r.path;
      const row = (label, to) => h("button", { onclick: () => open(to) }, icon("folder"), label);
      list.replaceChildren(...[r.parent != null && row("..", r.parent), ...r.folders.map((n) => row(n, (r.path === "/" ? "" : r.path) + "/" + n))].filter(Boolean));
      list.scrollTop = 0;
    } catch (e) { if (input.value) toast(e.message, true); else if (path !== "/") open("/"); }
  }
  const d = modal("Add Root Folder", [h("p", { class: "dim" }, "Folders as seen inside the container."), input, list],
    [h("button", { class: "btn", onclick: () => d.close() }, "Cancel"), h("button", { class: "btn primary", onclick: act(async () => { await choose(input.value.trim()); d.close(); }) }, "OK")]);
  open(start);
}

// ---- profiles ----

async function profilesPage(s, form, data) {
  const folders = { ...s.folder_languages.value };
  const own = (folder) => {
    const box = h("div", { class: "stack" });
    const save = () => form.set("folder_languages", { ...folders });
    const draw = () => {
      const pick = h("select", { class: "medium", "aria-label": L`Ranking for ${folder}`, onchange: () => { if (pick.value) folders[folder] = [...(form.changes.preferred_languages || s.preferred_languages.value)]; else delete folders[folder]; save(); draw(); } },
        h("option", { value: "", selected: !folders[folder] }, "Same as above"), h("option", { value: "own", selected: !!folders[folder] }, "Its own ranking"));
      box.replaceChildren(pick, folders[folder] ? languageRank(folders[folder], (l) => { folders[folder] = l; save(); }) : "");
    };
    draw();
    return h("div", { class: "field" }, h("span", { class: "flabel path" }, folder), box);
  };
  return { nodes: [
    fieldset("Language Ranking",
      form.field("preferred_languages", "Audio Languages", languageRank(s.preferred_languages.value, (l) => form.set("preferred_languages", l)),
        L`Drag to set the order. Each file's tracks are put in this order, skipping languages it doesn't have; other languages follow. ${data.original_known ? "Original Language comes from Sonarr and Radarr." : "Original Language only works once Sonarr or Radarr is connected under Connect."}`)),
    fieldset("Ranking by Root Folder", h("p", { class: "dim" }, "For example Japanese first for an anime folder. A single title can have its own ranking too, on its page."), s.media_dirs.value.map(own),
      form.field("folder_languages", "", h("span", {}))),
    fieldset("Track Choice",
      form.choice("same_language", "Same Language", [["file", "First in the file"], ["most", "Most channels (surround)"], ["fewest", "Fewest channels (stereo)"]], "Which track leads when a file has several in one language. Commentary never leads if there is another."),
      form.toggle("commentary_last", "Commentary Last", "Move commentary tracks behind all other audio"),
      form.choice("untagged_language", "Untagged Audio", [["", "Leave alone"], ...languagesByName().map(([c, n]) => [c, L`Assume ${n}`])], "How to treat tracks that don't say which language they are. Tagged tracks always win.")),
    fieldset("Finding the Primary Language", h("p", { class: "dim" }, "Has Sonarr or Radarr replace files that lack the language at the top of their ranking. See Wanted > Primary Language. The file you have stays until the new one is imported."),
      form.toggle("find_language", "Find Automatically", "Look for every monitored file that lacks it, a few at a time. This can download a large part of your library again. Off: only what you choose under Wanted."),
      form.number("language_searches_per_day", "Searches per Day", "Each one asks all your indexers, and many of them limit how often you may ask."),
      form.number("language_at_once", "Downloads at Once", "Wait with the next search while this many are still downloading"),
      form.number("language_retry_days", "Search Again After", "Days until something that wasn't found is searched again. Only when finding automatically."))] };
}

// ---- connect ----

async function connectPage(s, _, data) {
  const c = await api("connections");
  const tests = []; // [name, mark on the card, request with the saved values]
  const card = (name, labels, onclick, test) => {
    const mark = h("span", { class: "test-result" });
    if (test) tests.push([name, mark, test]);
    return h("button", { class: "card-button", onclick }, h("span", { class: "card-top" }, h("span", { class: "card-name" }, name), test && mark), h("span", { class: "labels" }, labels.map(([t, on, bad]) => h("span", { class: "label" + (on ? " good" : bad ? " bad" : "") }, t))));
  };
  const testAll = async () => {
    if (!tests.length) return toast("Connect an app first.", "info");
    const results = await Promise.all(tests.map(async ([name, mark, send]) => {
      mark.replaceChildren(h("span", { class: "spinner" }));
      let failed = "";
      try { mark.title = (await send()).message; } catch (e) { mark.title = failed = e.message; }
      mark.replaceChildren(statusMark(failed ? "bad" : "ok"), h("span", { class: "sr" }, failed ? L`Test failed. ${failed}` : "Test passed"));
      return failed && [name, failed];
    }));
    const failures = results.filter(Boolean);
    failures.slice(0, 3).forEach(([name, text]) => toast(text, "bad", L`${name}: Test Failed`));
    const passed = tests.length - failures.length;
    if (passed || failures.length > 3) toast(L`${passed} of ${plural(tests.length, "connection")} passed.`, failures.length ? "info" : "ok", failures.length ? "Testing Finished" : "All Tests Passed");
  };
  const plexOn = s.plex_url.value && s.plex_token.set;
  const apps = { ...await api("services"), key: data.api_key }, types = Object.entries(apps.types);
  const mine = (group) => apps.items.filter((x) => apps.types[x.type].group === group).map((x) => card(x.name, x.error ? [["Not Working", false, true]] : apps.types[x.type].does.map((d) => [d, true]), () => serviceDialog(apps, x.type, x), () => api(`services/${x.id}/test`, "POST", { ...x, api_key: "" })));
  const add = (group, label) => h("button", { class: "card-button add", "aria-label": L`Add ${label}`, title: L`Add ${label}`, onclick: () => pickService(apps, types.filter(([, t]) => t.group === group)) }, icon("plus"));
  return { save: false, tools: [tool("check", "Test All", testAll, { title: "Test every connection. Notification services get a test message." })], nodes: [
    fieldset("Media Servers", h("div", { class: "cards" }, card("Plex Media Server", plexOn ? [["Posters", true], ["Library Refresh", true]] : [["Not Connected"]], () => plexDialog(s), plexOn && (() => api("settings/test/plex", "POST", { url: s.plex_url.value, token: "" }))), mine("media"), add("media", "Jellyfin or Emby"))),
    fieldset("Sonarr and Radarr", h("div", { class: "cards" }, card("Webhook", [["On Import", true], ["On Upgrade", true], s.webhook_require_key.value ? ["Key Required", true] : ["Key Optional"]], () => webhookDialog(s, data.api_key)), mine("arr"), add("arr", "Sonarr or Radarr"))),
    fieldset("Requests", h("div", { class: "cards" }, mine("requests"), add("requests", "Seerr"))),
    fieldset("Notifications", h("div", { class: "cards" }, c.items.map((x) => card(x.name, x.events.length ? x.events.map((e) => [c.events[e], true]) : [["Disabled"]], () => connectionDialog(c, x.type, x), () => api(`connections/${x.id}/test`, "POST", x))),
      h("button", { class: "card-button add", "aria-label": "Add notification", onclick: () => pickType(c) }, icon("plus"))))] };
}

function pickService(apps, choices) {
  if (choices.length === 1) return serviceDialog(apps, choices[0][0]);
  const d = modal("Add Service", h("div", { class: "cards small" }, choices.map(([id, t]) => h("button", { class: "card-button", onclick: () => { d.close(); serviceDialog(apps, id); } }, h("span", { class: "card-name" }, t.label)))),
    [h("button", { class: "btn", onclick: () => d.close() }, "Close")]);
}

const ABOUT = {
  media: "Gives titles their posters, and is told when a file was fixed so it reads it again.",
  arr: "Tells the original language of each title, reads fixed files again, and can download a new copy of a broken file.",
  requests: "Issues people report show up under Issues and can be repaired. Titles that someone requested are fixed before the rest.",
};

function serviceDialog(apps, type, item) {
  const t = apps.types[type], path = item ? `services/${item.id}` : "services";
  const name = h("input", { value: item?.name || t.label, maxlength: "60" });
  const url = h("input", { value: item?.url || "", placeholder: `http://192.168.1.10:${t.port}`, spellcheck: "false" });
  const key = h("input", { type: "password", autocomplete: "off", placeholder: item ? "Saved. Type to replace it." : "" });
  const map = h("textarea", { rows: 2, spellcheck: "false", placeholder: "/data/media:/media", value: (item?.path_map || []).join("\n") });
  const value = () => ({ type, name: name.value, url: url.value, api_key: key.value, path_map: toLines(map) });
  const d = modal(`${item ? "Edit" : "Add"} ${t.label}`, [h("p", { class: "dim" }, ABOUT[t.group]), item?.error && h("p", { class: "error-text" }, item.error), plainField("Name", name), plainField("Address", url), plainField("API Key", key, t.hint),
    t.group === "requests" && h("div", { class: "field" }, h("span", { class: "flabel" }, "Webhook URL"), h("div", { class: "stack" }, copyBox(`${location.origin}${location.pathname}api/webhook/seerr?apikey=${apps.key}`, { secret: true }),
      h("span", { class: "help" }, "Optional, so new issues show up at once. In Seerr, open Settings > Notifications > Webhook, paste this address, and turn on Issue Reported and Issue Reopened."))),
    t.group !== "requests" && plainField("Path Map", map, L`Only needed if ${t.label} sees your media at a different path. Container path first, one per line.`)], [
    item && h("button", { class: "btn danger left", onclick: act(async () => { if (await confirmDialog("Remove Service", L`Remove ${item.name}? Nothing changes in ${t.label} itself.`, "Remove", true)) { await api(path, "DELETE"); d.close(); render(); } }) }, "Remove"),
    testButton(() => name.value, () => api(`${path}/test`, "POST", value())),
    h("button", { class: "btn", onclick: () => d.close() }, "Cancel"),
    h("button", { class: "btn primary", onclick: act(async () => { await api(path, item ? "PUT" : "POST", value()); toast("Saved"); d.close(); render(); }) }, "Save")]);
}

function pickType(c) {
  const d = modal("Add Connection", h("div", { class: "cards small" }, Object.entries(c.types).map(([id, t]) => h("button", { class: "card-button", onclick: () => { d.close(); connectionDialog(c, id); } }, h("span", { class: "card-name" }, txt(t.label))))),
    [h("button", { class: "btn", onclick: () => d.close() }, "Close")]);
}

// A Test button with its result in a circle on the left. Editing the window clears the result, as it no longer applies.
function testButton(name, send) {
  const result = h("span", { class: "test-result", role: "status" });
  let run = 0, watching = false;
  const show = (kind, text) => {
    result.title = tr(text) || "";
    result.replaceChildren(...(kind ? [kind === "busy" ? h("span", { class: "spinner" }) : statusMark(kind), h("span", { class: "sr" }, text)] : []));
  };
  const button = h("button", { class: "btn", onclick: async () => {
    if (!watching) button.closest("dialog").addEventListener("input", () => { run += 1; show(); });
    watching = true;
    const mine = ++run, title = name().trim() || "Connection";
    button.disabled = true;
    show("busy", "Testing");
    let kind = "ok", text;
    try { text = (await send()).message; } catch (e) { kind = "bad"; text = e.message; }
    button.disabled = false;
    if (mine === run) show(kind, `${kind === "ok" ? "Test passed" : "Test failed"}. ${text}`);
    toast(text, kind, L`${title}: Test ${kind === "ok" ? "Passed" : "Failed"}`);
  } }, "Test");
  return h("span", { class: "test" }, result, button);
}

// Puts an eye next to a hidden field. What is saved for other apps is never sent back here, so there it shows what you type.
function secretBox(input, ...extra) {
  input.type = "password";
  input.autocomplete = "off";
  input.spellcheck = false;
  const eye = h("button", { type: "button", class: "btn", onclick: () => set(input.type === "password") });
  const set = (shown) => {
    input.type = shown ? "text" : "password";
    eye.title = tr(shown ? "Hide" : "Show");
    eye.setAttribute("aria-label", eye.title);
    eye.setAttribute("aria-pressed", String(shown));
    eye.replaceChildren(icon(shown ? "eye-off" : "eye"));
  };
  const update = () => { eye.disabled = !input.value; if (!input.value) set(false); };
  input.addEventListener("input", update);
  set(false);
  update();
  return h("div", { class: "joined" }, input, eye, extra);
}

const plainField = (label, control, help) => {
  control.id ||= "d-" + label.replace(/\W/g, "");
  const secret = control.type === "password" && control.autocomplete === "off";
  return h("div", { class: "field" }, h("label", { for: control.id }, label), h("div", { class: "stack" }, control.type === "checkbox" ? h("label", { class: "check" }, control, h("span", { class: "help" }, help)) : [secret ? secretBox(control) : control, help && h("span", { class: "help" }, help)]));
};

function connectionDialog(c, type, item) {
  const t = c.types[type];
  const name = h("input", { value: item?.name || t.label, maxlength: "60" });
  const events = Object.entries(c.events).map(([id, label]) => [id, label, h("input", { type: "checkbox", checked: item ? item.events.includes(id) : id !== "restored" })]);
  const inputs = Object.entries(t.fields).map(([id, f]) => [id, f, f.choices ? h("select", { class: "medium" }, f.choices.map(([v, l]) => h("option", { value: v, selected: (item?.config[id] || f.default) === v }, l))) : h("input", { type: f.secret ? "password" : "text", autocomplete: "off", spellcheck: "false", value: item ? item.config[id] || "" : f.default, placeholder: item && f.secret ? "Saved. Type to replace it." : f.optional ? "Optional" : "" })]);
  const value = () => ({ type, name: name.value, events: events.filter(([, , b]) => b.checked).map(([id]) => id), config: Object.fromEntries(inputs.map(([id, , i]) => [id, i.value])) });
  const path = item ? `connections/${item.id}` : "connections";
  const d = modal(L`${item ? "Edit" : "Add"} Connection - ${t.label}`, [plainField("Name", name),
    h("div", { class: "field" }, h("span", { class: "flabel" }, "Notification Triggers"), h("div", { class: "stack" }, events.map(([, label, box]) => h("label", { class: "check" }, box, label)))),
    inputs.map(([, f, i]) => plainField(f.label, i, f.help))], [
    item && h("button", { class: "btn danger left", onclick: act(async () => { if (await confirmDialog("Delete Connection", L`Delete ${item.name}?`, "Delete", true)) { await api(path, "DELETE"); d.close(); render(); } }) }, "Delete"),
    testButton(() => name.value, () => api(`${path}/test`, "POST", value())),
    h("button", { class: "btn", onclick: () => d.close() }, "Cancel"),
    h("button", { class: "btn primary", onclick: act(async () => { await api(path, item ? "PUT" : "POST", value()); toast("Saved"); d.close(); render(); }) }, "Save")]);
}

// Settings that live in a dialog are saved together when it closes with Save.
async function saveFrom(d, changes) {
  try {
    await api("settings", "PUT", { changes });
  } catch (e) {
    throw new Error(Object.values(e.fields || {})[0] || e.message);
  }
  toast("Saved");
  d.close();
  await poll();
  render();
}
const toLines = (el) => el.value.split("\n").map((x) => x.trim()).filter(Boolean);

function plexDialog(s) {
  const address = h("input", { value: s.plex_url.value, placeholder: "http://192.168.1.10:32400", spellcheck: "false" });
  const token = h("input", { type: "password", autocomplete: "off", placeholder: s.plex_token.set ? "Saved. Type to replace it." : "" });
  const map = h("textarea", { rows: 2, spellcheck: "false", placeholder: "/data/media:/media", value: s.plex_path_map.value.join("\n") });
  const d = modal("Plex Media Server", [plainField("Address", address), plainField("Token", token, "Used for posters and to have Plex rescan fixed files. It is never shown again after saving."),
    plainField("Path Map", map, "Only needed if Plex sees your media at a different path. Container path first, one per line.")], [
    s.plex_token.set && h("button", { class: "btn danger left", onclick: act(async () => { if (await confirmDialog("Disconnect Plex", "Posters and library refreshes stop until you enter a token again.", "Disconnect", true)) await saveFrom(d, { plex_token: "" }); }) }, "Disconnect"),
    testButton(() => "Plex", () => api("settings/test/plex", "POST", { url: address.value, token: token.value })),
    h("button", { class: "btn", onclick: () => d.close() }, "Cancel"),
    h("button", { class: "btn primary", onclick: act(() => saveFrom(d, { plex_url: address.value, plex_path_map: toLines(map), ...(token.value ? { plex_token: token.value } : {}) })) }, "Save")]);
}

function webhookDialog(s, key) {
  const address = copyBox(`${location.origin}${location.pathname}api/webhook?apikey=${key}`, { secret: true });
  const required = h("input", { type: "checkbox", checked: s.webhook_require_key.value });
  const map = h("textarea", { rows: 2, spellcheck: "false", placeholder: "/tv:/data/media/tv", value: s.arr_path_map.value.join("\n") });
  const d = modal("Sonarr and Radarr Webhook", [h("p", {}, "In Sonarr or Radarr, open Settings > Connect and add a Webhook with On File Import and On File Upgrade turned on. Set the method to POST and paste this address."),
    h("div", { class: "field" }, h("span", { class: "flabel" }, "Webhook URL"), h("div", { class: "stack" }, address, h("span", { class: "help" }, "Contains your API key, so it is hidden until you press the eye."))),
    plainField("Require API Key", required, "Turn off only while older connections without a key still need to work."),
    plainField("Path Map", map, "Only needed if Sonarr or Radarr see your media at a different path. One per line.")],
  [h("button", { class: "btn", onclick: () => d.close() }, "Cancel"), h("button", { class: "btn primary", onclick: act(() => saveFrom(d, { webhook_require_key: required.checked, arr_path_map: toLines(map) })) }, "Save")]);
}

function copyBox(text, { secret, extra } = {}) {
  const input = h("input", { readonly: "", value: text, "aria-label": secret ? "API key, hidden" : "Copy this", onfocus: (e) => e.target.select() });
  const copy = h("button", { type: "button", class: "btn", title: "Copy", "aria-label": "Copy", onclick: () => {
    const type = input.type;
    input.type = "text"; // browsers refuse to copy from a hidden field
    input.select();
    const copied = document.execCommand("copy"); // navigator.clipboard needs https
    input.type = type;
    toast(copied ? "Copied" : "Your browser didn't allow copying. Show the text and copy it yourself.", copied ? "ok" : "bad");
  } }, icon("copy"));
  return secret ? secretBox(input, copy, extra) : h("div", { class: "joined" }, input, copy, extra);
}

// ---- general ----

async function generalPage(s, form, data) {
  const sessions = await api("sessions");
  const row = (label, ...kids) => h("div", { class: "field" }, h("span", { class: "flabel" }, label), h("div", { class: "stack" }, kids));
  const password = h("input", { type: "password", autocomplete: "off", class: "medium", placeholder: s.proxy_password.set ? "Saved. Type to replace it." : "", oninput: (e) => { if (e.target.value) form.set("proxy_password", e.target.value); else form.unset("proxy_password"); } });
  return { nodes: [
    fieldset("Host",
      row("Address and Port", h("span", { class: "value num" }, `${data.bind.address}:${data.bind.port}`), h("span", { class: "help" }, "Inside the container. To use another port, change the port mapping of the container, as Docker decides where it can be reached.")),
      form.text("url_base", "URL Base", "For a reverse proxy that uses a path, such as /mendarr. The plain address keeps working.", { advanced: true, short: true }),
      form.list("allowed_hosts", "Allowed Hosts", "Only answer when opened under one of these names or addresses, separated by commas. Include the ones Sonarr and Radarr use for the webhook. Empty allows any.", { placeholder: "192.168.1.10, nas.local" }),
      form.text("instance_name", "Instance Name", "Name in the browser tab and in notifications", { advanced: true, short: true }),
      form.text("application_url", "Application URL", "The address you open Mendarr with. It is added to notifications as a link.", { advanced: true, placeholder: "http://192.168.1.10:8787" })),
    fieldset("Security",
      row("Username", h("div", { class: "row" }, txt(user), h("button", { class: "btn", onclick: accountDialog }, "Change Username or Password"))),
      row("API Key", copyBox(data.api_key, { secret: true, extra: h("button", { class: "btn danger", title: "Reset API key", "aria-label": "Reset API key", onclick: act(async () => { if (await confirmDialog("Reset API Key", "Sonarr, Radarr and anything else using the old key stop working until you give them the new one.", "Reset", true)) { await api("apikey", "POST", {}); render(); } }) }, icon("scan")) }), h("span", { class: "help" }, "Opens the webhook and GET /api/summary, nothing else.")),
      row("Signed-in Devices", sessions.map((x) => h("div", {}, browser(x.agent), x.current ? " (this one)" : "", h("div", { class: "help" }, L`${x.ip}, active ${ago(x.seen)}`))),
        sessions.length > 1 && h("button", { class: "btn", onclick: act(async () => { await api("sessions/others", "DELETE"); toast("Other devices signed out"); render(); }) }, "Sign Out Other Devices")),
      form.list("allowed_networks", "Allowed Networks", L`Only answer devices with these addresses, separated by commas. Include Sonarr, Radarr and Seerr if they send webhooks. Empty allows any. Your address is ${data.you}.`, { placeholder: "192.168.1.0/24" }),
      form.list("trusted_proxies", "Trusted Proxies", "Address of your reverse proxy, if you use one. Only its word is taken for who is visiting and whether the connection is secure.", { placeholder: "172.18.0.5", advanced: true }),
      form.choice("certificate_validation", "Certificate Validation", [["enabled", "Enabled"], ["local", "Disabled for Local Addresses"]], "Whether https addresses need a valid certificate. Only turn it off for local addresses if a server of yours uses a self-signed one."),
      form.number("session_hours", "Sign Out After", "Hours without use, if Keep Me Signed In was off", { advanced: true }),
      form.number("session_days", "Keep Me Signed In", "Days without use. Every device has to sign in again after 90 days in any case.", { advanced: true }),
      form.number("login_attempts", "Sign-in Attempts", "Wrong passwords per address before it has to wait, longer each time", { advanced: true })),
    fieldset("Proxy",
      form.toggle("proxy_enabled", "Use Proxy", "Reach the internet through an HTTP proxy, for notifications and the update check"),
      form.under("proxy_enabled",
        form.text("proxy_host", "Hostname", "", { short: true }), form.number("proxy_port", "Port"),
        form.text("proxy_username", "Username", "Leave empty if the proxy doesn't ask for one", { short: true }),
        form.field("proxy_password", "Password", secretBox(password)),
        form.list("proxy_ignored", "Ignored Addresses", "Reached directly, separated by commas. Use *. as a wildcard for subdomains. Your own network is always reached directly."))),
    fieldset("Logging",
      form.choice("log_level", "Log Level", [["debug", "Debug"], ["info", "Info"], ["warning", "Warning"]], "Debug should only be used while looking into a problem."),
      form.number("log_size_limit", "Log Size Limit", "Megabytes per file, from 1 to 10. The 20 files before it are kept.", { advanced: true })),
    fieldset("Updates", form.toggle("check_updates", "Check for Updates", "Ask GitHub once a day whether there is a newer version. Nothing is installed by itself.")),
    fieldset("Backups",
      form.text("backup_folder", "Folder", L`A name is a folder in ${data.config_folder}. A full path has to be in a folder of the container that isn't a media folder, as backups hold your keys. Backups you already have stay where they are.`, { advanced: true }),
      form.number("backup_interval_days", "Interval", "Days between automatic backups. 0 turns them off."),
      form.number("backup_retention_days", "Retention", "Days. Older automatic backups are deleted. 0 keeps them forever.", { advanced: true }))] };
}

function accountDialog() {
  const name = h("input", { value: user, autocomplete: "username" });
  const [now, next, again] = ["current-password", "new-password", "new-password"].map((a) => h("input", { type: "password", autocomplete: a }));
  const d = modal("Username and Password", [plainField("Username", name), plainField("New Password", next, "Leave empty to keep your current password."), plainField("Password Confirmation", again), plainField("Current Password", now, "Changing the password signs out every other device.")],
    [h("button", { class: "btn", onclick: () => d.close() }, "Cancel"), h("button", { class: "btn primary", onclick: act(async () => {
      if (next.value !== again.value) throw new Error("The two new passwords don't match.");
      user = (await api("account", "POST", { current: now.value, username: name.value, new: next.value })).user;
      toast("Saved");
      d.close();
      render();
    }) }, "Save")]);
}

// ---- ui ----

async function uiPage(s, form, data) {
  const now = new Date(), example = (patterns) => patterns.map((p) => [p, dateText(now, p)]);
  return { nodes: [
    fieldset("Language", form.choice("ui_language", "UI Language", [["auto", "Auto"], ...Object.entries(data.ui_languages)], "Language that Mendarr uses. Auto follows your browser. Details of errors, the event log and some messages are only in English.")),
    fieldset("Dates",
      form.choice("ui_short_date", "Short Date Format", example(["MMM D YYYY", "D MMM YYYY", "MM/DD/YYYY", "DD/MM/YYYY", "DD.MM.YYYY", "YYYY-MM-DD"])),
      form.choice("ui_long_date", "Long Date Format", example(["dddd, MMMM D YYYY", "dddd, D MMMM YYYY"]), "Shown when you point at a date"),
      form.choice("ui_time_format", "Time Format", [["12h", "5pm/5:30pm"], ["24h", "17:00/17:30"]]),
      form.toggle("ui_relative_dates", "Show Relative Dates", "Show relative (5 min ago) or absolute dates")),
    fieldset("Style",
      form.choice("ui_theme", "Theme", [["auto", "Auto"], ["dark", "Dark"], ["light", "Light"]], "Auto follows the light or dark mode of your device."),
      form.toggle("ui_color_impaired", "Enable Color-Impaired Mode", "Altered style to allow color-impaired users to better distinguish color coded information"))] };
}

async function uiLanguageDialog() {
  const r = await waiting(api("settings")), now = r.settings.ui_language.value;
  const pick = h("select", { class: "medium" }, [["auto", "Auto"], ...Object.entries(r.ui_languages)].map(([v, l]) => h("option", { value: v, selected: v === now }, l)));
  const d = modal("Language", [plainField("UI Language", pick, "Auto follows your browser.")], [h("button", { class: "btn", onclick: () => d.close() }, "Cancel"), h("button", { class: "btn primary", onclick: act(async () => {
    if (pick.value !== now) { await api("settings", "PUT", { changes: { ui_language: pick.value } }); await loadPreferences(); await poll(); }
    d.close();
    render();
  }) }, "Save")]);
}

// ---- system ----

async function systemView(page) {
  const found = SYSTEM_PAGES.find(([id]) => id === page) || SYSTEM_PAGES[0];
  return { title: found[1], ...await found[2]() };
}

async function systemStatus() {
  const s = await api("system"), c = status.counts;
  return { live: true, nodes: [
    fieldset("Health", s.health.length ? h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["", "Message", "What to Do"].map((x) => h("th", {}, x)))),
      h("tbody", {}, s.health.map((x) => h("tr", {}, h("td", {}, h("span", { class: "st " + ({ error: "bad", warning: "todo" }[x.level] || "wait"), title: x.level })), h("td", {}, x.message), h("td", { class: "dim" }, x.fix)))))) : h("p", {}, "No issues with your configuration")),
    fieldset("Disk Space", h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Location", "Free Space", "Total Space", ""].map((x) => h("th", {}, x)))),
      h("tbody", {}, s.disks.map((d) => h("tr", {}, h("td", { class: "name" }, d.path), h("td", { class: "num nowrap" }, bytes(d.free)), h("td", { class: "num nowrap" }, bytes(d.total)), h("td", { class: "barcell" }, bar(1 - d.free / d.total, true)))))))),
    fieldset("Library", h("div", { class: "stats num" }, [[c.titles, "titles"], [c.total, "files"], [c.fixed, "fixed"], [c.needs_fix, "need fixing"], [c.error, "errors"]].map(([n, l]) => h("span", {}, h("b", {}, n.toLocaleString(locale)), l)))),
    fieldset("About", h("dl", { class: "about num" }, Object.entries(s.about).filter(([, v]) => v !== "").map(([k, v]) => [h("dt", {}, k), h("dd", {}, k === "Uptime" ? duration(v) : k === "Database Size" ? bytes(v) : v)]))),
    fieldset("More Info", h("dl", { class: "about" }, [["Source", "github.com/ty8447/mendarr"], ["Report a Problem", "github.com/ty8447/mendarr/issues"]].map(([k, v]) => [h("dt", {}, k), h("dd", {}, h("a", { class: "link", href: `https://${v}`, target: "_blank", rel: "noreferrer" }, v))])))] };
}

async function tasksPage() {
  const every = (s) => (s ? (s % 86400 === 0 ? plural(s / 86400, "day") : s % 3600 === 0 ? plural(s / 3600, "hour") : plural(s / 60, "minute")) : "Automatic");
  return { live: true, nodes: [fieldset("Scheduled", h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Name", "Interval", "Last Execution", "Last Duration", "Next Execution", ""].map((x) => h("th", {}, x)))),
    h("tbody", {}, (await api("tasks")).map((t) => h("tr", {}, h("td", {}, t.name), h("td", {}, t.id !== "posters" && !t.interval ? "Off" : every(t.interval)), h("td", { class: "nowrap", title: full(t.last) }, ago(t.last)), h("td", { class: "num nowrap" }, t.took == null ? "" : duration(t.took)),
      h("td", { class: "nowrap" }, t.running ? "Running now" : t.next ? (t.next * 1000 < Date.now() ? "now" : when(t.next)) : ""),
      h("td", { class: "right" }, h("button", { class: "btn plain", disabled: t.running, title: "Run now", "aria-label": L`Run ${t.name} now`, onclick: act(async () => { await api(`tasks/${t.id}`, "POST", {}); toast(L`${t.name} started`, "info"); await poll(); setTimeout(() => render(true), 1500); }) }, icon("scan")))))))))] };
}

async function download(href, name) {
  await api("confirm"); // asks for the password if that was a while ago
  const a = h("a", { href, download: name });
  document.body.append(a);
  a.click();
  a.remove();
}

async function backupPage() {
  const list = await api("backups");
  return { tools: [tool("download", "Backup Now", act(async () => { await api("tasks/backup", "POST", {}); toast("Backup created"); render(); }))], nodes: [
    list.length ? h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Name", "Type", "Size", "Time", ""].map((x) => h("th", {}, x)))),
      h("tbody", {}, list.map((b) => h("tr", {}, h("td", { class: "name" }, h("button", { class: "link", onclick: act(() => download(`api/backups/${b.name}`, b.name)) }, b.name)), h("td", {}, b.type === "manual" ? "Manual" : "Scheduled"), h("td", { class: "num nowrap" }, bytes(b.size)), h("td", { class: "nowrap", title: full(b.time) }, ago(b.time)),
        h("td", { class: "right" }, h("button", { class: "btn plain", title: "Delete", "aria-label": L`Delete ${b.name}`, onclick: act(async () => { if (await confirmDialog("Delete Backup", L`Delete ${b.name}?`, "Delete", true)) { await api(`backups/${b.name}`, "DELETE"); render(); } }) }, icon("x")))))))) : h("div", { class: "empty" }, h("h2", {}, "No backups yet")),
    h("p", { class: "dim" }, "A backup holds your settings, account, per-title choices and history, including your Plex token, so keep downloads somewhere safe. To restore one: stop the container, delete state.db, state.db-wal and state.db-shm from the config folder, unzip the backup there, and start the container again.")] };
}

async function updatesPage() {
  const r = await api("updates");
  return { tools: [tool("scan", "Check Now", async () => { const x = await api("updates/check", "POST", {}); toast(x.newer ? L`Version ${x.newer} is available.` : "No newer version was found.", x.newer ? "info" : "ok"); render(true); })], nodes: [
    r.newer ? h("div", { class: "notice" }, h("span", { class: "grow" }, L`Version ${r.newer} is available. In Unraid, choose force update for this container; its normal update check can miss new versions.`)) : h("p", { class: "dim" }, r.checking ? "Checks GitHub once a day for a newer version. Nothing is installed by itself." : "Looking for updates is turned off under Settings > General."),
    r.changes.map((c) => h("section", { class: "fieldset" }, h("h2", {}, c.version, " ", h("span", { class: "dim" }, c.date), c.version === r.version && h("span", { class: "label good installed" }, "Currently Installed")), h("div", { class: "stack" }, h("b", {}, "New"), h("ul", { class: "changes" }, c.new.map((x) => h("li", {}, x))))))] };
}

async function eventsPage() {
  const lines = await api("logs"), kinds = [["", "All"], ["info", "Info"], ["warning", "Warning"], ["error", "Error"]];
  const box = h("tbody", {}), filters = h("div", { class: "filters" });
  const draw = (kind) => {
    const shown = lines.filter((l) => !kind || l.level === kind);
    filters.replaceChildren(...kinds.map(([k, label]) => h("button", { "aria-pressed": String(k === kind), onclick: () => draw(k) }, label, h("span", { class: "num" }, ` ${lines.filter((l) => !k || l.level === k).length}`))));
    box.replaceChildren(...(shown.length ? shown.map((l) => h("tr", {}, h("td", { class: "markcell" }, l.level === "warning" ? h("span", { class: "status-mark warning", title: "Warning" }, icon("warn")) : statusMark(l.level === "error" ? "bad" : "info")), h("td", { class: "nowrap dim" }, when(l.time)), h("td", { class: "name" }, l.message))) : [h("tr", {}, h("td", { colspan: "3", class: "dim" }, "No events"))]));
  };
  draw("");
  return { tools: [tool("scan", "Refresh", () => render()), tool("x", "Clear", async () => { await api("logs", "DELETE"); render(); })], nodes: [filters,
    h("div", { class: "scroll" }, h("table", { class: "dense" }, h("thead", {}, h("tr", {}, ["", "Time", "Message"].map((x) => h("th", {}, x)))), box)),
    h("p", { class: "dim" }, "Since the container last started. Log Files go back further.")] };
}

async function logFilesPage() {
  const r = await api("logfiles");
  const level = { debug: "Debug", info: "Info", warning: "Warning" }[r.level];
  return { tools: [tool("scan", "Refresh", () => render()), tool("trash", "Clear", async () => { if (await confirmDialog("Clear Log Files", "Delete every log file?", "Delete", true)) { await api("logfiles", "DELETE"); render(); } })], nodes: [
    h("div", { class: "notice about" }, h("div", {}, L`Log files are located in: ${r.folder}`), h("div", {}, L`The log level is ${level} and can be changed in `, h("a", { class: "link", href: "#/settings/general" }, "General Settings"))),
    r.items.length ? h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Filename", "Size", "Last Write Time", ""].map((x) => h("th", {}, x)))),
      h("tbody", {}, r.items.map((f) => h("tr", {}, h("td", { class: "name" }, txt(f.name)), h("td", { class: "num nowrap" }, bytes(f.size)), h("td", { class: "nowrap", title: full(f.time) }, when(f.time)),
        h("td", { class: "right" }, h("a", { class: "link", href: `api/logfiles/${f.name}`, download: f.name }, "Download"))))))) : h("div", { class: "empty" }, h("h2", {}, "No log files yet")),
    h("p", { class: "dim" }, "Log files name your titles and files, so look through one before sharing it. Keys and passwords are left out.")] };
}

boot();
