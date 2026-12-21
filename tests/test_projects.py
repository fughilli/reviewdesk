#!/usr/bin/env python3
"""Tests for projects (schema v7 migration, shelving filters) and the owner-odds model.

Self-contained: the HTTP tests start their own server on a free port with a
temporary data dir. Run: python3 tests/test_projects.py
"""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # repo root
sys.path.insert(0, HERE)
import projects as PJ  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def ago(days):
    return iso(NOW - timedelta(days=days))


def load_server(data_dir):
    os.environ["RD_DATA"] = data_dir       # live desk
    os.environ["RD_DATA_DIR"] = data_dir   # open-source desk
    os.environ["RD_GH_OFFLINE"] = "1"
    import importlib
    import server
    return importlib.reload(server)


def pre_projects_db(path, server):
    """A desk DB as it was before projects existed (one schema version back)."""
    conn = sqlite3.connect(path)
    conn.executescript(server.SCHEMA)
    conn.execute("PRAGMA user_version=%d" % (server.SCHEMA_VERSION - 1))
    return conn


def add_item(conn, title, project="alpha", kind="decision", created=None, status="open", priority="soon"):
    ts = created or ago(1)
    cur = conn.execute(
        "INSERT INTO items(title, tag, project, kind, status, priority, created, updated, assistant_activity)"
        " VALUES (?,?,?,?,?,?,?,?,?)", (title, project, project, kind, status, priority, ts, ts, ts))
    conn.execute("INSERT INTO events(item_id, actor, kind, created) VALUES (?,?,?,?)", (cur.lastrowid, "assistant", "created", ts))
    return cur.lastrowid


def event(conn, iid, kind, when, actor="owner"):
    conn.execute("INSERT INTO events(item_id, actor, kind, created) VALUES (?,?,?,?)", (iid, actor, kind, when))


def answer(conn, iid, when):
    conn.execute("INSERT INTO answers(item_id, choices, text, created) VALUES (?,?,?,?)", (iid, "[]", "ok", when))
    event(conn, iid, "answered", when)


# ------------------------------------------------------------------ migration


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = load_server(self.tmp.name)
        os.makedirs(os.path.join(self.tmp.name, "files", "1"))
        with open(os.path.join(self.tmp.name, "files", "1", "big.bin"), "wb") as f:
            f.write(b"x" * 1000)
        conn = pre_projects_db(self.server.DB_PATH, self.server)
        add_item(conn, "a", "alpha", created=ago(10))
        add_item(conn, "b", "alpha", created=ago(3))
        add_item(conn, "c", "beta", kind="todo", created=ago(5))
        add_item(conn, "d", "demo", created=ago(2))
        conn.commit()
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_migrates_from_project_strings_and_backs_up_db_first(self):
        self.server.init_db()
        conn = sqlite3.connect(self.server.DB_PATH)
        conn.row_factory = sqlite3.Row
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], self.server.SCHEMA_VERSION)
        rows = {r["name"]: r for r in conn.execute("SELECT * FROM projects")}
        self.assertEqual(set(rows), {"alpha", "beta", "demo"})
        self.assertTrue(all(r["status"] == "active" for r in rows.values()))
        self.assertEqual(rows["alpha"]["created"], ago(10))        # earliest item in the project
        cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
        self.assertIn("filed_shelved", cols)
        backups = [d for d in os.listdir(self.server.DATA) if d.startswith("backup-")]
        self.assertEqual(len(backups), 1)
        b = os.path.join(self.server.DATA, backups[0])
        self.assertTrue(os.path.exists(os.path.join(b, "reviewdesk.db")))
        self.assertFalse(os.path.exists(os.path.join(b, "files")), "the projects backup is DB-only")
        bk = sqlite3.connect(os.path.join(b, "reviewdesk.db"))
        self.assertEqual(bk.execute("PRAGMA user_version").fetchone()[0], self.server.SCHEMA_VERSION - 1,
                         "backup taken before migrating")
        bk.close()
        conn.close()

    def test_idempotent(self):
        self.server.init_db()
        conn = sqlite3.connect(self.server.DB_PATH)
        conn.row_factory = sqlite3.Row
        PJ.shelve(conn, "beta", "parked", "owner", iso(NOW))
        conn.commit()
        n_ev = conn.execute("SELECT COUNT(*) FROM project_events").fetchone()[0]
        PJ.migrate_projects(conn)          # again, by hand
        conn.commit()
        conn.close()
        self.server.init_db()        # and again through the server (already migrated: no-op, no backup)
        conn = sqlite3.connect(self.server.DB_PATH)
        conn.row_factory = sqlite3.Row
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 3)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM project_events").fetchone()[0], n_ev)
        self.assertEqual(conn.execute("SELECT status FROM projects WHERE name='beta'").fetchone()[0], "shelved")
        self.assertEqual(len([d for d in os.listdir(self.server.DATA) if d.startswith("backup-")]), 1)
        conn.close()


