"use strict";
// The queue: drag rows to change what is fixed first, or select some and move them together. Uses the helpers from app.js.

const queuePicks = new Set(); // job ids, kept while the list redraws itself
let queueBusy = false; // a row is being dragged or moved, so the list must not be redrawn

async function queueView(_, p) {
  if (!view?.queue) queuePicks.clear();
  const q = await firstPage("queue", p), rows = h("tbody", { class: "queue" }), working = h("div", {}), present = new Set(q.ids);
  for (const id of queuePicks) if (!present.has(id)) queuePicks.delete(id);
  const cancel = async (j) => {
    const auto = j.source !== "manual";
    if (await confirmDialog("Remove from queue?", L`${j.label} stays as it is.${auto ? " The file will also be ignored from now on, so the next scan doesn't add it again. You can monitor it again from its details." : ""}`, "Remove", true)) {
      await api(`queue/${j.id}`, "DELETE");
      await poll();
      render(true);
    }
  };

  // ---- the file being fixed now ----
  let shownId, parts;
  const draw = ({ current: c, paused, queued }) => {
    if (!c) {
      shownId = null;
      working.replaceChildren(h("div", { class: "card" }, h("h2", {}, paused ? "Paused" : queued ? "Starting" : "Nothing to fix right now"),
        h("p", { class: "dim" }, paused ? "Nothing new starts until you resume." : queued ? "The next file is about to start." : L`Files show up here while they are being fixed. Last scan ${ago(status.scan.last)}.`)));
      return;
    }
    if (shownId !== c.id) { // build once per job, then only move the numbers, so the bar animates
      shownId = c.id;
      parts = { bar: bar(0, true), text: h("span", { class: "num grow" }), phase: h("span", { class: "dim" }) };
      working.replaceChildren(h("div", { class: "card working" },
        h("div", { class: "row" }, h("a", { class: "grow", href: `#/title/${c.title_id}` }, h("h2", {}, txt(c.label))), parts.phase,
          h("button", { class: "btn danger", onclick: act(() => cancel(c)) }, "Cancel")),
        order(c.before), parts.bar, h("div", { class: "row" }, parts.text), h("p", { class: "path" }, c.path)));
    }
    parts.bar.firstChild.style.transform = `scaleX(${fraction(c)})`;
    parts.phase.textContent = tr(c.phase);
    parts.text.textContent = L`${bytes(c.done)} of ${bytes(c.total)}` + (c.rate ? `, ${bytes(c.rate)}/s` : "") + (c.eta != null && c.phase === "Remuxing" ? L`, ${duration(c.eta)} left` : "");
  };
  draw(status);

  // ---- selecting ----
  const boxes = () => [...rows.querySelectorAll(".pick")];
  const all = h("input", { type: "checkbox", "aria-label": "Select all files in the queue", onchange: () => { queuePicks.clear(); if (all.checked) q.ids.forEach((id) => queuePicks.add(id)); update(); } });
  const count = h("span", { class: "grow", role: "status" });
  const send = async (body, said, focus) => {
    queueBusy = true;
    try { await api("queue/move", "POST", body); if (said) toast(said); } finally { queueBusy = false; await poll(); await render(true); }
    if (focus) document.querySelector(`.queue tr[data-id="${focus}"] .grip`)?.focus();
  };
  const moveTo = (to) => act(() => send({ ids: [...queuePicks], to }, L`${plural(queuePicks.size, "file")} moved to the ${to}`));
  const actions = [
    h("button", { class: "btn", onclick: moveTo("top") }, icon("totop"), "Move to Top"),
    h("button", { class: "btn", onclick: moveTo("bottom") }, icon("tobottom"), "Move to Bottom"),
    h("button", { class: "btn danger", onclick: act(async () => {
      const ids = [...queuePicks];
      if (!await confirmDialog(L`Remove ${plural(ids.length, "File")}`, "The files stay as they are. Those that were added automatically are also no longer monitored, so the next scan doesn't add them again.", "Remove", true)) return;
      toast(L`${plural((await api("queue/remove", "POST", { ids })).count, "file")} removed from the queue`);
      queuePicks.clear();
      await poll();
      render(true);
    }) }, "Remove"),
    h("button", { class: "btn plain", title: "Clear selection", "aria-label": "Clear selection", onclick: () => { queuePicks.clear(); update(); } }, icon("x"))];
  function update() {
    for (const b of boxes()) {
      b.checked = queuePicks.has(Number(b.value));
      b.closest("tr").classList.toggle("picked", b.checked);
    }
    const n = queuePicks.size;
    all.checked = n > 0 && n === q.ids.length;
    all.indeterminate = n > 0 && !all.checked;
    count.textContent = n ? L`${plural(n, "file")} selected` : tr("Drag files to change their order, or select some to move them together.");
    count.classList.toggle("dim", !n);
    actions.forEach((b) => (b.hidden = !n));
  }
  let last = null; // the box that was clicked before, for selecting a range with Shift
  const pick = (e) => {
    const list = boxes(), box = e.currentTarget, from = list.indexOf(last), to = list.indexOf(box);
    const range = e.shiftKey && from >= 0 ? list.slice(Math.min(from, to), Math.max(from, to) + 1) : [box];
    for (const b of range) queuePicks[box.checked ? "add" : "delete"](Number(b.value));
    last = box;
    update();
  };

  // ---- rows ----
  const key = (j) => (e) => {
    const tr = e.currentTarget.closest("tr"), up = e.key === "ArrowUp", down = e.key === "ArrowDown";
    const other = up ? tr.previousElementSibling : down ? tr.nextElementSibling : null;
    if (!other || queueBusy) return;
    e.preventDefault();
    const after = up ? other.previousElementSibling : other;
    send({ ids: [j.id], ...(after ? { after: Number(after.dataset.id) } : { to: "top" }) }, "", j.id).catch((x) => toast(x.message, true));
  };
  const row = (j) => {
    const tr = h("tr", { class: queuePicks.has(j.id) ? "picked" : "", "data-id": String(j.id) },
      h("td", { class: "gripcell" }, h("button", { type: "button", class: "grip", title: "Drag to reorder", "aria-label": L`${j.label}. Use the arrow keys to move it in the queue.`, onkeydown: key(j) }, icon("grip"))),
      h("td", { class: "markcell" }, h("input", { type: "checkbox", class: "pick", value: String(j.id), checked: queuePicks.has(j.id), "aria-label": L`Select ${j.label}`, onclick: pick })),
      h("td", {}, h("a", { href: `#/title/${j.title_id}`, class: "name", draggable: "false" }, txt(j.label)), h("div", { class: "path" }, j.path.split("/").pop())),
      h("td", {}, order(j.before), j.languages.length > 0 && h("div", { class: "help" }, L`Set to ${j.languages.map(langName).join(", ")}`)),
      h("td", { class: "nowrap" }, SOURCE[j.source]), h("td", { class: "num nowrap" }, bytes(j.size)),
      h("td", { class: "right" }, h("button", { class: "btn plain", "aria-label": L`Remove ${j.label}`, title: "Remove", onclick: act(() => cancel(j)) }, icon("x"))));
    tr.addEventListener("pointerdown", (e) => dragRow(e, tr, rows, send));
    return tr;
  };
  const list = q.items.length > 0 && [
    h("div", { class: "pickbar steady" }, count, actions),
    h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", { class: "gripcell" }), h("th", { class: "markcell" }, all), ["Up next", "Current order", "Added by", "Size", ""].map((x) => h("th", {}, x)))), rows)),
    endless(q, { path: "queue", params: p, box: rows, end: (x) => L`${plural(x.total, "file")} waiting`, draw: row })];
  update();
  return {
    queue: true, live: () => !queueBusy, onStatus: draw, nodes: [working, ...(list || [])],
    tools: [tool(status.paused ? "play" : "pause", status.paused ? "Resume" : "Pause Queue", async () => { await api("queue/pause", "POST", { paused: !status.paused }); if (!status.paused && status.current) toast("The current file finishes first", "info"); await poll(); render(true); })],
  };
}

