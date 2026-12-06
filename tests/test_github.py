#!/usr/bin/env python3
"""Tests for the GitHub source against a fake GitHub API (nothing reaches GitHub).

    python3 tests/test_github.py
"""

import copy
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from openrtx import paths  # noqa: E402
from openrtx.sources import github  # noqa: E402

OLD = "2026-01-0%dT00:00:00Z"


def user(login):
    return {"login": login}


def issue(n, title, body="", updated=OLD % 1, pr=False, state="open", labels=()):
    d = {"number": n, "title": title, "body": body, "state": state, "user": user("alice"),
         "labels": [{"name": l} for l in labels], "created_at": OLD % 1,
         "updated_at": updated, "closed_at": None,
         "html_url": "https://github.com/OpenRTX/OpenRTX/%s/%d" % ("pull" if pr else "issues", n)}
    if pr:
        d["pull_request"] = {"merged_at": None}
    return d


def pull(d, base="master", head="topic", head_repo="alice/OpenRTX", merge=None):
    """A /pulls listing row for an issue() made with pr=True."""
    return dict(d, base={"ref": base, "sha": "b" * 40},
                head={"ref": head, "sha": "h" * 40, "repo": {"full_name": head_repo}},
                merge_commit_sha=merge, draft=False, author_association="CONTRIBUTOR")


def commit(sha, message, name="Alice", date="2026-01-01T10:00:00Z"):
    return {"sha": sha, "author": user(name.lower()),
            "commit": {"message": message,
                       "author": {"name": name, "email": "%s@example.org" % name.lower(),
                                  "date": date},
                       "committer": {"name": "Silvano Seva", "date": OLD % 9}}}