# ------------------------------------------------------------- HTTP: shelving


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class ShelvingApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.port = free_port()
        env = dict(os.environ, RD_DATA=cls.tmp.name, RD_DATA_DIR=cls.tmp.name, RD_GH_OFFLINE="1")
        cls.proc = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py"), "--port", str(cls.port)],
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.base = f"http://127.0.0.1:{cls.port}"
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen(cls.base + "/healthz", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("test server did not start")
        with open(os.path.join(cls.tmp.name, "owner-token")) as f:
            cls.owner = {"Authorization": "Bearer " + f.read().strip()}

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(10)
        cls.tmp.cleanup()

    def call(self, method, path, body=None, expect=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        if body and body.get("author") == "owner":
            headers.update(self.owner)        # owner actions need the owner credential
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                code, out = r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            code, out = e.code, json.loads(e.read() or b"null")
        if expect:
            self.assertEqual(code, expect, out)
        elif code >= 400:
            self.fail(f"{method} {path}: {code} {out}")
        return out

    def ids(self, path):
        return {x["id"] for x in self.call("GET", path)["items"]}

    def test_shelve_filters_and_unshelve(self):
        a = self.call("POST", "/api/items", {"title": "A decision", "project": "alpha"})["id"]
        b = self.call("POST", "/api/items", {"title": "B decision", "project": "beta"})["id"]
        bt = self.call("POST", "/api/items", {"title": "B todo", "project": "beta", "kind": "todo"})["id"]
        self.assertTrue({a, b, bt} <= self.ids("/api/items?status=open"))

        self.call("POST", "/api/projects/beta/shelve", {"author": "owner"}, expect=400)   # reason required
        req = urllib.request.Request(self.base + "/api/projects/beta/shelve", method="POST",
                                     data=json.dumps({"reason": "x", "author": "owner"}).encode(),
                                     headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as cm:   # an agent can't act as the owner
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(cm.exception.code, 401)
        card = self.call("POST", "/api/projects/beta/shelve",
                         {"reason": "not now", "blocker": "parts", "blocker_item": f"D-{a}",
                          "revisit_on": "2099-01-01", "author": "owner"})
        self.assertTrue(card["shelved"])
        self.assertEqual(card["blocker_item"], a)
        self.call("POST", "/api/projects/beta/shelve", {"reason": "again"}, expect=400)
        self.call("POST", "/api/projects/nope/shelve", {"reason": "x"}, expect=404)

        # hidden by default, reachable with a filter
        lst = self.call("GET", "/api/items?status=open")
        self.assertNotIn(b, {x["id"] for x in lst["items"]})
        self.assertEqual(lst["hidden_shelved"], 2)
        self.assertEqual(lst["shelved_projects"], ["beta"])
        self.assertTrue({b, bt} <= self.ids("/api/items?status=open&shelved=include"))
        self.assertEqual(self.ids("/api/items?status=open&shelved=only"), {b, bt})
        self.assertEqual(self.ids("/api/items?status=open&project=beta"), {b, bt})
        q = {x["id"] for x in self.call("GET", "/api/queue")["items"]}
        self.assertIn(a, q)
        self.assertFalse({b, bt} & q)
        self.assertEqual({x["id"] for x in self.call("GET", "/api/queue?project=beta")["items"]}, {b, bt})
        self.assertEqual(self.call("GET", "/api/queue?count=1")["todo"], 0)
        td = self.call("GET", "/api/todos")
        self.assertEqual(td["open"], [])
        self.assertEqual(td["hidden_shelved"], 1)
        self.assertEqual([x["id"] for x in self.call("GET", "/api/todos?project=beta")["open"]], [bt])
        self.assertEqual([x["id"] for x in self.call("GET", "/api/todos?shelved=include")["open"]], [bt])
        self.assertTrue(self.call("GET", f"/api/items/{b}")["shelved"])
        rollup = self.call("GET", "/api/projects")
        self.assertEqual([c["project"] for c in rollup["shelved"]], ["beta"])
        self.assertNotIn("beta", [c["project"] for c in rollup["projects"]])

        # filing into a shelved project is marked
        n = self.call("POST", "/api/items", {"title": "late idea", "project": "beta"})
        self.assertTrue(n["filed_shelved"])
        self.assertTrue(n["project_info"]["shelved"])
        self.assertIn("shelved", n["events"][0]["detail"])
        self.assertFalse(self.call("POST", "/api/items", {"title": "ok", "project": "alpha"})["filed_shelved"])
        moved = self.call("PATCH", f"/api/items/{a}", {"project": "beta"})
        self.assertTrue(moved["filed_shelved"])
        self.call("PATCH", f"/api/items/{a}", {"project": "alpha"})

        # unshelve: everything is back, with a "was shelved" note; the owner's actions reach `changes`
        since = "2000-01-01T00:00:00Z"
        card = self.call("POST", "/api/projects/beta/unshelve", {"author": "owner"})
        self.assertFalse(card["shelved"])
        self.assertRegex(card["back_from_shelf"]["note"], r"^was shelved \d+ (hour|day)s?$")
        self.call("POST", "/api/projects/beta/unshelve", {}, expect=400)
        self.assertTrue({b, bt, n["id"]} <= self.ids("/api/items?status=open"))
        self.assertIn(b, {x["id"] for x in self.call("GET", "/api/queue")["items"]})
        ch = self.call("GET", "/api/changes?since=" + since)
        self.assertEqual([e["kind"] for e in ch["projects"] if e["project"] == "beta"], ["shelved", "unshelved"])

    def test_update_and_odds_endpoint(self):
        self.call("POST", "/api/items", {"title": "Wire the lamp", "project": "gamma", "kind": "todo"})
        c = self.call("PATCH", "/api/projects/gamma", {"description": "lamps", "revisit_on": "2099-02-03"})
        self.assertEqual((c["description"], c["revisit_on"]), ("lamps", "2099-02-03"))
        self.call("PATCH", "/api/projects/gamma", {"revisit_on": "soon"}, expect=400)
        d = self.call("GET", "/api/odds?project=gamma")
        self.assertEqual(len(d["items"]), 1)
        o = d["items"][0]
        self.assertEqual(o["class"], "physical")
        self.assertTrue(0 <= o["p"]["1"] <= o["p"]["7"] <= o["p"]["30"] <= 1)
        self.assertEqual([b["step"] for b in o["basis"]], ["all", "cls", "project", "priority", "load"])


# ------------------------------------------------------------------ odds model


class OddsModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        server = load_server(self.tmp.name)
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(server.SCHEMA)
        PJ.migrate_projects(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def history(self):
        return PJ.History(self.conn, iso(NOW))

    def test_classify(self):
        self.assertEqual(PJ.classify("decision", "Wire the lamp")[0], "decision")
        self.assertEqual(PJ.classify("todo", "Wire a touch sensor to the lamp")[0], "physical")
        self.assertEqual(PJ.classify("todo", "Sign in to the billing dashboard in Chrome")[0], "desk")
        self.assertEqual(PJ.classify("todo", "Add the bench hosts to the CI variable")[0], "desk")

    def test_episodes_and_censoring(self):
        done = add_item(self.conn, "Plug in the board", kind="todo", created=ago(10))
        event(self.conn, done, "done", ago(8))
        moot = add_item(self.conn, "Solder the jumper", kind="todo", created=ago(10), status="closed")
        event(self.conn, moot, "closed", ago(9), actor="assistant")
        dec = add_item(self.conn, "Pick a rule", created=ago(4), status="answered")
        answer(self.conn, dec, ago(3.9))
        still = add_item(self.conn, "Flash a board", kind="todo", created=ago(3))
        eps = {e["id"]: e for e in self.history().episodes}
        self.assertTrue(eps[done]["completed"])
        self.assertAlmostEqual(eps[done]["dur"], 2.0, places=3)
        self.assertFalse(eps[moot]["completed"])                   # closed without the owner: censored
        self.assertAlmostEqual(eps[moot]["dur"], 1.0, places=3)
        self.assertTrue(eps[dec]["completed"])
        self.assertFalse(eps[still]["completed"])
        self.assertAlmostEqual(eps[still]["dur"], 3.0, places=3)   # open: censored at now

    def test_kaplan_meier_counts_censoring(self):
        eps = [{"dur": d, "completed": c} for d, c in
               [(0.5, True), (0.5, True), (2, True), (3, False), (10, False)]]
        n, seen, km, eff = PJ.History.survival(eps, 0, (1, 7))
        self.assertEqual(n, 5)
        self.assertEqual(seen, {1: 2, 7: 3})
        self.assertAlmostEqual(km[1], 0.4)                         # 2 of 5 by day 1
        self.assertAlmostEqual(km[7], 1 - 0.6 * (2 / 3))           # then 1 of the 3 still at risk at day 2
        self.assertAlmostEqual(eff[7], 4 + 3 / 7)                  # the one censored at day 3 counts 3/7
        n, seen, km, eff = PJ.History.survival(eps, 1, (1, 7))     # conditional on waiting 1 day
        self.assertEqual(n, 3)
        self.assertAlmostEqual(km[1], 1 / 3)

    def make_history(self, project, n_fast, n_stale, kind="todo", title="Wire the lamp"):
        for i in range(n_fast):
            iid = add_item(self.conn, title, project, kind=kind, created=ago(20 + i), status="done")
            event(self.conn, iid, "done", ago(19.5 + i))
        for i in range(n_stale):
            add_item(self.conn, title, project, kind=kind, created=ago(25 + i))

    def test_estimates_follow_history_with_shrinkage(self):
        self.make_history("fastp", 8, 0)
        self.make_history("slowp", 0, 8)
        hist = self.history()
        pf, basis_f, _ = PJ.estimate(hist, "physical", "fastp", "soon", 0.0, 3)
        ps, basis_s, _ = PJ.estimate(hist, "physical", "slowp", "soon", 0.0, 3)
        self.assertGreater(pf["1"], 0.6)
        self.assertLess(ps["7"], 0.3)
        for p in (pf, ps):
            self.assertTrue(0 <= p["1"] <= p["7"] <= p["30"] <= 1)
        proj = [b for b in basis_f if b["step"] == "project"][0]
        self.assertEqual((proj["n"], proj["k"]["7"]), (8, 8))
        # an unseen project has no data at its step: the estimate stays at the kind's level
        pu, basis_u, _ = PJ.estimate(hist, "physical", "unseen", "soon", 0.0, 3)
        cls_p = [b for b in basis_u if b["step"] == "cls"][0]["p"]["7"]
        self.assertEqual([b for b in basis_u if b["step"] == "project"][0]["n"], 0)
        self.assertAlmostEqual(pu["7"], cls_p, places=3)
        self.assertIn("of", PJ.basis_text(basis_f))

    def test_old_items_condition_on_an_age_with_data(self):
        self.make_history("p", 6, 0)
        hist = self.history()
        _, basis, cond = PJ.estimate(hist, "physical", "p", "soon", 400.0, 3)
        self.assertLess(cond, 400.0)
        self.assertGreater(basis[0]["n"], 0)

    def test_labels(self):
        self.assertEqual(PJ.odds_label({"1": 0.7, "7": 0.9})[1], "likely in 1 day: 70%")
        self.assertEqual(PJ.odds_label({"1": 0.1, "7": 0.15})[1], "stale: 15% within a week")
        self.assertEqual(PJ.odds_label({"1": 0.2, "7": 0.6})[0], "week")

    def test_waiting_items_and_chains(self):
        self.make_history("slowp", 0, 8, title="Solder the RTC board")
        stale = add_item(self.conn, "Solder the RTC board", "slowp", kind="todo", created=ago(6))
        mid = add_item(self.conn, "Bring up the RTC driver", "fw", created=ago(2), status="answered")
        top = add_item(self.conn, "Ship clock sync", "fw", kind="workstream", created=ago(1), status="in_progress")
        answer(self.conn, mid, ago(1.5))
        ts = iso(NOW)
        self.conn.execute("INSERT INTO links(src, dst, kind, created) VALUES (?,?, 'blocks', ?)", (stale, mid, ts))
        self.conn.execute("INSERT INTO links(src, dst, kind, created) VALUES (?,?, 'blocks', ?)", (mid, top, ts))
        waiting = {w["id"] for w in PJ.waiting_items(self.conn)}
        self.assertIn(stale, waiting)
        self.assertNotIn(mid, waiting)                     # answered: on the assistant, not the owner
        odds = PJ.compute_odds(self.conn, iso(NOW))
        self.assertTrue(odds[stale]["low"], odds[stale])
        ch = PJ.chains(self.conn, odds)
        self.assertEqual(ch[mid]["via"], [stale])
        self.assertEqual(ch[top]["via"], [mid, stale])     # transitive
        self.assertIn(f"D-{stale}", ch[top]["text"])
        self.assertNotIn(stale, ch)                        # the low-odds item itself is not "waiting on" one


if __name__ == "__main__":
    unittest.main(verbosity=2)
