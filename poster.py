#!/usr/bin/env python3
"""Publishes approved Instagram posts at their scheduled time. Standard library only.

  poster.py list      show the queue (no network, no key)
  poster.py approve ID [ID...] --by NAME --quote "their words"
  poster.py check     test the key and queued posts with Instagram; never publishes
  poster.py run       publish at most one approved post that is due
  poster.py renew     check when the key expires, and renew it if this kind can be renewed

The key is read from IG_TOKEN and is never printed or written to a file.
"""
import argparse, datetime as dt, hashlib, json, os, re, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(os.environ.get("POSTER_ROOT", Path(__file__).resolve().parent))
VERSION = "v26.0"
ACCOUNT = "beyondalderwick"
POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "20"))
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


class Problem(Exception):
    """A failure that is safe to print."""


class Blocked(Problem):
    """Meta is refusing the whole app. Not the post's fault, so it doesn't use up a try."""


def token():
    t = os.environ.get("IG_TOKEN", "").strip()
    if not t:
        raise Problem("The IG_TOKEN secret is missing.")
    return t


def instagram_key():
    """Keys made with Instagram Login start with IG. Unified Login and Facebook Login keys don't."""
    return token().startswith("IG")


def api():
    return os.environ.get("IG_API") or (
        "https://graph.instagram.com" if instagram_key() else "https://graph.facebook.com")


def scrub(text):
    t = os.environ.get("IG_TOKEN", "").strip()
    return str(text).replace(t, "***") if t else str(text)


def call(method, path, **params):
    data = urllib.parse.urlencode({**params, "access_token": token()})
    url = f"{api()}/{path}"
    req = (urllib.request.Request(f"{url}?{data}") if method == "GET"
           else urllib.request.Request(url, data=data.encode(), method="POST"))
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        kind = Problem
        try:
            err = json.loads(e.read()).get("error", {})
            if err.get("error_subcode") == 5258005 or "API access blocked" in (err.get("message") or ""):
                kind = Blocked
            detail = err.get("error_user_msg") or err.get("message") or ""
            detail = f"{detail} (code {err.get('code')}/{err.get('error_subcode')})"
        except Exception:
            detail = "no details"
        raise kind(scrub(f"Instagram answered {e.code} to {path}: {detail}")) from None
    except (OSError, ValueError) as e:
        raise Problem(scrub(f"No usable answer from Instagram for {path}: {e}")) from None


# ---- rules ----

def load_rules():
    """Reads the settings table in RULES.md. Anything missing or unclear stops all posting."""
    try:
        rows = dict(re.findall(r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|[^|]*\|\s*$",
                               (ROOT / "RULES.md").read_text(), re.M))
        switch = {"on": True, "yes": True, "off": False, "no": False}
        number = lambda k, low, high: next(n for n in [int(rows[k])] if low <= n <= high)
        times = [t.strip() for t in rows["Posting times"].split(",")]
        for t in times:
            if t != "any" and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
                raise ValueError(t)
        ZoneInfo(rows["Time zone"])
        return {"on": switch[rows["Automatic posting"].lower()],
                "stories": switch[rows["Also post Reels to the story"].lower()],
                "per_day": number("Posts per day", 1, 25), "times": times, "zone": rows["Time zone"],
                "gap": number("Hours between posts, at least", 0, 24),
                "late": number("Hours late before a post is held", 1, 24),
                "tries": number("Tries before giving up", 1, 10),
                "hashtags": number("Hashtags per post, at most", 0, 30)}
    except (OSError, KeyError, ValueError, StopIteration) as e:
        raise Problem(f"RULES.md can't be read ({type(e).__name__}: {e}), so nothing will be posted.") from None


def check_slot(p, rules):
    """Checked when a post is approved, so the queue can't break the timetable."""
    if p["timezone"] != rules["zone"]:
        raise Problem(f"{p['id']}: the time zone must be {rules['zone']}")
    if "any" not in rules["times"] and f"{p['when']:%H:%M}" not in rules["times"]:
        raise Problem(f"{p['id']}: {p['when']:%H:%M} isn't one of the posting times in RULES.md")
    others = [json.loads((ROOT / "posts" / i / "post.json").read_text())["publish_at"]
              for i in all_ids() if i != p["id"] and read(state_path(i)).get("status") not in ("missed", "failed")]
    if p["publish_at"] in others:
        raise Problem(f"{p['id']}: another post already has {p['publish_at']}")
    if sum(o[:10] == p["publish_at"][:10] for o in others) >= rules["per_day"]:
        raise Problem(f"{p['id']}: {p['publish_at'][:10]} already has {rules['per_day']} posts")


