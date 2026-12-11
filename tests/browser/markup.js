#!/usr/bin/env node
// Browser test for image markup (static/viewer.js markup mode + server.py add_markup).
//
// Starts a throwaway server (own port, temporary data directory), files an item with
// an image through `rd`, signs in through the one-time link like a person would, then:
// draws every tool with the mouse, undo/redo (buttons and keys), zooms and checks the
// drawing layer stays on the image and that shapes land in image pixels, draws with a
// pen pointer (Apple Pencil) and checks a finger then pans instead of drawing, saves
// with a note, checks the result through the API (`rd markups`, the PNG, the JSON,
// `rd changes`), the thumbnail under the source image and the original <-> markup
// toggle; then draws with a finger on a phone viewport, and checks that a browser
// without the owner sign-in can't save.
//
//   cd tests/browser && node markup.js
//   PLAYWRIGHT_CORE=/path/to/node_modules/playwright-core CHROMIUM_PATH=/path/to/chrome node markup.js
//   RD_SHOTS=/some/dir  keeps the screenshots (default: a temporary directory, printed)
"use strict";
const fs = require("fs");
const os = require("os");
const path = require("path");
const net = require("net");
const zlib = require("zlib");
const { spawn, execFileSync } = require("child_process");

let pw;
try { pw = require(process.env.PLAYWRIGHT_CORE || "playwright-core"); } catch (e) {
  console.error("playwright-core not found: npm install it here, or set PLAYWRIGHT_CORE"); process.exit(2);
}
const ROOT = path.resolve(__dirname, "..", "..");
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), "rd-markup-"));
const DATA = path.join(TMP, "data");
const SHOTS = process.env.RD_SHOTS || path.join(TMP, "shots");
fs.mkdirSync(SHOTS, { recursive: true });
let BASE = "", server = null, browser = null;

function check(cond, msg) { if (!cond) throw new Error("FAILED: " + msg); console.log("  ok:", msg); }
const near = (a, b, tol) => Math.abs(a - b) <= tol;
// page.waitForFunction compiles its predicate with eval, which the desk's CSP
// (script-src 'self') blocks; poll with page.evaluate instead.
async function until(page, fn, arg, timeout = 10000) {
  const end = Date.now() + timeout;
  while (!(await page.evaluate(fn, arg))) {
    if (Date.now() > end) throw new Error("timed out waiting for " + fn.toString().slice(0, 80));
    await new Promise((r) => setTimeout(r, 50));
  }
}

function pngFile(w, h) {
  // white with a light grid, so drawings are visible in screenshots
  const raw = Buffer.alloc((w * 3 + 1) * h, 255);
  for (let y = 0; y < h; y++) {
    raw[y * (w * 3 + 1)] = 0;
    for (let x = 0; x < w; x++) if (x % 50 === 0 || y % 50 === 0) raw.fill(200, y * (w * 3 + 1) + 1 + x * 3, y * (w * 3 + 1) + 4 + x * 3);
  }
  const chunk = (t, d) => { const l = Buffer.alloc(4); l.writeUInt32BE(d.length); const c = Buffer.alloc(4); c.writeUInt32BE(zlib.crc32(Buffer.concat([Buffer.from(t), d])) >>> 0); return Buffer.concat([l, Buffer.from(t), d, c]); };
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4); ihdr[8] = 8; ihdr[9] = 2;
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk("IHDR", ihdr), chunk("IDAT", zlib.deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
}
const pngSize = (b) => [b.readUInt32BE(16), b.readUInt32BE(20)];

