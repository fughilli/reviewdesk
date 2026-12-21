"""Review Desk: projects (shelve/unshelve) and the owner-odds model.

Stdlib only; imported by server.py. Everything here takes an open sqlite3
connection (row_factory=sqlite3.Row) and returns plain dicts, so it can be
tested without the HTTP server.

Projects
--------
Items carry a free-text ``project`` name; schema v6 adds a ``projects`` table
(one row per name, created on demand) with a status (active | shelved), the
shelve reason, an optional blocker (text and/or the desk item that blocks it),
when it was shelved and an optional "revisit on" date. Items of a shelved
project are hidden from the default inbox, review queue and to-do list (but
reachable with a project filter or ``shelved=include``) and are skipped by
follow-up checks. ``project_events`` keeps the shelve/unshelve history.

Odds model ("will the owner get to this, and how soon?")
--------------------------------------------------------
Every past item the owner had to act on is an *episode*: a decision waits for
the owner's first answer or comment, a TODO for its first ``done``. An episode
that was closed without the owner acting (moot) or is still open is censored
at that time. For an open owner item of age ``a`` and a horizon ``h`` (1, 7,
30 days) the estimate is the empirical share of comparable past episodes that
were still waiting at age ``a`` and got done within ``h`` more days.
"Comparable" narrows in steps (all owner items -> same kind -> same project ->
same priority -> same owner load); each step is shrunk toward the previous one
with PRIOR_N pseudo-observations, so a thin stratum barely moves the estimate:

    p_step = (n_eff * p_km + PRIOR_N * p_prev) / (n_eff + PRIOR_N)

where p_km is the Kaplan-Meier estimate (handles items still open or closed
unanswered), n_eff the items at risk weighted by how much of the horizon they
were observed, and the root prior a vague 1 - 0.5 ** (h / 14 days)

The basis (k of n at every step) is returned with every estimate.
"""

import bisect
import re
import threading
from datetime import datetime, timezone

PROJECT_STATUSES = ("active", "shelved")
HORIZONS = (1, 7, 30)        # days
PRIOR_N = 3.0                # pseudo-observations pulling a step toward its parent
MIN_AT_RISK = 5              # condition on a younger age if fewer items ever waited this long
ROOT_HALF_LIFE = 14.0        # vague starting prior: P(done within h) = 1 - 0.5 ** (h / 14)
LOW_P7 = 0.30                # below this a week-odds counts as "low" (route around it)
LOAD_BUCKETS = ((8, "light"), (14, "busy"), (10 ** 9, "heavy"))   # open owner TODOs
SHELVED_NOTE_DAYS = 7        # show "back from the shelf" this long after an unshelve
DAY = 86400.0

PROJECT_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  name TEXT PRIMARY KEY,
  description TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'active',     -- active | shelved
  shelve_reason TEXT NOT NULL DEFAULT '',
  blocker TEXT NOT NULL DEFAULT '',          -- free text: what it waits on
  blocker_item INTEGER,                      -- optional desk item that blocks it
  shelved_at TEXT,
  revisit_on TEXT,                           -- optional YYYY-MM-DD
  last_unshelved_at TEXT,
  last_shelved_days REAL,                    -- length of the last shelving, for the note
  created TEXT NOT NULL,
  updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project TEXT NOT NULL,
  actor TEXT NOT NULL,
  kind TEXT NOT NULL,                        -- created | shelved | unshelved | updated
  detail TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_pevt_created ON project_events(created)
