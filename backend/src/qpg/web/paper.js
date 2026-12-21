// The paper editor, shared by a teacher's review link and the admin dashboard.
// The paper is drawn as it prints; tapping the header, a section or a question opens a
// sheet to change it. Every change is saved as a new version of the paper's PDFs.
// A paper is reached at `base`: GET base -> paper; POST base/<action> -> paper.

const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Same markup as the PDF: x^{2} / x^2 -> superscript, H_{2} / H_2 -> subscript.
// A run of underscores is a blank to fill in, not a subscript.
function fmt(text) {
  return esc(text).split(/(_{2,})/).map(seg => /^_{2,}$/.test(seg) ? seg : seg
    .replace(/\^\{([^}]*)\}|\^(-?\w)/g, (_, a, b) => `<sup>${a ?? b}</sup>`)
    .replace(/_\{([^}]*)\}|_(\w)/g, (_, a, b) => `<sub>${a ?? b}</sub>`)).join("");
}

const num = x => (x == null ? "" : String(Math.round(+x * 100) / 100));

function busy(on, text = "Updating the paper…") {
  let el = $("#busy");
  if (!el) { el = document.createElement("div"); el.id = "busy"; document.body.appendChild(el); }
  el.innerHTML = `<div class="spin"></div><div>${esc(text)}</div>`;
  el.classList.toggle("on", on);
}

let toastTimer;
function toast(msg, bad = false) {
  let el = $("#toast");
  if (!el) { el = document.createElement("div"); el.id = "toast"; document.body.appendChild(el); }
  el.textContent = msg;
  el.className = bad ? "bad" : "";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), bad ? 6000 : 2500);
}

async function api(url, opts = {}) {
  const r = await fetch(url, { credentials: "same-origin", ...opts });
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch {}
    const err = new Error(typeof msg === "string" ? msg : "Something went wrong. Please try again.");
    err.status = r.status;
    throw err;
  }
  return r.json();
}
const postJSON = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

// ---- bottom sheet (a centred dialog on wide screens) ----
function openSheet(title, html) {
  closeSheet();
  const back = document.createElement("div");
  back.className = "sheet-back";
  back.innerHTML = `<div class="sheet" role="dialog" aria-label="${esc(title)}">
    <div class="grab"></div>
    <div class="sheet-head"><h2>${esc(title)}</h2><button class="ghost" data-close aria-label="Close">✕</button></div>
    <div class="sheet-body">${html}</div></div>`;
  back.addEventListener("click", e => { if (e.target === back || e.target.closest("[data-close]")) closeSheet(); });
  document.body.appendChild(back);
  document.body.style.overflow = "hidden";
  return $(".sheet-body", back);
}
function closeSheet() {
  $$(".sheet-back").forEach(el => el.remove());
  document.body.style.overflow = "";
}
document.addEventListener("keydown", e => { if (e.key === "Escape") closeSheet(); });

// − value +
function stepper(name, value, min, max, step = 1, shown = value) {
  return `<div class="stepper" data-stepper="${name}" data-min="${min}" data-max="${max}" data-step="${step}" data-value="${value}">
    <button type="button" data-d="-1" aria-label="less">−</button><output>${esc(shown)}</output>
    <button type="button" data-d="1" aria-label="more">+</button></div>`;
}
function wireSteppers(root, onChange) {
  $$("[data-stepper]", root).forEach(el => {
    el.addEventListener("click", e => {
      const b = e.target.closest("button[data-d]");
      if (!b) return;
      const v = Math.round((+el.dataset.value + +el.dataset.step * +b.dataset.d) * 100) / 100;
      if (v < +el.dataset.min || v > +el.dataset.max) return;
      el.dataset.value = v;
      $("output", el).textContent = num(v);
      onChange?.(el.dataset.stepper, v, el);
    });
  });
}
const val = (root, name) => +$(`[data-stepper="${name}"]`, root).dataset.value;

