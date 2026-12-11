// Browser test for owner sign-in: a browser without the owner cookie sees the
// sign-in prompt and can't answer; opening the one-time link signs it in.
//   node auth_test.js BASE   (tests/browser/run.js starts a throwaway server and sets RD_DATA_DIR)
const fs = require("fs");
const path = require("path");
const { launch, client } = require("./lib");
const ok = (c, m) => { console.log((c ? "  ok: " : "  FAIL: ") + m); if (!c) process.exitCode = 1; };
(async () => {
  const b = await launch();
  const [B] = process.argv.slice(2);
  const { J } = client(B);
  const item = await J("POST", "/api/items", { title: "[auth test] pick one", project: "atest" + Date.now().toString(36),
    options: [{ label: "Yes", recommended: true }, { label: "No" }] });
  try {
    const ctx = await b.newContext({ viewport: { width: 1280, height: 900 } });
    const p = await ctx.newPage();
    p.on("pageerror", (e) => { console.log("  pageerror", e.message); process.exitCode = 1; });
    await p.goto(B + "/item/" + item.id, { waitUntil: "networkidle" });
    ok(await p.locator("#signin").isVisible(), "signed out: the sign-in prompt is shown");
    await p.locator('#ans-form input[name="choice"]').first().check();
    await p.click("#ans-submit");
    await p.locator("#toast", { hasText: "sign-in" }).waitFor({ timeout: 5000 });
    ok((await J("GET", "/api/items/" + item.id)).answers.length === 0, "signed out: the answer is refused");
    const link = fs.readFileSync(path.join(process.env.RD_DATA_DIR, "login-link.txt"), "utf8").trim();
    await p.goto(B + new URL(link).pathname + new URL(link).search, { waitUntil: "networkidle" });
    ok(new URL(p.url()).pathname === "/" && !p.url().includes("code="), "the sign-in link lands on the desk without the code in the URL");
    const cookie = (await ctx.cookies()).find((c) => c.name === "rd_owner");
    ok(cookie && cookie.httpOnly && cookie.sameSite === "Strict", "owner cookie is HttpOnly + SameSite=Strict");
    ok(!(await p.locator("#signin").isVisible()), "signed in: no sign-in prompt");
    ok(await p.evaluate(() => document.cookie.indexOf("rd_owner") === -1), "page script can't read the cookie");
    await p.goto(B + "/item/" + item.id, { waitUntil: "networkidle" });
    await p.locator('#ans-form input[name="choice"]').first().check();
    await p.click("#ans-submit");
    await p.locator("#toast", { hasText: "Answer submitted" }).waitFor({ timeout: 5000 });
    const it = await J("GET", "/api/items/" + item.id);
    ok(it.answers.length === 1 && it.answers[0].choices[0] === "o1", "signed in: the answer is stored");
    await ctx.close();
  } finally {
    await J("DELETE", "/api/items/" + item.id);
    await b.close();
  }
})();