function freePort() {
  return new Promise((res) => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => res(p)); }); });
}
async function startServer() {
  const port = await freePort();
  BASE = "http://127.0.0.1:" + port;
  const log = fs.openSync(path.join(TMP, "server.log"), "w");
  server = spawn("python3", [path.join(ROOT, "server.py"), "--port", String(port)], { env: Object.assign({}, process.env, { RD_DATA_DIR: DATA }), stdio: ["ignore", log, log] });
  for (let i = 0; i < 100; i++) {
    try { if ((await fetch(BASE + "/healthz")).ok) return; } catch (e) { /* not yet */ }
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error("server did not start: " + fs.readFileSync(path.join(TMP, "server.log"), "utf8"));
}
const rd = (...args) => execFileSync("python3", [path.join(ROOT, "rd"), ...args], { env: Object.assign({}, process.env, { RD_URL: BASE }), encoding: "utf8" });
const getJson = async (p) => (await fetch(BASE + p)).json();
const loginLink = () => fs.readFileSync(path.join(DATA, "login-link.txt"), "utf8").trim().split(/\s+/).find((x) => x.includes("/login?code="));

// screen point of an image pixel, from the viewer's transformed <img>
async function imgPt(page, x, y) {
  return page.evaluate(([x, y]) => {
    const im = document.querySelector(".vimg"), r = im.getBoundingClientRect();
    return { x: r.left + x * r.width / im.naturalWidth, y: r.top + y * r.height / im.naturalHeight };
  }, [x, y]);
}
async function drag(page, a, b, steps = 8) {
  const p = await imgPt(page, a[0], a[1]), q = await imgPt(page, b[0], b[1]);
  await page.mouse.move(p.x, p.y);
  await page.mouse.down();
  for (let i = 1; i <= steps; i++) await page.mouse.move(p.x + (q.x - p.x) * i / steps, p.y + (q.y - p.y) * i / steps);
  await page.mouse.up();
}
async function openImage(page, id) {
  // the item page renders, then wires its thumbnails after one more request
  const sel = '.atts .thumb[data-id="' + id + '"]';
  await until(page, (sel) => { const b = document.querySelector(sel); return !!(b && b.onclick); }, sel);
  await page.click(sel);
  await page.waitForSelector(".vimg.ready");
}
const nShapes = (page) => page.evaluate(() => document.querySelector(".vmark .mdone").childElementCount);
// synthetic pointer stroke (pointerType "pen" = Apple Pencil, "touch" = finger)
async function pointerStroke(page, type, pts, id) {
  const scr = [];
  for (const p of pts) scr.push(await imgPt(page, p[0], p[1]));
  await page.evaluate(([type, scr, id]) => {
    const st = document.querySelector(".vstage");
    const ev = (k, p) => st.dispatchEvent(new PointerEvent(k, { pointerId: id, pointerType: type, isPrimary: true, clientX: p.x, clientY: p.y, button: k === "pointermove" ? -1 : 0, buttons: k === "pointerup" ? 0 : 1, bubbles: true }));
    ev("pointerdown", scr[0]);
    scr.slice(1).forEach((p) => ev("pointermove", p));
    ev("pointerup", scr[scr.length - 1]);
  }, [type, scr, id]);
}

async function desktop(iid, srcId) {
  console.log("desktop: draw, undo/redo, zoom, pen, save");
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 820 } });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(loginLink());
  check((await ctx.cookies()).some((c) => c.name === "rd_owner"), "signed in through the one-time link");
  await page.goto(BASE + "/item/" + iid);
  await openImage(page, srcId);
  check(await page.isVisible(".vmk"), "the viewer offers Mark up on an image");
  await page.click(".vmk");
  await page.waitForSelector(".mbar:not([hidden])");
  check(await page.isVisible('.mtool[data-v="pen"][aria-pressed="true"]'), "markup mode opens with the pen");

  await drag(page, [100, 100], [220, 160], 12);
  check(await nShapes(page) === 1, "pen stroke drawn");
  await page.keyboard.press("a");
  await drag(page, [300, 300], [520, 200]);
  check(await nShapes(page) === 2, "arrow drawn (key a)");
  await page.click('[data-act="mundo"]');
  check(await nShapes(page) === 1, "Undo removes the arrow");
  await page.click('[data-act="mredo"]');
  check(await nShapes(page) === 2, "Redo brings it back");
  await page.keyboard.press("Control+z");
  check(await nShapes(page) === 1, "Ctrl+Z undoes");
  await page.keyboard.press("Control+Shift+z");
  check(await nShapes(page) === 2, "Ctrl+Shift+Z redoes");
  await page.keyboard.press("l");
  await drag(page, [60, 420], [260, 440]);
  check(await nShapes(page) === 3, "line drawn (key l)");

  // zoom in about a point; the drawing layer must stay on the image
  const c = await imgPt(page, 300, 300);
  await page.mouse.move(c.x, c.y);
  for (let i = 0; i < 4; i++) await page.mouse.wheel(0, -120);
  await page.waitForTimeout(100);
  const boxes = await page.evaluate(() => {
    const a = document.querySelector(".vimg").getBoundingClientRect(), b = document.querySelector(".vmark").getBoundingClientRect();
    return { a: [a.left, a.top, a.width, a.height], b: [b.left, b.top, b.width, b.height], zoom: document.querySelector(".vzoom").textContent };
  });
  check(boxes.a.every((v, i) => near(v, boxes.b[i], 1.5)), "zoomed to " + boxes.zoom + ": the drawing layer still covers the image exactly");
  await page.click('.mcolor[data-v="#0b6fe0"]');
  await page.click('.mwidth[data-v="thick"]');
  await page.keyboard.press("r");
  await drag(page, [250, 250], [340, 330]);
  await page.keyboard.press("c");
  await drag(page, [360, 260], [420, 320]);
  check(await nShapes(page) === 5, "box and circle drawn while zoomed in, in blue, thick");
  await page.keyboard.press("0"); // back to fit
  await page.waitForTimeout(250);
  await page.keyboard.press("t");
  const tp = await imgPt(page, 560, 80);
  await page.mouse.click(tp.x, tp.y);
  await page.waitForSelector(".mtext:not([hidden])");
  await page.keyboard.type("via here");
  await page.keyboard.press("Enter");
  check(await nShapes(page) === 6, "text label placed");

  await page.keyboard.press("p");
  await pointerStroke(page, "pen", [[600, 300], [640, 330], [680, 320], [720, 360]], 7);
  check(await nShapes(page) === 7, "Apple Pencil (pointerType pen) draws");
  const before = await page.evaluate(() => document.querySelector(".vimg").style.transform);
  await pointerStroke(page, "touch", [[400, 400], [380, 380], [350, 350]], 8);
  const after = await page.evaluate(() => document.querySelector(".vimg").style.transform);
  check(await nShapes(page) === 7 && before !== after, "after the pencil, a finger pans instead of drawing");
  await page.screenshot({ path: path.join(SHOTS, "markup-desktop-drawing.png") });

  await page.fill(".mnote", "Route the trace under the shield, not around it");
  await page.click('[data-act="msave"]');
  await until(page, () => /Markup 1 of/.test(document.querySelector(".vcap").textContent));
  check(await page.isHidden(".mbar"), "saved: markup mode closes and the viewer shows the new markup");
  check(await page.isVisible(".vorig"), "the markup offers Show original");
  const mkSrc = await page.getAttribute(".vimg", "src");
  await page.click(".vorig");
  await until(page, (s) => document.querySelector(".vimg").getAttribute("src") !== s, mkSrc);
  check((await page.textContent(".vcap")).includes("(original)") && (await page.textContent(".vorig")) === "Show markup", "toggle shows the original");
  await page.click(".vorig");
  check((await page.getAttribute(".vimg", "src")) === mkSrc, "toggle back shows the markup");
  await page.screenshot({ path: path.join(SHOTS, "markup-desktop-saved.png") });
  await page.keyboard.press("Escape");
  await page.waitForSelector('.atts .mkups .thumb');
  const fig = await page.$$eval(".atts figure", (fs) => fs.map((f) => ({ src: f.querySelector(".thumb").dataset.id, mk: [...f.querySelectorAll(".mkups .thumb")].map((b) => b.dataset.id) })));
  check(fig.length === 1 && fig[0].src === String(srcId) && fig[0].mk.length === 1, "the markup is a thumbnail under its source image, not a separate image");
  await page.click(".mkups .thumb");
  await page.waitForSelector(".vimg.ready");
  check((await page.textContent(".vcap")).startsWith("Markup 1 of"), "clicking the thumbnail opens the markup");
  await page.screenshot({ path: path.join(SHOTS, "markup-desktop-item.png") });
  await page.keyboard.press("Escape");
  await page.screenshot({ path: path.join(SHOTS, "markup-desktop-item-page.png"), fullPage: true });
  check(!errors.length, "no page errors" + (errors.length ? ": " + errors.join("; ") : ""));
  await ctx.close();
}