const LABELS = ["(a)", "(b)", "(c)", "(d)", "(e)", "(f)"];
const RTL_LABELS = ["(الف)", "(ب)", "(ج)", "(د)", "(ہ)", "(و)"];
const TYPE_NAMES = { mcq: "MCQs", short: "Short questions", long: "Long questions" };
const DEFAULT_MARKS = { mcq: 1, short: 4, long: 8 };
const COMPULSORY = { en: "(Compulsory)", ur: "(لازمی)", sd: "(لازمي)" };

function questionHTML(q, compulsory = "") {
  const labels = q.dir === "rtl" ? RTL_LABELS : LABELS;
  const opts = q.options?.length
    ? `<div class="opts">${q.options.map((o, i) => `<div>${labels[i] || ""} ${fmt(o)}</div>`).join("")}</div>` : "";
  const parts = q.parts?.length
    ? q.parts.map(p => `<div class="p-part"><span>${esc(p.label)}</span><span>${fmt(p.text)}</span></div>`).join("") : "";
  const fig = q.image ? `<img src="${esc(q.image)}" alt="figure" loading="lazy">` : "";
  const must = compulsory ? `<span class="must">${esc(compulsory)}</span> ` : "";
  return `<div class="stem" dir="${esc(q.dir || "ltr")}">${must}${fmt(q.stem)}</div>${parts}${opts}${fig}`;
}

function chapterLine(q) {
  const years = q.years_appeared?.length ? ` · in exams ${q.years_appeared.join(", ")}` : "";
  return `${q.chapter === 0 ? "General" : "Chapter " + q.chapter}${q.chapter_title ? ": " + esc(q.chapter_title) : ""}${years}`;
}

class PaperView {
  // opts: canApprove; menu: [{label, run(view)}] extra buttons in "More"; onChange(paper)
  constructor(root, base, opts = {}) {
    this.root = root; this.base = base; this.opts = { canApprove: true, menu: [], ...opts };
  }

  async load() {
    this.paper = await api(this.base);
    this.render();
    return this.paper;
  }

  get bp() { return this.paper.blueprint; }
  get locked() { return this.paper.status === "approved"; }

  async act(path, body, text, done = "Saved") {
    busy(true, text);
    try {
      this.paper = body instanceof FormData
        ? await api(this.base + path, { method: "POST", body })
        : await postJSON(this.base + path, body);
      closeSheet();
      this.render();
      this.opts.onChange?.(this.paper);
      toast(done);
    } catch (e) {
      toast(e.message, true);
    } finally {
      busy(false);
    }
  }

  // ---------- drawing ----------
  render() {
    const p = this.paper, h = this.bp.header, head = p.head, lang = this.bp.language || "en";
    const title = `${esc(h.class)} ${esc(h.subject)}${h.module ? " · Module " + esc(h.module) : ""}`;
    const notes = (p.notes || []).map(n => `<div class="banner warn">${esc(friendly(n))}</div>`).join("");
    const tap = this.locked ? "" : "tap";
    const editMark = this.locked ? "" : `<span class="edit-mark">Edit</span>`;

    this.root.innerHTML = `
      <div class="row spread"><h1>${title}</h1>
        <span class="chip ${this.locked ? "ok" : "warn"}">${this.locked ? "Approved" : "Draft"}</span></div>
      ${this.locked ? `<div class="banner ok">Approved and locked. The final PDFs are saved.</div>`
        : `<p class="muted">Tap any part of the paper to change it.</p>`}
      ${notes}
      <div class="paper" dir="${p.dir}" lang="${esc(lang)}">
        <div class="p-head ${tap}" data-edit="header">${editMark}
          <div class="inst">${esc(h.institute || "LIFE EDUCATION CENTRE")}</div>
          ${head.module ? `<div class="line">${esc(head.module)}</div>` : ""}
          <div class="line">${esc(head.klass)}</div>
          <div class="meta"><span>${esc(head.marks)}</span><span>${esc(head.time)}</span></div>
        </div>
        ${p.sections.map((s, si) => `
          <div class="p-sec">
            <div class="p-sec-head ${tap}" data-edit="section" data-si="${si}">${editMark}
              <div class="t">${esc(s.title)}</div>
              ${s.instruction ? `<div class="i">${esc(s.instruction)}</div>` : ""}
            </div>
            ${s.items.map(it => this.itemHTML(s, si, it, tap, COMPULSORY[lang] || COMPULSORY.en)).join("")}
          </div>`).join("")}
        ${this.locked ? "" : `<button class="add-sec" data-edit="add">+ Add a section</button>`}
      </div>
      <div class="bar"><div class="in">
        <div class="sum">${this.summary()}</div>
        <button data-edit="more">More</button>
        <button data-edit="pdf">PDF</button>
        ${this.locked || !this.opts.canApprove ? "" : `<button class="ok" data-edit="approve">Approve</button>`}
      </div></div>`;

    this.root.onclick = e => {
      const t = e.target.closest("[data-edit]");
      if (!t || !this.root.contains(t)) return;
      const what = t.dataset.edit;
      if (what === "pdf") return this.pdfSheet();
      if (what === "more") return this.moreSheet();
      if (this.locked) return;
      if (what === "header") this.headerSheet();
      else if (what === "section") this.sectionSheet(+t.dataset.si);
      else if (what === "add") this.sectionSheet(-1);
      else if (what === "question") this.questionSheet(+t.dataset.si, t.dataset.qid);
      else if (what === "approve") this.approveSheet();
    };
  }

