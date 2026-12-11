// Better Prompts page logic. Vanilla JS, no build step, no network beyond this server.
//
// SAFETY: questions, changes, audit rows, tell excerpts and rewrite reasons come from the
// model or the draft, so they are written with textContent only. innerHTML is used only for
// server-rendered HTML that the server has already escaped (the Markdown preview with raw
// HTML off, the diff, and each rewrite hunk's diff).
"use strict";

const $ = (sel) => document.querySelector(sel);
const el = (tag, props = {}, ...kids) => {
  const n = document.createElement(tag);
  Object.assign(n, props);
  for (const k of kids) n.append(k);
  return n;
};

const state = {
  sessionId: Number(document.body.dataset.session),
  revisions: [],
  latestId: null,
  current: null, // the revision payload being viewed
  tab: "rendered",
  busy: false,
  cancelling: false,
};

// ---------- HTTP ----------
async function api(method, url, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(url, opts);
  const data = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (!res.ok) throw Object.assign(new Error((data && data.detail) || `${res.status} ${res.statusText}`), { status: res.status });
  return data;
}

let statusTimer = null;
function say(msg, { error = false, sticky = false } = {}) {
  const s = $("#status");
  s.textContent = msg;
  s.classList.toggle("error", error);
  clearTimeout(statusTimer);
  if (!sticky && msg) statusTimer = setTimeout(() => (s.textContent = ""), error ? 9000 : 3500);
}