async function apiChecks(iid, srcId, t0) {
  console.log("API and rd");
  const d = await getJson("/api/items/" + iid + "/markups");
  check(d.markups.length === 1, "one markup listed");
  const m = d.markups[0];
  check(m.source_id === srcId && m.note.startsWith("Route the trace") && m.author === "owner", "linked to its source, with the note, by the owner");
  check(["arrow", "ellipse", "line", "pen", "rect", "text"].every((t) => m.tools.includes(t)), "every tool is in the saved shapes: " + m.tools.join(","));
  const doc = await getJson(m.json_href);
  const rect = doc.shapes.find((s) => s.type === "rect");
  check(rect && near(rect.points[0][0], 250, 2) && near(rect.points[0][1], 250, 2) && near(rect.points[1][0], 340, 2) && near(rect.points[1][1], 330, 2),
    "the box drawn while zoomed in is stored in image pixels: " + JSON.stringify(rect && rect.points));
  const txt = doc.shapes.find((s) => s.type === "text");
  check(txt && txt.text === "via here", "text label stored");
  check(rect.color === "#0b6fe0" && rect.width > doc.shapes[0].width, "colour and thick width stored");
  const png = Buffer.from(await (await fetch(BASE + m.png.href)).arrayBuffer());
  check(pngSize(png).join("x") === "800x500", "flattened PNG has the source's size (" + doc.rendered_by + " rendering)");
  const out = path.join(TMP, "got.png");
  const o = rd("fetch-attachment", "D-" + iid, String(m.id), "-o", out);
  check(fs.existsSync(out) && fs.existsSync(path.join(TMP, "got.json")) && /markup vector JSON/.test(o), "rd fetch-attachment writes the PNG and the JSON");
  check(/MARKUP|#\d+ on #/.test(rd("markups", String(iid))), "rd markups lists it");
  const ch = JSON.parse(rd("changes", "--since", t0));
  check(ch.markups.some((x) => x.id === m.id && x.item_id === iid), "rd changes reports the markup");
}

async function phone(iid, srcId) {
  console.log("phone: finger drawing");
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  await page.goto(loginLink());
  await page.goto(BASE + "/item/" + iid);
  await openImage(page, srcId);
  await page.click(".vmk");
  await page.waitForSelector(".mbar:not([hidden])");
  const cdp = await ctx.newCDPSession(page);
  const a = await imgPt(page, 100, 300), b = await imgPt(page, 500, 380);
  await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: a.x, y: a.y }] });
  for (let i = 1; i <= 8; i++) await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: a.x + (b.x - a.x) * i / 8, y: a.y + (b.y - a.y) * i / 8 }] });
  await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  check(await nShapes(page) === 1, "a finger draws when no pencil is in use");
  await page.screenshot({ path: path.join(SHOTS, "markup-phone.png") });
  await ctx.close();
}

