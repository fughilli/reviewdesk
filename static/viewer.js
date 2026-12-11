// Image viewer for attachments: prev/next, 2D-CAD-style zoom + pan, and markup.
//
//   Viewer.open(images, index, hooks)
//     images = [{id, href, label, item?, markupOf?, srcHref?}], in attachment order.
//       item: the desk item id (enables "Mark up"); markupOf/srcHref: this image is
//       a markup of attachment markupOf (enables the original <-> markup toggle).
//     hooks = {onSaved(markup), onAuth()}: called after a markup is saved, and when
//       saving needs the owner sign-in.
//
// Markup mode draws on an SVG layer that carries the same transform as the <img>,
// so shapes are stored in image pixels and stay aligned at any zoom. Saving posts
// the shapes (and a canvas rendering of them) to the server, which keeps the
// vector JSON plus a flattened PNG as a new attachment (server.py, add_markup;
// keep the drawing code here and render_markup there in step).
//
// Model: the <img> sits at its natural pixel size, top-left at the stage origin,
// and is placed with transform: translate(tx, ty) scale(s). Zooming "about" a
// stage point (px, py) keeps the image pixel under that point fixed:
//   tx' = px - (px - tx) * k,  ty' = py - (py - ty) * k,  s' = s * k
(function () {
  "use strict";
  const MIN_OF_FIT = 0.1;   // can zoom out to 10 % of fit-to-screen
  const MAX_PIXEL = 32;     // ... and in to 32 screen px per image px
  const PIXELATED_AT = 4;   // crisp (nearest-neighbour) pixels from 400 %
  const SWIPE_PX = 60;      // horizontal travel that counts as a swipe
  const DOUBLE_TAP_MS = 300;

  let dlg, stage, img, posEl, capEl, zoomEl, dlEl, prevBtn, nextBtn, loadingEl;
  let list = [], idx = 0;
  let s = 1, tx = 0, ty = 0, fit = 1, natW = 0, natH = 0;
  let atFit = true;          // track "fit" so a resize refits
  let shown = "";            // src already fitted (cached images fire load twice)
  const ptrs = new Map();    // pointerId -> {x, y, type}
  let gesture = null;        // {kind: "pan"|"pinch"|"swipe", ...}
  let lastTap = { t: 0, x: 0, y: 0 };
  let hooks = {};
  let mkBtn, origBtn, mbar, svg, liveG, doneG, textEl, noteEl, statusEl;
  let showingOrig = false;   // a markup is open and its source image is shown instead
  let keepView = false;      // the next load swaps the same-size image: keep zoom and pan
  let mk = null;             // the markup session (null outside markup mode)

  function build() {
    dlg = document.createElement("dialog");
    dlg.className = "viewer";
    dlg.tabIndex = -1; // a click on the image focuses the dialog, so its keys keep working
    dlg.setAttribute("aria-label", "Image viewer");
    dlg.innerHTML =
      '<div class="vbar">' +
      '<span class="vpos" aria-live="polite"></span><span class="vcap"></span>' +
      '<div class="vtools">' +
      '<button type="button" class="vbtn vzbtn" data-act="out" aria-label="Zoom out" title="Zoom out (-)">−</button>' +
      '<span class="vzoom" title="Zoom (1 = 100 %, 0 = fit)"></span>' +
      '<button type="button" class="vbtn vzbtn" data-act="in" aria-label="Zoom in" title="Zoom in (+)">+</button>' +
      '<button type="button" class="vbtn" data-act="fit" title="Fit to screen (0 or f)">Fit</button>' +
      '<button type="button" class="vbtn vorig" data-act="orig" title="Switch between the markup and the original image (o)" hidden>Show original</button>' +
      '<button type="button" class="vbtn vmk" data-act="markup" title="Draw on this image (m)" hidden>Mark up</button>' +
      '<a class="vbtn vdl" download title="Download">Download</a>' +
      '<button type="button" class="vbtn vclose" data-act="close" aria-label="Close" title="Close (Esc)">✕</button>' +
      "</div></div>" + markupBarHtml() +
      '<div class="vstage"><img class="vimg" alt="" draggable="false">' +
      '<svg class="vmark" xmlns="http://www.w3.org/2000/svg" aria-hidden="true"><g class="mdone"></g><g class="mlive"></g></svg>' +
      '<input type="text" class="mtext" aria-label="Text label" maxlength="300" hidden>' +
      '<p class="vloading">Loading…</p></div>' +
      '<button type="button" class="vnav vprev" data-act="prev" aria-label="Previous image" title="Previous (←)">‹</button>' +
      '<button type="button" class="vnav vnext" data-act="next" aria-label="Next image" title="Next (→)">›</button>';
    document.body.appendChild(dlg);
    stage = dlg.querySelector(".vstage");
    img = dlg.querySelector(".vimg");
    posEl = dlg.querySelector(".vpos");
    capEl = dlg.querySelector(".vcap");
    zoomEl = dlg.querySelector(".vzoom");
    dlEl = dlg.querySelector(".vdl");
    prevBtn = dlg.querySelector(".vprev");
    nextBtn = dlg.querySelector(".vnext");
    loadingEl = dlg.querySelector(".vloading");
    mkBtn = dlg.querySelector(".vmk");
    origBtn = dlg.querySelector(".vorig");
    mbar = dlg.querySelector(".mbar");
    svg = dlg.querySelector(".vmark");
    doneG = svg.querySelector(".mdone");
    liveG = svg.querySelector(".mlive");
    textEl = dlg.querySelector(".mtext");
    noteEl = dlg.querySelector(".mnote");
    statusEl = dlg.querySelector(".mstatus");
    // swatch colours via the CSSOM: the page's CSP refuses inline style attributes
    mbar.querySelectorAll(".mcolor span").forEach((sp) => (sp.style.background = sp.parentNode.dataset.v));
    textEl.addEventListener("keydown", onTextKey);
    textEl.addEventListener("blur", () => commitText());

    dlg.addEventListener("click", (e) => {
      const b = e.target.closest("[data-act]");
      if (!b) return;
      const act = b.dataset.act;
      if (act === "close") close();
      else if (act === "markup") startMarkup();
      else if (act === "orig") toggleOriginal();
      else if (act === "mtool") setPref("tool", b.dataset.v);
      else if (act === "mcolor") setPref("color", b.dataset.v);
      else if (act === "mwidth") setPref("thick", b.dataset.v === "thick");
      else if (act === "mundo") undo();
      else if (act === "mredo") redo();
      else if (act === "mclear") clearAll();
      else if (act === "msave") saveMarkup();
      else if (act === "mcancel") endMarkup(false);
      else if (act === "prev") step(-1);
      else if (act === "next") step(1);
      else if (act === "in") zoomBy(1.5, center(), true);
      else if (act === "out") zoomBy(1 / 1.5, center(), true);
      else if (act === "fit") fitView(true);
    });
    dlg.addEventListener("close", onClosed);
    dlg.addEventListener("cancel", (e) => {
      // Esc in markup mode leaves markup mode (asking first if there is a drawing)
      if (mk) { e.preventDefault(); if (!mk.editing) endMarkup(false); }
    });
    dlg.addEventListener("keydown", onKey);
    dlg.addEventListener("keyup", (e) => { if (e.key === " ") spaceDown = false; });
    stage.addEventListener("wheel", onWheel, { passive: false });
    stage.addEventListener("pointerdown", onDown);
    stage.addEventListener("pointermove", onMove);
    stage.addEventListener("pointerup", onUp);
    stage.addEventListener("pointercancel", onUp);
    stage.addEventListener("dblclick", (e) => { e.preventDefault(); if (!mk) toggleFit(local(e)); });
    stage.addEventListener("auxclick", (e) => { if (e.button === 1) e.preventDefault(); });
    img.addEventListener("load", onLoad);
    window.addEventListener("resize", () => { if (dlg.open) { computeFit(); if (atFit) fitView(false); else apply(); } });
  }

  // ------------------------------------------------------------ navigation
  function open(images, index, h) {
    if (!images || !images.length) return;
    if (!dlg) build();
    if (mk) endMarkup(true);
    hooks = h || {};
    list = images;
    idx = Math.max(0, Math.min(index || 0, list.length - 1));
    if (!dlg.open) dlg.showModal();
    show();
  }
  function step(d) {
    if (list.length < 2 || mk) return;
    idx = (idx + d + list.length) % list.length; // wraps at the ends
    show();
  }
  function show() {
    const a = list[idx];
    showingOrig = false;
    keepView = false;
    posEl.textContent = list.length > 1 ? idx + 1 + " / " + list.length : "";
    capEl.textContent = a.label || "";
    capEl.title = a.label || "";
    dlEl.href = a.href;
    prevBtn.hidden = nextBtn.hidden = list.length < 2;
    mkBtn.hidden = !a.item;
    origBtn.hidden = !a.srcHref;
    origBtn.textContent = "Show original";
    origBtn.setAttribute("aria-pressed", "false");
    natW = natH = 0;
    shown = "";
    img.classList.remove("ready");
    loadingEl.hidden = false;
    img.src = a.href;
    if (img.complete && img.naturalWidth) onLoad();
    try { history.replaceState(history.state, "", location.pathname + location.search + "#att-" + a.id); } catch (e) { /* ignore */ }
    // warm the neighbours so arrowing through is instant
    [idx - 1, idx + 1].forEach((j) => { const n = list[(j + list.length) % list.length]; if (n) new Image().src = n.href; });
  }
  function onLoad() {
    // A cached image is complete right after src= (handled synchronously in show())
    // AND still fires "load" later; fit only once, or a late load undoes the user's zoom.
    if (!img.naturalWidth || shown === img.src) return;
    if (keepView && img.naturalWidth === natW && img.naturalHeight === natH) {
      // original <-> markup: same pixels, same place
      keepView = false;
      shown = img.src;
      return;
    }
    keepView = false;
    shown = img.src;
    natW = img.naturalWidth;
    natH = img.naturalHeight;
    loadingEl.hidden = true;
    img.classList.add("ready");
    svg.setAttribute("width", natW);
    svg.setAttribute("height", natH);
    svg.setAttribute("viewBox", "0 0 " + natW + " " + natH);
    computeFit();
    fitView(false);
  }
  function close() {
    if (!dlg || !dlg.open) return;
    if (mk && !endMarkup(false)) return;
    dlg.close();
  }
  function onClosed() {
    if (mk) endMarkup(true);
    ptrs.clear();
    gesture = null;
    if (/^#att-\d+$/.test(location.hash)) {
      try { history.replaceState(history.state, "", location.pathname + location.search); } catch (e) { /* ignore */ }
    }
  }

  // -------------------------------------------------------------- geometry
  const rect = () => stage.getBoundingClientRect();
  const center = () => { const r = rect(); return { x: r.width / 2, y: r.height / 2 }; };
  const local = (e) => { const r = rect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
  function computeFit() {
    const r = rect();
    fit = natW && natH ? Math.min(r.width / natW, r.height / natH) : 1;
  }
  const minS = () => fit * MIN_OF_FIT;
  const maxS = () => Math.max(MAX_PIXEL, fit);
  function apply(animate) {
    // keep at least 48 px of the image on screen so it can't be lost
    const r = rect(), w = natW * s, h = natH * s, m = 48;
    tx = Math.min(r.width - m, Math.max(m - w, tx));
    ty = Math.min(r.height - m, Math.max(m - h, ty));
    img.classList.toggle("anim", !!animate);
    img.style.transform = "translate(" + tx + "px," + ty + "px) scale(" + s + ")";
    svg.style.transform = img.style.transform;
    svg.classList.toggle("anim", !!animate);
    img.classList.toggle("px", s >= PIXELATED_AT);
    zoomEl.textContent = Math.round(s * 100) + "%";
  }
  function fitView(animate) {
    const r = rect();
    s = fit;
    tx = (r.width - natW * s) / 2;
    ty = (r.height - natH * s) / 2;
    atFit = true;
    apply(animate);
  }
  function zoomBy(k, p, animate) {
    if (!natW) return;
    const ns = Math.min(maxS(), Math.max(minS(), s * k));
    k = ns / s;
    tx = p.x - (p.x - tx) * k;
    ty = p.y - (p.y - ty) * k;
    s = ns;
    atFit = false;
    apply(animate);
  }
  const zoomTo = (target, p, animate) => zoomBy(target / s, p, animate);
  function toggleFit(p) {
    if (Math.abs(s - fit) / fit < 0.02) {
      // at fit: go to 100 % at that point (or 4x if the image already fits at ~100 %)
      zoomTo(Math.abs(fit - 1) < 0.05 ? 4 : 1, p, true);
    } else fitView(true);
  }
  function panBy(dx, dy) { tx += dx; ty += dy; atFit = false; apply(false); }

  // ----------------------------------------------------------------- wheel
  // Every wheel event zooms about the pointer (owner's choice): trackpad
  // two-finger scroll, trackpad pinch (reported as wheel + ctrlKey) and mouse
  // wheel all zoom. Panning is click-and-drag (or touch drag).
  // Kept as a function so tests and callers have one place to ask.
  function wheelIsZoom(e) { return true; }
  function onWheel(e) {
    e.preventDefault();
    if (!natW) return;
    if (mk && mk.editing) commitText();
    // Use the dominant axis so a slightly diagonal two-finger scroll still zooms.
    const d = Math.abs(e.deltaY) >= Math.abs(e.deltaX) ? e.deltaY : e.deltaX;
    // normalise to pixels: one line ~ 33 px, one page ~ the stage height
    const px = e.deltaMode === 1 ? d * 33 : e.deltaMode === 2 ? d * rect().height : d;
    // pinch deltas are small and frequent; a mouse notch (100 px) ~ 1.2x;
    // a two-finger scroll sends many small deltas, so it zooms smoothly.
    const k = Math.exp(-px * (e.ctrlKey ? 0.01 : 0.0018));
    zoomBy(k, local(e), false);
  }

  // --------------------------------------------------------------- pointer
  const zoomed = () => s > fit * 1.02;
  function pinchInfo() {
    const [a, b] = [...ptrs.values()];
    return { cx: (a.x + b.x) / 2, cy: (a.y + b.y) / 2, d: Math.hypot(a.x - b.x, a.y - b.y) || 1 };
  }
  function onDown(e) {
    if (mkDown(e)) return;
    if (e.pointerType === "mouse" && e.button !== 0 && e.button !== 1) return;
    if (e.button === 1) e.preventDefault(); // no autoscroll on middle-drag
    try { stage.setPointerCapture(e.pointerId); } catch (err) { /* synthetic or already gone */ }
    ptrs.set(e.pointerId, Object.assign(local(e), { type: e.pointerType }));
    if (ptrs.size === 2) {
      const p = pinchInfo();
      gesture = { kind: "pinch", cx: p.cx, cy: p.cy, d: p.d };
    } else if (ptrs.size === 1) {
      const p = local(e);
      if (e.pointerType === "touch" && !zoomed() && !mk) gesture = { kind: "swipe", x0: p.x, y0: p.y, x: p.x, y: p.y, tx0: tx };
      else gesture = { kind: "pan", x: p.x, y: p.y };
      stage.classList.add("grabbing");
    }
  }
  function onMove(e) {
    if (mkMove(e)) return;
    if (!ptrs.has(e.pointerId)) return;
    const p = local(e);
    ptrs.set(e.pointerId, Object.assign(p, { type: e.pointerType }));
    if (!gesture) return;
    if (gesture.kind === "pinch" && ptrs.size >= 2) {
      const q = pinchInfo();
      // pinch zooms about the (previous) pinch centre, then the centre's movement
      // pans: the image point under the fingers stays under the fingers.
      zoomBy(q.d / gesture.d, { x: gesture.cx, y: gesture.cy }, false);
      panBy(q.cx - gesture.cx, q.cy - gesture.cy);
      Object.assign(gesture, { cx: q.cx, cy: q.cy, d: q.d });
    } else if (gesture.kind === "pan") {
      panBy(p.x - gesture.x, p.y - gesture.y);
      gesture.x = p.x;
      gesture.y = p.y;
    } else if (gesture.kind === "swipe") {
      gesture.x = p.x;
      gesture.y = p.y;
      // follow the finger a little so the swipe feels physical
      img.classList.remove("anim");
      img.style.transform = "translate(" + (gesture.tx0 + (p.x - gesture.x0) * 0.6) + "px," + ty + "px) scale(" + s + ")";
    }
  }
  function onUp(e) {
    if (mkUp(e)) return;
    if (!ptrs.has(e.pointerId)) return;
    const p = local(e);
    ptrs.delete(e.pointerId);
    if (gesture && gesture.kind === "swipe") {
      const dx = gesture.x - gesture.x0, dy = gesture.y - gesture.y0;
      if (Math.abs(dx) > SWIPE_PX && Math.abs(dx) > 1.5 * Math.abs(dy) && list.length > 1) step(dx < 0 ? 1 : -1);
      else apply(true); // snap back
      if (Math.hypot(dx, dy) < 10) tapped(p);
    } else if (gesture && gesture.kind === "pan" && e.pointerType === "touch") {
      tapped(p);
    }
    if (ptrs.size === 1) {
      // pinch -> one finger left: keep panning with it
      const q = [...ptrs.values()][0];
      gesture = { kind: "pan", x: q.x, y: q.y };
    } else if (!ptrs.size) {
      gesture = null;
      stage.classList.remove("grabbing");
    }
  }
  function tapped(p) {
    // double tap toggles fit <-> 100 % at that point (mouse uses dblclick)
    const now = Date.now();
    if (now - lastTap.t < DOUBLE_TAP_MS && Math.hypot(p.x - lastTap.x, p.y - lastTap.y) < 30) {
      lastTap.t = 0;
      toggleFit(p);
    } else lastTap = { t: now, x: p.x, y: p.y };
  }

  // -------------------------------------------------------------- keyboard
  function onKey(e) {
    const t = e.target;
    if (t && t.matches && t.matches("input, textarea, select, [contenteditable]")) {
      if (t === noteEl && e.key === "Enter") { e.preventDefault(); saveMarkup(); }
      return;
    }
    if (mk && markupKey(e)) { e.preventDefault(); e.stopPropagation(); return; }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const k = e.key;
    let used = true;
    if (k === "m" && list[idx] && list[idx].item && !mk) startMarkup();
    else if (k === "o" && list[idx] && list[idx].srcHref && !mk) toggleOriginal();
    else if (k === "ArrowLeft") step(-1);
    else if (k === "ArrowRight") step(1);
    else if (k === "+" || k === "=") zoomBy(1.5, center(), true);
    else if (k === "-" || k === "_") zoomBy(1 / 1.5, center(), true);
    else if (k === "0" || k === "f") fitView(true);
    else if (k === "1") zoomTo(1, center(), true);
    else used = false; // Esc: the dialog's own cancel closes it
    if (used) { e.preventDefault(); e.stopPropagation(); }
  }

  // ---------------------------------------------------------------- markup
  // Shapes live in image pixels: {type, color, width | size+text, points: [[x, y], ...]}.
  //   pen: the stroke's points; line/arrow: start, end; rect/ellipse: two corners;
  //   text: one point, the left end of the baseline.
  const NS = "http://www.w3.org/2000/svg";
  const TOOLS = [["pen", "Pen", "p"], ["line", "Line", "l"], ["arrow", "Arrow", "a"], ["rect", "Box", "r"],
    ["ellipse", "Circle", "c"], ["text", "Text", "t"], ["pan", "Pan", "h"]];
  const COLORS = [["#e5484d", "Red"], ["#0b6fe0", "Blue"], ["#24a148", "Green"], ["#111111", "Black"]];
  const FONT = '"DejaVu Sans", "Liberation Sans", Arial, Helvetica, sans-serif';
  const MAX_CANVAS_PX = 16000000;  // iOS refuses bigger canvases; the server renders those
  const TOUCH_PINCH_MS = 300;      // a 2nd finger this soon after a touch stroke began = pinch
  let prefs = { tool: "pen", color: COLORS[0][0], thick: false };
  let spaceDown = false;
  try { Object.assign(prefs, JSON.parse(localStorage.getItem("rd.markup") || "{}")); } catch (e) { /* defaults */ }

  function markupBarHtml() {
    return '<div class="mbar" role="toolbar" aria-label="Markup tools" hidden>' +
      '<div class="mgroup mtools">' + TOOLS.map(([v, label, key]) =>
        '<button type="button" class="vbtn mtool" data-act="mtool" data-v="' + v + '" title="' + label + " (" + key + ')" aria-pressed="false">' + label + "</button>").join("") + "</div>" +
      '<div class="mgroup">' + COLORS.map(([v, name]) =>
        '<button type="button" class="vbtn mcolor" data-act="mcolor" data-v="' + v + '" title="' + name + '" aria-label="' + name + '" aria-pressed="false"><span></span></button>').join("") +
      '<button type="button" class="vbtn mwidth" data-act="mwidth" data-v="thin" title="Thin" aria-label="Thin stroke" aria-pressed="false"><span class="mw1"></span></button>' +
      '<button type="button" class="vbtn mwidth" data-act="mwidth" data-v="thick" title="Thick" aria-label="Thick stroke" aria-pressed="false"><span class="mw2"></span></button></div>' +
      '<div class="mgroup">' +
      '<button type="button" class="vbtn" data-act="mundo" title="Undo (Ctrl/⌘+Z)">Undo</button>' +
      '<button type="button" class="vbtn" data-act="mredo" title="Redo (Ctrl/⌘+Shift+Z)">Redo</button>' +
      '<button type="button" class="vbtn" data-act="mclear" title="Remove every shape">Clear</button></div>' +
      '<div class="mgroup msavegrp">' +
      '<input type="text" class="mnote" placeholder="Note for the agent (optional)" aria-label="Note for the agent" maxlength="2000">' +
      '<button type="button" class="vbtn mprimary" data-act="msave" title="Save as a new attachment (Enter in the note)">Save</button>' +
      '<button type="button" class="vbtn" data-act="mcancel" title="Leave markup mode (Esc)">Cancel</button>' +
      '<span class="mstatus" role="status" aria-live="polite"></span></div></div>';
  }

  function setPref(k, v) {
    if (mk && mk.editing) commitText();
    prefs[k] = v;
    try { localStorage.setItem("rd.markup", JSON.stringify(prefs)); } catch (e) { /* per-browser only */ }
    syncBar();
  }
  function syncBar() {
    if (!mbar) return;
    mbar.querySelectorAll(".mtool").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === prefs.tool)));
    mbar.querySelectorAll(".mcolor").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === prefs.color)));
    mbar.querySelectorAll(".mwidth").forEach((b) => b.setAttribute("aria-pressed", String((b.dataset.v === "thick") === !!prefs.thick)));
    if (mk) {
      mbar.querySelector('[data-act="mundo"]').disabled = !mk.past.length;
      mbar.querySelector('[data-act="mredo"]').disabled = !mk.future.length;
      mbar.querySelector('[data-act="mclear"]').disabled = !mk.shapes.length;
      mbar.querySelector('[data-act="msave"]').disabled = mk.saving;
    }
    stage.classList.toggle("marking", !!mk && prefs.tool !== "pan");
  }
  function setStatus(msg, err) {
    statusEl.textContent = msg || "";
    statusEl.classList.toggle("err", !!err);
  }

  function startMarkup() {
    const a = list[idx];
    if (!a || !a.item || !natW || mk) return;
    // On a markup showing its original, draw on the original.
    const src = showingOrig && a.markupOf ? { id: a.markupOf, href: a.srcHref } : { id: a.id, href: a.href };
    // Stroke widths and text sizes in image pixels, chosen so they look the same on
    // screen at fit-to-screen whatever the image's size.
    const unit = Math.max(0.5, 1 / (fit || 1));
    mk = { item: a.item, src, shapes: [], past: [], future: [], live: null, ptr: null, ptrType: "",
      t0: 0, sawPen: false, saving: false, editing: null, unit };
    noteEl.value = "";
    setStatus("");
    doneG.textContent = "";
    liveG.textContent = "";
    mbar.hidden = false;
    svg.classList.add("on");
    dlg.classList.add("marking");
    mkBtn.hidden = origBtn.hidden = true;
    prevBtn.hidden = nextBtn.hidden = true;
    refit();
    syncBar();
  }
  function refit() { // the toolbar changed the stage's height
    computeFit();
    if (atFit) fitView(false); else apply(false);
  }
  function endMarkup(force) {
    if (!mk) return true;
    if (!force && mk.shapes.length && !window.confirm("Discard this markup?")) return false;
    cancelText();
    mk = null;
    spaceDown = false;
    mbar.hidden = true;
    svg.classList.remove("on");
    dlg.classList.remove("marking");
    doneG.textContent = "";
    liveG.textContent = "";
    const a = list[idx];
    mkBtn.hidden = !(a && a.item);
    origBtn.hidden = !(a && a.srcHref);
    prevBtn.hidden = nextBtn.hidden = list.length < 2;
    refit();
    syncBar();
    return true;
  }

  function toggleOriginal() {
    const a = list[idx];
    if (!a || !a.srcHref || mk) return;
    showingOrig = !showingOrig;
    keepView = true;
    img.src = showingOrig ? a.srcHref : a.href;
    dlEl.href = img.src;
    origBtn.textContent = showingOrig ? "Show markup" : "Show original";
    origBtn.setAttribute("aria-pressed", String(showingOrig));
    capEl.textContent = (a.label || "") + (showingOrig ? " (original)" : "");
  }

  // ---- history (snapshots: shapes are never mutated once committed)
  function commit(next) {
    mk.past.push(mk.shapes);
    mk.future = [];
    mk.shapes = next;
    renderDone();
  }
  function undo() { if (mk && mk.past.length) { cancelText(); mk.future.push(mk.shapes); mk.shapes = mk.past.pop(); renderDone(); } }
  function redo() { if (mk && mk.future.length) { cancelText(); mk.past.push(mk.shapes); mk.shapes = mk.future.pop(); renderDone(); } }
  function clearAll() { if (mk && mk.shapes.length) { cancelText(); commit([]); } }

  // ---- geometry shared by the SVG and canvas renderers (and server.py render_markup)
  function arrowHead(x1, y1, x2, y2, w) {
    const d = Math.hypot(x2 - x1, y2 - y1) || 1;
    const L = Math.min(Math.max(w * 4, 12), d);
    const ux = (x2 - x1) / d, uy = (y2 - y1) / d;
    const bx = x2 - ux * L, by = y2 - uy * L, hw = L * 0.5;
    return { end: [bx + ux, by + uy], head: [[x2, y2], [bx - uy * hw, by + ux * hw], [bx + uy * hw, by - ux * hw]] };
  }
  const textHalo = (size) => Math.max(1, Math.round(size / 12));
  const r1 = (v) => Math.round(v * 10) / 10;

  function svgEl(tag, attrs) {
    const n = document.createElementNS(NS, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    return n;
  }
  function penD(P) { return "M" + P.map((p) => p[0] + " " + p[1]).join("L"); }
  function shapeSvg(sh) {
    const c = sh.color, w = sh.width, P = sh.points;
    const st = { stroke: c, "stroke-width": w, fill: "none", "stroke-linecap": "round", "stroke-linejoin": "round" };
    if (sh.type === "pen") {
      if (P.length === 1) return svgEl("circle", { cx: P[0][0], cy: P[0][1], r: w / 2, fill: c });
      return svgEl("path", Object.assign({ d: penD(P) }, st));
    }
    if (sh.type === "text") {
      const t = svgEl("text", { x: P[0][0], y: P[0][1], fill: c, stroke: "#ffffff", "stroke-width": 2 * textHalo(sh.size),
        "stroke-linejoin": "round", "paint-order": "stroke", "font-size": sh.size, "font-weight": "700", "font-family": FONT });
      t.textContent = sh.text;
      return t;
    }
    const [[x1, y1], [x2, y2]] = P;
    if (sh.type === "line") return svgEl("line", Object.assign({ x1, y1, x2, y2 }, st));
    if (sh.type === "arrow") {
      const a = arrowHead(x1, y1, x2, y2, w);
      const g = svgEl("g", {});
      g.appendChild(svgEl("line", Object.assign({ x1, y1, x2: a.end[0], y2: a.end[1] }, st)));
      g.appendChild(svgEl("polygon", { points: a.head.map((p) => p.join(",")).join(" "), fill: c }));
      return g;
    }
    if (sh.type === "rect") {
      return svgEl("rect", Object.assign({ x: Math.min(x1, x2), y: Math.min(y1, y2), width: Math.abs(x2 - x1),
        height: Math.abs(y2 - y1) }, st, { "stroke-linejoin": "miter" }));
    }
    return svgEl("ellipse", Object.assign({ cx: (x1 + x2) / 2, cy: (y1 + y2) / 2, rx: Math.abs(x2 - x1) / 2, ry: Math.abs(y2 - y1) / 2 }, st));
  }
  function drawShape(ctx, sh) {
    const c = sh.color, w = sh.width, P = sh.points;
    ctx.strokeStyle = ctx.fillStyle = c;
    ctx.lineWidth = w;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.beginPath();
    if (sh.type === "pen") {
      if (P.length === 1) { ctx.arc(P[0][0], P[0][1], w / 2, 0, 2 * Math.PI); ctx.fill(); return; }
      P.forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])));
      ctx.stroke();
      return;
    }
    if (sh.type === "text") {
      ctx.font = "bold " + sh.size + "px " + FONT;
      ctx.textBaseline = "alphabetic";
      ctx.lineWidth = 2 * textHalo(sh.size);
      ctx.strokeStyle = "#ffffff";
      ctx.strokeText(sh.text, P[0][0], P[0][1]);
      ctx.fillText(sh.text, P[0][0], P[0][1]);
      return;
    }
    const [[x1, y1], [x2, y2]] = P;
    if (sh.type === "line" || sh.type === "arrow") {
      const a = sh.type === "arrow" ? arrowHead(x1, y1, x2, y2, w) : null;
      ctx.moveTo(x1, y1);
      ctx.lineTo(a ? a.end[0] : x2, a ? a.end[1] : y2);
      ctx.stroke();
      if (a) { ctx.beginPath(); a.head.forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1]))); ctx.closePath(); ctx.fill(); }
    } else if (sh.type === "rect") {
      ctx.lineJoin = "miter";
      ctx.strokeRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
    } else {
      ctx.ellipse((x1 + x2) / 2, (y1 + y2) / 2, Math.abs(x2 - x1) / 2, Math.abs(y2 - y1) / 2, 0, 0, 2 * Math.PI);
      ctx.stroke();
    }
  }
  function renderDone() {
    doneG.textContent = "";
    if (mk) mk.shapes.forEach((sh) => doneG.appendChild(shapeSvg(sh)));
    syncBar();
  }
  function renderLive() {
    liveG.textContent = "";
    if (mk && mk.live) liveG.appendChild(shapeSvg(mk.live));
  }

  // ---- drawing with mouse, pen (Apple Pencil) or finger
  const toImg = (p) => [r1((p.x - tx) / s), r1((p.y - ty) / s)];
  function constrain(t, a, b, shift) {
    if (!shift) return b;
    const dx = b[0] - a[0], dy = b[1] - a[1];
    if (t === "rect" || t === "ellipse") {   // square / circle
      const m = Math.max(Math.abs(dx), Math.abs(dy));
      return [r1(a[0] + Math.sign(dx || 1) * m), r1(a[1] + Math.sign(dy || 1) * m)];
    }
    const ang = Math.round(Math.atan2(dy, dx) / (Math.PI / 4)) * (Math.PI / 4), d = Math.hypot(dx, dy);
    return [r1(a[0] + Math.cos(ang) * d), r1(a[1] + Math.sin(ang) * d)];
  }
  function mkDown(e) {
    if (!mk || mk.saving) return false;
    if (e.target === textEl) return true; // typing a label: let the input have it
    if (e.pointerType === "pen") mk.sawPen = true;
    if (mk.ptr != null) {
      if (e.pointerType === "touch" && mk.ptrType === "touch" && Date.now() - mk.t0 < TOUCH_PINCH_MS) {
        // two fingers: that was the start of a pinch, not a stroke
        ptrs.set(mk.ptr, Object.assign({}, mk.lastP, { type: "touch" }));
        mk.ptr = null;
        mk.live = null;
        renderLive();
        return false;
      }
      return true; // one shape at a time (a palm or second finger is ignored)
    }
    if (mk.editing) { commitText(); return true; }
    if (e.pointerType === "touch" && (mk.sawPen || ptrs.size)) return false; // with a pencil, fingers navigate
    if (e.pointerType === "mouse" && e.button !== 0) return false;
    if (prefs.tool === "pan" || spaceDown) return false;
    try { stage.setPointerCapture(e.pointerId); } catch (err) { /* synthetic */ }
    const p = local(e), ip = toImg(p);
    mk.ptr = e.pointerId;
    mk.ptrType = e.pointerType;
    mk.t0 = Date.now();
    mk.lastP = p;
    mk.downP = p;
    const thick = !!prefs.thick, u = mk.unit;
    if (prefs.tool === "text") { mk.live = null; return true; }
    mk.live = { type: prefs.tool, color: prefs.color, width: r1((thick ? 7 : 2.5) * u),
      points: prefs.tool === "pen" ? [ip] : [ip, ip] };
    renderLive();
    return true;
  }
  function mkMove(e) {
    if (!mk || e.pointerId !== mk.ptr) return false;
    const evs = e.getCoalescedEvents ? e.getCoalescedEvents() : [];
    mk.lastP = local(e);
    const sh = mk.live;
    if (!sh) return true;
    if (sh.type === "pen") {
      const minD = 1.5 / s; // skip points closer than 1.5 screen px
      (evs.length ? evs : [e]).forEach((ev) => {
        const q = toImg(local(ev)), last = sh.points[sh.points.length - 1];
        if (Math.hypot(q[0] - last[0], q[1] - last[1]) >= minD) sh.points.push(q);
      });
      const path = liveG.firstChild;
      if (path && path.tagName === "path") path.setAttribute("d", penD(sh.points));
      else renderLive();
    } else {
      sh.points = [sh.points[0], constrain(sh.type, sh.points[0], toImg(mk.lastP), e.shiftKey)];
      renderLive();
    }
    return true;
  }
  function mkUp(e) {
    if (!mk || e.pointerId !== mk.ptr) return false;
    const sh = mk.live, p = local(e);
    mk.ptr = null;
    mk.live = null;
    renderLive();
    if (e.type === "pointercancel") return true;
    if (prefs.tool === "text") {
      if (Math.hypot(p.x - mk.downP.x, p.y - mk.downP.y) < 10) openText(mk.downP);
      return true;
    }
    if (!sh) return true;
    if (sh.type !== "pen") {
      const [[x1, y1], [x2, y2]] = sh.points;
      const big = sh.type === "line" || sh.type === "arrow" ? Math.hypot(x2 - x1, y2 - y1) * s >= 4
        : Math.abs(x2 - x1) * s >= 4 || Math.abs(y2 - y1) * s >= 4;
      if (!big) return true; // a click, not a shape
    }
    commit(mk.shapes.concat([sh]));
    return true;
  }

  // ---- text labels: an input over the image; Enter or a click elsewhere places it
  function textSize() { return r1((prefs.thick ? 30 : 18) * mk.unit); }
  function openText(p) {
    const size = textSize();
    mk.editing = { p, ip: toImg(p), size, color: prefs.color };
    const px = Math.max(14, size * s);
    Object.assign(textEl.style, { left: p.x + "px", top: p.y - px * 0.75 + "px", fontSize: px + "px", color: prefs.color });
    textEl.value = "";
    textEl.hidden = false;
    textEl.focus();
  }
  function commitText() {
    const ed = mk && mk.editing;
    if (!ed) return;
    mk.editing = null;
    const text = textEl.value.trim();
    textEl.hidden = true;
    textEl.value = "";
    // the click point is the middle of the text's height; store its baseline
    if (text) commit(mk.shapes.concat([{ type: "text", color: ed.color, size: ed.size, text,
      points: [[ed.ip[0], r1(ed.ip[1] + ed.size * 0.35)]] }]));
  }
  function cancelText() {
    if (mk) mk.editing = null;
    if (textEl) { textEl.hidden = true; textEl.value = ""; }
  }
  function onTextKey(e) {
    if (e.key === "Enter") { e.preventDefault(); commitText(); dlg.focus(); }
    else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancelText(); dlg.focus(); }
  }

  function markupKey(e) {
    const k = e.key, mod = e.ctrlKey || e.metaKey;
    if (mod && (k === "z" || k === "Z")) { if (e.shiftKey) redo(); else undo(); return true; }
    if (mod && (k === "y" || k === "Y")) { redo(); return true; }
    if (mod || e.altKey) return false;
    if (k === " ") { spaceDown = true; return true; } // hold Space and drag to pan
    if (k === "ArrowLeft" || k === "ArrowRight") return true; // no paging while drawing
    const tool = TOOLS.find((x) => x[2] === k);
    if (tool) { setPref("tool", tool[0]); return true; }
    return false;
  }

  // ---- save
  function renderPng() {
    // The browser's rendering of the same shapes; the server uses its own when it can.
    return new Promise((resolve) => {
      if (natW * natH > MAX_CANVAS_PX) return resolve(null);
      try {
        const cv = document.createElement("canvas");
        cv.width = natW;
        cv.height = natH;
        const ctx = cv.getContext("2d");
        ctx.drawImage(img, 0, 0, natW, natH);
        mk.shapes.forEach((sh) => drawShape(ctx, sh));
        cv.toBlob((b) => resolve(b), "image/png");
      } catch (e) { resolve(null); }
    });
  }
  async function saveMarkup() {
    if (!mk || mk.saving) return;
    commitText();
    if (!mk.shapes.length) { setStatus("Draw something first.", true); return; }
    mk.saving = true;
    syncBar();
    setStatus("Saving…");
    const m = mk;
    try {
      const fd = new FormData();
      fd.append("markup", JSON.stringify({ width: natW, height: natH, shapes: m.shapes }));
      fd.append("note", noteEl.value);
      const png = await renderPng();
      if (png) fd.append("png", png, "markup.png");
      const r = await fetch("/api/items/" + m.item + "/attachments/" + m.src.id + "/markups", { method: "POST", body: fd });
      let data = null;
      try { data = await r.json(); } catch (e) { /* non-JSON */ }
      if (!r.ok) {
        if (r.status === 401 && hooks.onAuth) hooks.onAuth();
        throw new Error((data && data.error) || r.status + " " + r.statusText);
      }
      if (mk !== m) return;
      endMarkup(true);
      const entry = { id: data.id, href: data.png.href, label: data.png.label, item: m.item,
        markupOf: data.source_id, srcHref: data.source ? data.source.href : m.src.href };
      list = list.concat([entry]);
      idx = list.length - 1;
      show();
      if (hooks.onSaved) hooks.onSaved(data);
    } catch (e) {
      if (mk === m) { m.saving = false; syncBar(); setStatus("Not saved: " + e.message, true); }
    }
  }

  window.Viewer = { open, close, wheelIsZoom, isOpen: () => !!(dlg && dlg.open), marking: () => !!mk };
})();