"""


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _days_between(a_iso, b_iso):
    return (parse_ts(b_iso) - parse_ts(a_iso)) / DAY


# ---------------------------------------------------------------- migration


def migrate_projects(conn, ts=None):
    """Create the project tables, add items.filed_shelved and make a project row
    for every name used by an item or milestone. Idempotent: safe to run again."""
    ts = ts or _now_iso()
    for stmt in PROJECT_SCHEMA.split(";"):
        if stmt.strip():
            conn.execute(stmt)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    if "filed_shelved" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN filed_shelved INTEGER NOT NULL DEFAULT 0")
    names = {}
    for name, first in conn.execute("SELECT project, MIN(created) FROM items GROUP BY project"):
        names[name] = first
    has_ms = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='milestones'").fetchone()
    if has_ms:
        for name, first in conn.execute("SELECT project, MIN(created) FROM milestones GROUP BY project"):
            names[name] = min(first, names.get(name) or first)
    for name, first in names.items():
        if name and not conn.execute("SELECT 1 FROM projects WHERE name=?", (name,)).fetchone():
            conn.execute("INSERT INTO projects(name, created, updated) VALUES (?,?,?)",
                         (name, first or ts, ts))
            conn.execute("INSERT INTO project_events(project, actor, kind, detail, created)"
                         " VALUES (?,?,?,?,?)", (name, "system", "created", "migrated from item projects", ts))


# ----------------------------------------------------------------- projects


def ensure_project(conn, name, actor="assistant", ts=None):
    """Make sure a project row exists; returns it."""
    r = conn.execute("SELECT * FROM projects WHERE name=?", (name,)).fetchone()
    if r:
        return r
    ts = ts or _now_iso()
    conn.execute("INSERT INTO projects(name, created, updated) VALUES (?,?,?)", (name, ts, ts))
    log_project_event(conn, name, actor, "created", "", ts)
    return conn.execute("SELECT * FROM projects WHERE name=?", (name,)).fetchone()


def log_project_event(conn, name, actor, kind, detail="", ts=None):
    conn.execute("INSERT INTO project_events(project, actor, kind, detail, created) VALUES (?,?,?,?,?)",
                 (name, actor, kind, detail, ts or _now_iso()))


def shelved_names(conn):
    return {r[0] for r in conn.execute("SELECT name FROM projects WHERE status='shelved'")}


def project_info(row, now_iso=None):
    """Public view of a project row, with derived ages and notes."""
    if row is None:
        return None
    d = dict(row)
    now = now_iso or _now_iso()
    d["shelved"] = d["status"] == "shelved"
    d["shelved_days"] = round(_days_between(d["shelved_at"], now), 1) if d["shelved"] and d["shelved_at"] else None
    today = now[:10]
    d["revisit_due"] = bool(d["shelved"] and d.get("revisit_on") and d["revisit_on"] <= today)
    back = None
    if not d["shelved"] and d.get("last_unshelved_at") and _days_between(d["last_unshelved_at"], now) <= SHELVED_NOTE_DAYS:
        n = d.get("last_shelved_days") or 0
        back = {"unshelved_at": d["last_unshelved_at"], "was_shelved_days": round(n, 1),
                "note": f"was shelved {fmt_days(n)}"}
    d["back_from_shelf"] = back
    return d


def fmt_days(n):
    n = float(n or 0)
    if n < 1:
        h = max(1, round(n * 24))
        return f"{h} hour" + ("s" if h != 1 else "")
    k = round(n)
    return f"{k} day" + ("s" if k != 1 else "")


def validate_date(s, field="revisit_on"):
    if s in (None, "", "none"):
        return None
    s = str(s).strip()
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"{field} must be YYYY-MM-DD")
    return s


def shelve(conn, name, reason, actor, ts, blocker="", blocker_item=None, revisit_on=None):
    """Shelve a project. Returns the updated row. Raises ValueError on bad input."""
    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("a reason is required to shelve a project")
    revisit_on = validate_date(revisit_on)
    r = ensure_project(conn, name, actor, ts)
    if r["status"] == "shelved":
        raise ValueError(f"project {name} is already shelved (since {r['shelved_at'][:10]})")
    conn.execute("UPDATE projects SET status='shelved', shelve_reason=?, blocker=?, blocker_item=?,"
                 " shelved_at=?, revisit_on=?, updated=? WHERE name=?",
                 (reason, str(blocker or "").strip(), blocker_item, ts, revisit_on, ts, name))
    detail = reason + (f"; blocker: {blocker}" if blocker else "") + \
        (f"; blocked by D-{blocker_item}" if blocker_item else "") + (f"; revisit {revisit_on}" if revisit_on else "")
    log_project_event(conn, name, actor, "shelved", detail, ts)
    return conn.execute("SELECT * FROM projects WHERE name=?", (name,)).fetchone()


def unshelve(conn, name, actor, ts, note=""):
    r = conn.execute("SELECT * FROM projects WHERE name=?", (name,)).fetchone()
    if not r:
        raise LookupError(f"no project {name}")
    if r["status"] != "shelved":
        raise ValueError(f"project {name} is not shelved")
    days = _days_between(r["shelved_at"], ts) if r["shelved_at"] else 0.0
    conn.execute("UPDATE projects SET status='active', last_unshelved_at=?, last_shelved_days=?, updated=?"
                 " WHERE name=?", (ts, days, ts, name))
    log_project_event(conn, name, actor, "unshelved",
                      f"was shelved {fmt_days(days)}" + (f"; {note}" if note else ""), ts)
    return conn.execute("SELECT * FROM projects WHERE name=?", (name,)).fetchone()


# ---------------------------------------------------------------- the model

PHYS_RE = re.compile(
    r"\b(wire|wiring|plug|unplug|reseat|solder|jumper|bodge|cable|coax|splitter|attenuators?|tape|"
    r"place|mount|power(?:ed)? (?:up|on|off|cycle)|flash|bench|rig(?:-\d+)?|lamps?|hardware|sd card|usb|"
    r"buy|arrived?|photos?|hand-held|re-?scan|measure|boards?|iphones?|phones?|pi ?3a?\+?|p4|c6s?|strips?|"
    r"ethernet|on hand|antenna|battery|batteries|in person|physically|parts?)\b", re.I)
DESK_RE = re.compile(
    r"\b(chrome|sign in|log in|approve|accountant|stripe|secret|token|github|apple|dashboard|repo|"
    r"ci variable|patches|permit|register|privacy|click|checkout|alert|font|sudo|daemon|ui automation|"
    r"prompt|email|reply|review|password|account)\b", re.I)


def classify(kind, title):
    """('decision'|'physical'|'desk', matched words). Physical = hands-on hardware task."""
    if kind != "todo":
        return "decision", []
    p = sorted({m.lower() for m in PHYS_RE.findall(title or "")})
    d = sorted({m.lower() for m in DESK_RE.findall(title or "")})
    if len(p) > 2 * len(d):
        return "physical", p
    return "desk", d


CLASS_LABEL = {"decision": "decisions", "physical": "physical/hardware TODOs", "desk": "at-the-keyboard TODOs"}


def load_bucket(n):
    for hi, name in LOAD_BUCKETS:
        if n <= hi:
            return name
    return LOAD_BUCKETS[-1][1]


class History:
    """Past owner-action episodes, built once per DB version."""

    def __init__(self, conn, now_iso=None):
        self.now = parse_ts(now_iso or _now_iso())
        first_answer = dict(conn.execute("SELECT item_id, MIN(created) FROM answers GROUP BY item_id"))
        first_owner_c = dict(conn.execute(
            "SELECT item_id, MIN(created) FROM comments WHERE author='owner' GROUP BY item_id"))
        first_done = dict(conn.execute("SELECT item_id, MIN(created) FROM events WHERE kind='done' GROUP BY item_id"))
        first_closed = dict(conn.execute(
            "SELECT item_id, MIN(created) FROM events WHERE kind='closed' GROUP BY item_id"))
        self.episodes = []
        todo_spans = []
        for r in conn.execute("SELECT id, kind, status, project, priority, title, created, updated FROM items"
                              " WHERE kind IN ('decision','todo')"):
            start = parse_ts(r["created"])
            if r["kind"] == "todo":
                done = first_done.get(r["id"])
            else:
                done = min([x for x in (first_answer.get(r["id"]), first_owner_c.get(r["id"])) if x], default=None)
            closed = first_closed.get(r["id"])
            if done and (not closed or done <= closed or r["kind"] == "todo"):
                end, completed = parse_ts(done), True
            elif closed:
                end, completed = parse_ts(closed), False
            elif r["status"] in ("closed", "done"):
                end, completed = parse_ts(r["updated"]), False
            else:
                end, completed = self.now, False
            end = max(end, start)
            cls, _ = classify(r["kind"], r["title"])
            self.episodes.append({"id": r["id"], "cls": cls, "project": r["project"], "priority": r["priority"],
                                  "start": start, "dur": (end - start) / DAY, "completed": completed})
            if r["kind"] == "todo":
                todo_spans.append((start, end if (completed or r["status"] in ("closed", "done")) else float("inf")))
        self._opens = sorted(s for s, _ in todo_spans)
        self._ends = sorted(e for _, e in todo_spans)

    def open_todos_at(self, t):
        return bisect.bisect_right(self._opens, t) - bisect.bisect_right(self._ends, t)

    @staticmethod
    def survival(eps, age, horizons=HORIZONS):
        """Kaplan-Meier, conditional on still waiting at `age` days. Returns (n at risk,
        {h: observed done within h}, {h: P(done within h)}, {h: effective n})."""
        risk = sorted((e["dur"], e["completed"]) for e in eps if e["dur"] > age)
        n = len(risk)
        seen = {h: sum(1 for d, c in risk if c and d <= age + h) for h in horizons}
        surv, s, i = {}, 1.0, 0
        hs = sorted(horizons)
        hi = 0
        while i < n:
            t = risk[i][0]
            while hi < len(hs) and t > age + hs[hi]:
                surv[hs[hi]] = s
                hi += 1
            if hi == len(hs):
                break
            at_risk = n - i
            d = 0
            while i < n and risk[i][0] == t:
                d += risk[i][1]
                i += 1
            s *= 1 - d / at_risk
        for h in hs[hi:]:
            surv[h] = s
        # effective sample: an item censored inside the window counts for the share observed
        eff = {h: sum(1.0 if (c and d <= age + h) or d > age + h else (d - age) / h for d, c in risk)
               for h in horizons}
        return n, seen, {h: 1 - surv[h] for h in horizons}, eff


STEPS = (("all", "all owner items"), ("cls", "kind"), ("project", "project"),
         ("priority", "priority"), ("load", "open-TODO load"))


def estimate(hist, cls, project, priority, age, load_n, exclude_id=None, horizons=HORIZONS):
    """Odds the owner acts within each horizon, with the basis per step."""
    load = load_bucket(load_n)
    eps = [e for e in hist.episodes if e["id"] != exclude_id]
    # The oldest open items have (almost) nobody who ever waited that long: condition on
    # the oldest age that still has MIN_AT_RISK comparable items instead.
    durs = sorted((e["dur"] for e in eps), reverse=True)
    if len(durs) >= MIN_AT_RISK and durs[MIN_AT_RISK - 1] <= age:
        age = max(0.0, durs[MIN_AT_RISK - 1] - 1e-6)
    p = {h: 1 - 0.5 ** (h / ROOT_HALF_LIFE) for h in horizons}
    basis = []
    for key, label in STEPS:
        if key == "cls":
            eps = [e for e in eps if e["cls"] == cls]
            value = CLASS_LABEL[cls]
        elif key == "project":
            eps = [e for e in eps if e["project"] == project]
            value = project
        elif key == "priority":
            eps = [e for e in eps if e["priority"] == priority]
            value = priority
        elif key == "load":
            eps = [e for e in eps if load_bucket(hist.open_todos_at(e["start"] + age * DAY)) == load]
            value = f"{load} ({load_n} open TODOs)"
        else:
            value = "all"
        n, seen, km, eff = hist.survival(eps, age, horizons)
        prev = dict(p)
        for h in horizons:
            # the waiting items vote with their KM estimate; the parent counts as PRIOR_N items
            p[h] = (eff[h] * km[h] + PRIOR_N * p[h]) / (eff[h] + PRIOR_N)
        for a_, b_ in zip(horizons, horizons[1:]):
            p[b_] = max(p[b_], p[a_])      # a longer horizon can't be less likely
        basis.append({"step": key, "label": label, "value": value, "n": n,
                      "k": {str(h): seen[h] for h in horizons},
                      "km": {str(h): round(km[h], 3) for h in horizons},
                      "n_eff": {str(h): round(eff[h], 1) for h in horizons},
                      "prior": {str(h): round(prev[h], 3) for h in horizons},
                      "p": {str(h): round(p[h], 3) for h in horizons}})
    return {str(h): round(p[h], 3) for h in horizons}, basis, age


def odds_label(p):
    p1, p7 = p.get("1", 0), p.get("7", 0)
    if p1 >= 0.5:
        return "likely", f"likely in 1 day: {p1:.0%}"
    if p7 >= 0.5:
        return "week", f"likely this week: {p7:.0%}"
    if p7 >= LOW_P7:
        return "maybe", f"maybe this week: {p7:.0%}"
    return "stale", f"stale: {p7:.0%} within a week"


def basis_text(basis, h="7"):
    parts = []
    for b in basis:
        if b["n"]:
            parts.append(f"{b['value']}: {b['k'][h]} of {b['n']} done in {h} d (KM {b['km'][h]:.0%}) -> {b['p'][h]:.0%}")
        else:
            parts.append(f"{b['value']}: no comparable items -> {b['p'][h]:.0%}")
    return ("items still waiting at this age, then done within " + h + " d: " + "; ".join(parts) +
            f". Each step is shrunk toward the one before with {PRIOR_N:g} pseudo-items (starting from a vague prior with a {ROOT_HALF_LIFE:g}-day half-life).")


def waiting_items(conn):
    """Open items that wait on the owner: open TODOs, and open decisions the owner
    hasn't answered since the assistant last acted. Returns rows with 'waiting_since'."""
    last_owner = {}
    for iid, t in conn.execute("SELECT item_id, MAX(created) FROM answers GROUP BY item_id"):
        last_owner[iid] = t
    for iid, t in conn.execute("SELECT item_id, MAX(created) FROM comments WHERE author='owner' GROUP BY item_id"):
        last_owner[iid] = max(t, last_owner.get(iid) or t)
    out = []
    for r in conn.execute("SELECT id, kind, status, project, priority, title, created, assistant_activity"
                          " FROM items WHERE (kind='todo' AND status='open') OR (kind='decision' AND status='open')"):
        lo = last_owner.get(r["id"])
        if r["kind"] == "decision" and lo and lo >= r["assistant_activity"]:
            continue   # the owner already replied; it's on the assistant
        since = r["created"] if not lo else r["assistant_activity"]
        out.append({"id": r["id"], "kind": r["kind"], "project": r["project"], "priority": r["priority"],
                    "title": r["title"], "waiting_since": since})
    return out


