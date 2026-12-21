#!/usr/bin/env python3
"""rd: the agent-side CLI for Review Desk. See README.md.

Server URL: $RD_URL (default http://127.0.0.1:8471). Python 3.10+, stdlib only.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("RD_URL", "http://127.0.0.1:8471").rstrip("/")


def call(method, path, body=None, raw=None, ctype=None):
    data, headers = None, {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    elif raw is not None:
        data = raw
        headers["Content-Type"] = ctype or "application/octet-stream"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error")
        except Exception:  # noqa: BLE001
            msg = e.reason
        sys.exit(f"rd: {method} {path}: HTTP {e.code}: {msg}")
    except urllib.error.URLError as e:
        sys.exit(f"rd: cannot reach {BASE} ({e.reason}); is the server running? "
                 f"(start it with {os.path.dirname(os.path.abspath(__file__))}/start.sh, or set RD_URL)")


def out(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def read_text(args, name):
    """--body / --body-file (- = stdin)."""
    inline, path = getattr(args, name, None), getattr(args, name + "_file", None)
    if path:
        return sys.stdin.read() if path == "-" else open(path, encoding="utf-8").read()
    return inline


def parse_options(opts):
    res = []
    for s in opts or []:
        parts = s.split("|")
        o = {"label": parts[0].strip()}
        if len(parts) > 1:
            o["description"] = parts[1].strip()
        if len(parts) > 2 and parts[2].strip().lower() in ("recommended", "rec", "1", "true", "yes", "*"):
            o["recommended"] = True
        res.append(o)
    return res


def cmd_new(a):
    body = {"title": a.title, "body": read_text(a, "body") or "",
            "project": a.project or a.tag or "general",
            "priority": a.priority, "options": parse_options(a.option), "multi": a.multi,
            "blocks": a.blocks or [], "blocked_by": a.blocked_by or [],
            "kind": getattr(a, "kind", None) or "decision"}
    if getattr(a, "due", None):
        body["due"] = a.due
    it = call("POST", "/api/items", body)
    for target in a.attach or []:
        attach(it["id"], target, None)
    # "created #N" kept for scripts that parse it; D-N is the canonical reference.
    print(f"created #{it['id']} (D-{it['id']})  {BASE}/item/{it['id']}")
    pi = it.get("project_info") or {}
    if pi.get("shelved"):
        print(f"WARNING: project {pi['name']} is SHELVED (since {pi['shelved_at'][:10]}: {pi['shelve_reason']}). "
              f"D-{it['id']} is marked 'filed while shelved' and stays out of the owner's inbox, queue and "
              f"to-do list until `rd project unshelve {pi['name']}`.", file=sys.stderr)
    if a.json:
        out(call("GET", f"/api/items/{it['id']}"))


def cmd_update(a):
    body = {}
    for k in ("title", "tag", "project", "priority", "status", "due"):
        if getattr(a, k) is not None:
            body[k] = getattr(a, k)
    text = read_text(a, "body")
    if text is not None:
        body["body"] = text
    if a.option is not None:
        body["options"] = parse_options(a.option)
    if a.clear_options:
        body["options"] = []
    if a.multi is not None:
        body["multi"] = a.multi == "yes"
    it = call("PATCH", f"/api/items/{a.id}", body)
    print(f"updated #{it['id']} ({it['status']})")
    if body.get("project") or body.get("tag"):
        pi = it.get("project_info") or {}
        if pi.get("shelved"):
            print(f"WARNING: project {pi['name']} is SHELVED ({pi['shelve_reason']}); D-{it['id']} is now hidden"
                  f" from the owner's inbox.", file=sys.stderr)


def attach(iid, target, label):
    if target.startswith(("http://", "https://")):
        return call("POST", f"/api/items/{iid}/attachments", {"url": target, "label": label or ""})
    if not os.path.isfile(target):
        sys.exit(f"rd: no such file: {target}")
    with open(target, "rb") as f:
        raw = f.read()
    q = urllib.parse.urlencode({"filename": os.path.basename(target), "label": label or ""})
    return call("POST", f"/api/items/{iid}/attachments?{q}", raw=raw)


def cmd_attach(a):
    r = attach(a.id, a.target, a.label)
    print(f"attached #{r['id']} to item {a.id}: {r['label']}"
          + (f" ({r['content_type']}, {r['size']} B)" if r["kind"] == "file" else ""))


def cmd_comment(a):
    body = read_text(a, "body")
    if not body:
        sys.exit("rd: --body or --body-file is required")
    c = call("POST", f"/api/items/{a.id}/comments", {"body": body, "author": "assistant"})
    print(f"comment #{c['id']} posted on item {a.id}")


def cmd_close(a):
    it = call("POST", f"/api/items/{a.id}/close", {"comment": a.comment or ""})
    print(f"closed #{it['id']}")


def cmd_todo(a):
    a.kind, a.option, a.multi = "todo", None, False
    cmd_new(a)


def cmd_done(a):
    it = call("POST", f"/api/items/{a.id}/done?author=assistant", {"comment": a.comment or ""})
    print(f"D-{it['id']} marked done")


def cmd_convert(a):
    body = {"kind": a.kind}
    for k in ("title", "status", "due"):
        if getattr(a, k):
            body[k] = getattr(a, k)
    it = call("POST", f"/api/items/{a.id}/convert", body)
    print(f"D-{it['id']} is now a {it['kind']} [{it['status']}]: {it['title']}")


def cmd_claim(a):
    it = call("POST", f"/api/items/{a.id}/claim", {"comment": a.note or ""})
    print(f"claimed D-{it['id']} ({it['status']})")


REL = {"blocks": "blocks", "blocked-by": "blocked_by", "blocked_by": "blocked_by"}


def item_id(s):
    t = s.strip().upper().removeprefix("D-").removeprefix("D").removeprefix("#")
    if not t.isdigit():
        sys.exit(f"rd: not a desk item id: {s!r} (use D-12 or 12)")
    return int(t)


def cmd_link(a):
    r = call("POST", "/api/links", {"src": item_id(a.a), "dst": item_id(a.b), "kind": REL[a.rel]})
    print(f"D-{r['src']} blocks D-{r['dst']}" + ("" if r["created"] else " (already linked)"))


def cmd_unlink(a):
    r = call("DELETE", f"/api/links/{item_id(a.a)}/{REL[a.rel]}/{item_id(a.b)}")
    print(f"D-{r['src']} no longer blocks D-{r['dst']}")


def cmd_projects(a):
    d = call("GET", "/api/projects")
    if a.json:
        return out(d)
    for c in d["projects"] + d.get("shelved", []):
        n = c["counts"]
        print(f"{c['project'] + (' (shelved)' if c.get('shelved') else ''):<14} open {n['open']:<3} waiting {n['waiting']:<3} blocking {n['blocking']:<3}"
              f" answered {n['answered']:<3} requests {n['requested']:<3} closed {n['closed']}")
        for b in c["blocked"]:
            print(f"    blocked: D-{b['id']} {b['title'][:60]} <- "
                  + ", ".join(f"D-{x}" for x in b["open_blockers"]))


def cmd_ref(a):
    out(call("GET", f"/api/refs/{a.type}/{urllib.parse.quote(a.key)}"))


def cmd_reopen(a):
    it = call("POST", f"/api/items/{a.id}/reopen?author=assistant", {"comment": a.comment or ""})
    print(f"reopened #{it['id']}")


def cmd_delete(a):
    call("DELETE", f"/api/items/{a.id}")
    print(f"deleted #{a.id}")


def cmd_list(a):
    q = {"status": a.status}
    if a.shelved:
        q["shelved"] = a.shelved
    if a.since:
        q["since"] = a.since
    if a.tag or a.project:
        q["project"] = a.project or a.tag
    if a.kind:
        q["kind"] = a.kind
    d = call("GET", "/api/items?" + urllib.parse.urlencode(q))
    if a.json:
        return out(d)
    if not d["items"]:
        print("(no items)")
    for it in d["items"]:
        flags = []
        if it["n_answers"]:
            flags.append(f"{it['n_answers']} ans")
        if it["n_comments"]:
            flags.append(f"{it['n_comments']} cmt")
        if it.get("open_blockers"):
            flags.append("blocked by " + ",".join(f"D-{x}" for x in it["open_blockers"]))
        kind = {"workstream": "request", "todo": "todo"}.get(it.get("kind"), "decision")
        if it.get("due"):
            flags.append(f"due {it['due']}")
        if it.get("shelved"):
            flags.append("SHELVED project")
        if it.get("odds"):
            flags.append(it["odds"]["label"])
        if it.get("route_around"):
            flags.append("ROUTE AROUND: " + it["route_around"]["text"])
        print(f"D-{it['id']:<4} {kind:<8} {it['status']:<11} {it['priority']:<9} {it['project']:<12} "
              f"{it['title'][:70]}  [{it['updated'][:16]}{'; ' + ', '.join(flags) if flags else ''}]")
    c = d["counts"]
    print(f"-- open {c['open']} / answered {c['answered']} / closed {c['closed']}"
          f" / requested {c.get('requested', 0)} / in progress {c.get('in_progress', 0)}"
          f" / done {c.get('done', 0)}")
    if d.get("hidden_shelved"):
        print(f"-- {d['hidden_shelved']} more in shelved projects ({', '.join(d['shelved_projects'])}):"
              f" --shelved include")


def cmd_show(a):
    it = call("GET", f"/api/items/{a.id}")
    if a.json:
        return out(it)
    kind = {"workstream": "workstream request from the owner",
            "todo": "owner TODO" + (f", due {it['due']}" if it.get("due") else "")}.get(it.get("kind"), "decision")
    print(f"D-{it['id']} [{it['status']}] [{it['priority']}] [{it['project']}] {it['title']}")
    print(f"{kind}; created {it['created']}  updated {it['updated']}  owner last viewed {it['owner_seen']}")
    pi = it.get("project_info") or {}
    if pi.get("shelved"):
        print(f"PROJECT SHELVED since {pi['shelved_at'][:10]} ({pi['shelved_days']} d): {pi['shelve_reason']}"
              + (f"; blocker: {pi['blocker']}" if pi.get("blocker") else "")
              + (f"; blocked by D-{pi['blocker_item']}" if pi.get("blocker_item") else ""))
    if it.get("filed_shelved"):
        print("(filed while its project was shelved)")
    if it.get("odds"):
        o = it["odds"]
        print(f"Owner odds: {o['label']} (1 d {o['p']['1']:.0%}, 7 d {o['p']['7']:.0%}, 30 d {o['p']['30']:.0%};"
              f" {o['class']}, waiting {o['age_days']} d)")
    if it.get("route_around"):
        print("ROUTE AROUND: " + it["route_around"]["text"])
    for label, key in (("Blocks", "blocks"), ("Blocked by", "blocked_by"), ("Mentions", "mentions"),
                       ("Mentioned by", "mentioned_by")):
        if it.get(key):
            print(f"{label}: " + ", ".join(f"D-{x['id']} ({x['status']})" for x in it[key]))
    if it.get("xrefs"):
        print("References: " + ", ".join(x["label"] + (f" (also D-{', D-'.join(map(str, x['also']))})"
                                                       if x["also"] else "") for x in it["xrefs"]))
    if it["body"]:
        print("\n" + it["body"].rstrip())
    labels = {o["key"]: o["label"] for o in it["options"]}
    if it["options"]:
        print(f"\nOptions ({'multi' if it['multi'] else 'single'}):")
        for o in it["options"]:
            print(f"  {o['key']}: {o['label']}{' (recommended)' if o['recommended'] else ''}"
                  f"{' - ' + o['description'] if o['description'] else ''}")
    if it["attachments"]:
        print("\nAttachments:")
        for x in it["attachments"]:
            src = x.get("url") or x.get("path") or f"{BASE}{x['href']}"
            who = (" [owner, with answer]" if x["answer_id"] else
                   f" [in comment {x['comment_id']}]" if x.get("comment_id") else "")
            if x.get("markup_of"):
                who += f" [owner markup of #{x['markup_of']}; JSON: {BASE}{x['markup_href']}]"
            print(f"  #{x['id']} {x['label']}: {src}{who}")
    if it["answers"]:
        print("\nAnswers (oldest first):")
        for ans in it["answers"]:
            ch = ", ".join(labels.get(k, k) for k in ans["choices"]) or "-"
            print(f"  [{ans['created']}] choices: {ch}")
            if ans["text"]:
                print("    " + ans["text"].replace("\n", "\n    "))
    if it["comments"]:
        print("\nThread:")
        for c in it["comments"]:
            print(f"  [{c['created']}] {c['author']}: " + c["body"].replace("\n", "\n    "))
            for x in c.get("attachments", []):
                print(f"    [file #{x['id']}] {x['filename']} ({x['content_type']}, {x['size']} B): {x['path']}")


def fetch_raw(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=120) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error")
        except Exception:  # noqa: BLE001
            msg = e.reason
        sys.exit(f"rd: GET {path}: HTTP {e.code}: {msg}")
    except urllib.error.URLError as e:
        sys.exit(f"rd: cannot reach {BASE} ({e.reason}); is the server running? (set RD_URL)")


def cmd_markups(a):
    d = call("GET", f"/api/items/{a.id}/markups")
    if a.json:
        return out(d)
    if not d["markups"]:
        print(f"(no markups on D-{a.id})")
    for m in d["markups"]:
        src = m["source"] or {}
        print(f"#{m['id']} on #{m['source_id']} {src.get('label') or src.get('filename') or '?'}"
              f"  [{m['created']}, {m['author']}, {m['n_shapes']} shapes: {', '.join(m['tools'])}]")
        if m["note"]:
            print("    note: " + m["note"].replace("\n", "\n          "))
        print(f"    png:  {m['png'].get('path') or BASE + m['png']['href']}")
        print(f"    json: {BASE}{m['json_href']}")
    if d["markups"]:
        print(f"-- fetch with: rd fetch-attachment {a.id} <attachment id> -o FILE.png"
              " (writes FILE.json too for a markup)")


def cmd_fetch_attachment(a):
    it = call("GET", f"/api/items/{a.id}")
    att = next((x for x in it["attachments"] if x["id"] == a.att), None)
    if not att:
        sys.exit(f"rd: D-{a.id} has no attachment #{a.att}")
    if att["kind"] != "file":
        sys.exit(f"rd: attachment #{a.att} is a link: {att['url']}")
    dest = a.output or att["filename"]
    if os.path.isdir(dest):
        dest = os.path.join(dest, att["filename"])
    with open(dest, "wb") as f:
        f.write(fetch_raw(att["href"]))
    print(f"wrote {dest} ({att['content_type']}, attachment #{a.att}: {att['label']})")
    if att.get("markup_href") and not a.no_json:
        jdest = a.json_output or os.path.splitext(dest)[0] + ".json"
        doc = json.loads(fetch_raw(att["markup_href"]))
        with open(jdest, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1, ensure_ascii=False)
            f.write("\n")
        print(f"wrote {jdest} (markup vector JSON: {len(doc.get('shapes', []))} shapes on"
              f" #{att['markup_of']}, {doc['source']['width']}x{doc['source']['height']} px)")


def pct(x):
    return f"{x:.0%}"


def cmd_project_list(a):
    d = call("GET", "/api/projects")
    if a.json:
        return out(d)
    rows = d["projects"] + ([] if a.active else d["shelved"])
    for c in rows:
        n = c["counts"]
        st = "SHELVED" if c["shelved"] else "active"
        idle = f"idle {c['idle_days']:.0f} d" if c.get("idle_days") is not None else "no activity"
        stale = f", {c['stale_owner_items']} stale owner item(s)" if c.get("stale_owner_items") else ""
        print(f"{c['project']:<14} {st:<8} open {n['open']:<3} waiting {n['waiting']:<3} todo {n['todo']:<3}"
              f" {idle}{stale}")
        if c["shelved"]:
            extra = []
            if c.get("blocker"):
                extra.append(f"blocker: {c['blocker']}")
            if c.get("blocker_item"):
                bi = c.get("blocker_item_info") or {}
                extra.append(f"blocked by D-{c['blocker_item']}"
                             + (f" ({bi['odds']['label']})" if bi.get("odds") else ""))
            if c.get("revisit_on"):
                extra.append(f"revisit {c['revisit_on']}" + (" (DUE)" if c.get("revisit_due") else ""))
            print(f"    shelved {c['shelved_days']} d: {c['shelve_reason']}" + ("; " + "; ".join(extra) if extra else ""))
        elif c.get("back_from_shelf"):
            print(f"    back from the shelf: {c['back_from_shelf']['note']}")


def cmd_project_show(a):
    c = call("GET", f"/api/projects/{urllib.parse.quote(a.name)}")
    if a.json:
        return out(c)
    print(f"{c['project']} [{c['status']}]" + (f" - {c['description']}" if c.get("description") else ""))
    if c["shelved"]:
        print(f"shelved {c['shelved_at'][:10]} ({c['shelved_days']} d): {c['shelve_reason']}")
        if c.get("blocker"):
            print(f"blocker: {c['blocker']}")
        if c.get("blocker_item"):
            print(f"blocked by D-{c['blocker_item']}")
        if c.get("revisit_on"):
            print(f"revisit on {c['revisit_on']}" + (" (due)" if c.get("revisit_due") else ""))
    n = c["counts"]
    print(f"open {n['open']} · waiting on owner {n['waiting']} · to do {n['todo']} · answered {n['answered']}"
          f" · requests {n['requested']} · closed {n['closed']}")
    for o in c.get("owner_items", []):
        print(f"  D-{o['id']:<5} {o['label']:<30} {o['title'][:70]}")
    for e in c.get("events", []):
        print(f"  [{e['created'][:16]}] {e['actor']} {e['kind']}" + (f": {e['detail']}" if e["detail"] else ""))


def cmd_project_shelve(a):
    body = {"reason": a.reason}
    if a.blocker:
        body["blocker"] = a.blocker
    if a.blocked_by:
        body["blocker_item"] = a.blocked_by
    if a.revisit:
        body["revisit_on"] = a.revisit
    c = call("POST", f"/api/projects/{urllib.parse.quote(a.name)}/shelve", body)
    print(f"shelved {c['project']}: {c['counts']['open']} open item(s) now hidden from the owner's inbox,"
          f" queue and to-do list")


def cmd_project_unshelve(a):
    c = call("POST", f"/api/projects/{urllib.parse.quote(a.name)}/unshelve", {"note": a.note or ""})
    note = (c.get("back_from_shelf") or {}).get("note", "")
    print(f"unshelved {c['project']} ({note}): {c['counts']['open']} open item(s) are back")


def cmd_project_update(a):
    body = {}
    for k, v in (("description", a.description), ("blocker", a.blocker), ("blocker_item", a.blocked_by),
                 ("revisit_on", a.revisit), ("shelve_reason", a.reason)):
        if v is not None:
            body[k] = None if v == "none" and k in ("blocker_item", "revisit_on") else v
    c = call("PATCH", f"/api/projects/{urllib.parse.quote(a.name)}", body)
    print(f"updated project {c['project']} [{c['status']}]")


def cmd_odds(a):
    q = {}
    if a.project:
        q["project"] = a.project
    if a.item:
        q["item"] = a.item
    d = call("GET", "/api/odds?" + urllib.parse.urlencode(q))
    if a.json:
        return out(d)
    print("Odds the owner gets to each item waiting on them (1 day / 1 week / 30 days):")
    for o in d["items"]:
        if o["shelved"] and not a.all:
            continue
        print(f"  D-{o['id']:<5} {pct(o['p']['1']):>4} {pct(o['p']['7']):>4} {pct(o['p']['30']):>4}  "
              f"{o['label']:<30} {o['class']:<8} {o['project']:<12} waiting {o['age_days']:>4} d  {o['title'][:50]}")
        if a.basis or a.item:
            print("         basis: " + o["basis_text"])
    if d["chains"]:
        print("\nItems waiting (through blocking links) on a low-odds owner item; find a way around:")
        for c in d["chains"]:
            if c["shelved"] and not a.all:
                continue
            print(f"  D-{c['id']:<5} {c['title'][:60]}\n         {c['text']}")
    if d.get("stale_projects") and not a.item:
        print("\nProjects that look dead or blocked (no activity for days, or only stale owner items):")
        for p in d["stale_projects"]:
            print(f"  {p['project']:<14} open {p['open']:<3} idle {p['idle_days']:>5} d"
                  f"  stale owner items {p['stale_owner_items']}/{p['owner_items']}")
    m = d["model"]
    print(f"\nModel: Kaplan-Meier on past owner items still waiting at the same age, narrowed by "
          f"{' -> '.join(m['steps'][1:])}, each step shrunk toward the last with {m['prior_n']:g} pseudo-items;"
          f" 'low' = under {pct(m['low_p7'])} within a week. --basis shows the counts.")


def cmd_changes(a):
    out(call("GET", "/api/changes?" + urllib.parse.urlencode({"since": a.since})))


def main():
    ap = argparse.ArgumentParser(prog="rd", description="Review Desk assistant CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("new", help="create an item")
    p.add_argument("--title", required=True)
    p.add_argument("--body")
    p.add_argument("--body-file", help="markdown file, or - for stdin")
    p.add_argument("--project", help="project name, e.g. docs, backend, release (default: general)")
    p.add_argument("--tag", help="alias of --project (legacy)")
    p.add_argument("--blocks", action="append", metavar="N", help="this item blocks D-N (repeatable)")
    p.add_argument("--blocked-by", action="append", metavar="N", help="D-N blocks this item (repeatable)")
    p.add_argument("--kind", choices=["decision", "todo"], default="decision",
                   help="todo = an action for the owner (see `rd todo`)")
    p.add_argument("--due", metavar="YYYY-MM-DD", help="due date (TODOs)")
    p.add_argument("--priority", default="soon", choices=["blocking", "soon", "whenever"])
    p.add_argument("--option", action="append", metavar="'label|description|recommended'")
    p.add_argument("--multi", action="store_true", help="options are multi-select")
    p.add_argument("--attach", action="append", metavar="PATH|URL")
    p.add_argument("--json", action="store_true", help="print the created item as JSON")
    p.set_defaults(fn=cmd_new)

    p = sub.add_parser("update", help="change fields of an item")
    p.add_argument("id", type=item_id)
    p.add_argument("--title")
    p.add_argument("--body")
    p.add_argument("--body-file")
    p.add_argument("--tag", help="alias of --project")
    p.add_argument("--project")
    p.add_argument("--priority", choices=["blocking", "soon", "whenever"])
    p.add_argument("--status", choices=["open", "answered", "closed", "requested", "in_progress", "done"])
    p.add_argument("--due", metavar="YYYY-MM-DD|none")
    p.add_argument("--option", action="append", help="replaces ALL options")
    p.add_argument("--clear-options", action="store_true")
    p.add_argument("--multi", choices=["yes", "no"])
    p.set_defaults(fn=cmd_update)

    p = sub.add_parser("attach", help="attach a file path or a link URL")
    p.add_argument("id", type=item_id)
    p.add_argument("target")
    p.add_argument("--label")
    p.set_defaults(fn=cmd_attach)

    p = sub.add_parser("comment", help="post an assistant comment")
    p.add_argument("id", type=item_id)
    p.add_argument("--body")
    p.add_argument("--body-file")
    p.set_defaults(fn=cmd_comment)

    p = sub.add_parser("close", help="close an item")
    p.add_argument("id", type=item_id)
    p.add_argument("--comment", help="optional closing comment")
    p.set_defaults(fn=cmd_close)

    p = sub.add_parser("todo", help="file a TODO for the owner (an action, not a decision)")
    p.add_argument("--title", required=True)
    p.add_argument("--body")
    p.add_argument("--body-file", help="markdown file, or - for stdin")
    p.add_argument("--project")
    p.add_argument("--tag", help="alias of --project")
    p.add_argument("--priority", default="soon", choices=["blocking", "soon", "whenever"])
    p.add_argument("--due", metavar="YYYY-MM-DD")
    p.add_argument("--blocks", action="append", metavar="N")
    p.add_argument("--blocked-by", action="append", metavar="N")
    p.add_argument("--attach", action="append", metavar="PATH|URL")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_todo)

    p = sub.add_parser("done", help="mark a TODO done (e.g. you verified the owner did it)")
    p.add_argument("id", type=item_id)
    p.add_argument("--comment")
    p.set_defaults(fn=cmd_done)

    p = sub.add_parser("convert", help="re-file an item as another kind (decision <-> todo)")
    p.add_argument("id", type=item_id)
    p.add_argument("--kind", required=True, choices=["todo", "decision"])
    p.add_argument("--title")
    p.add_argument("--status", help="todo: open|done|closed; decision: open|answered|closed")
    p.add_argument("--due", metavar="YYYY-MM-DD")
    p.set_defaults(fn=cmd_convert)

    p = sub.add_parser("claim", help="claim an owner's workstream request (-> in_progress)")
    p.add_argument("id", type=item_id)
    p.add_argument("--note", help="comment posted with the claim (plan, branch, ETA)")
    p.set_defaults(fn=cmd_claim)

    for name, fn, hlp in (("link", cmd_link, "A blocks B / A blocked-by B"),
                          ("unlink", cmd_unlink, "remove a blocks link")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("a", metavar="A")
        p.add_argument("rel", choices=["blocks", "blocked-by", "blocked_by"])
        p.add_argument("b", metavar="B")
        p.set_defaults(fn=fn)

    pp = sub.add_parser("project", help="projects: list, show, shelve, unshelve, update")
    ps = pp.add_subparsers(dest="pcmd", required=True)
    q = ps.add_parser("list", help="every project with status, counts, idle days, shelve reason")
    q.add_argument("--active", action="store_true", help="hide shelved projects")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_project_list)
    q = ps.add_parser("show", help="one project: shelving state, owner items with odds, history")
    q.add_argument("name")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_project_show)
    q = ps.add_parser("shelve", help="shelve a project: its items leave the owner's inbox/queue/to-do list")
    q.add_argument("name")
    q.add_argument("--reason", required=True)
    q.add_argument("--blocker", help="free text: what it waits on")
    q.add_argument("--blocked-by", metavar="D-N", help="the desk item that blocks it")
    q.add_argument("--revisit", metavar="YYYY-MM-DD", help="date to look at it again")
    q.set_defaults(fn=cmd_project_shelve)
    q = ps.add_parser("unshelve", help="bring a shelved project back")
    q.add_argument("name")
    q.add_argument("--note")
    q.set_defaults(fn=cmd_project_unshelve)
    q = ps.add_parser("update", help="description / blocker / revisit date / reason")
    q.add_argument("name")
    q.add_argument("--description")
    q.add_argument("--blocker")
    q.add_argument("--blocked-by", metavar="D-N|none")
    q.add_argument("--revisit", metavar="YYYY-MM-DD|none")
    q.add_argument("--reason")
    q.set_defaults(fn=cmd_project_update)

    p = sub.add_parser("odds", help="odds the owner gets to each waiting item; chains to route around")
    p.add_argument("--project")
    p.add_argument("--item", metavar="D-N")
    p.add_argument("--basis", action="store_true", help="print the counts behind each estimate")
    p.add_argument("--all", action="store_true", help="include shelved projects")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_odds)

    p = sub.add_parser("projects", help="per-project rollup")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_projects)

    p = sub.add_parser("ref", help="desk items that mention a PR / commit / issue (JSON)")
    p.add_argument("type", choices=["pr", "commit", "issue"])
    p.add_argument("key")
    p.set_defaults(fn=cmd_ref)

    p = sub.add_parser("reopen", help="reopen an item (as assistant)")
    p.add_argument("id", type=item_id)
    p.add_argument("--comment")
    p.set_defaults(fn=cmd_reopen)

    p = sub.add_parser("delete", help="permanently delete an item and its files")
    p.add_argument("id", type=item_id)
    p.set_defaults(fn=cmd_delete)

    p = sub.add_parser("list", help="list items")
    p.add_argument("--status", default="open",
                   help="open|answered|closed|requested|in_progress|requests|active|all or comma list")
    p.add_argument("--since", help="only items updated after this ISO time")
    p.add_argument("--tag", help="alias of --project")
    p.add_argument("--project")
    p.add_argument("--kind", choices=["decision", "workstream", "todo"])
    p.add_argument("--shelved", choices=["hide", "include", "only"], default=None,
                   help="items of shelved projects: hide (default; shown when --project names one) | include | only")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("show", help="show an item with answers and comments")
    p.add_argument("id", type=item_id)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("markups", help="the owner's drawings on an item's images")
    p.add_argument("id", type=item_id)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_markups)

    p = sub.add_parser("fetch-attachment", help="download an attachment (a markup: its PNG and its JSON)")
    p.add_argument("id", type=item_id)
    p.add_argument("att", type=item_id, metavar="ATTACHMENT_ID")
    p.add_argument("-o", "--output", help="file or directory (default: the attachment's filename here)")
    p.add_argument("--json-output", help="where to write a markup's vector JSON (default: OUTPUT with .json)")
    p.add_argument("--no-json", action="store_true", help="don't write a markup's vector JSON")
    p.set_defaults(fn=cmd_fetch_attachment)

    p = sub.add_parser("changes", help="owner answers/comments/events, new requests, TODOs done (JSON)")
    p.add_argument("--since", required=True, help="ISO-8601; use the previous result's 'now'")
    p.set_defaults(fn=cmd_changes)

    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