  itemHTML(s, si, it, tap, compulsoryWord) {
    const must = it.compulsory ? compulsoryWord : "";
    if (s.spec.parts === 1) {
      const q = it.questions[0];
      return `<div class="p-q ${tap}" data-edit="question" data-si="${si}" data-qid="${esc(q.id)}">
        <span class="n">${esc(it.number)}</span><div class="b">${questionHTML(q, must)}</div></div>`;
    }
    const labels = this.paper.dir === "rtl" ? RTL_LABELS : LABELS;
    return `<div class="p-q"><span class="n">${esc(it.number)}</span><div class="b">
      ${must ? `<div class="must">${esc(must)}</div>` : ""}
      ${it.questions.map((q, k) => `<div class="p-part ${tap}" data-edit="question" data-si="${si}" data-qid="${esc(q.id)}">
        <span>${labels[k]}</span><div class="b">${questionHTML(q)}</div></div>`).join("")}</div></div>`;
  }

  summary() {
    const p = this.paper, v = p.latest;
    const marks = p.marks_sum === p.total_marks ? `<b>${num(p.total_marks)} marks</b> ✓`
      : `<b style="color:var(--bad)">Sections add up to ${num(p.marks_sum)}, not ${num(p.total_marks)}</b>`;
    const pages = v.overflow ? `<span style="color:var(--bad)">too long for ${this.bp.target_pages} pages</span>`
      : `${v.pages} page${v.pages > 1 ? "s" : ""}`;
    return `${marks}<br><span class="muted">${pages}</span>`;
  }

  // ---------- header: pages, module, time, total, chapters ----------
  headerSheet() {
    const h = this.bp.header, names = this.paper.chapter_names || {};
    const chs = Object.keys(names).map(Number).sort((a, b) => a - b);
    const chosen = new Set(this.bp.chapters || chs.filter(c => c !== 0));
    const own = h.total_marks != null;
    const body = openSheet("Paper details", `
      <div class="field-row"><span class="what">Pages</span>${stepper("pages", this.bp.target_pages, 1, 4)}</div>
      <label class="field">Module</label><input id="h-module" value="${esc(h.module ?? "")}">
      <label class="field">Time</label><input id="h-time" value="${esc(h.time ?? "")}">
      <label class="check"><input type="checkbox" id="h-own-total" ${own ? "checked" : ""}>
        <span>Print a different total <span class="muted">(now the sections' sum: ${num(this.paper.marks_sum)})</span></span></label>
      <input id="h-total" type="number" inputmode="decimal" value="${esc(own ? h.total_marks : this.paper.marks_sum)}" ${own ? "" : "disabled"}>
      <label class="field">Chapters</label>
      <div class="row"><button type="button" id="h-all">All</button><button type="button" id="h-none">None</button></div>
      <div id="h-chs">${chs.map(c => `<label class="check"><input type="checkbox" value="${c}" ${chosen.has(c) ? "checked" : ""}>
        <span>${c === 0 ? "General (essays, letters, not from a lesson)" : c + ". " + esc(names[c] || "")}</span></label>`).join("")}</div>
      <p class="muted small">New chapters are used for questions added from now on. To refresh one, tap it and choose "Change question".</p>
      <button class="primary block big" id="h-save" style="margin-top:12px">Save</button>`);
    wireSteppers(body);
    $("#h-own-total", body).onchange = e => { $("#h-total", body).disabled = !e.target.checked; };
    $("#h-all", body).onclick = () => $$("#h-chs input", body).forEach(i => (i.checked = true));
    $("#h-none", body).onclick = () => $$("#h-chs input", body).forEach(i => (i.checked = false));
    $("#h-save", body).onclick = () => {
      const chapters = $$("#h-chs input:checked", body).map(i => +i.value);
      this.act("/layout", {
        header: { module: $("#h-module", body).value.trim() || null, time: $("#h-time", body).value.trim() || null,
                  total_marks: $("#h-own-total", body).checked ? +$("#h-total", body).value : null },
        target_pages: val(body, "pages"),
        chapters: chapters.length ? chapters : null,
      }, "Saving…");
    };
  }