// ---------- formatting ----------
const fmtMs = (ms) => (ms == null ? "?" : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);
const fmtUsd = (v) => (v == null ? "n/a" : `$${v < 0.01 ? v.toFixed(4) : v.toFixed(3)}`);
const fmtTok = (n) => (n == null ? "?" : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

function passMeta(rev) {
  if (rev.kind === "restore") return `Restored from an earlier revision · no CLI call`;
  if (rev.kind === "rewrite") return `Rewrite for voice: the hunks you accepted · no CLI call here (the proposal's cost is in the Rewrite tab of the revision it rewrote)`;
  const parts = rev.calls.map((c) => {
    const u = c.usage || {};
    const inTok = (u.input_tokens || 0) + (u.cache_read_input_tokens || 0) + (u.cache_creation_input_tokens || 0);
    return `${c.kind} ${c.model}/${c.effort} · ${fmtMs(c.wall_ms)} · ${fmtUsd(c.cost_usd)} · ${fmtTok(inTok)} in / ${fmtTok(u.output_tokens)} out`;
  });
  const total = rev.cost_usd == null ? "" : ` · total ${fmtUsd(rev.cost_usd)} API-equivalent`;
  return `${rev.mode === "deep" ? "Deep" : "Fast"}: ${parts.join(" + ")}${total}`;
}

// ---------- guidance ----------
function readGuidance() {
  const f = $("#guidance-form");
  const g = {};
  for (const box of f.querySelectorAll("input[type=checkbox]")) g[box.name] = box.checked;
  g.free_text = f.elements.free_text.value;
  return g;
}
function writeGuidance(g) {
  const f = $("#guidance-form");
  for (const box of f.querySelectorAll("input[type=checkbox]")) if (box.name in g) box.checked = !!g[box.name];
  f.elements.free_text.value = g.free_text || "";
}
// "Fix spelling only" and "Regroup" contradict each other: checking one clears the other.
$("#guidance-form").addEventListener("change", (e) => {
  const other = { spelling_only: "regroup", regroup: "spelling_only" }[e.target.name];
  if (other && e.target.checked) $("#guidance-form").elements[other].checked = false;
});

// ---------- source ----------
const srcKey = () => `bp-unsent-source-${state.sessionId}`;
function updateCount() {
  const n = $("#source").value.length;
  $("#source-count").textContent = `${n.toLocaleString()} chars`;
}
$("#source").addEventListener("input", () => {
  updateCount();
  // Unsent edits survive a reload. The server copy is only written when a pass runs.
  localStorage.setItem(srcKey(), $("#source").value);
});
$("#mono").addEventListener("change", (e) => {
  $("#source").classList.toggle("mono", e.target.checked);
  localStorage.setItem("bp-mono", e.target.checked ? "1" : "");
});

// ---------- questions ----------
function renderQuestions(rev) {
  const box = $("#questions");
  box.replaceChildren();
  const qs = rev ? rev.questions : [];
  const open = qs.filter((q) => q.answer == null);
  $("#q-count").textContent = String(rev && rev.is_latest ? open.length : 0);
  if (!qs.length) {
    box.append(el("p", { className: "empty", textContent: "No open questions." }));
    return;
  }
  const editable = rev.is_latest;
  if (!editable) box.append(el("p", { className: "hint", textContent: "Questions of an older revision (read-only)." }));
  for (const q of qs) {
    const fs = el("fieldset", { className: "q", disabled: !editable });
    fs.dataset.qid = q.id;
    const legend = el("legend", { textContent: q.text });
    if (q.stakes === "high" && q.answer == null) legend.append(el("span", { className: "stakes", textContent: "needs your answer" }));
    fs.append(legend);
    if (q.why) fs.append(el("p", { className: "why", textContent: q.why }));
    const name = `q-${q.id}`;
    // Pre-select: the saved answer, else the default for low-stakes questions only.
    const chosen = q.answer ?? (q.stakes === "low" ? q.default : null);
    let matched = false;
    for (const opt of q.options) {
      const radio = el("input", { type: "radio", name, value: opt, checked: chosen === opt });
      matched ||= chosen === opt;
      fs.append(el("label", {}, radio, opt));
    }
    const otherRadio = el("input", { type: "radio", name, value: "__other__", checked: chosen != null && !matched });
    const otherText = el("input", { type: "text", placeholder: "Other…", value: chosen != null && !matched ? chosen : "" });
    otherText.addEventListener("input", () => (otherRadio.checked = true));
    fs.append(el("label", { className: "other" }, otherRadio, otherText));
    box.append(fs);
  }
}
function readAnswers() {
  const out = {};
  if (!state.current || !state.current.is_latest) return out;
  for (const fs of document.querySelectorAll("#questions fieldset.q")) {
    const picked = fs.querySelector("input[type=radio]:checked");
    if (!picked) continue; // unanswered: a high-stakes question is never guessed
    const value = picked.value === "__other__" ? fs.querySelector("input[type=text]").value.trim() : picked.value;
    if (value) out[fs.dataset.qid] = value;
  }
  return out;
}

// ---------- result ----------
function setTab(tab) {
  state.tab = tab;
  if (location.hash !== `#${tab}`) history.replaceState(null, "", `#${tab}`);
  for (const b of document.querySelectorAll(".tabs [data-tab]")) b.setAttribute("aria-selected", String(b.dataset.tab === tab));
  for (const p of document.querySelectorAll("[data-pane]")) p.hidden = p.dataset.pane !== tab;
  if (tab === "diff") loadDiff();
}
for (const b of document.querySelectorAll(".tabs [data-tab]")) b.addEventListener("click", () => setTab(b.dataset.tab));

// The Diff tab compares the shown revision with the source (default) or any other revision.
function renderDiffChoices(rev) {
  const sel = $("#diff-against");
  const keep = sel.value;
  const others = state.revisions.slice().reverse().filter((r) => r.id !== rev.id);
  sel.replaceChildren(
    el("option", { value: "", textContent: "Source" }),
    ...others.map((r) => el("option", { value: String(r.id), textContent: revLabel(r) })),
  );
  sel.value = others.some((r) => String(r.id) === keep) ? keep : "";
}
$("#diff-against").addEventListener("change", loadDiff);

async function loadDiff() {
  const rev = state.current;
  const pane = $("#diff");
  const body = $("#diff-body");
  if (!rev) return;
  const against = $("#diff-against").value;
  const key = `${rev.id}:${against}`;
  if (pane.dataset.key === key) return;
  pane.dataset.key = key;
  body.textContent = "Computing diff…";
  try {
    const d = await api("GET", `/api/revisions/${rev.id}/diff${against ? `?against=${against}` : ""}`);
    if (pane.dataset.key !== key) return; // a newer choice was made meanwhile
    body.innerHTML = d.html; // escaped server-side
    const from = d.from.kind === "source" ? "Source" : `Revision ${d.from.number}`;
    body.prepend(
      el("p", {
        className: "diff-stats",
        textContent: `${from} → revision ${rev.number}: ${d.stats.deleted_words} words removed (struck through), ${d.stats.inserted_words} added. Check every removal.`,
      }),
    );
  } catch (e) {
    pane.dataset.key = "";
    body.textContent = `Diff failed: ${e.message}`;
  }
}

function renderAudit(rev) {
  const tabBtn = document.querySelector('[data-tab="audit"]');
  const pane = $("#audit");
  pane.replaceChildren();
  const has = rev && (rev.audit || rev.audit_error);
  tabBtn.hidden = !has;
  if (!has) {
    if (state.tab === "audit") setTab("rendered");
    return;
  }
  if (rev.audit_error) {
    pane.append(el("p", { className: "error", textContent: `The faithfulness check failed: ${rev.audit_error}` }));
    tabBtn.textContent = "Audit (failed)";
    return;
  }
  const items = rev.audit.items;
  const n = (s) => items.filter((i) => i.status === s).length;
  tabBtn.textContent = n("missing") ? `Audit (${n("missing")} missing)` : "Audit";
  pane.append(
    el("p", { className: "diff-stats", textContent: `${items.length} checked · ${n("kept")} kept · ${n("changed")} changed · ${n("missing")} missing. ${rev.audit.summary || ""}` }),
  );
  const table = el("table", { className: "audit-table" });
  table.append(el("tr", {}, el("th", { textContent: "Status" }), el("th", { textContent: "Kind" }), el("th", { textContent: "In the source" }), el("th", { textContent: "In the draft / note" })));
  const order = { missing: 0, changed: 1, kept: 2 };
  for (const it of [...items].sort((a, b) => order[a.status] - order[b.status])) {
    const inDraft = el("td");
    if (it.draft_excerpt) inDraft.append(el("div", { className: "excerpt", textContent: it.draft_excerpt }));
    if (it.note) inDraft.append(el("div", { className: "note", textContent: it.note }));
    table.append(
      el("tr", {},
        el("td", {}, el("span", { className: `status ${it.status}`, textContent: it.status })),
        el("td", { textContent: it.kind }),
        el("td", {}, el("div", { className: "excerpt", textContent: it.source_excerpt })),
        inDraft),
    );
  }
  pane.append(table);
}

// ---------- style tells (flag only) ----------
function renderTells(rev) {
  const tells = rev.tells || [];
  $("#tells").replaceChildren(
    ...tells.map((t) =>
      el("li", {},
        el("span", { className: "loc", textContent: `line ${t.line}, col ${t.col}` }),
        " · ",
        el("strong", { textContent: t.label }),
        " · ",
        el("q", { textContent: t.excerpt }),
        el("div", { className: "why", textContent: t.why })),
    ),
  );
  $("#t-count").textContent = String(tells.length);
  $("#tells-panel").hidden = !tells.length;
  // Open on wide screens until a rewrite exists; then the review matters more than the list.
  $("#tells-panel").open = window.matchMedia("(min-width: 901px)").matches && !rev.rewrite;
  $("#voice-form").hidden = !rev.is_latest; // only the latest draft can be rewritten
}

// ---------- the voice rewrite: review hunk by hunk ----------
const revisionNumber = (id) => (state.revisions.find((r) => r.id === id) || {}).number ?? "?";

function updateApply() {
  const btn = $("#apply-rewrite");
  if (!btn) return;
  const n = document.querySelectorAll("#rewrite-pane input[data-hunk]:checked").length;
  btn.textContent = `Apply accepted (${n})`;
  btn.disabled = state.busy || n === 0;
}

function renderRewrite(rev) {
  const tabBtn = document.querySelector('[data-tab="rewrite"]');
  const pane = $("#rewrite-pane");
  pane.replaceChildren();
  const rw = rev.rewrite;
  tabBtn.hidden = !rw;
  if (!rw) {
    if (state.tab === "rewrite") setTab("rendered");
    return;
  }
  const blocked = rw.hunks.filter((h) => h.blocked.length).length;
  const allowed = rw.hunks.length - blocked;
  const applied = rw.applied;
  const accepted = new Set(applied ? applied.accepted : []);
  const editable = !applied && rev.is_latest;
  tabBtn.textContent = editable && allowed ? `Rewrite (${allowed} to review)` : "Rewrite";

  const calls = rw.calls.map((c) => `${c.kind} ${c.model}/${c.effort} · ${fmtMs(c.wall_ms)} · ${fmtUsd(c.cost_usd)}`).join(" + ");
  pane.append(
    el("p", {
      className: "diff-stats",
      textContent: `Rewrite for voice (${rw.mode === "deep" ? "with the Deep check" : "Fast"}): ${rw.hunks.length} changed hunks, ${blocked} blocked by the meaning check · ${calls}`,
    }),
  );
  if (rw.audit_error) pane.append(el("p", { className: "error", textContent: `The meaning audit failed: ${rw.audit_error}. The deterministic checks still apply.` }));
  else if (rw.audit && rw.audit.summary) pane.append(el("p", { className: "hint", textContent: `Audit: ${rw.audit.summary}` }));
  if (applied) pane.append(el("p", { className: "applied", textContent: `Applied as revision ${revisionNumber(applied.revision_id)} (accepted: ${applied.accepted.join(", ")}).` }));
  else if (!rev.is_latest) pane.append(el("p", { className: "hint", textContent: "Not applied. A newer revision exists, so this proposal is read-only." }));
  if (!rw.hunks.length) pane.append(el("p", { className: "empty", textContent: "The rewrite changed nothing." }));

  for (const h of rw.hunks) {
    const isBlocked = h.blocked.length > 0;
    const head = el("header", {}, el("strong", { textContent: `Hunk ${h.id}` }));
    if (isBlocked) head.append(el("span", { className: "status missing", textContent: "blocked" }));
    else if (applied) {
      const ok = accepted.has(h.id);
      head.append(el("span", { className: `status ${ok ? "kept" : "changed"}`, textContent: ok ? "accepted" : "rejected" }));
    } else if (editable) {
      const box = el("input", { type: "checkbox" });
      box.dataset.hunk = String(h.id);
      box.addEventListener("change", updateApply);
      head.append(el("label", { className: "accept" }, box, "Accept"));
    }
    const diff = el("div", { className: "hunk-diff" });
    diff.innerHTML = h.diff_html; // escaped server-side
    const card = el("article", { className: isBlocked ? "hunk blocked" : "hunk" }, head, diff);
    if (isBlocked) {
      card.append(el("ul", { className: "reasons" }, ...h.blocked.map((r) => el("li", {}, el("strong", { textContent: r.check }), `: ${r.why}`))));
    } else if (h.audit) {
      card.append(el("p", { className: "hint", textContent: `Audit: ${h.audit}` }));
    }
    pane.append(card);
  }

  if (editable && allowed) {
    const all = el("button", { type: "button", className: "ghost", textContent: "Accept all allowed" });
    all.addEventListener("click", () => {
      for (const b of pane.querySelectorAll("input[data-hunk]")) b.checked = true;
      updateApply();
    });
    const apply = el("button", { type: "button", id: "apply-rewrite", textContent: "Apply accepted (0)", disabled: true });
    apply.addEventListener("click", () => applyRewrite(rw.id));
    pane.append(el("div", { className: "apply-bar" }, all, apply, el("span", { className: "hint", textContent: "Only accepted hunks go into the new revision. Nothing is accepted until you tick it." })));
  }
}

async function applyRewrite(rewriteId) {
  if (state.busy) return;
  const ids = [...document.querySelectorAll("#rewrite-pane input[data-hunk]:checked")].map((b) => Number(b.dataset.hunk));
  try {
    const rev = await api("POST", `/api/rewrites/${rewriteId}/apply`, { accepted: ids });
    state.revisions.push({ id: rev.id, number: rev.number, kind: rev.kind, mode: rev.mode, instruction: rev.instruction });
    state.latestId = rev.id;
    renderRevisionList();
    renderRevision(rev);
    setTab("rendered");
    say(`Revision ${rev.number} ready, with ${ids.length} accepted hunk${ids.length === 1 ? "" : "s"}.`);
  } catch (e) {
    say(e.message, { error: true });
  }
}

$("#voice-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (state.busy || !state.current) return;
  const deep = $("#rewrite-deep").checked;
  setBusy(true, deep ? "Rewrite for voice, then the meaning audit" : "Rewrite for voice");
  try {
    await api("POST", `/api/revisions/${state.current.id}/rewrites`, { mode: deep ? "deep" : "fast", instruction: $("#voice-note").value });
    const rev = await api("GET", `/api/revisions/${state.current.id}`);
    setBusy(false);
    renderRevision(rev);
    setTab("rewrite");
    say("Rewrite ready: review each hunk.");
  } catch (err) {
    runFailed(err);
  }
});