# ---- posts and approvals ----

def load(pid):
    if not ID_RE.fullmatch(pid):
        raise Problem(f"Bad post name: {pid}")
    folder = ROOT / "posts" / pid
    p = json.loads((folder / "post.json").read_text())
    p["id"], p["folder"] = pid, folder
    p["when"] = dt.datetime.fromisoformat(p["publish_at"]).replace(tzinfo=ZoneInfo(p["timezone"]))
    imgs, video = p.setdefault("images", []), p.get("video")
    if video:
        if imgs:
            raise Problem(f"{pid}: use either a video or pictures, not both")
        f = folder / video
        if Path(video).name != video or not re.fullmatch(r"[A-Za-z0-9._-]+\.mp4", video) or not f.is_file():
            raise Problem(f"{pid}: video {video} is missing or badly named")
        if not isinstance(p.get("ai_generated"), bool):
            raise Problem(f"{pid}: say whether the video uses an AI voice or footage (ai_generated: true or false)")
        if f.stat().st_size > 95_000_000:   # GitHub refuses files over 100 MB
            raise Problem(f"{pid}: {video} must be under 95 MB")
        if not index_first(f):
            raise Problem(f"{pid}: {video} must be saved for streaming (ffmpeg -movflags +faststart)")
    elif not 1 <= len(imgs) <= 10:
        raise Problem(f"{pid}: needs a video, or 1 to 10 pictures")
    if len(p["caption"]) > 2200:
        raise Problem(f"{pid}: caption is over Instagram's limit")
    for i in imgs:
        f = folder / i["file"]
        if Path(i["file"]).name != i["file"] or not f.is_file():
            raise Problem(f"{pid}: picture {i['file']} is missing")
        if f.read_bytes()[:3] != b"\xff\xd8\xff" or f.stat().st_size > 8_000_000:
            raise Problem(f"{pid}: {i['file']} must be a JPEG under 8 MB")
    return p


def index_first(path):
    """Instagram needs an MP4's index (moov) before its content (mdat)."""
    with path.open("rb") as f:
        while len(h := f.read(8)) == 8:
            size, kind = int.from_bytes(h[:4], "big"), h[4:]
            if kind in (b"moov", b"mdat"):
                return kind == b"moov"
            if size == 1:
                size = int.from_bytes(f.read(8), "big") - 8
            if size < 8:
                return False
            f.seek(size - 8, 1)
    return False