  // ---------- a section: how many, attempt, marks, parts, wording ----------
  sectionSheet(si) {
    const isNew = si < 0, sec = isNew ? null : this.paper.sections[si];
    const s = isNew ? { type: "short", count: 5, attempt: null, parts: 1, form: "any", source: "chapters" } : sec.spec;
    const marks = isNew ? DEFAULT_MARKS.short : sec.marks_each, attempt = Math.min(s.attempt ?? s.count, s.count);
    const ownInstr = s.instruction != null;
    const many = this.paper.sections.length > 1;
    const body = openSheet(isNew ? "New section" : "Section", `
      ${isNew ? `<label class="field">Kind of questions</label>
        <div class="choices" id="s-type">${Object.entries(TYPE_NAMES).map(([k, t]) =>
          `<button type="button" data-type="${k}" class="${k === s.type ? "on" : ""}">${t}</button>`).join("")}</div>` : ""}
      <div class="field-row"><span class="what">Questions on the paper</span>${stepper("count", s.count, 1, 60)}</div>
      <div class="field-row"><span class="what">Students answer<div class="hint">"Attempt any …"</div></span>
        ${stepper("attempt", attempt, 1, s.count, 1, attempt >= s.count ? "all" : attempt)}</div>
      <div class="field-row"><span class="what">Marks for each</span>${stepper("marks", marks, 0.5, 50, 0.5, num(marks))}</div>
      <div class="field-row"><span class="what">Parts in each question<div class="hint">2 = each has (a) and (b)</div></span>
        ${stepper("parts", s.parts || 1, 1, 6)}</div>
      <div class="banner info" id="s-sum"></div>
      <label class="field">Name in the title</label>
      <input id="s-name" value="${esc(s.name || "")}" placeholder="${esc(TYPE_NAMES[s.type])}" dir="auto">
      <label class="check"><input type="checkbox" id="s-own" ${ownInstr ? "checked" : ""}><span>Write my own instruction
        <span class="muted small" style="display:block">Otherwise it is written for you from the numbers above.</span></span></label>
      <textarea id="s-instr" dir="auto" class="${ownInstr ? "" : "hidden"}">${esc(ownInstr ? s.instruction : (sec?.auto_instruction || ""))}</textarea>
      <details class="more"><summary>More options</summary>
        ${isNew ? "" : `<label class="field">Kind of questions</label>
        <select id="s-kind">${Object.entries(TYPE_NAMES).map(([k, t]) => `<option value="${k}" ${k === s.type ? "selected" : ""}>${t}</option>`).join("")}</select>`}
        <label class="field">Questions come from</label>
        <select id="s-source">
          <option value="chapters" ${s.source === "chapters" ? "selected" : ""}>The paper's chapters</option>
          <option value="general" ${s.source === "general" ? "selected" : ""}>General (essays, letters, not from a lesson)</option>
          <option value="all" ${s.source === "all" ? "selected" : ""}>Every chapter</option></select>
        <label class="field">Fill-in-the-blanks</label>
        <select id="s-form">
          <option value="any" ${s.form === "any" ? "selected" : ""}>Allowed</option>
          <option value="question" ${s.form === "question" ? "selected" : ""}>Leave them out</option>
          <option value="blank" ${s.form === "blank" ? "selected" : ""}>Only fill-in-the-blanks</option></select>
      </details>
      <button class="primary block big" id="s-save" style="margin-top:14px">${isNew ? "Add section" : "Save"}</button>
      ${isNew ? "" : `<div class="row" style="margin-top:8px">
        ${many ? `<button class="ghost" id="s-up">↑ Up</button><button class="ghost" id="s-down">↓ Down</button>` : ""}
        <span class="grow"></span>${many ? `<button class="danger ghost" id="s-del">Remove section</button>` : ""}</div>`}`);

    let type = s.type;
    const refresh = () => {
      const c = val(body, "count"), att = $('[data-stepper="attempt"]', body), m = val(body, "marks");
      const a = Math.min(+att.dataset.value, c);
      att.dataset.max = c; att.dataset.value = a;
      $("output", att).textContent = a >= c ? "all" : a;
      $("#s-sum", body).textContent = `${a >= c ? "All " + c : a + " of " + c} × ${num(m)} = ${num(a * m)} marks`;
    };
    wireSteppers(body, refresh);
    refresh();
    $("#s-own", body).onchange = e => { $("#s-instr", body).classList.toggle("hidden", !e.target.checked); };
    $$("#s-type button", body).forEach(b => b.onclick = () => {
      type = b.dataset.type;
      $$("#s-type button", body).forEach(x => x.classList.toggle("on", x === b));
      $("#s-name", body).placeholder = TYPE_NAMES[type];
      const el = $('[data-stepper="marks"]', body);
      el.dataset.value = DEFAULT_MARKS[type]; $("output", el).textContent = DEFAULT_MARKS[type];
      refresh();
    });

    const sections = () => this.bp.sections.map(x => ({ ...x }));
    $("#s-save", body).onclick = () => {
      const c = val(body, "count"), a = Math.min(val(body, "attempt"), c);
      const next = {
        ...(isNew ? {} : s),
        type: isNew ? type : $("#s-kind", body).value,
        count: c, attempt: a >= c ? null : a, marks_each: val(body, "marks"), parts: val(body, "parts"),
        name: $("#s-name", body).value.trim() || null,
        instruction: $("#s-own", body).checked ? $("#s-instr", body).value.trim() : null,
        source: $("#s-source", body).value, form: $("#s-form", body).value,
      };
      if (!isNew && next.type !== s.type) next.section = null;  // the bank section follows the type
      const all = sections();
      if (isNew) all.push(next); else all[si] = next;
      this.act("/layout", { sections: all }, isNew ? "Adding the section…" : "Updating the paper…");
    };
    const move = d => {
      const all = sections(), j = si + d;
      if (j < 0 || j >= all.length) return toast("It is already at the " + (d < 0 ? "top." : "bottom."), true);
      [all[si], all[j]] = [all[j], all[si]];
      this.act("/layout", { sections: all }, "Moving the section…", "Moved");
    };
    if ($("#s-up", body)) {
      $("#s-up", body).onclick = () => move(-1);
      $("#s-down", body).onclick = () => move(1);
      $("#s-del", body).onclick = () => {
        if (!confirm("Remove this whole section from the paper?")) return;
        this.act("/layout", { sections: sections().filter((_, i) => i !== si) }, "Removing the section…", "Removed");
      };
    }
  }