function renderRevision(rev) {
  state.current = rev;
  $("#rendered").innerHTML = rev.html; // escaped server-side (raw HTML disabled)
  $("#raw").textContent = rev.draft;
  $("#diff").dataset.key = "";
  renderDiffChoices(rev);
  $("#pass-meta").textContent = passMeta(rev);
  $("#restore").hidden = rev.is_latest;
  $("#revisions").value = String(rev.id);

  const ch = $("#changes");
  ch.replaceChildren(...rev.changes.map((c) => el("li", { textContent: c })));
  $("#c-count").textContent = String(rev.changes.length);
  $("#changes-panel").hidden = !rev.changes.length;
  // Open on wide screens; on narrow ones it would push the result far down the page.
  $("#changes-panel").open = window.matchMedia("(min-width: 901px)").matches;

  const f = $("#findings");
  f.replaceChildren(...rev.local_findings.map((x) => el("li", { textContent: `${x.kind}: ${x.excerpt}` })));
  $("#f-count").textContent = String(rev.local_findings.length);
  $("#findings-panel").hidden = !rev.local_findings.length;

  renderQuestions(rev);
  renderAudit(rev);
  renderTells(rev);
  renderRewrite(rev);
  if (state.tab === "diff") loadDiff();
}

function revLabel(r) {
  const what = r.kind === "restore" ? "restored" : r.kind === "rewrite" ? "voice" : r.mode === "deep" ? "deep" : "fast";
  const note = r.instruction ? ` · ${r.instruction.slice(0, 40)}` : "";
  return `r${r.number} · ${what}${note}`;
}