class FakeGitHub:
    def __init__(self):
        self.repos = [
            {"full_name": "OpenRTX/OpenRTX", "has_issues": True, "fork": False, "archived": False},
            {"full_name": "OpenRTX/rtxlink", "has_issues": True, "fork": False, "archived": True},
            {"full_name": "OpenRTX/forked", "has_issues": True, "fork": True, "archived": False},
            {"full_name": "OpenRTX/mirror", "has_issues": False, "fork": False, "archived": False},
        ]
        self.issues = {
            "OpenRTX/OpenRTX": [
                issue(1, "Golden image tests", "Screenshots of the UI", OLD % 2, pr=True,
                      labels=["ui"]),
                issue(2, "Crash on boot", "It crashes", OLD % 3),
                issue(3, "clang-format drift", "Two configs", OLD % 4),
                issue(4, "Add keyhold", "Hold keys", OLD % 5, pr=True),
                issue(5, "Five", "body five", OLD % 6),
            ],
            "OpenRTX/rtxlink": [issue(1, "rtxlink bug", "Serial issue", OLD % 2)],
            "OpenRTX/forked": [issue(1, "fork issue", "should be skipped", OLD % 2)],
        }
        keyhold = self.issues["OpenRTX/OpenRTX"][3]
        keyhold.update(state="closed", pull_request={"merged_at": OLD % 6})
        self.pulls = {
            "OpenRTX/mirror": [
                dict(issue(7, "Mirror PR", "mirrored", OLD % 3), merged_at=OLD % 4),
            ],
            "OpenRTX/OpenRTX": [
                pull(self.issues["OpenRTX/OpenRTX"][0], head="goldens"),
                pull(self.issues["OpenRTX/OpenRTX"][3], base="release-v0.5.0", head="keyhold",
                     merge="9" * 40),
            ],
        }
        self.pr_commits = {
            ("OpenRTX/OpenRTX", 1): [commit("1" * 40, "ui: add golden image tests\n\nBody"),
                                     commit("2" * 40, "fixup! ui: add golden image tests")],
            ("OpenRTX/OpenRTX", 4): [commit("4" * 40, "ui: add keyhold", "Bob",
                                            "2026-01-02T08:30:00Z")],
        }
        self.pr_files = {("OpenRTX/OpenRTX", 1): [
            {"filename": "tests/golden.py", "status": "added", "additions": 40, "deletions": 0},
            {"filename": "ui/new.c", "status": "renamed", "additions": 1, "deletions": 1,
             "previous_filename": "ui/old.c"},
        ]}
        self.timeline = {("OpenRTX/OpenRTX", 4): [
            {"event": "committed", "sha": "4" * 40},
            {"id": 91, "event": "head_ref_force_pushed", "actor": user("bob"),
             "commit_id": "4" * 40, "created_at": OLD % 5},
            {"id": 92, "event": "subscribed", "actor": user("bob"), "created_at": OLD % 5},
            {"id": 93, "event": "merged", "actor": user("silseva"), "commit_id": "9" * 40,
             "created_at": OLD % 6},
        ]}
        self.comments = {"OpenRTX/OpenRTX": [
            {"id": 11, "issue_url": "https://x/repos/OpenRTX/OpenRTX/issues/1",
             "user": user("bob"), "body": "Please use PNG goldens", "created_at": OLD % 3,
             "updated_at": OLD % 3, "html_url": "https://github.com/c/11"},
            {"id": 12, "issue_url": "https://x/repos/OpenRTX/OpenRTX/issues/1",
             "user": user("carol"), "body": "Agreed, smaller repo", "created_at": OLD % 4,
             "updated_at": OLD % 4, "html_url": "https://github.com/c/12"},
        ]}
        self.review_comments = {"OpenRTX/OpenRTX": [
            {"id": 21, "pull_request_url": "https://x/repos/OpenRTX/OpenRTX/pulls/1",
             "user": user("silseva"), "body": "Move this into the runner", "path": "scripts/run_e2e.py",
             "line": 12, "created_at": OLD % 5, "updated_at": OLD % 5,
             "html_url": "https://github.com/rc/21", "author_association": "MEMBER",
             "commit_id": "2" * 40, "original_commit_id": "1" * 40},
            {"id": 22, "pull_request_url": "https://x/repos/OpenRTX/OpenRTX/pulls/1",
             "user": user("alice"), "body": "Done", "path": "scripts/run_e2e.py",
             "line": 12, "created_at": OLD % 6, "updated_at": OLD % 6, "in_reply_to_id": 21,
             "html_url": "https://github.com/rc/22", "author_association": "CONTRIBUTOR"},
        ]}
        self.reviews = {("OpenRTX/OpenRTX", 1): [
            {"id": 31, "user": user("silseva"), "body": "Split the goldens out", "state":
             "CHANGES_REQUESTED", "submitted_at": OLD % 6, "html_url": "https://github.com/r/31"},
            {"id": 32, "user": user("bob"), "body": "", "state": "COMMENTED",
             "submitted_at": OLD % 7, "html_url": "https://github.com/r/32"},
        ]}
        self.page_size = 2
        self.remaining = 5000
        self.reset_ts = int(time.time()) + 3600
        self.requests = []
        self.auth = set()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, data, link=None):
        fake = self.server.fake
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-RateLimit-Remaining", str(max(fake.remaining, 0)))
        self.send_header("X-RateLimit-Reset", str(fake.reset_ts))
        if link:
            self.send_header("Link", link)
        self.end_headers()
        self.wfile.write(body)

    def page(self, rows, u, q):
        n = int(q.get("page", "1"))
        size = self.server.fake.page_size
        chunk = rows[(n - 1) * size:n * size]
        link = None
        if n * size < len(rows):
            q2 = dict(q, page=str(n + 1))
            link = '<http://127.0.0.1:%d%s?%s>; rel="next"' % (
                self.server.server_port, u.path, urlencode(q2))
        self.reply(200, chunk, link)

    def do_GET(self):
        fake = self.server.fake
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        fake.requests.append((u.path, q))
        fake.auth.add(self.headers.get("Authorization"))
        if fake.remaining <= 0:
            return self.reply(403, {"message": "API rate limit exceeded"})
        fake.remaining -= 1
        since = q.get("since")
        recent = lambda rows: [r for r in rows if not since or
                               (r.get("updated_at") or "") >= since]
        parts = u.path.strip("/").split("/")
        if parts[:1] == ["orgs"]:
            return self.page(fake.repos, u, q)
        repo = "/".join(parts[1:3])
        rest = parts[3:]
        if rest == ["issues"]:
            if repo == "OpenRTX/mirror":
                return self.reply(410, {"message": "Issues are disabled"})
            rows = sorted(recent(fake.issues.get(repo, [])), key=lambda r: r["updated_at"])
            return self.page(rows, u, q)
        if rest == ["issues", "comments"]:
            return self.page(recent(fake.comments.get(repo, [])), u, q)
        if rest == ["pulls", "comments"]:
            return self.page(recent(fake.review_comments.get(repo, [])), u, q)
        if rest == ["pulls"]:
            rows = sorted(fake.pulls.get(repo, []), key=lambda r: r["updated_at"], reverse=True)
            return self.page(rows, u, q)
        if len(rest) == 3 and rest[0] == "pulls" and rest[2] == "reviews":
            return self.page(fake.reviews.get((repo, int(rest[1])), []), u, q)
        if len(rest) == 3 and rest[0] == "pulls" and rest[2] == "commits":
            return self.page(fake.pr_commits.get((repo, int(rest[1])), []), u, q)
        if len(rest) == 3 and rest[0] == "pulls" and rest[2] == "files":
            return self.page(fake.pr_files.get((repo, int(rest[1])), []), u, q)
        if len(rest) == 3 and rest[0] == "issues" and rest[2] == "timeline":
            return self.page(fake.timeline.get((repo, int(rest[1])), []), u, q)
        self.reply(404, {"message": "Not Found"})


class GitHubSourceTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeGitHub()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.fake = self.fake
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.env = dict(os.environ)
        os.environ.update(
            OPENRTX_CACHE=os.path.join(self.tmp.name, "cache"),
            OPENRTX_CONFIG=os.path.join(self.tmp.name, "config"),
            GITHUB_API="http://127.0.0.1:%d" % self.server.server_port,
            GITHUB_TOKEN="test-token", GITHUB_RATE_FLOOR="1")
        os.environ.pop("GH_TOKEN", None)
        self.db = paths.db_path("github")
        self.stderr, sys.stderr = sys.stderr, io.StringIO()  # progress lines

    def tearDown(self):
        sys.stderr = self.stderr
        self.server.shutdown()
        self.server.server_close()
        os.environ.clear()
        os.environ.update(self.env)
        self.tmp.cleanup()

    def rows(self, sql, *args):
        return github.connect_ro(self.db).execute(sql, args).fetchall()

    def test_first_sync_stores_items_comments_and_reviews(self):
        summary = github.sync(self.db)
        self.assertIn("issues/PRs", summary)
        items = {(r["repo"], r["number"]): r for r in self.rows("SELECT * FROM items")}
        self.assertEqual(len(items), 5 + 1 + 1)  # OpenRTX, rtxlink, mirror; fork skipped
        self.assertNotIn(("OpenRTX/forked", 1), items)
        self.assertEqual(items[("OpenRTX/OpenRTX", 1)]["is_pr"], 1)
        self.assertEqual(items[("OpenRTX/OpenRTX", 2)]["is_pr"], 0)
        self.assertEqual(items[("OpenRTX/OpenRTX", 1)]["labels"], "ui")
        self.assertEqual(items[("OpenRTX/mirror", 7)]["merged_at"], OLD % 4)
        kinds = sorted(r["kind"] for r in self.rows("SELECT kind FROM comments"))
        # the empty COMMENTED review is skipped; the change request is kept
        self.assertEqual(kinds, ["comment", "comment", "review", "review_comment",
                                 "review_comment"])
        self.assertEqual(self.fake.auth, {"Bearer test-token"})
        self.assertIsNotNone(github.last_sync(self.db))

    def test_pagination_follows_link_headers(self):
        github.sync(self.db)
        pages = [q.get("page") for p, q in self.fake.requests if p == "/repos/OpenRTX/OpenRTX/issues"]
        self.assertEqual(pages, [None, "2", "3"])  # 5 items, 2 per page
        self.assertTrue(all(q.get("per_page") == "100" for p, q in self.fake.requests
                            if q.get("page") is None))

    def test_incremental_sync_uses_since(self):
        github.sync(self.db)
        self.fake.requests.clear()
        now = github.iso(github.now_utc() + github.dt.timedelta(seconds=5))
        self.fake.comments["OpenRTX/OpenRTX"].append(
            {"id": 13, "issue_url": "https://x/repos/OpenRTX/OpenRTX/issues/2",
             "user": user("dave"), "body": "Fixed by the new boot order", "created_at": now,
             "updated_at": now, "html_url": "https://github.com/c/13"})
        changed = copy.deepcopy(self.fake.issues["OpenRTX/OpenRTX"][1])
        changed.update(updated_at=now, state="closed")
        self.fake.issues["OpenRTX/OpenRTX"][1] = changed
        summary = github.sync(self.db)
        self.assertIn("0 new and 1 updated", summary)
        issue_reqs = [q for p, q in self.fake.requests if p == "/repos/OpenRTX/OpenRTX/issues"]
        self.assertTrue(issue_reqs and "since" in issue_reqs[0])
        self.assertEqual(self.rows("SELECT state FROM items WHERE number = 2 AND "
                                   "repo = 'OpenRTX/OpenRTX'")[0]["state"], "closed")
        versions = self.rows("SELECT count(*) AS n FROM versions WHERE number = 2 AND "
                             "repo = 'OpenRTX/OpenRTX'")[0]["n"]
        self.assertEqual(versions, 2)
        self.assertIn("boot order", github.show(self.db, "OpenRTX/OpenRTX#2"))

    def test_full_sync_ignores_since(self):
        github.sync(self.db)
        self.fake.requests.clear()
        github.sync(self.db, full=True)
        self.assertFalse(any("since" in q for p, q in self.fake.requests))

    def test_rate_limit_stops_then_resumes(self):
        self.fake.remaining = 4
        self.fake.reset_ts = int(time.time()) - 1  # already reset by the next sync
        summary = github.sync(self.db)
        self.assertIn("partial, rate-limited", summary)
        self.assertIsNone(github.last_sync(self.db))  # not a successful sync
        self.fake.remaining = 5000
        summary = github.sync(self.db)
        self.assertNotIn("partial", summary)
        self.assertEqual(len(self.rows("SELECT * FROM items")), 7)
        self.assertIsNotNone(github.last_sync(self.db))

    def test_rate_limit_waits_until_reset(self):
        self.fake.remaining = 3
        github.sync(self.db)
        self.fake.remaining = 5000
        self.fake.requests.clear()
        summary = github.sync(self.db)
        self.assertIn("resuming after", summary)
        self.assertEqual(self.fake.requests, [])

    def test_search_returns_one_hit_per_item(self):
        github.sync(self.db)
        hits = github.search(self.db, "goldens", 10)
        self.assertEqual([h["ref"] for h in hits], ["OpenRTX/OpenRTX#1"])
        self.assertEqual(hits[0]["source"], "github")
        self.assertTrue(hits[0]["kind"].startswith("pr"))
        self.assertIn("[goldens]", hits[0]["snippet"].lower())
        self.assertEqual(github.search(self.db, "clang-format", 5)[0]["ref"], "OpenRTX/OpenRTX#3")
        self.assertEqual(github.search(self.db, "nothing-matches-this", 5), [])

    def test_search_before_any_sync_is_empty(self):
        self.assertEqual(github.search(self.db, "x", 5), [])
        self.assertIsNone(github.show(self.db, "OpenRTX/OpenRTX#1"))

    def test_show_lists_discussion_in_time_order(self):
        github.sync(self.db)
        text = github.show(self.db, "https://github.com/OpenRTX/OpenRTX/pull/1")
        self.assertTrue(text.startswith("OpenRTX/OpenRTX#1  Golden image tests"))
        self.assertIn("PR, open, by alice", text)
        self.assertIn("labels: ui", text)
        order = [text.index(s) for s in ("Please use PNG goldens", "Agreed, smaller repo",
                                         "Move this into the runner", "Split the goldens out")]
        self.assertEqual(order, sorted(order))
        self.assertIn("review comment by silseva, 2026-01-05, scripts/run_e2e.py:12", text)
        self.assertIn("(changes requested)", text)
        self.assertIsNone(github.show(self.db, "OpenRTX/OpenRTX#99"))

    def test_prs_store_branches_commits_files_and_events(self):
        github.sync(self.db)
        pulls = {r["number"]: r for r in self.rows(
            "SELECT * FROM pulls WHERE repo = 'OpenRTX/OpenRTX'")}
        self.assertEqual((pulls[1]["base_ref"], pulls[1]["head_repo"], pulls[1]["head_ref"]),
                         ("master", "alice/OpenRTX", "goldens"))
        self.assertEqual((pulls[4]["base_ref"], pulls[4]["merge_commit_sha"],
                          pulls[4]["merged_by"]), ("release-v0.5.0", "9" * 40, "silseva"))
        c = self.rows("SELECT * FROM pr_commits WHERE sha = ?", "1" * 40)[0]
        self.assertEqual((c["number"], c["subject"], c["author_name"], c["author_email"],
                          c["author_login"], c["author_date"], c["in_head"]),
                         (1, "ui: add golden image tests", "Alice", "alice@example.org",
                          "alice", "2026-01-01T10:00:00Z", 1))
        files = self.rows("SELECT path, status, previous_path FROM pr_files ORDER BY path")
        self.assertEqual([tuple(f) for f in files],
                         [("tests/golden.py", "added", None), ("ui/new.c", "renamed", "ui/old.c")])
        events = [tuple(e) for e in self.rows(
            "SELECT event, actor, commit_id FROM pr_events ORDER BY id")]
        # only branch/commit events are kept; `committed` duplicates pr_commits
        self.assertEqual(events, [("head_ref_force_pushed", "bob", "4" * 40),
                                  ("merged", "silseva", "9" * 40)])
        text = github.show(self.db, "OpenRTX/OpenRTX#1")
        self.assertIn("master <- alice/OpenRTX:goldens", text)
        self.assertIn("1111111111 ui: add golden image tests (Alice, 2026-01-01)", text)
        self.assertIn("renamed ui/new.c", text)
        self.assertIn("merged by silseva as 9999999999",
                      github.show(self.db, "OpenRTX/OpenRTX#4").replace("\n", " "))

    def test_force_push_keeps_dropped_commits(self):
        github.sync(self.db)
        first = self.rows("SELECT first_seen FROM pr_commits WHERE sha = ?", "1" * 40)[0][0]
        now = github.iso(github.now_utc() + github.dt.timedelta(seconds=5))
        self.fake.issues["OpenRTX/OpenRTX"][0] = dict(self.fake.issues["OpenRTX/OpenRTX"][0],
                                                     updated_at=now)
        self.fake.pulls["OpenRTX/OpenRTX"][0] = dict(self.fake.pulls["OpenRTX/OpenRTX"][0],
                                                    updated_at=now)
        # the fixup was autosquashed: a new SHA, same author and author date
        self.fake.pr_commits[("OpenRTX/OpenRTX", 1)] = [
            commit("3" * 40, "ui: add golden image tests")]
        github.sync(self.db)
        rows = {r["sha"][:1]: r for r in self.rows(
            "SELECT * FROM pr_commits WHERE number = 1 AND repo = 'OpenRTX/OpenRTX'")}
        self.assertEqual({k: r["in_head"] for k, r in rows.items()},
                         {"1": 0, "2": 0, "3": 1})
        self.assertEqual(rows["1"]["first_seen"], first)
        self.assertEqual(rows["1"]["author_date"], rows["3"]["author_date"])
        text = github.show(self.db, "OpenRTX/OpenRTX#1")
        self.assertIn("--- dropped by a force-push (2)", text)
        self.assertIn("2222222222 fixup! ui: add golden image tests", text)

    def test_review_comments_carry_thread_role_and_commit(self):
        github.sync(self.db)
        rc = {r["id"]: r for r in self.rows(
            "SELECT * FROM comments WHERE kind = 'review_comment'")}
        self.assertEqual((rc[21]["thread"], rc[21]["in_reply_to"], rc[21]["author_association"],
                          rc[21]["commit_id"], rc[21]["original_commit_id"]),
                         (21, None, "MEMBER", "2" * 40, "1" * 40))
        self.assertEqual((rc[22]["thread"], rc[22]["in_reply_to"], rc[22]["author_association"]),
                         (21, 21, "CONTRIBUTOR"))
        self.assertIsNone(self.rows("SELECT thread FROM comments WHERE kind = 'comment'")[0][0])

    def test_old_cache_is_migrated_and_rewalked(self):
        os.makedirs(os.path.dirname(self.db), exist_ok=True)
        old = github.connect(self.db)
        old.executescript("""
            CREATE TABLE comments (
                kind TEXT NOT NULL, id INTEGER NOT NULL, repo TEXT NOT NULL,
                number INTEGER NOT NULL, author TEXT, body TEXT, state TEXT, path TEXT,
                line INTEGER, created_at TEXT, updated_at TEXT, url TEXT, data TEXT,
                PRIMARY KEY (kind, id));
            CREATE TABLE repo_state (repo TEXT PRIMARY KEY, synced_through TEXT);""")
        old.execute("INSERT INTO comments VALUES ('review_comment', 77, 'OpenRTX/OpenRTX', 1, "
                    "'bob', 'old', NULL, 'a.c', 1, ?, ?, 'u', ?)",
                    (OLD % 2, OLD % 2, json.dumps({"in_reply_to_id": 70,
                                                   "author_association": "NONE",
                                                   "commit_id": "c" * 40})))
        old.execute("INSERT INTO repo_state VALUES ('OpenRTX/OpenRTX', ?)",
                    (github.iso(github.now_utc()),))
        old.close()
        github.sync(self.db)
        r = self.rows("SELECT * FROM comments WHERE id = 77")[0]
        self.assertEqual((r["thread"], r["author_association"], r["commit_id"]),
                         (70, "NONE", "c" * 40))
        issue_reqs = [q for p, q in self.fake.requests if p == "/repos/OpenRTX/OpenRTX/issues"]
        self.assertNotIn("since", issue_reqs[0])  # repo_state was cleared: a full walk
        self.assertTrue(self.rows("SELECT * FROM pr_commits"))
        self.fake.requests.clear()
        github.sync(self.db)  # migrated once; the next sync is incremental again
        issue_reqs = [q for p, q in self.fake.requests if p == "/repos/OpenRTX/OpenRTX/issues"]
        self.assertIn("since", issue_reqs[0])

    def test_refs(self):
        self.assertEqual(github.parse_ref("OpenRTX/OpenRTX#520"), ("OpenRTX/OpenRTX", 520))
        self.assertEqual(github.parse_ref("https://github.com/OpenRTX/rtxlink/issues/12"),
                         ("OpenRTX/rtxlink", 12))
        self.assertEqual(github.parse_ref("https://github.com/OpenRTX/OpenRTX/pull/509"
                                          "#pullrequestreview-5"), ("OpenRTX/OpenRTX", 509))
        for other in ("taiga#841", "#520", "pad:officehours", "OpenRTX/OpenRTX",
                      "https://tasks.openrtx.org/project/openrtx/us/841"):
            self.assertFalse(github.owns(other), other)
        self.assertTrue(github.owns("OpenRTX/OpenRTX#520"))


if __name__ == "__main__":
    unittest.main()
