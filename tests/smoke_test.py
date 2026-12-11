#!/usr/bin/env python3
"""End-to-end smoke test for Review Desk.

Starts its own server on a free port with a throwaway data directory, then:
creates items through the rd CLI (options, PNG, link, HTML and Markdown files),
answers and comments as the owner (with the owner token from the data
directory, as an owner script would), reads them back
with `rd changes`, checks upload sanitising and file headers, reference linking,
blocking links, workstream requests, the review queue and owner TODOs, and
owner authentication (sign-in link, cookie, CSRF, agents can't act as the owner,
options locked once answered), owner markup on images (save, list, fetch,
change event, refusals), and deletes what it created. Stops the server
at the end. Exit 0 = pass.

    python3 tests/smoke_test.py
"""

import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RD = os.path.join(ROOT, "rd")
SERVER = os.path.join(ROOT, "server.py")
TMP = tempfile.mkdtemp(prefix="rd-smoke-")
DATA = os.path.join(TMP, "data")
BASE = ""
OWNER = {}  # Authorization header with the owner token, read from the data directory
created = []

# Reference linking is off by default; the test turns every kind on.
REF_ENV = {
    "RD_PR_URL_BASE": "https://github.com/example/project/pull/",
    "RD_ISSUE_PREFIXES": "ABC",
    "RD_ISSUE_URL": "https://tracker.example.com/browse/{id}",
}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_git_repo():
    """A throwaway repo with one commit, so commit hashes can be recognised. None without git."""
    if not shutil.which("git"):
        return None, None
    d = os.path.join(TMP, "repo")
    os.makedirs(d)
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    for cmd in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "first"]):
        subprocess.run(["git", "-C", d, *cmd], check=True, env=env, capture_output=True)
    sha = subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], capture_output=True, text=True,
                         check=True).stdout.strip()
    return d, sha


GIT_REPO, GIT_SHA = make_git_repo()
if GIT_REPO:
    REF_ENV["RD_GIT_DIR"] = GIT_REPO