function renderRevisionList() {
  const sel = $("#revisions");
  sel.replaceChildren(
    ...state.revisions
      .slice()
      .reverse()
      .map((r) => el("option", { value: String(r.id), textContent: revLabel(r) })),
  );
  sel.disabled = !state.revisions.length;
}

async function showRevision(id) {
  try {
    renderRevision(await api("GET", `/api/revisions/${id}`));
  } catch (e) {
    say(e.message, { error: true });
  }
}
$("#revisions").addEventListener("change", (e) => showRevision(e.target.value));

// ---------- cancelled runs ----------
function renderCancellations(list) {
  const note = $("#cancelled-note");
  note.hidden = !list.length;
  if (!list.length) return;
  const last = list[list.length - 1];
  const what = last.kind === "rewrite" ? "voice rewrite" : `${last.mode === "deep" ? "Deep" : "Fast"} pass`;
  const pids = last.killed_pids.length ? `PID ${last.killed_pids.join(", ")} stopped` : "stopped before its CLI call started";
  const paid = last.cost_usd ? ` · ${fmtUsd(last.cost_usd)} spent on calls that had finished` : "";
  note.textContent = `Cancelled runs in this session: ${list.length}. Latest: ${what} after ${fmtMs(last.wall_ms)}, ${pids}; nothing from it was kept${paid}.`;
}
async function refreshCancellations() {
  try {
    renderCancellations((await api("GET", `/api/sessions/${state.sessionId}`)).cancellations);
  } catch {
    /* the note is informational; the status line already said what happened */
  }
}