  // ---------- one question ----------
  questionSheet(si, id) {
    const sec = this.paper.sections[si], q = sec.questions.find(x => x.id === id);
    const it = sec.items.find(x => x.questions.some(y => y.id === id));
    const many = sec.spec.parts > 1;
    const name = /^\d+\.$/.test(it.number) ? `Question ${it.number.slice(0, -1)}` : it.number;
    const body = openSheet(many ? `${name}, one part` : name, `
      <div class="preview">${questionHTML(q)}</div>
      <div class="muted small">${chapterLine(q)}</div>
      <div class="actions-list">
        <button data-q="swap">🔄 Change question</button>
        <button data-q="edit">✏️ Fix a mistake in it</button>
        <button data-q="own">📝 Write my own instead</button>
        <button data-q="photo">📷 Add a picture or diagram</button>
        ${sec.objective ? "" : `<button data-q="must">${it.compulsory ? "☆ Not compulsory" : "★ Make compulsory"}</button>`}
        <div class="pair"><button data-q="up">↑ Move up</button><button data-q="down">↓ Move down</button></div>
        <button data-q="remove" class="danger">🗑 Remove ${many ? "this whole question" : "from the paper"}</button>
      </div>
      <div id="q-panel"></div>`);
    const panel = $("#q-panel", body);
    const isMcq = q.type === "mcq";
    const labels = q.dir === "rtl" ? RTL_LABELS : LABELS;
    const optInputs = vals => isMcq ? [0, 1, 2, 3].map(i =>
      `<label class="field">Option ${labels[i]}</label><input class="opt" value="${esc(vals?.[i] || "")}" dir="auto">`).join("") : "";
    const hint = `<p class="muted small">For powers write x^2; for H₂O write H_2O.</p>`;
    const readOpts = () => $$(".opt", panel).map(i => i.value);
    const showPanel = html => { $(".actions-list", body).classList.add("hidden"); panel.innerHTML = html; };

    $$("[data-q]", body).forEach(b => b.onclick = async () => {
      const a = b.dataset.q;
      if (a === "swap") {
        showPanel(`<p class="muted">Looking for other questions…</p>`);
        let list;
        try { list = await api(`${this.base}/candidates/${encodeURIComponent(id)}?limit=25`); }
        catch (e) { panel.innerHTML = `<div class="banner bad">${esc(e.message)}</div>`; return; }
        if (!list.length) { panel.innerHTML = `<div class="banner warn">No other question is left for this section.</div>`; return; }
        panel.innerHTML = `<button class="primary block big" data-pick="">Pick one for me</button>
          <p class="muted small" style="margin-top:12px">Or choose one (same chapter first):</p>` +
          list.map(c => `<div class="cand">${questionHTML(c)}<div class="row spread"><span class="muted small">${chapterLine(c)}</span>
            <button data-pick="${esc(c.id)}">Use this</button></div></div>`).join("");
        $$("[data-pick]", panel).forEach(x => x.onclick = () =>
          this.act("/swap", { question_id: id, replacement_id: x.dataset.pick || null }, "Changing the question…", "Question changed"));
      } else if (a === "edit") {
        showPanel(`<label class="field">Question</label><textarea class="stem-in" dir="auto">${esc(q.stem)}</textarea>${optInputs(q.options)}${hint}
          <p class="muted small">The fix is kept for later papers too.</p>
          <button class="primary block big save">Save</button>`);
        $(".save", panel).onclick = () => this.act("/edit",
          { question_id: id, stem: $(".stem-in", panel).value, options: isMcq ? readOpts() : null }, "Saving…");
      } else if (a === "own") {
        showPanel(`<label class="field">Your question</label><textarea class="stem-in" dir="auto"></textarea>${optInputs()}${hint}
          <button class="primary block big save">Use my question</button>`);
        $(".save", panel).onclick = () => {
          const stem = $(".stem-in", panel).value.trim();
          if (!stem) return toast("Write the question first.", true);
          this.act("/own", { question_id: id, stem, options: isMcq ? readOpts() : null }, "Adding your question…");
        };
      } else if (a === "photo") {
        showPanel(`<label class="field">Picture of the diagram or table</label>
          <input type="file" accept="image/jpeg,image/png,image/webp" class="file">
          <button class="primary block big save" style="margin-top:10px">Add picture</button>`);
        $(".save", panel).onclick = () => {
          const f = $(".file", panel).files[0];
          if (!f) return toast("Choose a picture first.", true);
          const fd = new FormData();
          fd.append("question_id", id);
          fd.append("file", f);
          this.act("/image", fd, "Adding the picture…");
        };
      } else if (a === "must") {
        this.act("/compulsory", { question_id: id, on: !it.compulsory }, "Updating…");
      } else if (a === "up" || a === "down") {
        this.act("/move", { question_id: id, step: a === "up" ? -1 : 1 }, "Moving…", "Moved");
      } else if (a === "remove") {
        if (!confirm("Remove this question? The section will have one question fewer.")) return;
        this.act("/remove", { question_id: id }, "Removing…", "Removed");
      }
    });
  }