def start_server():
    global BASE
    port = free_port()
    BASE = f"http://127.0.0.1:{port}"
    env = dict(os.environ, RD_DATA_DIR=DATA, **REF_ENV)
    log = open(os.path.join(TMP, "server.log"), "w")
    proc = subprocess.Popen([sys.executable, SERVER, "--port", str(port)], env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    for _ in range(100):
        try:
            urllib.request.urlopen(BASE + "/healthz", timeout=1)
            break
        except OSError:
            if proc.poll() is not None:
                break
            time.sleep(0.1)
    else:
        proc.kill()
    if proc.poll() is not None:
        raise SystemExit("server did not start:\n" + open(os.path.join(TMP, "server.log")).read())
    os.environ["RD_URL"] = BASE  # for the rd subprocesses
    with open(os.path.join(DATA, "owner-token")) as f:
        OWNER["Authorization"] = "Bearer " + f.read().strip()
    return proc


def rd(*args):
    r = subprocess.run([sys.executable, RD, *args], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"rd {' '.join(args)} failed: {r.stderr}")
    return r.stdout


def req(method, path, data=None, headers=None):
    """An unauthenticated request: what an agent (or anyone else on the network) can send."""
    rq = urllib.request.Request(BASE + path, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(rq, timeout=30) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def oreq(method, path, data=None, headers=None):
    """The same request with the owner credential."""
    return req(method, path, data, dict(headers or {}, **OWNER))


def multipart(fields, files):
    b = uuid.uuid4().hex
    out = []
    for k, v in fields:
        out.append(f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    for k, fn, data, ct in files:
        out.append(f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{fn}\"\r\n"
                   f"Content-Type: {ct}\r\n\r\n".encode() + data + b"\r\n")
    out.append(f"--{b}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={b}"


def png(w=8, h=8):
    rows = b"".join(b"\x00" + b"".join(bytes([x * 32 % 256, y * 32 % 256, 160]) for x in range(w)) for y in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  ok:", msg)


def main():
    t0 = json.loads(req("GET", "/healthz")[2])["now"]
    tmp = os.path.join(TMP, "files")
    os.makedirs(tmp)
    p_png = os.path.join(tmp, "smoke chart.png")
    with open(p_png, "wb") as f:
        f.write(png())
    p_md = os.path.join(tmp, "notes.md")
    with open(p_md, "w") as f:
        f.write("# Notes\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
    p_html = os.path.join(tmp, "evil.html")
    with open(p_html, "w") as f:
        f.write("<script>alert(1)</script>")
    body = os.path.join(tmp, "body.md")
    with open(body, "w") as f:
        f.write("## Smoke\n\n- one\n- two\n\n<b>not html</b>\n")

    print("create item via rd")
    o = rd("new", "--title", "[smoke test] throwaway item", "--body-file", body, "--tag", "smoke",
           "--priority", "blocking", "--option", "Alpha|first choice|recommended",
           "--option", "Beta|second choice", "--attach", p_png,
           "--attach", "https://github.com/example/example/pull/1")
    iid = int(o.split()[1].lstrip("#"))
    created.append(iid)
    rd("attach", str(iid), p_md, "--label", "notes")
    rd("attach", str(iid), p_html)
    rd("comment", str(iid), "--body", "assistant follow-up")
    it = json.loads(rd("show", str(iid), "--json"))
    check(len(it["options"]) == 2 and it["options"][0]["recommended"], "options stored, first recommended")
    atts = {a["filename"] or a["kind"]: a for a in it["attachments"]}
    check("smoke_chart.png" in atts, "png filename sanitised to smoke_chart.png")
    check(any(a["kind"] == "link" for a in it["attachments"]), "link attachment present")

    print("file serving headers")
    st, h, data = req("GET", atts["smoke_chart.png"]["href"])
    check(st == 200 and h["Content-Type"] == "image/png" and data.startswith(b"\x89PNG"), "png served as image/png")
    check(h["Content-Disposition"].startswith("inline"), "png inline")
    check("sandbox" in h.get("Content-Security-Policy", ""), "files carry CSP sandbox")
    st, h, _ = req("GET", atts["evil.html"]["href"])
    check(h["Content-Disposition"].startswith("attachment"), "html served as download by default")
    st, h, _ = req("GET", atts["notes.md"]["href"])
    check(h["Content-Disposition"].startswith("attachment"), "md downloadable")
    st, h, _ = req("GET", atts["notes.md"]["href"] + "?mode=raw")
    check(h["Content-Type"].startswith("text/plain"), "md raw view is text/plain")

    print("pages")
    for path in ("/", f"/item/{iid}", "/static/app.js", "/static/md.js", "/static/app.css"):
        st, h, _ = req("GET", path)
        check(st == 200, f"GET {path} 200")

    print("owner answers + comments (browser endpoints)")
    st, _, _ = oreq("POST", f"/api/items/{iid}/answer", json.dumps({"choices": ["o1", "o2"]}).encode(),
                   {"Content-Type": "application/json"})
    check(st == 400, "single-select rejects two choices")
    data, ct = multipart([("choice", "o1"), ("text", "Go with alpha.")],
                         [("file", "../../etc/answer.txt", b"owner file", "text/plain")])
    st, _, b = oreq("POST", f"/api/items/{iid}/answer", data, {"Content-Type": ct})
    check(st == 201, "answer accepted")
    st, _, _ = oreq("POST", f"/api/items/{iid}/comments",
                   json.dumps({"body": "owner reply", "author": "owner"}).encode(),
                   {"Content-Type": "application/json"})
    check(st == 201, "owner comment accepted")
    st, _, b = oreq("GET", f"/api/items/{iid}?view=owner")
    it = json.loads(b)
    check(it["status"] == "answered", "status -> answered")
    check("prev_owner_seen" in it, "owner view reports the previous visit")
    it2 = json.loads(req("GET", f"/api/items/{iid}")[2])
    check(it2["owner_seen"] is not None, "owner_seen recorded by owner view")
    ans_file = [a for a in it["attachments"] if a["answer_id"]]
    check(ans_file and ans_file[0]["filename"] == "answer.txt", "answer file stored, path stripped")

    print("rd changes")
    ch = json.loads(rd("changes", "--since", t0))
    check(any(a["item_id"] == iid and a["choice_labels"] == ["Alpha"] and a["text"] == "Go with alpha."
              for a in ch["answers"]), "changes lists the answer with labels")
    check(any(c["item_id"] == iid and c["body"] == "owner reply" for c in ch["comments"]),
          "changes lists the owner comment (not the assistant one)")
    check(not any(c["body"] == "assistant follow-up" for c in ch["comments"]), "assistant comments excluded")
    ch2 = json.loads(rd("changes", "--since", ch["now"]))
    check(not ch2["answers"] and not ch2["comments"], "polling from 'now' returns nothing new")

    print("close / reopen")
    rd("close", str(iid), "--comment", "thanks")
    st, _, _ = oreq("POST", f"/api/items/{iid}/reopen", b"{}", {"Content-Type": "application/json"})
    ch3 = json.loads(rd("changes", "--since", ch["now"]))
    check(any(e["kind"] == "reopened" and e["item_id"] == iid for e in ch3["events"]), "owner reopen shows in changes")

    print("upload limit")
    big = b"\0" * (25 * 1024 * 1024 + 1)
    st, _, _ = req("POST", f"/api/items/{iid}/attachments?filename=big.bin", big)
    check(st == 413, "26 MB upload rejected with 413")

    print("xss in link url rejected")
    st, _, _ = req("POST", f"/api/items/{iid}/attachments",
                   json.dumps({"url": "javascript:alert(1)"}).encode(), {"Content-Type": "application/json"})
    check(st == 400, "javascript: link rejected")

    v2(iid, t0)
    markup_tests()


def jpost(path, obj, headers=None):
    st, _, b = req("POST", path, json.dumps(obj).encode(), dict({"Content-Type": "application/json"},
                                                                **(headers or {})))
    return st, json.loads(b or b"null")


def ojpost(path, obj):
    return jpost(path, obj, OWNER)


def v2(iid, t0):
    """Projects, blocking links, reference linking, workstream requests."""
    print("reference scanning (pure function, with and without config)")
    import importlib.util

    def load_server(name, env):
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            spec = importlib.util.spec_from_file_location(name, SERVER)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    text = ("D-3 desk #4 #569 example/project#570 ABC-71 `D-9` "
            "https://github.com/example/project/pull/571 https://tracker.example.com/browse/ABC-72 &#39;")
    srv = load_server("rdserver_on", dict(REF_ENV, RD_GIT_DIR=""))
    refs = srv.scan_refs(text)
    check({("item", "3"), ("item", "4"), ("pr", "569"), ("pr", "570"), ("pr", "571"),
           ("issue", "ABC-71"), ("issue", "ABC-72")} == refs,
          "scan_refs finds D-, desk #, #n, repo#n, issue ids, PR + issue URLs; skips code")
    off = load_server("rdserver_off", {k: "" for k in REF_ENV})
    check(off.scan_refs(text) == {("item", "3"), ("item", "4")},
          "with no RD_* reference config only desk items (D-n) are references")
    check(off.ref_url("pr", "5") is None, "no PR URL base -> no outbound PR link")

    print("projects + tag alias")
    it = json.loads(rd("show", str(iid), "--json"))
    check(it["project"] == "smoke" and it["tag"] == "smoke", "--tag sets project (alias)")
    o = rd("new", "--title", "[smoke test] blocker", "--project", "smoke2", "--priority", "soon")
    a = int(o.split()[1].lstrip("#"))
    created.append(a)
    o = rd("new", "--title", "[smoke test] blocked", "--project", "smoke2", "--blocked-by", f"D-{a}",
           "--body", f"Waits on D-{a} and desk #{iid}; see #569 and ABC-71." + (f" Fixed in {GIT_SHA[:10]}." if GIT_SHA else ""))
    b = int(o.split()[1].lstrip("#"))
    created.append(b)
    lst = json.loads(rd("list", "--project", "smoke2", "--json"))
    row = {x["id"]: x for x in lst["items"]}
    check(row[b]["open_blockers"] == [a] and row[b]["kind"] == "decision", "list: kind + open_blockers")
    check("D-%d" % b in rd("list", "--project", "smoke2"), "rd list prints D-ids and kind")

    print("blocking links")
    it = json.loads(rd("show", str(b), "--json"))
    check([x["id"] for x in it["blocked_by"]] == [a], "--blocked-by made the edge")
    rd("link", f"D-{b}", "blocks", str(iid))
    r = subprocess.run([sys.executable, RD, "link", str(iid), "blocks", str(a)], capture_output=True, text=True)
    check(r.returncode != 0 and "cycle" in r.stderr, "cycle rejected")
    st, _ = jpost("/api/links", {"src": a, "dst": a})
    check(st == 400, "self-link rejected")
    rd("unlink", f"D-{b}", "blocks", str(iid))
    it = json.loads(rd("show", str(iid), "--json"))
    check(not it["blocked_by"], "unlink removed the edge")
    rd("close", str(a))
    lst = json.loads(rd("list", "--project", "smoke2", "--status", "all", "--json"))
    check({x["id"]: x for x in lst["items"]}[b]["open_blockers"] == [], "closing the blocker unblocks")

    print("reference linking + backlinks")
    it = json.loads(rd("show", str(iid), "--json"))
    check(b in [x["id"] for x in it["mentioned_by"]], "desk #N in another item -> Mentioned by")
    it = json.loads(rd("show", str(b), "--json"))
    xr = {(x["type"], x["key"]) for x in it["xrefs"]}
    check(("pr", "569") in xr and ("issue", "ABC-71") in xr, "xrefs: PR + issue")
    check(str(iid) in it["ref_ctx"]["items"], "render context carries referenced item titles")
    ref = json.loads(rd("ref", "pr", "569"))
    check(b in [x["id"] for x in ref["items"]] and ref["url"].endswith("/pull/569"), "/api/refs/pr lists the item")
    ref = json.loads(rd("ref", "issue", "abc-71"))
    check(b in [x["id"] for x in ref["items"]] and ref["url"] == "https://tracker.example.com/browse/ABC-71",
          "/api/refs/issue lists the item, url from the RD_ISSUE_URL template")
    cfg = json.loads(req("GET", "/api/config")[2])
    check(cfg["pr_url_base"] == REF_ENV["RD_PR_URL_BASE"] and cfg["repo"] == "example/project"
          and cfg["issue_prefixes"] == ["ABC"], "/api/config exposes the reference settings")
    if GIT_SHA:
        check(("commit", GIT_SHA) in xr and it["ref_ctx"]["commits"].get(GIT_SHA[:10]) == GIT_SHA,
              "a short hash found in RD_GIT_DIR becomes a commit reference")
        ref = json.loads(rd("ref", "commit", GIT_SHA[:8]))
        check(b in [x["id"] for x in ref["items"]] and ref["url"].endswith("/commit/" + GIT_SHA),
              "/api/refs/commit resolves a short hash; GitHub commit URL derived from the PR base")
    else:
        print("  skip: git not installed, commit references not tested")
    rd("comment", str(a), "--body", f"Unblocks D-{b}.")
    it = json.loads(rd("show", str(b), "--json"))
    check(a in [x["id"] for x in it["mentioned_by"]], "comment text adds a backlink")
    for path in ("/projects", "/new", "/ref/pr/569", "/ref/issue/ABC-71", "/ref/commit/abcdef1"):
        st, _, _ = req("GET", path)
        check(st == 200, f"GET {path} 200")
    proj = json.loads(req("GET", "/api/projects")[2])["projects"]
    check(any(p["project"] == "smoke2" and p["counts"]["closed"] == 1 for p in proj), "projects rollup counts")

    print("workstream requests")
    data, ct = multipart([("title", "[smoke test] request"), ("project", "smoke2"), ("priority", "whenever"),
                          ("body", f"Please do X after D-{b}."), ("blocked_by", f"D-{b}")],
                         [("file", "spec.md", b"# spec", "text/markdown")])
    st, _, body = oreq("POST", "/api/requests", data, {"Content-Type": ct})
    w = json.loads(body)
    check(st == 201 and w["kind"] == "workstream" and w["author"] == "owner" and w["status"] == "requested",
          "owner request stored as kind=workstream, status=requested")
    created.append(w["id"])
    check(len(w["attachments"]) == 1 and w["open_blockers"] == [b], "request carries file + blocker")
    ch = json.loads(rd("changes", "--since", t0))
    check({"answers", "comments", "events", "now", "requests"} <= set(ch), "changes keeps old keys, adds requests")
    rq = [x for x in ch["requests"] if x["id"] == w["id"]]
    check(rq and rq[0]["project"] == "smoke2" and rq[0]["priority"] == "whenever" and rq[0]["blocked_by"] == [b],
          "changes.requests has id/title/project/body/priority/blocked_by")
    check(not any(e["item_id"] == w["id"] for e in ch["events"]), "request creation is not duplicated in events")
    r = subprocess.run([sys.executable, RD, "claim", str(b)], capture_output=True, text=True)
    check(r.returncode != 0, "claim refuses a decision item")
    rd("claim", f"D-{w['id']}", "--note", "on it")
    it = json.loads(rd("show", str(w["id"]), "--json"))
    check(it["status"] == "in_progress" and it["comments"][-1]["body"] == "on it", "claim -> in_progress + note")
    check("request" in rd("list", "--status", "requests"), "rd list --status requests shows it")
    rd("close", str(w["id"]))
    st, it = ojpost(f"/api/items/{w['id']}/reopen", {})
    check(it["status"] == "requested", "owner reopen of a request -> requested")

    print("pasted images on comments / answers")
    t1 = json.loads(req("GET", "/healthz")[2])["now"]
    data, ct = multipart([("body", f"Screenshot for D-{b}"), ("author", "owner")],
                         [("file", "image.png", png(), "image/png"), ("file", "pasted-2.png", png(4, 4), "image/png")])
    st, _, body = oreq("POST", f"/api/items/{b}/comments", data, {"Content-Type": ct})
    c = json.loads(body)
    check(st == 201 and len(c["attachments"]) == 2 and all(x["comment_id"] == c["id"] for x in c["attachments"]),
          "multipart comment stores its images tied to the comment")
    data, ct = multipart([("author", "owner")], [("file", "only.png", png(), "image/png")])
    st, _, _ = oreq("POST", f"/api/items/{b}/comments", data, {"Content-Type": ct})
    check(st == 201, "image-only comment accepted")
    data, ct = multipart([("author", "owner")], [("file", f"f{i}.png", png(2, 2), "image/png") for i in range(21)])
    st, _, _ = oreq("POST", f"/api/items/{b}/comments", data, {"Content-Type": ct})
    check(st == 400, "more than 20 files in one message refused")
    ch = json.loads(rd("changes", "--since", t1))
    cm = [x for x in ch["comments"] if x["id"] == c["id"]]
    check(cm and [a["filename"] for a in cm[0]["attachments"]] == ["image.png", "pasted-2.png"]
          and all(a["href"].startswith("/files/") and os.path.isfile(a["path"]) for a in cm[0]["attachments"]),
          "rd changes: comment.attachments with href + local path")
    st, _, d = req("GET", cm[0]["attachments"][0]["href"])
    check(st == 200 and d.startswith(b"\x89PNG"), "comment image served")
    it = json.loads(rd("show", str(b), "--json"))
    check(len([x for x in it["comments"] if x["id"] == c["id"]][0]["attachments"]) == 2,
          "item JSON: comment carries its attachments")
    data, ct = multipart([("text", "two files")], [("file", "a.png", png(), "image/png"),
                                                   ("file", "b.txt", b"hi", "text/plain")])
    st, _, _ = oreq("POST", f"/api/items/{b}/answer", data, {"Content-Type": ct})
    it = json.loads(rd("show", str(b), "--json"))
    check(st == 201 and len([x for x in it["attachments"] if x["answer_id"]]) == 2, "answer keeps every file")

    queue_tests()


def queue_tests():
    """Review queue: membership, order, blockers, snooze, retract (undo)."""
    print("review queue")
    proj = "smokeq"
    mk = lambda title, **kw: jpost("/api/items", dict(title=title, project=proj, **kw))[1]  # noqa: E731
    a = mk("[smoke] q soon old", priority="soon", options=[{"label": "A", "recommended": True}, {"label": "B"}])
    created.append(a["id"])
    w = mk("[smoke] q whenever", priority="whenever")
    created.append(w["id"])
    bl = mk("[smoke] q blocking new", priority="blocking", options=[{"label": "X"}])
    created.append(bl["id"])
    held = mk("[smoke] q held", priority="blocking", blocked_by=[w["id"]])
    created.append(held["id"])
    q = json.loads(req("GET", f"/api/queue?project={proj}")[2])
    check([x["id"] for x in q["items"]] == [bl["id"], a["id"], w["id"]], "queue order: priority, then oldest")
    check([x["id"] for x in q["waiting"]] == [held["id"]], "item with an open blocker is in `waiting`, not the queue")
    check(all(x["reason"] == "answer" for x in q["items"]), "reason=answer for unanswered decisions")
    st, s1 = ojpost(f"/api/items/{bl['id']}/snooze", {})
    q = json.loads(req("GET", f"/api/queue?project={proj}")[2])
    check(q["items"][-1]["id"] == bl["id"] and q["items"][-1]["snoozed_at"], "snoozed item moves to the back")
    ojpost(f"/api/items/{a['id']}/snooze", {})
    q = json.loads(req("GET", f"/api/queue?project={proj}")[2])
    check([x["id"] for x in q["items"]][-2:] == [bl["id"], a["id"]], "snoozed items ordered by snooze time")
    ojpost(f"/api/items/{a['id']}/snooze", {"snoozed_at": None})
    t0 = json.loads(req("GET", "/healthz")[2])["now"]
    st, ans = ojpost(f"/api/items/{bl['id']}/answer", {"choices": ["o1"], "text": "go"})
    it = json.loads(rd("show", str(bl["id"]), "--json"))
    check(it["status"] == "answered" and it["snoozed_at"] is None, "answering clears the snooze")
    q = json.loads(req("GET", f"/api/queue?project={proj}")[2])
    check(bl["id"] not in [x["id"] for x in q["items"]], "answered item leaves the queue")
    st, it = ojpost(f"/api/answers/{ans['id']}/retract", {"snoozed_at": s1["snoozed_at"]})
    check(st == 200 and it["status"] == "open" and not it["answers"] and it["snoozed_at"], "retract (undo) restores status + snooze")
    ch = json.loads(rd("changes", "--since", t0))
    check(not any(x["id"] == ans["id"] for x in ch["answers"]), "retracted answer is gone from rd changes")
    check(any(e["item_id"] == bl["id"] and e["kind"] == "retracted" for e in ch["events"]), "retraction reported as an event")
    check(not any(e["kind"] in ("snoozed", "answered") for e in ch["events"]), "snooze is not an event")
    st, c = ojpost(f"/api/items/{w['id']}/comments", {"body": "note", "author": "owner"})
    st, _ = ojpost(f"/api/comments/{c['id']}/retract", {})
    check(st == 200, "owner comment retract")
    st, c2 = jpost(f"/api/items/{w['id']}/comments", {"body": "asst", "author": "assistant"})
    st, _ = ojpost(f"/api/comments/{c2['id']}/retract", {})
    check(st == 403, "assistant comments cannot be retracted by the owner endpoint")
    oreq("GET", f"/api/items/{w['id']}?view=owner")
    q = json.loads(req("GET", f"/api/queue?project={proj}")[2])
    check(w["id"] in [x["id"] for x in q["items"]], "unanswered decision stays queued after being seen")
    cnt = json.loads(req("GET", "/api/queue?count=1")[2])
    check(isinstance(cnt["count"], int) and "waiting" in cnt, "count endpoint for the header badge")
    st, _, _ = req("GET", "/queue")
    check(st == 200, "GET /queue 200")
    # answered, then the assistant is still working on it: stays out of the queue
    pa = mk("[smoke] q processing", priority="soon", options=[{"label": "X"}])
    created.append(pa["id"])
    ojpost(f"/api/items/{pa['id']}/answer", {"choices": ["o1"], "text": "go"})
    rd("comment", str(pa["id"]), "--body", "started on it")
    inq = lambda: pa["id"] in [x["id"] for x in json.loads(req("GET", f"/api/queue?project={proj}")[2])["items"]]  # noqa: E731
    check(not inq(), "answered item stays out while the assistant works on it")
    rd("reopen", str(pa["id"]), "--comment", "follow-up question")
    check(inq(), "reopened (follow-up) answered item returns to the queue")
    ojpost(f"/api/items/{pa['id']}/comments", {"body": "prose answer", "author": "owner"})
    check(not inq(), "a prose reply also takes it out of the queue")
    todo_tests()


def todo_tests():
    """Owner TODOs: create, due, done/reopen, rd changes, queue, convert, rollup."""
    print("owner TODOs")
    proj = "smoket"
    t0 = json.loads(req("GET", "/healthz")[2])["now"]
    o = rd("todo", "--title", "[smoke] sign in somewhere", "--body", "See D-1 and #569.", "--project", proj,
           "--priority", "soon", "--due", "2030-01-02")
    t1 = int(o.split()[1].lstrip("#"))
    created.append(t1)
    o = rd("new", "--kind", "todo", "--title", "[smoke] later thing", "--project", proj,
           "--priority", "soon", "--due", "2029-06-01")
    t2 = int(o.split()[1].lstrip("#"))
    created.append(t2)
    o = rd("new", "--title", "[smoke] waits on the todo", "--project", proj, "--blocked-by", str(t1))
    dep = int(o.split()[1].lstrip("#"))
    created.append(dep)
    it = json.loads(rd("show", str(t1), "--json"))
    check(it["kind"] == "todo" and it["status"] == "open" and it["due"] == "2030-01-02", "rd todo: kind, status open, due")
    r = subprocess.run([sys.executable, RD, "todo", "--title", "x", "--project", proj, "--due", "2030-02-30"], capture_output=True, text=True)
    check(r.returncode != 0 and "date" in r.stderr, "bad due date rejected")
    lst = rd("list", "--kind", "todo", "--project", proj)
    check(f"D-{t1}" in lst and "todo" in lst and "due 2030-01-02" in lst, "rd list shows todo kind + due")
    q = json.loads(req("GET", f"/api/queue?project={proj}")[2])
    ids = [x["id"] for x in q["items"]]
    check(ids[:2] == [t2, t1] and q["items"][0]["reason"] == "todo", "todos in the queue, sooner due first")
    check(dep in [x["id"] for x in q["waiting"]], "item blocked by an open todo is waiting")
    todos = json.loads(req("GET", f"/api/todos?project={proj}")[2])
    check([x["id"] for x in todos["open"]] == [t2, t1] and todos["count"] == 2, "/api/todos open list, ordered")
    st, _ = ojpost(f"/api/items/{dep}/done", {})
    check(st == 400, "done is only for todos")
    st, d = ojpost(f"/api/items/{t1}/done", {"comment": "did it"})
    check(st == 200 and d["status"] == "done", "owner marks done (with a note)")
    lst = json.loads(rd("list", "--project", proj, "--status", "all", "--json"))
    check({x["id"]: x for x in lst["items"]}[dep]["open_blockers"] == [], "a done todo no longer blocks")
    ch = json.loads(rd("changes", "--since", t0))
    td = [x for x in ch.get("todos_done", []) if x["id"] == t1]
    check(td and td[0]["note"] == "did it" and td[0]["project"] == proj, "rd changes: todos_done with the note")
    check(not any(e["kind"] == "done" for e in ch["events"]), "done is reported in todos_done, not events")
    t_mid = ch["now"]
    st, d = ojpost(f"/api/items/{t1}/reopen", {})
    check(d["status"] == "open", "owner reopens a todo -> open")
    ch = json.loads(rd("changes", "--since", t_mid))
    check(any(e["item_id"] == t1 and e["kind"] == "reopened" and e["item_kind"] == "todo" for e in ch["events"]),
          "reopen of a todo shows in events (item_kind todo)")
    rd("done", str(t2), "--comment", "verified")
    ch = json.loads(rd("changes", "--since", t_mid))
    check(not any(x["id"] == t2 for x in ch["todos_done"]), "assistant `rd done` is not reported back as owner work")
    roll = {p["project"]: p for p in json.loads(req("GET", "/api/projects")[2])["projects"]}
    check(roll[proj]["counts"]["todo"] == 1 and roll[proj]["counts"]["done"] == 1, "rollup counts to do + done")
    st, _, _ = req("GET", "/todo")
    check(st == 200, "GET /todo 200")
    print("convert decision -> todo")
    o = rd("new", "--title", "[smoke] TODO: owner does X", "--project", proj, "--option", "I'll do it|ok|recommended")
    cv = int(o.split()[1].lstrip("#"))
    created.append(cv)
    ojpost(f"/api/items/{cv}/answer", {"choices": ["o1"], "text": "will do"})
    rd("comment", str(cv), "--body", "thanks")
    o = rd("convert", str(cv), "--kind", "todo", "--title", "[smoke] Do X")
    it = json.loads(rd("show", str(cv), "--json"))
    check(it["kind"] == "todo" and it["status"] == "open" and it["title"] == "[smoke] Do X"
          and len(it["answers"]) == 1 and len(it["comments"]) == 1, "convert keeps answers + comments, sets open")
    check(any(e["kind"] == "converted" and "decision -> todo" in e["detail"] for e in it["events"]), "conversion event")
    logs = [f for f in os.listdir(DATA) if f.startswith("conversions-")]
    check(bool(logs), "conversion log written (<data>/conversions-<date>.log)")
    auth_tests()


def rd_fails(*args):
    r = subprocess.run([sys.executable, RD, *args], capture_output=True, text=True)
    return r.returncode != 0, r.stderr


def auth_tests():
    """Owner credential, sign-in link + cookie, CSRF, agents can't act as the owner,
    options locked once the owner has answered."""
    print("owner credential files")
    tok_path, link_path = os.path.join(DATA, "owner-token"), os.path.join(DATA, "login-link.txt")
    check(os.stat(tok_path).st_mode & 0o777 == 0o600, "owner-token is mode 0600")
    check(os.stat(link_path).st_mode & 0o777 == 0o600, "login-link.txt is mode 0600")
    token = open(tok_path).read().strip()
    link = open(link_path).read().strip()
    check(link.startswith(BASE + "/login?code=") and token not in link, "login link is a one-time code, not the token")
    log = open(os.path.join(TMP, "server.log")).read()
    check(token not in log and link.split("code=")[1] not in log and link_path in log,
          "server log names the link file but never prints the token or the code")
    rd_src = open(RD).read()
    check("owner-token" not in rd_src and "RD_OWNER_TOKEN" not in rd_src and "Authorization" not in rd_src,
          "rd never reads or sends the owner token")

    print("unauthenticated owner actions are refused")
    proj = "smokeauth"
    o = rd("new", "--title", "[smoke] auth", "--project", proj, "--option", "A|first|recommended", "--option", "B")
    iid = int(o.split()[1].lstrip("#"))
    created.append(iid)
    o = rd("todo", "--title", "[smoke] auth todo", "--project", proj)
    tid = int(o.split()[1].lstrip("#"))
    created.append(tid)
    J = {"Content-Type": "application/json"}
    attempts = [
        ("answer", "POST", f"/api/items/{iid}/answer", {"choices": ["o1"]}),
        ("owner comment", "POST", f"/api/items/{iid}/comments", {"body": "I am the owner", "author": "owner"}),
        ("workstream request", "POST", "/api/requests", {"title": "[smoke] forged request"}),
        ("snooze", "POST", f"/api/items/{iid}/snooze", {}),
        ("owner close", "POST", f"/api/items/{iid}/close?author=owner", {}),
        ("owner link", "POST", "/api/links", {"src": iid, "dst": tid, "author": "owner"}),
        ("owner attachment", "POST", f"/api/items/{iid}/attachments?author=owner", {"url": "https://example.com/"}),
        ("item created as owner", "POST", "/api/items", {"title": "[smoke] forged", "author": "owner"}),
        ("update as owner", "PATCH", f"/api/items/{iid}", {"title": "forged", "author": "owner"}),
        ("convert as owner", "POST", f"/api/items/{iid}/convert", {"kind": "todo", "author": "owner"}),
        ("reopen as owner", "POST", f"/api/items/{iid}/reopen?author=owner", {}),
        ("done as owner", "POST", f"/api/items/{tid}/done?author=owner", {}),
    ]
    for name, method, path, body in attempts:
        st, _, b = req(method, path, json.dumps(body).encode(), J)
        check(st == 401 and "sign-in" in json.loads(b)["error"], f"{name} without the owner credential -> 401")
    data, ct = multipart([("choice", "o1"), ("text", "forged")], [])
    check(req("POST", f"/api/items/{iid}/answer", data, {"Content-Type": ct})[0] == 401, "multipart answer -> 401")
    data, ct = multipart([("body", "forged"), ("author", "owner")], [("file", "x.png", png(), "image/png")])
    check(req("POST", f"/api/items/{iid}/comments", data, {"Content-Type": ct})[0] == 401,
          "multipart owner comment -> 401")
    st, ans = ojpost(f"/api/items/{iid}/answer", {"choices": ["o2"], "text": "B"})
    check(st == 201, "the same answer with the owner credential -> 201")
    check(req("POST", f"/api/answers/{ans['id']}/retract", b"{}", J)[0] == 401, "retract answer -> 401")
    st, c = ojpost(f"/api/items/{iid}/comments", {"body": "owner note", "author": "owner"})
    check(req("POST", f"/api/comments/{c['id']}/retract", b"{}", J)[0] == 401, "retract comment -> 401")
    st, _, _ = req("POST", f"/api/items/{iid}/answer", b'{"choices":["o1"]}',
                   dict(J, Authorization="Bearer not-the-token"))
    check(st == 401, "a wrong bearer token -> 401")
    it = json.loads(rd("show", str(iid), "--json"))
    check(len(it["answers"]) == 1 and it["title"] == "[smoke] auth" and it["kind"] == "decision"
          and not it["snoozed_at"] and not it["blocks"]
          and [x["body"] for x in it["comments"] if x["author"] == "owner"] == ["owner note"],
          "refused requests changed nothing")
    req("GET", f"/api/items/{tid}?view=owner")
    check(json.loads(rd("show", str(tid), "--json"))["owner_seen"] is None,
          "?view=owner without the credential does not mark the item seen")

    print("agents act as the agent")
    t0 = json.loads(req("GET", "/healthz")[2])["now"]
    rd("comment", str(iid), "--body", "agent note")
    st, c = jpost(f"/api/items/{iid}/comments", {"body": "no author"})
    check(st == 201 and c["author"] == "assistant", "a comment with no author is the agent's")
    st, it = jpost(f"/api/items/{tid}/done", {})
    check(st == 200 and it["events"][-1]["actor"] == "assistant", "done without the credential acts as the agent")
    st, it = jpost(f"/api/items/{tid}/reopen", {})
    check(st == 200 and it["events"][-1]["actor"] == "assistant", "reopen without the credential acts as the agent")
    ch = json.loads(rd("changes", "--since", t0))
    check(not ch["comments"] and not ch["todos_done"] and not ch["events"] and not ch["answers"],
          "nothing an agent did shows up as the owner's in rd changes")

    print("options are locked once the owner has answered")
    for args in (["--option", "C|new"], ["--clear-options"], ["--multi", "yes"]):
        failed, err = rd_fails("update", str(iid), *args)
        check(failed and "locked" in err and "rd reopen" in err, f"rd update {args[0]} after an answer is refused")
    st, _ = jpost(f"/api/items/{iid}/update", {"options": [{"label": "Z"}]})
    check(st == 409, "PATCH options over the API -> 409")
    it = json.loads(rd("show", str(iid), "--json"))
    check([o["label"] for o in it["options"]] == ["A", "B"] and not it["multi"], "options and multi unchanged")
    rd("update", str(iid), "--title", "[smoke] auth (retitled)", "--priority", "blocking")
    rd("reopen", str(iid), "--comment", "Follow-up: B for both?")
    rd("close", str(iid), "--comment", "done")
    it = json.loads(rd("show", str(iid), "--json"))
    check(it["status"] == "closed" and it["title"] == "[smoke] auth (retitled)",
          "the agent can still retitle, comment, reopen and close")
    o = rd("new", "--title", "[smoke] auth unanswered", "--project", proj, "--option", "X")
    un = int(o.split()[1].lstrip("#"))
    created.append(un)
    rd("update", str(un), "--option", "X|x", "--option", "Y", "--multi", "yes")
    check(len(json.loads(rd("show", str(un), "--json"))["options"]) == 2, "options of an unanswered item can change")

    print("sign-in link, cookie and CSRF")
    st, _, _ = req("GET", "/login?code=wrong")
    check(st == 403, "a wrong sign-in code -> 403")

    def login(headers=None):
        code = open(link_path).read().strip().split("code=")[1]
        rq = urllib.request.Request(BASE + "/login?code=" + code, headers=headers or {})

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        try:
            urllib.request.build_opener(NoRedirect).open(rq, timeout=10)
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), code
        raise AssertionError("login did not redirect")
    st, h, code = login()
    cookie = h.get("Set-Cookie", "")
    check(st == 303 and h.get("Location") == "/", "the sign-in link redirects to the desk")
    check(cookie.startswith("rd_owner=") and "HttpOnly" in cookie and "SameSite=Strict" in cookie
          and "Path=/" in cookie and "Secure" not in cookie,
          "sets an HttpOnly, SameSite=Strict cookie (no Secure on http)")
    check(req("GET", "/login?code=" + code)[0] == 403, "the link works once")
    check(open(link_path).read().strip().split("code=")[1] != code, "login-link.txt now holds a fresh link")
    sess = {"Cookie": "other=1; " + cookie.split(";")[0] + "; theme=\"dark mode\""}
    check(json.loads(req("GET", "/api/session", None, sess)[2])["owner"] is True, "/api/session: owner with the cookie")
    check(json.loads(req("GET", "/api/session")[2])["owner"] is False, "/api/session: not owner without it")
    o = rd("new", "--title", "[smoke] auth cookie", "--project", proj, "--option", "Yes")
    ck = int(o.split()[1].lstrip("#"))
    created.append(ck)
    body = json.dumps({"choices": ["o1"]}).encode()
    st, _, b = req("POST", f"/api/items/{ck}/answer", body, dict(J, **sess))
    check(st == 403 and "cross-origin" in json.loads(b)["error"], "cookie without Origin/Referer -> 403")
    st, _, _ = req("POST", f"/api/items/{ck}/answer", body, dict(J, Origin="http://evil.example", **sess))
    check(st == 403, "cookie from another origin -> 403")
    st, _, _ = req("POST", f"/api/items/{ck}/answer", body,
                   dict(J, Referer="http://evil.example/" + BASE.split("//")[1], **sess))
    check(st == 403, "cookie with a foreign Referer -> 403")
    st, _, _ = req("POST", f"/api/items/{ck}/answer", body, dict(J, Origin=BASE, **sess))
    check(st == 201, "cookie + same Origin -> answer accepted")
    st, _, b = req("POST", f"/api/items/{ck}/comments", json.dumps({"body": "hi", "author": "owner"}).encode(),
                   dict(J, Referer=BASE + f"/item/{ck}", **sess))
    check(st == 201 and json.loads(b)["author"] == "owner", "cookie + same-origin Referer -> owner comment")
    st, _, _ = req("GET", f"/api/items/{ck}?view=owner", None, sess)
    check(json.loads(rd("show", str(ck), "--json"))["owner_seen"], "?view=owner with the cookie marks it seen")
    bad = {"Cookie": "rd_owner=" + "0" * 64}
    check(req("POST", f"/api/items/{ck}/answer", body, dict(J, Origin=BASE, **bad))[0] == 401,
          "a forged cookie -> 401")
    st, h, _ = login({"X-Forwarded-Proto": "https"})
    check(st == 303 and "Secure" in h.get("Set-Cookie", ""), "behind an https proxy the cookie is Secure")
    st, h, _ = req("POST", "/logout", b"", dict(Origin=BASE, **sess))
    check(st == 204 and "Max-Age=0" in h.get("Set-Cookie", ""), "/logout clears the cookie")


def has_pillow():
    try:
        import PIL.Image  # noqa: F401
        return True
    except ImportError:
        return False


def markup_tests():
    print("owner markup on images")
    t0 = json.loads(req("GET", "/healthz")[2])["now"]
    tmp = os.path.join(TMP, "markup")
    os.makedirs(tmp)
    p_png = os.path.join(tmp, "layout.png")
    with open(p_png, "wb") as f:
        f.write(png(40, 30))
    p_svg = os.path.join(tmp, "diagram.svg")
    with open(p_svg, "w") as f:
        f.write('<svg xmlns="http://www.w3.org/2000/svg" width="40" height="30"><rect width="40" height="30" fill="#fff"/></svg>')
    p_md = os.path.join(tmp, "notes.md")
    with open(p_md, "w") as f:
        f.write("# notes\n")
    iid = int(rd("new", "--title", "[smoke test] markup", "--attach", p_png, "--attach", p_svg,
                 "--attach", p_md).split()[1].lstrip("#"))
    created.append(iid)
    other = int(rd("new", "--title", "[smoke test] markup other", "--attach", p_png).split()[1].lstrip("#"))
    created.append(other)
    atts = {a["filename"]: a for a in json.loads(rd("show", str(iid), "--json"))["attachments"]}
    src, svg, md = atts["layout.png"]["id"], atts["diagram.svg"]["id"], atts["notes.md"]["id"]
    other_src = json.loads(rd("show", str(other), "--json"))["attachments"][0]["id"]
    shapes = [
        {"type": "pen", "color": "#E5484D", "width": 2, "points": [[2, 2], [10, 6], [18, 4]], "junk": 1},
        {"type": "line", "color": "#111111", "width": 1, "points": [[0, 29], [39, 29]]},
        {"type": "arrow", "color": "#0b6fe0", "width": 2, "points": [[5, 25], [35, 8]]},
        {"type": "rect", "color": "#24a148", "width": 1.5, "points": [[4, 4], [20, 20]]},
        {"type": "ellipse", "color": "#24a148", "width": 1.5, "points": [[22, 10], [36, 24]]},
        {"type": "text", "color": "#e5484d", "size": 9, "text": "via", "points": [[24, 9]]},
    ]

    def post(src_id, doc, note="", png_bytes=None, item=iid, headers=None):
        files = [("png", "markup.png", png_bytes, "image/png")] if png_bytes else []
        data, ct = multipart([("markup", json.dumps(doc)), ("note", note)], files)
        return req("POST", f"/api/items/{item}/attachments/{src_id}/markups", data,
                   dict({"Content-Type": ct}, **(headers if headers is not None else OWNER)))

    doc = {"width": 40, "height": 30, "shapes": shapes}
    st, _, _ = post(src, doc, headers={})
    check(st == 401, "markup without the owner credential -> 401")
    st, _, _ = post(src, doc, headers={"Authorization": "Bearer wrong-token-0123456789"})
    check(st == 401, "markup with a wrong owner token -> 401")
    for bad, why in (({"shapes": []}, "no shapes"),
                     ({"shapes": [{"type": "blob", "color": "#000000", "points": [[1, 1]]}]}, "an unknown tool"),
                     ({"shapes": [{"type": "line", "color": "red", "points": [[1, 1], [2, 2]]}]}, "a colour that is not #rrggbb"),
                     ({"shapes": [{"type": "line", "color": "#000000", "points": [[1, 1]]}]}, "a line with one point"),
                     ({"shapes": [{"type": "text", "color": "#000000", "text": " ", "points": [[1, 1]]}]}, "empty text")):
        st, _, _ = post(src, dict(bad, width=40, height=30))
        check(st == 400, f"markup with {why} -> 400")
    check(post(md, doc)[0] == 404, "markup of a Markdown attachment -> 404")
    check(post(other_src, doc)[0] == 404, "markup of another item's attachment -> 404")

    if has_pillow():
        st, _, b = post(src, doc, "Route it under the shield\nsecond line")
        check(st == 201 and json.loads(b)["rendered_by"] == "server", "owner markup saved, PNG rendered by the server")
    else:
        st, _, b = post(src, doc, "Route it under the shield\nsecond line")
        check(st == 400, "without Pillow, a markup needs the browser's PNG")
        st, _, b = post(src, doc, "Route it under the shield\nsecond line", png(40, 30))
        check(st == 201 and json.loads(b)["rendered_by"] == "browser", "owner markup saved with the browser's PNG")
    m = json.loads(b)
    check(m["source_id"] == src and m["author"] == "owner" and m["n_shapes"] == 6
          and m["note"] == "Route it under the shield\nsecond line", "markup links its source, author, note and shapes")
    check(m["png"]["markup_of"] == src and m["png"]["label"].startswith("Markup 1 of layout.png: Route it"),
          "the markup is an attachment labelled after its source and note")

    # a source Pillow can't read (SVG): the browser's PNG is required, at the source's size
    check(post(svg, doc)[0] == 400, "SVG source without the browser's PNG -> 400")
    check(post(svg, doc, "", png(20, 10))[0] == 400, "SVG source with a PNG of the wrong size -> 400")
    st, _, b = post(svg, doc, "svg", png(40, 30))
    check(st == 201 and json.loads(b)["rendered_by"] == "browser", "SVG source: the browser's PNG is kept")
    svg_mk = json.loads(b)["id"]

    print("markups: list, fetch, item JSON")
    lst = json.loads(req("GET", f"/api/items/{iid}/markups")[2])["markups"]
    check([x["id"] for x in lst] == [m["id"], svg_mk], "GET /api/items/<id>/markups lists both, oldest first")
    out = rd("markups", f"D-{iid}")
    check(f"#{m['id']} on #{src} layout.png" in out and "note: Route it under the shield" in out, "rd markups prints them")
    it = json.loads(rd("show", str(iid), "--json"))
    a = next(x for x in it["attachments"] if x["id"] == m["id"])
    check(a["render"] == "image" and a["markup_href"] == f"/api/attachments/{m['id']}/markup" and "markup" not in a,
          "the item lists the markup as an image with a link to its JSON (not the JSON itself)")
    check(f"owner markup of #{src}" in rd("show", str(iid)), "rd show marks the markup")
    dest = os.path.join(tmp, "got.png")
    o = rd("fetch-attachment", str(iid), str(m["id"]), "-o", dest)
    with open(dest, "rb") as f:
        got = f.read()
    check(got.startswith(b"\x89PNG") and struct.unpack(">II", got[16:24]) == (40, 30),
          "rd fetch-attachment writes the flattened PNG, at the source's size")
    with open(os.path.join(tmp, "got.json")) as f:
        jd = json.load(f)
    check("got.json" in o and jd["author"] == "owner" and jd["source"]["attachment_id"] == src
          and jd["source"]["width"] == 40 and len(jd["shapes"]) == 6, "... and the vector JSON next to it")
    check(jd["shapes"][0] == {"type": "pen", "color": "#e5484d", "points": [[2.0, 2.0], [10.0, 6.0], [18.0, 4.0]],
                              "width": 2.0}, "shapes are stored cleaned (unknown keys dropped, colour lower-cased)")
    if has_pillow():
        from PIL import Image
        px = Image.open(dest).convert("RGB").getpixel((4, 12))  # on the green box's left edge
        check(px[0] < 100 and px[1] > px[0], f"the drawing is burnt into the PNG (pixel {px})")
    rd("fetch-attachment", str(iid), str(src), "-o", os.path.join(tmp, "orig.png"))
    check(not os.path.exists(os.path.join(tmp, "orig.json")), "a plain image is fetched without a JSON")
    check(req("GET", f"/api/attachments/{src}/markup")[0] == 404, "GET /api/attachments/<plain image>/markup -> 404")

    print("markups: rd changes")
    ch = json.loads(rd("changes", "--since", t0))
    mc = [x for x in ch["markups"] if x["item_id"] == iid]
    check([x["id"] for x in mc] == [m["id"], svg_mk], "rd changes lists the owner's markups")
    check(mc[0]["note"].startswith("Route it") and mc[0]["source"]["id"] == src and mc[0]["item_title"] == "[smoke test] markup"
          and mc[0]["png"]["path"], "... with the note, the source, the item title and the PNG's local path")
    check(not any(e["kind"] == "markup" for e in ch["events"]), "... and not again as a plain event")
    watch = subprocess.run([sys.executable, os.path.join(ROOT, "rd_watch.py"), os.path.join(tmp, "last")],
                           input=json.dumps(ch), capture_output=True, text=True, check=True)
    check(f"MARKUP D-{iid} on #{src} layout.png: Route it under the shield" in watch.stdout,
          "rd_watch.py prints a MARKUP line")
    ch2 = json.loads(rd("changes", "--since", ch["now"]))
    check(not ch2["markups"], "polling from 'now' returns no markup again")
    hist = [e for e in json.loads(rd("show", str(iid), "--json"))["events"] if e["kind"] == "markup"]
    check(len(hist) == 2 and hist[0]["actor"] == "owner", "item history records the markups")


if __name__ == "__main__":
    server = start_server()
    print(f"server {BASE}, data {DATA}")
    ok = False
    try:
        main()
        for iid in created:
            rd("delete", str(iid))
        items = json.loads(req("GET", "/api/items?status=all")[2])["items"]
        check(not items, "everything the test created was deleted")
        ok = True
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        if ok:
            shutil.rmtree(TMP, ignore_errors=True)
            print("PASS")
        else:
            print(f"FAIL (server log and data kept in {TMP})")