// A failed run: a cancel is news, not an error.
function runFailed(e) {
  setBusy(false);
  if (e.status === 409 && state.cancelling) {
    say(e.message);
    refreshCancellations();
  } else say(e.message, { error: true });
}

$("#cancel").addEventListener("click", async () => {
  if (!state.busy || state.cancelling) return;
  state.cancelling = true;
  $("#cancel").disabled = true;
  try {
    await api("POST", `/api/sessions/${state.sessionId}/cancel`, {});
  } catch (e) {
    say(e.message, { error: true }); // e.g. it finished just before the click
  }
});

// ---------- session ----------
async function loadSession() {
  const s = await api("GET", `/api/sessions/${state.sessionId}`);
  state.title = s.title;
  renderCancellations(s.cancellations);
  state.revisions = s.revisions;
  state.latestId = s.latest_revision_id;
  const unsent = localStorage.getItem(srcKey());
  $("#source").value = unsent ?? s.source;
  updateCount();
  writeGuidance(s.guidance);
  renderRevisionList();
  if (s.latest_revision_id) await showRevision(s.latest_revision_id);
}

$("#session-select").addEventListener("change", (e) => (location.href = `/?session=${e.target.value}`));

// ---------- session menu: rename, delete (after a confirm step), restore ----------
const fmtWhen = (iso) => new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