def check_reel(p):
    """Instagram's Reel rules, checked when a post is approved rather than when it is due."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
                              str(p["folder"] / p["video"])], capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        raise Problem(f"{p['id']}: ffprobe could not read the video") from None
    info = json.loads(out)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), {})
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), {})
    n, d = map(int, v.get("avg_frame_rate", "0/1").split("/"))
    wrong = [msg for ok, msg in [
        (v.get("codec_name") in ("h264", "hevc"), "video must be H.264 or HEVC"),
        (v.get("pix_fmt") == "yuv420p", "colour format must be yuv420p"),
        (d and 23 <= n / d <= 60, "must be 23 to 60 frames a second"),
        (v.get("width", 0) * 16 == v.get("height", 1) * 9, "shape must be 9:16"),
        (v.get("width", 9999) <= 1920, "too wide"),
        (a.get("codec_name") == "aac", "needs an AAC sound track"),
        (int(a.get("sample_rate", 0)) <= 48000 and a.get("channels", 9) <= 2, "sound must be 48 kHz or less, mono or stereo"),
        (3 <= float(info["format"].get("duration", 0)) <= 60, "must be 3 to 60 seconds, so it also fits the story"),
        (int(info["format"].get("bit_rate", 0)) <= 25_000_000, "over 25 Mbps"),
    ] if not ok]
    if wrong:
        raise Problem(f"{p['id']}: " + "; ".join(wrong))


def fingerprint(p):
    """Covers everything landyn approves: words, time, and the pictures or video themselves."""
    h = hashlib.sha256()
    h.update(json.dumps([p["publish_at"], p["timezone"], p["caption"],
                         [[i["file"], i["alt"]] for i in p["images"]],
                         p.get("video"), p.get("cover_ms", 0), p.get("ai_generated", False)]).encode())
    for name in [i["file"] for i in p["images"]] + ([p["video"]] if p.get("video") else []):
        h.update(hashlib.sha256((p["folder"] / name).read_bytes()).digest())
    return h.hexdigest()


def approval_path(pid): return ROOT / "posts" / pid / "approval.json"
def state_path(pid): return ROOT / "state" / f"{pid}.json"
def read(path): return json.loads(path.read_text()) if path.exists() else {}


def approved(p):
    a = read(approval_path(p["id"]))
    return bool(a.get("by")) and a.get("fingerprint") == fingerprint(p)


def all_ids():
    return sorted(d.parent.name for d in (ROOT / "posts").glob("*/post.json"))


def save_state(pid, **new):
    """Commit and push the record. If this fails, the caller must not publish."""
    s = {**read(state_path(pid)), **new, "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    state_path(pid).parent.mkdir(exist_ok=True)
    state_path(pid).write_text(json.dumps(s, indent=2) + "\n")
    commit(state_path(pid), f"{pid}: story {new['story']}" if "story" in new else f"{pid}: {s['status']}")


def commit(path, message):
    if os.environ.get("NO_GIT"):
        return
    try:
        subprocess.run(["git", "add", "--", str(path)], cwd=ROOT, check=True)
        subprocess.run(["git", "commit", "-qm", message, "--", str(path)], cwd=ROOT, check=True)
        for n in range(3):
            if subprocess.run(["git", "push", "-q"], cwd=ROOT).returncode == 0:
                return
            subprocess.run(["git", "pull", "-q", "--rebase"], cwd=ROOT, check=True)
    except subprocess.CalledProcessError:
        pass
    raise Problem("Could not save the posting record to GitHub.")


# ---- Instagram ----

def account_id():
    if instagram_key():
        me = call("GET", f"{VERSION}/me", fields="user_id,username")
        found = [{"id": me.get("user_id"), "username": me.get("username")}]
    else:   # here /me is a system user, so ask which Instagram accounts it was given
        found = call("GET", f"{VERSION}/me/assigned_instagram_accounts", fields="id,username").get("data", [])
    for a in found:
        if a.get("username") == ACCOUNT and a.get("id"):
            return a["id"]
    raise Problem(f"The key works but isn't connected to @{ACCOUNT}.")


def key_info():
    """Kind, permissions and expiry of a Unified or Facebook Login key. Holds nothing secret."""
    try:
        d = call("GET", f"{VERSION}/debug_token", input_token=token()).get("data", {})
    except Problem:   # Meta refuses this for system-user keys; permissions can still be listed
        given = call("GET", f"{VERSION}/me/permissions").get("data", [])
        d = {"scopes": [g["permission"] for g in given if g.get("status") == "granted"]}
    ends = [d[k] for k in ("expires_at", "data_access_expires_at") if d.get(k)]
    days = int((min(ends) - time.time()) // 86400) if ends else None
    return {"kind": d.get("type", "unknown"), "scopes": d.get("scopes", []), "days": days,
            "known": "expires_at" in d}


def describe(i):
    if not i["known"]:
        return "Meta didn't say when it expires"
    return "it doesn't expire" if i["days"] is None else f"it lasts {i['days']} more days"


def head():
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, check=True,
                          capture_output=True, text=True).stdout.strip()


def picture_url(p, name):
    base = os.environ.get("MEDIA_BASE") or (
        f"https://raw.githubusercontent.com/{os.environ['GITHUB_REPOSITORY']}/{head()}")
    url = f"{base}/posts/{p['id']}/{urllib.parse.quote(name)}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=30) as r:
            kind = r.headers.get("Content-Type", "")
    except OSError as e:
        raise Problem(f"{p['id']}: {name} isn't publicly reachable ({e}). Is the repository public?") from None
    if not kind.startswith("image/jpeg"):
        raise Problem(f"{p['id']}: {name} is served as {kind}, not image/jpeg")
    return url


def video_url(p):
    """Videos go through GitHub Pages: raw.githubusercontent.com doesn't label them as video."""
    owner, repo = os.environ.get("GITHUB_REPOSITORY", "/").split("/")
    base = os.environ.get("MEDIA_BASE") or f"https://{owner.lower()}.github.io/{repo}"
    url = f"{base}/posts/{p['id']}/{p['video']}"
    got = hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            kind = r.headers.get("Content-Type", "")
            while chunk := r.read(1 << 20):
                got.update(chunk)
    except OSError as e:
        raise Problem(f"{p['id']}: the video isn't publicly reachable ({e}). Is GitHub Pages on?") from None
    if not kind.startswith("video/"):
        raise Problem(f"{p['id']}: the video is served as {kind}")
    if got.digest() != hashlib.sha256((p["folder"] / p["video"]).read_bytes()).digest():
        raise Problem(f"{p['id']}: the public copy isn't the approved video yet. GitHub Pages may still be updating.")
    return url