  // ---------- PDF, changes, approve ----------
  pdfSheet() {
    const v = this.paper.latest;
    openSheet("PDF", `
      <div class="actions-list">
        <a class="btn primary big" href="${v.review_pdf}" target="_blank" rel="noopener">Open the paper</a>
        <a class="btn big" href="${v.print_pdf}" target="_blank" rel="noopener">For printing (2 copies per sheet)</a>
      </div>
      ${v.page_images.map(u => `<a href="${u}" target="_blank" rel="noopener"><img src="${u}" alt="page" loading="lazy"
        style="width:100%;border:1px solid var(--line);border-radius:8px;margin:8px 0 0"></a>`).join("")}`);
  }

  moreSheet() {
    const vs = this.paper.versions.slice().reverse();
    const body = openSheet("More", `
      ${this.opts.menu.length ? `<div class="actions-list">${this.opts.menu.map((m, i) =>
        `<button data-m="${i}">${esc(m.label)}</button>`).join("")}</div>` : ""}
      <h2>Changes</h2>
      ${vs.map((x, i) => `<div class="cand"><div class="row spread"><b>Version ${x.number}</b>
          <span class="muted small">${new Date(x.created_at).toLocaleString()}</span></div>
        <div class="muted small">${esc(friendlyNote(x.note))}</div>
        ${i > 0 && !this.locked ? `<div class="row"><button data-back="${x.number}">Go back to this</button></div>` : ""}</div>`).join("")}`);
    $$("[data-m]", body).forEach(b => b.onclick = () => this.opts.menu[+b.dataset.m].run(this));
    $$("[data-back]", body).forEach(b => b.onclick = () =>
      this.act("/restore", { number: +b.dataset.back }, "Going back…", `Back to version ${b.dataset.back}`));
  }