async function fillSessionMenu() {
  $("#delete-confirm").hidden = true;
  $("#delete-session").hidden = false;
  try {
    const [s, deleted] = await Promise.all([
      api("GET", `/api/sessions/${state.sessionId}`),
      api("GET", "/api/deleted-sessions"),
    ]);
    state.title = s.title;
    $("#session-title").value = s.custom_title || "";
    $("#session-title").placeholder = s.auto_title;
    $("#deleted-box").hidden = !deleted.length;
    $("#deleted-list").replaceChildren(
      ...deleted.map((d) => {
        const btn = el("button", { type: "button", className: "ghost", textContent: "Restore" });
        btn.addEventListener("click", () => restoreSession(d.id));
        return el("li", {},
          el("span", { textContent: `#${d.id} · ${d.title}` }),
          el("span", { className: "hint", textContent: ` · deleted ${fmtWhen(d.deleted_at)}, restorable until ${fmtWhen(d.restorable_until)}` }),
          btn);
      }),
    );
  } catch (e) {
    say(e.message, { error: true });
  }
}
$("#session-menu").addEventListener("toggle", (e) => e.target.open && fillSessionMenu());

$("#rename-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const s = await api("PATCH", `/api/sessions/${state.sessionId}`, { title: $("#session-title").value });
    state.title = s.title;
    const opt = $(`#session-select option[value="${state.sessionId}"]`);
    if (opt) opt.textContent = `#${s.id} · ${s.title}`;
    say(s.named ? `Renamed to “${s.title}”.` : "Name cleared: the first source line names the session.");
  } catch (err) {
    say(err.message, { error: true });
  }
});

$("#delete-session").addEventListener("click", () => {
  $("#delete-question").textContent =
    `Delete “${state.title}”? It leaves the session list. You can restore it from this menu for 7 days.`;
  $("#delete-confirm").hidden = false;
  $("#delete-session").hidden = true;
  $("#delete-cancel").focus();
});
$("#delete-cancel").addEventListener("click", () => {
  $("#delete-confirm").hidden = true;
  $("#delete-session").hidden = false;
});
$("#delete-yes").addEventListener("click", async () => {
  try {
    await api("DELETE", `/api/sessions/${state.sessionId}`, { confirm: true });
    localStorage.removeItem(srcKey());
    const rest = await api("GET", "/api/sessions");
    location.href = rest.length ? `/?session=${rest[0].id}` : "/";
  } catch (err) {
    say(err.message, { error: true });
  }
});