def compute_odds(conn, now_iso=None):
    """{item id: odds dict} for every open owner-waiting item, plus the history."""
    now_iso = now_iso or _now_iso()
    hist = History(conn, now_iso)
    load_now = conn.execute("SELECT COUNT(*) FROM items WHERE kind='todo' AND status='open'").fetchone()[0]
    out = {}
    for w in waiting_items(conn):
        age = max(0.0, (hist.now - parse_ts(w["waiting_since"])) / DAY)
        cls, words = classify(w["kind"], w["title"])
        p, basis, cond_age = estimate(hist, cls, w["project"], w["priority"], age, load_now, exclude_id=w["id"])
        level, label = odds_label(p)
        out[w["id"]] = {"id": w["id"], "kind": w["kind"], "class": cls, "class_words": words,
                        "project": w["project"], "priority": w["priority"], "title": w["title"],
                        "age_days": round(age, 1), "conditioned_age_days": round(cond_age, 1), "p": p, "level": level, "label": label,
                        "low": p["7"] < LOW_P7, "basis": basis,
                        "basis_text": basis_text(basis) + (
                            f" Waiting {age:.0f} d; too few items ever waited that long, so this uses"
                            f" items still waiting at {cond_age:.0f} d." if cond_age < age - 0.5 else "")}
    return out