// Drag a row with the mouse from anywhere on it, or by its grip on a touch screen. The other rows make room while it moves.
// Dragging a selected row takes all selected files along.
function dragRow(e, tr, rows, send) {
  if (e.button || queueBusy || e.target.closest("input, button:not(.grip)") || (e.pointerType !== "mouse" && !e.target.closest(".grip"))) return;
  const id = Number(tr.dataset.id), table = rows.closest("table"), startY = e.clientY, calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const before = [...rows.children];
  let y = startY, started = false, hold = 0, shift = 0, frame, group = [id], badge;
  const step = (x, way) => { do x = x[way]; while (x?.classList.contains("tucked")); return x; };
  const place = () => { // offsetTop ignores transforms, so rows that are still sliding don't confuse it
    const base = table.getBoundingClientRect().top, middle = y - hold + tr.offsetHeight / 2;
    const centre = (x) => base + x.offsetTop + x.offsetHeight / 2;
    const pass = (x, where) => {
      const from = x.offsetTop;
      tr[where](x); // the neighbour moves, never the dragged row: a touch would be lost
      if (!calm) x.animate([{ transform: `translateY(${from - x.offsetTop}px)` }, { transform: "none" }], { duration: 170, easing: "ease-out" });
    };
    for (let x; (x = step(tr, "previousElementSibling")) && middle < centre(x);) pass(x, "after");
    for (let x; (x = step(tr, "nextElementSibling")) && middle > centre(x);) pass(x, "before");
    shift += y - hold - tr.getBoundingClientRect().top; // where it is drawn now, to where the pointer wants it
    tr.style.transform = `translateY(${shift}px)`;
  };
  const tick = () => {
    if (!tr.isConnected) return finish(false); // the page changed
    const top = 150, bottom = innerHeight - 70;
    const speed = y < top ? (y - top) / 6 : y > bottom ? (y - bottom) / 6 : 0;
    if (speed) scrollBy(0, Math.max(-22, Math.min(22, speed)));
    place();
    frame = requestAnimationFrame(tick);
  };
  const move = (ev) => {
    if (ev.pointerId !== e.pointerId) return;
    y = ev.clientY;
    if (started || Math.abs(y - startY) < 5) return;
    started = queueBusy = true;
    if (queuePicks.has(id) && queuePicks.size > 1) {
      group = [...queuePicks];
      for (const x of rows.children) if (x !== tr && queuePicks.has(Number(x.dataset.id))) x.classList.add("tucked");
      tr.children[2].append(badge = h("span", { class: "label together" }, L`${group.length} files together`));
    }
    hold = Math.max(0, Math.min(tr.offsetHeight, startY - tr.getBoundingClientRect().top));
    if (group.length > 1) hold = tr.offsetHeight / 2; // the rows above were folded away
    tr.classList.add("dragging");
    document.body.classList.add("grabbing");
    tick();
  };
  const stop = (ev) => { if (ev.pointerId === e.pointerId) finish(ev.type === "pointerup"); };
  const escape = (ev) => { if (ev.key === "Escape" && started) { ev.preventDefault(); finish(false); } };
  const events = { pointermove: move, pointerup: stop, pointercancel: stop, keydown: escape };
  async function finish(keep) {
    cancelAnimationFrame(frame);
    for (const [name, fn] of Object.entries(events)) removeEventListener(name, fn);
    if (!started) return;
    const noClick = (ev) => { ev.preventDefault(); ev.stopPropagation(); }; // letting go over the title must not open it
    addEventListener("click", noClick, { capture: true, once: true });
    setTimeout(() => removeEventListener("click", noClick, { capture: true }), 50);
    document.body.classList.remove("grabbing");
    const prev = step(tr, "previousElementSibling"), moved = keep && (group.length > 1 || before.some((x, i) => x !== rows.children[i]));
    if (!keep) rows.replaceChildren(...before);
    else if (!calm) await tr.animate([{ transform: tr.style.transform }, { transform: "none" }], { duration: 140, easing: "ease-out" }).finished.catch(() => {});
    tr.style.transform = "";
    tr.classList.remove("dragging");
    const tidy = () => { badge?.remove(); rows.querySelectorAll(".tucked").forEach((x) => x.classList.remove("tucked")); };
    if (!moved) { tidy(); queueBusy = false; return; }
    if (group.length > 1) { // unfold around the row that was dragged, in the order they had
      tr.before(...before.filter((x) => queuePicks.has(Number(x.dataset.id)) && before.indexOf(x) < before.indexOf(tr)));
      tr.after(...before.filter((x) => queuePicks.has(Number(x.dataset.id)) && before.indexOf(x) > before.indexOf(tr)));
      tidy();
    }
    send({ ids: group, ...(prev ? { after: Number(prev.dataset.id) } : { to: "top" }) }).catch((x) => toast(x.message, true));
  }
  for (const [name, fn] of Object.entries(events)) addEventListener(name, fn);
}