async function signedOut(iid, srcId) {
  console.log("signed out: save refused");
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 820 } });
  const page = await ctx.newPage();
  await page.goto(BASE + "/item/" + iid);
  await openImage(page, srcId);
  await page.click(".vmk");
  await drag(page, [100, 100], [300, 200]);
  await page.click('[data-act="msave"]');
  await until(page, () => /sign-in/.test(document.querySelector(".mstatus").textContent));
  check(await page.isVisible("#signin"), "without the owner sign-in, saving is refused and the sign-in banner shows");
  check((await getJson("/api/items/" + iid + "/markups")).markups.length === 1, "nothing was saved");
  page.on("dialog", (d) => d.accept());
  await page.click('[data-act="mcancel"]');
  check(await page.isHidden(".mbar"), "Cancel (confirmed) leaves markup mode");
  await ctx.close();
}

(async () => {
  let ok = false;
  try {
    await startServer();
    const t0 = (await getJson("/healthz")).now;
    const img = path.join(TMP, "layout.png");
    fs.writeFileSync(img, pngFile(800, 500));
    const iid = +rd("new", "--title", "Route the RF trace", "--attach", img).match(/created #(\d+)/)[1];
    const srcId = (await getJson("/api/items/" + iid)).attachments[0].id;
    browser = await pw.chromium.launch(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {});
    await desktop(iid, srcId);
    await apiChecks(iid, srcId, t0);
    await phone(iid, srcId);
    await signedOut(iid, srcId);
    ok = true;
  } catch (e) {
    console.error(e.stack || e.message);
  } finally {
    if (browser) await browser.close();
    if (server) server.kill();
    console.log("screenshots: " + SHOTS);
    if (ok && !process.env.RD_SHOTS) fs.rmSync(path.join(TMP, "data"), { recursive: true, force: true });
    console.log(ok ? "PASS" : "FAIL (server log in " + TMP + ")");
    process.exit(ok ? 0 : 1);
  }
})();