  approveSheet() {
    const p = this.paper;
    const check = p.marks_sum !== p.total_marks || p.latest.overflow || (p.notes || []).length;
    const body = openSheet("Approve this paper?", `
      <p>The paper will be locked and its final PDFs saved. Nobody can change it after this.</p>
      ${check ? `<div class="banner warn">Please read the notes at the top of the paper first.</div>` : ""}
      <button class="ok block big" id="ap-yes">Yes, approve</button>
      <button class="block" data-close style="margin-top:8px">Not yet</button>`);
    $("#ap-yes", body).onclick = () => this.act("/approve", {}, "Approving…", "Approved");
  }
}

// Server notes in plain words.
function friendly(n) {
  return n
    .replace(/^The paper fits on (\d+) page\(s\), not (\d+): add questions, or set Pages to \d+\.$/,
      "The paper fills only $1 page, not $2. Add questions, or tap the top of the paper and set Pages to $1.")
    .replace(/^Too long for (\d+) page\(s\) even at the smallest font: it takes (\d+)\. Remove a question or two, or allow another page\.$/,
      "Too long for $1 pages even with small letters (it takes $2). Remove a question or two, or allow another page.")
    .replace(/^The last page is only (\d+%) full at the largest font: add a question or two so the paper fills its pages\.$/,
      "The last page is only $1 full. Add a question or two to fill it.");
}
function friendlyNote(note) {
  return (note || "")
    .replace(/^generated$/, "Paper made")
    .replace(/swap (\S+) -> \S+/g, "changed a question")
    .replace(/own question \S+ for \S+/g, "wrote their own question")
    .replace(/\b(?:ix|x|xi|xii)-[\w-]+-[0-9a-f]{8}\b/gi, "a question")
    .replace(/; approved by/, " · approved by");
}
