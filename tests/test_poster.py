"""Runs the real poster.py against a stand-in Instagram and a real local git remote."""
import datetime as dt, json, os, subprocess, sys, tempfile, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent.parent
KEY = "EAASECRETKEY123"
IGKEY = "IGAASECRETKEY9"
NEW = "RENEWEDKEY456"


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_HEAD(self):
        self.send_response(200); self.send_header("Content-Type", self.server.kind); self.end_headers()
    def do_GET(self):
        if self.path.endswith(".mp4"):
            self.send_response(200); self.send_header("Content-Type", self.server.vkind); self.end_headers()
            return self.wfile.write((self.server.root / self.path[1:]).read_bytes() + self.server.stale)
        self.go(parse_qs(urlparse(self.path).query))
    def do_POST(self): self.go(parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()))
    def go(self, q):
        s, path = self.server, urlparse(self.path).path
        q = {k: v[0] for k, v in q.items()}
        s.calls.append((path, q)); code = 200
        if path.endswith("/me"): out = {"user_id": "77", "username": s.username}
        elif path.endswith("/assigned_instagram_accounts"):
            out = {"data": [{"id": "1", "username": "other"}, {"id": "77", "username": s.username}]}
        elif path.endswith("/debug_token"):
            out = {"data": {"type": "SYSTEM_USER", "expires_at": s.expires, "scopes": s.scopes}}
            if s.no_debug: code, out = 400, {"error": {"message": "no", "code": 100}}
        elif path.endswith("/me/permissions"):
            out = {"data": [{"permission": p, "status": "granted"} for p in s.scopes]}
        elif path.endswith("/media"):
            s.n += 1; out = {"id": f"c{s.n}"}
            if s.media_error or (s.story_error and q.get("media_type") == "STORIES"): code, out = 400, {"error": {"message": f"bad {q['access_token']}", "code": 1}}
        elif path.endswith("/media_publish"):
            out = {"id": "m1"}
            if s.publish_error: code, out = 500, {"error": {"message": "oops", "code": 2}}
        elif path.endswith("refresh_access_token"): out = {"access_token": NEW, "expires_in": 5184000}
        elif q.get("fields") == "is_ai_generated": out = {"is_ai_generated": s.labelled}
        elif q.get("fields") == "permalink": out = {"permalink": "https://instagram.test/p/1"}
        else: out = {"status_code": "PUBLISHED" if s.actually_live and s.published() else "FINISHED"}
        if s.blocked: code, out = 400, {"error": {"message": "API access blocked.", "code": 200, "error_subcode": 5258005}}
        body = json.dumps(out).encode()
        self.send_response(code); self.end_headers(); self.wfile.write(body)


class PosterTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.tmp = Path(t.name); self.root = self.tmp / "work"
        self.srv = s = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        s.calls, s.n, s.username, s.kind = [], 0, "beyondalderwick", "image/jpeg"
        s.blocked = False
        s.no_debug = s.story_error = False
        s.labelled, s.expires, s.scopes = True, 0, ["instagram_basic", "instagram_content_publish"]
        s.root, s.vkind, s.stale = self.root, "video/mp4", b""
        s.media_error = s.publish_error = s.actually_live = False
        s.published = lambda: self.count("media_publish")
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close); self.addCleanup(s.shutdown)
        self.git("init", "-q", "--bare", str(self.tmp / "remote"), cwd=self.tmp)
        self.git("clone", "-q", str(self.tmp / "remote"), str(self.root), cwd=self.tmp)
        self.git("config", "user.name", "t"); self.git("config", "user.email", "t@example.com")
        rules = (HERE / "RULES.md").read_text()
        (self.root / "RULES.md").write_text(rules.replace("| 12:00, 17:00 |", "| any |").replace("| Posts per day | 2 |", "| Posts per day | 25 |"))
        base = f"http://127.0.0.1:{s.server_port}"
        self.env = {**os.environ, "POSTER_ROOT": str(self.root), "IG_API": base, "MEDIA_BASE": base,
                    "IG_TOKEN": KEY, "POLL_SECONDS": "0", "no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1"}
        self.env.pop("GITHUB_ACTIONS", None)

    def git(self, *a, cwd=None): subprocess.run(["git", *a], cwd=cwd or self.root, check=True, capture_output=True)
    def count(self, end): return sum(p.endswith("/" + end) for p, _ in self.srv.calls)
    def state(self, pid="a"): return json.loads((self.root / "state" / f"{pid}.json").read_text())

    def post(self, pid="a", minutes_ago=5, n=1, approve=True):
        d = self.root / "posts" / pid; d.mkdir(parents=True)
        when = dt.datetime.now(ZoneInfo("America/Chicago")) - dt.timedelta(minutes=minutes_ago)
        for i in range(n): (d / f"{i}.jpg").write_bytes(b"\xff\xd8\xff" + bytes([i]))
        (d / "post.json").write_text(json.dumps({
            "publish_at": when.strftime("%Y-%m-%dT%H:%M"), "timezone": "America/Chicago", "caption": "Hi #roblox",
            "images": [{"file": f"{i}.jpg", "alt": f"alt {i}"} for i in range(n)]}))
        if approve: self.go("approve", pid, "--by", "landyn", "--quote", "yes")
        self.git("add", "-A"); self.git("commit", "-qm", "x"); self.git("push", "-q", "-u", "origin", "HEAD")

    def go(self, *a, ok=True):
        r = subprocess.run([sys.executable, str(HERE / "poster.py"), *a], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        for k in (KEY, IGKEY, NEW): self.assertNotIn(k, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def test_posts_once_and_records_it_on_the_remote(self):
        self.post(); self.go("run"); self.go("run")
        self.assertEqual(self.count("media_publish"), 1)
        self.assertEqual(self.state()["status"], "posted")
        log = subprocess.run(["git", "log", "--format=%s", "--all"], cwd=self.tmp / "remote", capture_output=True, text=True).stdout
        self.assertIn("a: posted", log); self.assertIn("a: publishing", log)

    def test_carousel_order_and_alt_text(self):
        self.post(n=3); self.go("run")
        m = [q for p, q in self.srv.calls if p.endswith("/media")]
        self.assertEqual([q.get("alt_text") for q in m], ["alt 0", "alt 1", "alt 2", None])
        self.assertEqual(m[3]["children"], "c1,c2,c3"); self.assertEqual(m[3]["caption"], "Hi #roblox")

    def reel(self, *extra, faststart=True, size="270x480", secs=4, ok=True, ai=True):
        d = self.root / "posts" / "r"; d.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s={size}:r=30:d={secs}",
                        "-f", "lavfi", "-i", f"sine=r=48000:d={secs}", "-pix_fmt", "yuv420p", "-c:a", "aac",
                        *(["-movflags", "+faststart"] if faststart else []), *extra, str(d / "v.mp4")], check=True)
        when = dt.datetime.now(ZoneInfo("America/Chicago")) - dt.timedelta(minutes=5)
        (d / "post.json").write_text(json.dumps({"publish_at": when.strftime("%Y-%m-%dT%H:%M"),
            "timezone": "America/Chicago", "caption": "Sail", "video": "v.mp4", "cover_ms": 1500, **({} if ai is None else {"ai_generated": ai})}))
        out = self.go("approve", "r", "--by", "landyn", "--quote", "yes", ok=ok)
        self.git("add", "-A"); self.git("commit", "-qm", "x"); self.git("push", "-q", "-u", "origin", "HEAD")
        return out

    def test_reel_posts_once(self):
        self.reel(); self.go("run"); self.go("run")
        m = [q for p, q in self.srv.calls if p.endswith("/media")]
        self.assertEqual(len(m), 2); self.assertEqual(self.count("media_publish"), 2)
        self.assertEqual((m[1]["media_type"], m[1]["is_ai_generated"], "caption" in m[1]), ("STORIES", "true", False))
        self.assertEqual((self.state("r")["status"], self.state("r")["story"]), ("posted", "posted"))
        self.assertEqual((m[0]["media_type"], m[0]["thumb_offset"], m[0]["caption"]), ("REELS", "1500", "Sail"))
        self.assertTrue(m[0]["video_url"].endswith("/posts/r/v.mp4"))

        self.assertEqual(m[0]["is_ai_generated"], "true")

    def test_reel_must_declare_ai(self):
        self.assertIn("ai_generated", self.reel(ai=None, ok=False))

    def test_missing_ai_label_is_reported_but_not_reposted(self):
        self.reel(); self.srv.labelled = False
        self.assertIn("AI label", self.go("run", ok=False)); self.go("run")
        self.assertEqual(self.count("media_publish"), 2); self.assertEqual(self.state("r")["status"], "posted")

    def test_story_failure_never_touches_the_reel(self):
        self.reel(); self.srv.story_error = True
        for _ in range(3): self.assertIn("story not posted", self.go("run", ok=False))
        self.go("run"); self.assertEqual(self.count("media_publish"), 1)
        self.assertEqual((self.state("r")["status"], self.state("r")["story"]), ("posted", "failed"))

    def test_story_retry_works_and_does_not_repeat_the_reel(self):
        self.reel(); self.srv.story_error = True; self.go("run", ok=False); self.srv.story_error = False
        self.go("run"); self.go("run"); self.assertEqual(self.count("media_publish"), 2)
        self.assertEqual(self.state("r")["story"], "posted")

    def test_interrupted_story_is_not_repeated(self):
        self.reel(); (self.root / "state").mkdir(exist_ok=True)
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        (self.root / "state/r.json").write_text(json.dumps({"status": "posted", "posted_at": now, "story": "publishing"}))
        self.go("run", ok=False); self.go("run"); self.assertEqual(self.srv.calls, [])

    def rule(self, old, new):
        f = self.root / "RULES.md"; s = f.read_text(); self.assertIn(old, s); f.write_text(s.replace(old, new))

    def test_stories_can_be_turned_off(self):
        self.reel(); self.rule("the story | yes", "the story | no"); self.go("run"); self.assertEqual(self.count("media"), 1)

    def test_posting_can_be_paused(self):
        self.post(); self.rule("posting | on", "posting | off"); self.go("run"); self.assertEqual(self.srv.calls, [])

    def test_unreadable_rules_stop_everything(self):
        self.post(); self.rule("least | 3 |", "least | three |")
        self.assertIn("nothing will be posted", self.go("run", ok=False)); self.assertEqual(self.srv.calls, [])

    def test_timetable_is_enforced_when_approving(self):
        self.rule("| any |", "| 12:00, 17:00 |"); self.rule("per day | 25", "per day | 1")
        for pid in "abc": self.post(pid, approve=False)
        def at(pid, t):
            f = self.root / f"posts/{pid}/post.json"; d = json.loads(f.read_text()); d["publish_at"] = t; f.write_text(json.dumps(d))
            return self.go("approve", pid, "--by", "landyn", "--quote", "y", ok=t in good)
        good = ["2027-03-01T12:00", "2027-03-02T17:00"]
        at("a", good[0]); self.assertIn("isn't one of", at("b", "2027-03-02T13:00")); at("b", good[1])
        self.assertIn("already has 1", at("c", "2027-03-01T17:00"))

    def test_bad_reels_cannot_be_approved(self):
        self.assertIn("streaming", self.reel(faststart=False, ok=False))
        self.assertIn("9:16", self.reel(size="480x480", ok=False))
        self.assertIn("3 to 60 seconds", self.reel(secs=2, ok=False))
        self.assertIn("sound", self.reel("-an", ok=False))

    def test_changed_reel_or_cover_cancels_approval(self):
        self.reel(); f = self.root / "posts/r/post.json"; f.write_text(f.read_text().replace("1500", "900"))
        self.go("run"); self.assertEqual(self.srv.calls, [])

    def test_reel_waits_for_the_right_public_copy(self):
        self.reel(); self.srv.stale = b"old"
        self.assertIn("isn't the approved video", self.go("run", ok=False))
        self.srv.stale = b""; self.srv.vkind = "application/octet-stream"
        self.assertIn("served as", self.go("run", ok=False)); self.assertEqual(self.count("media"), 0)

    def test_unapproved_never_posts(self):
        self.post(approve=False); self.go("run"); self.assertEqual(self.srv.calls, [])

    def test_any_edit_cancels_approval(self):
        for pid, edit in [("a", "caption"), ("b", "picture")]:
            self.post(pid, minutes_ago=5 if pid == "a" else 4); d = self.root / "posts" / pid
            if edit == "caption": (d / "post.json").write_text((d / "post.json").read_text().replace("Hi", "Yo"))
            else: (d / "0.jpg").write_bytes(b"\xff\xd8\xffzzz")
        self.go("run"); self.assertEqual(self.srv.calls, [])

    def test_future_post_waits(self):
        self.post(minutes_ago=-30); self.go("run"); self.assertEqual(self.srv.calls, [])

    def test_two_due_posts_are_spaced_out(self):
        self.post("a", minutes_ago=20); self.post("b", minutes_ago=10)
        self.go("run"); self.assertIn("waits", self.go("run")); self.assertEqual(self.count("media_publish"), 1)
        f = self.root / "state/a.json"; s = json.loads(f.read_text()); self.assertEqual(s["status"], "posted")
        s["posted_at"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=4)).isoformat(); f.write_text(json.dumps(s))
        self.git("commit", "-qam", "older"); self.go("run"); self.assertEqual(self.state("b")["status"], "posted")

    def test_very_late_post_is_held(self):
        self.post(minutes_ago=13 * 60); self.go("run", ok=False); self.go("run")
        self.assertEqual(self.state()["status"], "missed"); self.assertEqual(self.srv.calls, [])

    def test_key_added_after_the_due_time_does_not_post(self):
        self.post(); self.env["IG_TOKEN"] = ""
        self.assertIn("by hand", self.go("run", ok=False)); self.env["IG_TOKEN"] = KEY; self.go("run")
        self.assertEqual(self.srv.calls, []); self.assertEqual(self.state()["status"], "missed")

    def test_no_publish_if_record_cannot_be_saved(self):
        self.post(); self.git("remote", "set-url", "origin", str(self.tmp / "gone"))
        self.go("run", ok=False); self.assertEqual(self.count("media_publish"), 0)

    def test_publish_error_is_not_retried(self):
        self.post(); self.srv.publish_error = True
        self.go("run", ok=False); self.go("run")
        self.assertEqual(self.count("media_publish"), 1); self.assertEqual(self.state()["status"], "failed")

    def test_publish_error_that_really_went_live(self):
        self.post(); self.srv.publish_error = self.srv.actually_live = True
        self.go("run"); self.assertEqual(self.state()["status"], "posted")

    def test_upload_errors_retry_three_times_then_stop(self):
        self.post(); self.srv.media_error = True
        for _ in range(3): self.go("run", ok=False)
        self.go("run"); self.assertEqual(self.count("media"), 3); self.assertEqual(self.count("media_publish"), 0)

    def test_app_block_uses_no_tries_and_posts_once_lifted(self):
        self.post(); self.srv.blocked = True
        for _ in range(5): self.assertIn("API access blocked", self.go("run", ok=False))
        self.assertEqual((self.state()["status"], self.state().get("tries")), ("retrying", None))
        self.srv.blocked = False; self.go("run"); self.go("run")
        self.assertEqual((self.state()["status"], self.count("media_publish")), ("posted", 1))

    def test_interrupted_run_is_not_repeated(self):
        self.post(); (self.root / "state").mkdir(); (self.root / "state/a.json").write_text('{"status": "publishing"}')
        self.go("run", ok=False); self.go("run"); self.assertEqual(self.srv.calls, [])

    def test_wrong_account_never_posts(self):
        self.post(); self.srv.username = "someoneelse"
        self.go("run", ok=False); self.assertEqual(self.count("media"), 0)

    def test_check_never_publishes(self):
        self.post(n=2); self.go("check"); self.assertEqual(self.count("media"), 3); self.assertEqual(self.count("media_publish"), 0)

    def test_picture_must_be_public_jpeg(self):
        self.post(); self.srv.kind = "text/html"
        self.assertIn("not image/jpeg", self.go("check", ok=False))

    def test_uses_the_right_account_with_either_kind_of_key(self):
        self.post(); self.post("b", minutes_ago=4); self.go("run"); (self.root / "state/a.json").write_text('{"status": "missed"}')
        self.env["IG_TOKEN"] = IGKEY; self.go("run")
        self.assertEqual([p for p, _ in self.srv.calls if p.endswith("/media")], ["/v26.0/77/media"] * 2)
        self.assertEqual((self.count("assigned_instagram_accounts"), self.count("me")), (1, 1))

    def test_check_catches_a_key_that_cannot_publish(self):
        self.srv.scopes = ["instagram_basic"]
        self.assertIn("can't publish", self.go("check", ok=False))

    def test_key_details_when_meta_refuses_debug_token(self):
        self.srv.no_debug = True; self.post()
        self.assertIn("instagram_content_publish", self.go("check")); self.assertIn("didn't say", self.go("renew"))
        self.srv.scopes = ["instagram_basic"]; self.assertIn("can't publish", self.go("check", ok=False))

    def test_key_expiry_warning(self):
        self.post(); self.assertIn("doesn't expire", self.go("renew"))
        self.srv.expires = int(time.time()) + 40 * 86400; self.assertIn("39 more days", self.go("renew"))
        self.srv.expires = int(time.time()) + 5 * 86400; self.assertIn("expires soon", self.go("renew", ok=False))
        self.assertEqual(self.count("refresh_access_token"), 0)

    def test_renew_stores_new_key_without_showing_it(self):
        self.post(); b = self.tmp / "bin"; b.mkdir()
        (b / "gh").write_text(f'#!/bin/sh\necho "$@" > {self.tmp}/args\ncat > {self.tmp}/got\n'); (b / "gh").chmod(0o755)
        self.env.update(PATH=f"{b}:{self.env['PATH']}", GH_TOKEN="x", IG_TOKEN=IGKEY, GITHUB_REPOSITORY="o/r")
        self.go("renew")
        self.assertEqual((self.tmp / "got").read_text(), NEW); self.assertNotIn(NEW, (self.tmp / "args").read_text())


if __name__ == "__main__":
    unittest.main()