def chains(conn, odds):
    """Open items that (transitively) wait on a low-odds owner item.
    {item id: {"via": [ids from the item's blocker to the low-odds one], "blocker": id, ...}}"""
    blockers = {}
    for src, dst in conn.execute(
            "SELECT l.src, l.dst FROM links l JOIN items s ON s.id=l.src"
            " WHERE l.kind='blocks' AND s.status NOT IN ('closed','done')"):
        blockers.setdefault(dst, []).append(src)
    open_ids = [r[0] for r in conn.execute("SELECT id FROM items WHERE status NOT IN ('closed','done')")]
    out = {}
    for iid in open_ids:
        # BFS for the nearest low-odds owner item upstream
        seen, frontier, found = {iid}, [(b, [b]) for b in blockers.get(iid, [])], None
        while frontier and not found:
            nxt = []
            for b, path in frontier:
                if b in seen:
                    continue
                seen.add(b)
                o = odds.get(b)
                if o and o["low"]:
                    found = (b, path)
                    break
                nxt += [(x, path + [x]) for x in blockers.get(b, [])]
            frontier = nxt
        if found:
            b, path = found
            o = odds[b]
            out[iid] = {"blocker": b, "via": path, "blocker_title": o["title"], "blocker_kind": o["kind"],
                        "blocker_class": o["class"], "p": o["p"], "label": o["label"],
                        "text": "waits on " + " -> ".join(f"D-{x}" for x in path) +
                                f" ({o['label']}): find a way around it"}
    return out