def wait_ready(cid, checks=15):
    for _ in range(checks):
        s = call("GET", f"{VERSION}/{cid}", fields="status_code").get("status_code")
        if s == "FINISHED":
            return
        if s in ("ERROR", "EXPIRED"):
            raise Problem(f"Instagram could not process the file ({s}).")
        time.sleep(POLL_SECONDS)
    raise Problem("Instagram took too long to process the post.")


def prepare(p, uid):
    """Upload as a hidden draft. Nothing is visible; Instagram deletes it after 24 hours."""
    label = {"is_ai_generated": "true"} if p.get("ai_generated") else {}   # Instagram's AI label
    if p.get("video"):
        c = call("POST", f"{VERSION}/{uid}/media", media_type="REELS", video_url=video_url(p), caption=p["caption"],
                 share_to_feed="true", thumb_offset=p.get("cover_ms", 0), **label)["id"]
        wait_ready(c, 36)   # about 12 minutes; videos take longer than pictures
        return c
    many = len(p["images"]) > 1
    urls = [picture_url(p, i["file"]) for i in p["images"]]
    ids = []
    for i, url in zip(p["images"], urls):
        extra = {"is_carousel_item": "true"} if many else {"caption": p["caption"], **label}
        ids.append(call("POST", f"{VERSION}/{uid}/media", image_url=url, alt_text=i["alt"], **extra)["id"])
    for c in ids:
        wait_ready(c)
    if not many:
        return ids[0]
    c = call("POST", f"{VERSION}/{uid}/media", media_type="CAROUSEL",
             children=",".join(ids), caption=p["caption"], **label)["id"]
    wait_ready(c)
    return c


def prepare_story(p, uid):
    """The same video as a hidden story draft. Instagram takes no caption, link or sticker here."""
    label = {"is_ai_generated": "true"} if p["ai_generated"] else {}
    c = call("POST", f"{VERSION}/{uid}/media", media_type="STORIES", video_url=video_url(p), **label)["id"]
    wait_ready(c, 36)
    return c


# ---- commands ----

def cmd_list(_):
    for pid in all_ids():
        p = load(pid)
        status = read(state_path(pid)).get("status") or ("approved" if approved(p) else "NOT approved, will not post")
        print(f"{p['when']:%a %b %d %Y %H:%M %Z}  {pid}  {status}")


