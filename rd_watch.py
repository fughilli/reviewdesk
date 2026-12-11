#!/usr/bin/env python3
"""Turn `rd changes` JSON into one line per owner event, for an agent's watch loop.

    rd changes --since "$(cat last)" | python3 rd_watch.py last

Reads the JSON on stdin, prints one line per answer, owner comment, markup and
workstream request, and writes the response's `now` to the file named on the
command line, so the next poll continues where this one stopped. A loop that
runs this every 20 seconds or so and wakes the agent on any output is enough to
react to the owner within a minute (see AGENTS.md).
"""
import json
import sys

d = json.load(sys.stdin)
for a in d.get("answers", []):
    print(("ANSWER D-%s %s -> %s %s" % (a["item_id"], a["item_title"][:70], ", ".join(a.get("choice_labels", [])),
                                        (a.get("text") or "")[:300])).strip(), flush=True)
for c in d.get("comments", []):
    if c.get("author") != "assistant":
        print("COMMENT D-%s %s: %s" % (c["item_id"], c["item_title"][:70], c["body"][:300]), flush=True)
for m in d.get("markups", []):
    src = (m.get("source") or {}).get("label") or f"#{m.get('source_id')}"
    note = (m.get("note") or "(no note)")[:300]
    print(f"MARKUP D-{m['item_id']} on #{m.get('source_id')} {src}: {note}"
          f"  (attachment #{m['id']}; rd markups {m['item_id']})", flush=True)
for r in d.get("requests", []):
    print("REQUEST " + json.dumps(r)[:300], flush=True)
with open(sys.argv[1], "w") as f:
    f.write(d["now"])