class OddsCache:
    """compute_odds + chains, recomputed when the desk changes or after `ttl` s."""

    def __init__(self, ttl=60):
        self.ttl, self.key, self.at, self.val = ttl, None, 0.0, None
        self.lock = threading.Lock()

    def get(self, conn):
        key = conn.execute("SELECT (SELECT MAX(id) FROM events), (SELECT MAX(id) FROM answers),"
                           " (SELECT MAX(id) FROM comments), (SELECT MAX(updated) FROM items),"
                           " (SELECT COUNT(*) FROM links)").fetchone()
        key = tuple(key)
        now = datetime.now(timezone.utc).timestamp()
        with self.lock:
            if self.val is not None and key == self.key and now - self.at < self.ttl:
                return self.val
        odds = compute_odds(conn)
        val = (odds, chains(conn, odds))
        with self.lock:
            self.key, self.at, self.val = key, now, val
        return val

    def clear(self):
        with self.lock:
            self.val = None


# ------------------------------------------------------- shelving proposals


def stale_projects(conn, projects_rows, odds, min_idle_days=5, now_iso=None):
    """Projects that look dead or blocked: active, with open items, and nothing
    touched for `min_idle_days`, or every open owner item there 'stale'."""
    now_iso = now_iso or _now_iso()
    out = []
    for p in projects_rows:
        if p["status"] != "active":
            continue
        rows = conn.execute("SELECT id, kind, status, updated FROM items WHERE project=? AND status NOT IN"
                            " ('closed','done')", (p["name"],)).fetchall()
        if not rows:
            continue
        last = conn.execute("SELECT MAX(e.created) FROM events e JOIN items i ON i.id=e.item_id WHERE i.project=?",
                            (p["name"],)).fetchone()[0] or p["created"]
        idle = _days_between(last, now_iso)
        mine = [odds[r["id"]] for r in rows if r["id"] in odds]
        stale = [o for o in mine if o["low"]]
        if idle >= min_idle_days or (mine and len(stale) == len(mine) and idle >= 2):
            out.append({"project": p["name"], "open": len(rows), "idle_days": round(idle, 1),
                        "last_activity": last, "owner_items": len(mine), "stale_owner_items": len(stale),
                        "stale": [{"id": o["id"], "title": o["title"], "label": o["label"]} for o in stale]})
    out.sort(key=lambda x: -x["idle_days"])
    return out