def cmd_approve(a):
    rules = load_rules()
    for pid in a.ids:
        p = load(pid)
        check_slot(p, rules)
        if len(re.findall(r"#\w+", p["caption"])) > rules["hashtags"]:
            raise Problem(f"{pid}: more than {rules['hashtags']} hashtags")
        if p.get("video"):
            check_reel(p)
        approval_path(pid).write_text(json.dumps({
            "by": a.by, "quote": a.quote, "fingerprint": fingerprint(p),
            "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}, indent=2) + "\n")
        print(f"Approved {pid}")


def can_read_stats(uid):
    """Yes or no only: this repository's logs are public, so no numbers."""
    try:
        call("GET", f"{VERSION}/{uid}/insights", metric="reach", period="day", metric_type="total_value")
        return True
    except Problem as e:
        print(f"Stats: {e}")
        return False


def cmd_check(_):
    uid = account_id()
    print(f"Key works for @{ACCOUNT}.")
    if not instagram_key():
        try:
            i = key_info()
        except Problem as e:
            print(f"Could not read the key's details: {e}")
        else:
            print(f"Key type {i['kind']}; {describe(i)}.")
            print("Permissions: " + (", ".join(sorted(i["scopes"])) or "not listed"))
            if i["scopes"] and "instagram_content_publish" not in i["scopes"]:
                raise Problem("The key can't publish. Add instagram_content_publish and make a new key.")
        print("Can read stats: " + ("yes" if can_read_stats(uid) else "no"))
    waiting = [p for p in map(load, all_ids()) if not read(state_path(p["id"])).get("status")]
    if not waiting:
        return print("No posts in the queue to test.")
    p = min(waiting, key=lambda p: p["when"])   # only the next one, to keep this quick
    prepare(p, uid)
    print(f"{p['id']}: Instagram accepted the post. NOT published.")
    if p.get("video") and load_rules()["stories"]:
        prepare_story(p, uid)
        print(f"{p['id']}: Instagram accepted the story. NOT published.")


def publish(uid, cid):
    """Returns the media id, or None if it is live but Instagram's answer got lost."""
    try:
        return call("POST", f"{VERSION}/{uid}/media_publish", creation_id=cid)["id"]
    except (Problem, KeyError) as e:
        try:
            if call("GET", f"{VERSION}/{cid}", fields="status_code").get("status_code") == "PUBLISHED":
                return None
        except Problem:
            pass
        raise Problem(f"{e}. It will not be retried; check Instagram first.") from None


def check_label(media, what):
    try:
        if media and call("GET", f"{VERSION}/{media}", fields="is_ai_generated").get("is_ai_generated"):
            return
    except Problem:
        pass
    raise Problem(f"{what} is live, but its AI label could not be confirmed. Check it in the Instagram app.")


def posted_at(s):
    return dt.datetime.fromisoformat(s.get("posted_at") or s["updated"])


def run_post(rules):
    now = dt.datetime.now(dt.timezone.utc)
    due = []
    for pid in all_ids():
        s = read(state_path(pid))
        if s.get("status") == "publishing":   # an earlier run died halfway; only one run happens at a time
            save_state(pid, status="failed", problem="Interrupted while publishing. Check Instagram.")
            raise Problem(f"{pid} was interrupted while publishing. Check Instagram before trying again.")
        if s.get("status") not in (None, "retrying"):
            continue            # posted, missed or failed: never touch again
        p = load(pid)
        if p["when"] <= now and approved(p):
            due.append((p["when"], pid, p, s))
    if not due:
        return print("Nothing approved is due.")
    for f in (ROOT / "state").glob("*.json"):
        s = read(f)
        if s.get("status") == "posted" and now - posted_at(s) < dt.timedelta(hours=rules["gap"]):
            return print(f"{f.stem} went out less than {rules['gap']} hours ago, so the next post waits.")
    when, pid, p, s = min(due, key=lambda d: d[:2])
    if now - when > dt.timedelta(hours=rules["late"]):
        save_state(pid, status="missed")
        raise Problem(f"{pid} is more than {rules['late']} hours late, so it was not posted. Pick a new time.")
    if not os.environ.get("IG_TOKEN", "").strip():
        # It will be posted by hand, so a key added later must not post it a second time.
        save_state(pid, status="missed", problem="No Instagram key when it was due.")
        raise Problem(f"{pid} is due but there is no Instagram key. Post it by hand.")
    try:
        uid = account_id()
        cid = prepare(p, uid)
    except Blocked as e:
        if s.get("problem") != str(e):   # record it once, then keep waiting quietly
            save_state(pid, status="retrying", problem=str(e))
        raise
    except Problem as e:
        tries = s.get("tries", 0) + 1
        save_state(pid, status="failed" if tries >= rules["tries"] else "retrying", tries=tries, problem=str(e))
        raise
    # Recorded before publishing, so a crash can never lead to the same post going out twice.
    save_state(pid, status="publishing", draft=cid)
    try:
        media = publish(uid, cid)
    except Problem as e:
        save_state(pid, status="failed", problem=str(e))
        raise Problem(f"{pid}: {e}") from None
    link = None
    if media:
        try:
            link = call("GET", f"{VERSION}/{media}", fields="permalink").get("permalink")
        except Problem:
            pass
    save_state(pid, status="posted", media=media, link=link,
               posted_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
    print(f"Posted {pid}: {link or 'live on Instagram'}")
    if p.get("ai_generated"):
        check_label(media, pid)


def run_story(rules):
    """Puts a Reel that is already live on the story. Only touches the story_ part of its record."""
    now = dt.datetime.now(dt.timezone.utc)
    if not rules["stories"] or not os.environ.get("IG_TOKEN", "").strip():
        return
    for pid in all_ids():
        s = read(state_path(pid))
        if s.get("story") == "publishing":
            save_state(pid, story="failed", story_problem="Interrupted while publishing. Check Instagram.")
            raise Problem(f"{pid}: its story was interrupted while publishing. It will not be retried.")
        if (s.get("status") != "posted" or s.get("story") not in (None, "retrying")
                or now - posted_at(s) > dt.timedelta(hours=rules["late"])):
            continue
        p = load(pid)
        if not p.get("video") or not approved(p):
            continue
        try:
            uid = account_id()
            cid = prepare_story(p, uid)
        except Blocked:
            raise
        except Problem as e:
            tries = s.get("story_tries", 0) + 1
            save_state(pid, story="failed" if tries >= rules["tries"] else "retrying",
                       story_tries=tries, story_problem=str(e))
            raise Problem(f"{pid}: story not posted. {e}") from None
        save_state(pid, story="publishing")
        try:
            media = publish(uid, cid)
        except Problem as e:
            save_state(pid, story="failed", story_problem=str(e))
            raise Problem(f"{pid}: story: {e}") from None
        save_state(pid, story="posted", story_media=media)
        print(f"Posted {pid} to the story.")
        if p["ai_generated"]:
            check_label(media, f"{pid}'s story")


def cmd_run(_):
    rules = load_rules()
    if not rules["on"]:
        return print("Automatic posting is off in RULES.md.")
    problems = []
    for step in (run_post, run_story):   # a problem in one never stops the other
        try:
            step(rules)
        except Problem as e:
            problems.append(str(e))
    if problems:
        raise Problem(" | ".join(problems))


def note_key(text):
    f = ROOT / "state" / "key-checked.txt"
    f.parent.mkdir(exist_ok=True)
    f.write_text(f"{dt.date.today()} {text}\n")
    commit(f, "Instagram key checked")   # also keeps GitHub from pausing an idle schedule


def cmd_renew(_):
    if not instagram_key():
        account_id()   # fails loudly if the key has stopped working
        i = key_info()
        note_key(describe(i))
        print(f"Key type {i['kind']}; {describe(i)}.")
        if i["days"] is not None and i["days"] < 14:
            raise Problem("The Instagram key expires soon. Make a new one and save it as IG_TOKEN.")
        return
    if not os.environ.get("GH_TOKEN"):
        raise Problem("The SECRETS_TOKEN secret is missing, so the Instagram key can't be renewed.")
    r = call("GET", "refresh_access_token", grant_type="ig_refresh_token")
    new = r.get("access_token")
    if not new:
        raise Problem("Instagram did not return a renewed key.")
    if os.environ.get("GITHUB_ACTIONS"):
        print(f"::add-mask::{new}", flush=True)
    done = subprocess.run(["gh", "secret", "set", "IG_TOKEN", "--repo", os.environ["GITHUB_REPOSITORY"]],
                          input=new, text=True, capture_output=True)
    if done.returncode:
        raise Problem("GitHub refused to store the renewed key. SECRETS_TOKEN may have expired.")
    days = int(r.get("expires_in", 0)) // 86400
    note_key(f"renewed, good for {days} days")
    print(f"Key renewed, good for {days} days.")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(required=True)
    for name, fn in [("list", cmd_list), ("check", cmd_check), ("run", cmd_run), ("renew", cmd_renew)]:
        sub.add_parser(name).set_defaults(fn=fn)
    a = sub.add_parser("approve")
    a.add_argument("ids", nargs="+"); a.add_argument("--by", required=True); a.add_argument("--quote", required=True)
    a.set_defaults(fn=cmd_approve)
    args = ap.parse_args()
    try:
        args.fn(args)
    except Problem as e:
        sys.exit(f"PROBLEM: {scrub(e)}")


if __name__ == "__main__":
    main()