async function restoreSession(id) {
  try {
    await api("POST", `/api/sessions/${id}/restore`, {});
    location.href = `/?session=${id}`;
  } catch (err) {
    say(err.message, { error: true });
  }
}
$("#new-session").addEventListener("click", async () => {
  const s = await api("POST", "/api/sessions", {});
  location.href = `/?session=${s.id}`;
});

// ---------- passes ----------
function setBusy(on, label) {
  state.busy = on;
  state.cancelling = on ? false : state.cancelling;
  for (const id of ["#send", "#deep", "#restore", "#rewrite"]) $(id).disabled = on;
  $("#cancel").hidden = !on;
  $("#cancel").disabled = false;
  updateApply();
  if (!on) return say("");
  const t0 = Date.now();
  const tick = () => state.busy && (say(`${label}… ${Math.round((Date.now() - t0) / 1000)} s`, { sticky: true }), setTimeout(tick, 1000));
  tick();
}

async function runPass(mode) {
  if (state.busy) return;
  const source = $("#source").value;
  if (!source.trim()) return say("Paste the source text first.", { error: true });
  setBusy(true, mode === "deep" ? "Deep audit: rewriting, then checking faithfulness" : "Fast pass");
  try {
    const rev = await api("POST", `/api/sessions/${state.sessionId}/passes`, {
      source,
      guidance: readGuidance(),
      instruction: $("#chat").value,
      mode,
      answers: readAnswers(),
    });
    localStorage.removeItem(srcKey());
    $("#chat").value = "";
    state.revisions.push({ id: rev.id, number: rev.number, kind: rev.kind, mode: rev.mode, instruction: rev.instruction });
    state.latestId = rev.id;
    renderRevisionList();
    renderRevision(rev);
    setBusy(false);
    say(`Revision ${rev.number} ready.`);
  } catch (e) {
    runFailed(e);
  }
}
$("#chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  runPass("fast");
});
$("#deep").addEventListener("click", () => runPass("deep"));
$("#source").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) runPass("fast");
});

$("#restore").addEventListener("click", async () => {
  if (!state.current || state.busy) return;
  try {
    const rev = await api("POST", `/api/revisions/${state.current.id}/restore`, {});
    state.revisions.push({ id: rev.id, number: rev.number, kind: rev.kind, mode: rev.mode, instruction: "" });
    renderRevisionList();
    renderRevision(rev);
    say(`Restored as revision ${rev.number}.`);
  } catch (e) {
    say(e.message, { error: true });
  }
});

// ---------- copy / export ----------
$("#copy").addEventListener("click", async () => {
  if (!state.current) return say("Nothing to copy yet.");
  try {
    await navigator.clipboard.writeText(state.current.draft);
  } catch {
    const t = el("textarea", { value: state.current.draft });
    document.body.append(t);
    t.select();
    document.execCommand("copy");
    t.remove();
  }
  say(`Copied revision ${state.current.number} as Markdown.`);
});
$("#export").addEventListener("click", () => {
  if (!state.current) return say("Nothing to export yet.");
  location.href = `/api/revisions/${state.current.id}/export`;
});

// ---------- settings ----------
$("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target).entries());
  try {
    await api("PUT", "/api/settings", body);
    $("#settings-menu").open = false;
    say("Settings saved.");
  } catch (err) {
    say(err.message, { error: true });
  }
});

// ---------- start ----------
if (localStorage.getItem("bp-mono")) {
  $("#mono").checked = true;
  $("#source").classList.add("mono");
}
// A URL hash (#raw, #diff, #audit) opens that tab once the revision is loaded.
function tabFromHash() {
  const btn = document.querySelector(`.tabs [data-tab="${location.hash.slice(1)}"]`);
  if (btn && !btn.hidden) setTab(btn.dataset.tab);
}
window.addEventListener("hashchange", tabFromHash);
loadSession()
  .then(tabFromHash)
  .catch((e) => say(e.message, { error: true }));
