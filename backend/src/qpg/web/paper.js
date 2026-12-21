// Shared by the teacher review page and the admin dashboard.
// A paper is reached at `base` (GET base -> paper JSON); actions are POST base/swap, /edit, /own, /image, /approve.

const $ = (sel, el = document) => el.querySelector(sel);

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Same markup as the PDF: x^{2} / x^2 -> superscript, H_{2} / H_2 -> subscript.
function fmt(text) {
  return esc(text)
    .replace(/\^\{([^}]*)\}|\^(-?\w)/g, (_, a, b) => `<sup>${a ?? b}</sup>`)
    .replace(/_\{([^}]*)\}|_(\w)/g, (_, a, b) => `<sub>${a ?? b}</sub>`);
}

function busy(on, text = "Updating the paper…") {
  const el = $("#busy");
  el.textContent = text;
  el.classList.toggle("on", on);
}

async function api(url, opts = {}) {
  const r = await fetch(url, { credentials: "same-origin", ...opts });
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch {}
    const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    err.status = r.status;
    throw err;
  }
  return r.json();
}

const postJSON = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

const LABELS = ["(a)", "(b)", "(c)", "(d)", "(e)", "(f)"];
const RTL_LABELS = ["(الف)", "(ب)", "(ج)", "(د)", "(ہ)", "(و)"];  // as on the PDF

function questionHTML(q) {
  const opts = q.options?.length
    ? `<ol class="opts">${q.options.map((o, i) => `<li>${(q.dir === "rtl" ? RTL_LABELS : LABELS)[i] || ""} ${fmt(o)}</li>`).join("")}</ol>` : "";
  const parts = q.parts?.length
    ? `<div>${q.parts.map(p => `<div>${esc(p.label)} ${fmt(p.text)}</div>`).join("")}</div>` : "";
  const fig = q.image ? `<img class="fig" src="${esc(q.image)}" alt="figure">` : "";
  return `<span class="stem" dir="${esc(q.dir || "ltr")}">${fmt(q.stem)}</span>${parts}${opts}${fig}`;
}

function meta(q) {
  const years = q.years_appeared?.length ? ` · asked ${q.years_appeared.join(", ")}` : "";
  return `Ch ${q.chapter}${q.chapter_title ? " " + esc(q.chapter_title) : ""}${years}`;
}

class PaperView {
  constructor(root, base, { onChange, canApprove = true } = {}) {
    this.root = root; this.base = base; this.onChange = onChange; this.canApprove = canApprove;
  }

  async load() {
    this.paper = await api(this.base);
    this.render();
    return this.paper;
  }

  async act(path, body, text) {
    busy(true, text);
    try {
      this.paper = body instanceof FormData
        ? await api(this.base + path, { method: "POST", body })
        : await postJSON(this.base + path, body);
      this.render();
      this.onChange?.(this.paper);
    } catch (e) {
      alert(e.message);
    } finally {
      busy(false);
    }
  }

  render() {
    const p = this.paper, v = p.latest, h = p.blueprint.header;
    const locked = p.status === "approved";
    const title = `${esc(h.class)} ${esc(h.subject)}${h.module != null ? " · Module " + esc(h.module) : ""}`;
    const fit = v.overflow
      ? `<div class="banner bad">Does not fit ${p.blueprint.target_pages} pages even at the smallest font: swap a long question for a shorter one.</div>`
      : "";
    const status = locked
      ? `<div class="banner ok">Approved and locked. The final PDFs are archived.</div>` : "";
    this.root.innerHTML = `
      <div class="row spread"><h1>${title}</h1>
        <span class="chip ${locked ? "ok" : "warn"}">${locked ? "approved" : "draft"} · v${v.number}</span></div>
      <div class="muted">${v.pages} page(s) at ${v.font_pt}pt · ${esc(v.note || "")}</div>
      ${status}${fit}
      <div class="row" style="margin:8px 0">
        <a class="btn" href="${v.review_pdf}" target="_blank" rel="noopener">Review PDF</a>
        <a class="btn" href="${v.print_pdf}" target="_blank" rel="noopener">Print PDF (2-up)</a>
      </div>
      <div class="pages">${v.page_images.map(u => `<a href="${u}" target="_blank" rel="noopener"><img src="${u}" alt="page" loading="lazy"></a>`).join("")}</div>
      ${p.sections.map(s => `
        <h2>${esc(s.title)}</h2>
        ${s.questions.map((q, i) => `
          <div class="card q" data-id="${esc(q.id)}" data-type="${esc(q.type)}">
            <div><span class="num">${s.objective ? i + 1 + "." : (q.dir === "rtl" ? "سوال " + (i + 1) + ":" : "Q." + (i + 1))}</span>${questionHTML(q)}</div>
            <div class="muted" style="margin-top:6px">${meta(q)}</div>
            ${locked ? "" : `<div class="row actions">
              <button data-act="swap">Swap</button>
              <button data-act="edit">Fix typo</button>
              <button data-act="own">Write my own</button>
              <button data-act="photo">Add photo</button>
            </div>`}
            <div class="panel hidden"></div>
          </div>`).join("")}`).join("")}
      <h2>History</h2>
      <div class="card muted">${p.versions.slice().reverse().map(x => `v${x.number}: ${esc(x.note || "")}`).join("<br>")}</div>
      ${locked || !this.canApprove ? "" : `<div class="sticky"><div class="row spread">
        <span class="muted">Happy with every question?</span>
        <button class="ok" id="approve">Approve paper</button></div></div>`}`;

    this.root.querySelectorAll(".q").forEach(card => {
      card.querySelectorAll("button[data-act]").forEach(b => b.onclick = () => this.open(card, b.dataset.act));
    });
    const ap = $("#approve", this.root);
    if (ap) ap.onclick = () => {
      if (confirm("Approve this paper? It will be locked and the final PDFs archived.")) this.act("/approve", {}, "Approving…");
    };
  }

  find(id) {
    for (const s of this.paper.sections) for (const q of s.questions) if (q.id === id) return q;
  }

  async open(card, act) {
    const panel = $(".panel", card), id = card.dataset.id, q = this.find(id);
    if (!panel.classList.contains("hidden") && panel.dataset.act === act) { panel.classList.add("hidden"); return; }
    panel.dataset.act = act;
    panel.classList.remove("hidden");
    const isMcq = card.dataset.type === "mcq";
    const optInputs = (vals) => isMcq
      ? [0, 1, 2, 3].map(i => `<label>Option ${LABELS[i]}</label><input class="opt" value="${esc(vals?.[i] || "")}">`).join("") : "";
    const hint = `<div class="muted">Write x^2 or x^{-1} for powers and H_2O or H_{2}SO_{4} for subscripts.</div>`;
    const readOpts = () => [...panel.querySelectorAll(".opt")].map(i => i.value);

    if (act === "swap") {
      panel.innerHTML = `<div class="muted">Loading questions from the same chapter that are not already in the paper…</div>`;
      let list;
      try { list = await api(`${this.base}/candidates/${encodeURIComponent(id)}`); }
      catch (e) { panel.innerHTML = `<div class="banner bad">${esc(e.message)}</div>`; return; }
      if (!list.length) { panel.innerHTML = `<div class="muted">No other question is available for this section.</div>`; return; }
      panel.innerHTML = `<button class="primary" data-pick="">Pick one for me</button>` +
        list.map(c => `<div class="cand">${questionHTML(c)}<div class="row spread"><span class="muted">${meta(c)}</span>
          <button data-pick="${esc(c.id)}">Use this</button></div></div>`).join("");
      panel.querySelectorAll("[data-pick]").forEach(b => b.onclick = () =>
        this.act("/swap", { question_id: id, replacement_id: b.dataset.pick || null }, "Swapping…"));
    } else if (act === "edit") {
      panel.innerHTML = `<label>Question</label><textarea class="stem-in">${esc(q.stem)}</textarea>${optInputs(q.options)}${hint}
        <div class="muted">The fix is saved in the question bank, so later papers get it too.</div>
        <div class="row" style="margin-top:8px"><button class="primary save">Save</button></div>`;
      $(".save", panel).onclick = () => this.act("/edit",
        { question_id: id, stem: $(".stem-in", panel).value, options: isMcq ? readOpts() : null }, "Saving…");
    } else if (act === "own") {
      panel.innerHTML = `<label>Your question (same chapter and section)</label><textarea class="stem-in"></textarea>${optInputs()}${hint}
        <div class="row" style="margin-top:8px"><button class="primary save">Use my question</button></div>`;
      $(".save", panel).onclick = () => {
        const stem = $(".stem-in", panel).value.trim();
        if (!stem) return alert("Write the question first.");
        this.act("/own", { question_id: id, stem, options: isMcq ? readOpts() : null }, "Adding your question…");
      };
    } else if (act === "photo") {
      panel.innerHTML = `<label>Photo of a diagram or table for this question</label>
        <input type="file" accept="image/jpeg,image/png,image/webp" class="file">
        <div class="row" style="margin-top:8px"><button class="primary save">Upload</button></div>`;
      $(".save", panel).onclick = () => {
        const f = $(".file", panel).files[0];
        if (!f) return alert("Choose a photo first.");
        const fd = new FormData();
        fd.append("question_id", id);
        fd.append("file", f);
        this.act("/image", fd, "Uploading…");
      };
    }
  }
}
