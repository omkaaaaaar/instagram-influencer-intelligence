#!/usr/bin/env python3
"""
youtube_seeds.py - harvest Instagram handles from YouTube ONLY (official YouTube Data API v3).

How it scales (quota: ~10,000 units/day free; search = 100 units, everything else = 1 unit)
  1. SNOWBALL (cheapest, 1 unit per 50 channels): every channel we read exposes the
     "featured channels" its owner chose. Those IDs go into a queue and get read next.
  2. SEARCH (100 units per 50 results): ~140 niche terms x regions x 5 search variants
     (channels, Shorts videos, by views, by date ...). Only runs when the queue runs low.
  3. MOST-POPULAR CHARTS (optional, --popular, ~1 unit per 50 videos): per country/category.
  Every channel's description is scanned for Instagram links / "IG: @name" patterns.

Output: new timestamped CSV in ./seeds/  ->  influencer_finder.py loads it automatically.
State : youtube_seeds.db (SQLite). Safe to stop and re-run any time, daily is ideal.
        On first run it imports your earlier yt_state.json + seeds/youtube_*.csv so nothing
        already collected is repeated.

Setup : pip install requests ; export YOUTUBE_API_KEY=...

Usage
  python youtube_seeds.py                                   # default: target 5000 handles
  python youtube_seeds.py --target 15000 --regions asia,english,mena --popular
  python youtube_seeds.py --regions all --popular --popular-regions IN,US,BR,ID,NG
  python youtube_seeds.py --extra-term "ev review" --extra-term "stock market india"
  python youtube_seeds.py --stats
"""
import argparse
import csv
import glob
import json
import os
import re
import sqlite3
import sys
import time
from datetime import date, datetime
from urllib.parse import urlparse

import requests


def _load_dotenv():
    """Minimal .env reader (no extra package needed). Looks in the current folder, then next to this script."""
    for path in (".env", os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")):
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line.startswith("export "):
                    line = line[7:]
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

DB_FILE = "youtube_seeds.db"
SEEDS_DIR = "seeds"
OLD_STATE = "yt_state.json"
YT_KEY = os.environ.get("YOUTUBE_API_KEY", "")

COST_SEARCH, COST_LIST = 100, 1

# ----------------------------------------------------------------------------
# SEARCH TERMS: add/remove freely (or use --extra-term)
# ----------------------------------------------------------------------------
TERMS = {
    "tech": ["tech review", "smartphone review", "laptop review", "gadgets unboxing", "budget phones",
             "tech news", "pc build", "android tips", "iphone tips", "smartwatch review",
             "earbuds review", "tech tips and tricks", "best apps", "drone review", "camera gear"],
    "ai_coding": ["coding tutorial", "python tutorial", "web development", "ai tools", "chatgpt tutorial",
                  "data science", "cybersecurity", "app development", "freelancing tips",
                  "software engineer vlog"],
    "gaming": ["gaming channel", "mobile gaming", "bgmi gameplay", "minecraft", "gta", "valorant",
               "free fire", "roblox", "esports", "gaming highlights", "retro games", "game reviews"],
    "fitness": ["fitness workout", "gym vlog", "home workout", "yoga", "calisthenics", "bodybuilding",
                "weight loss journey", "running", "diet plan", "zumba", "martial arts"],
    "fashion_beauty": ["fashion haul", "mens fashion", "womens fashion", "outfit ideas", "thrift haul",
                       "makeup tutorial", "skincare routine", "hair care", "nail art", "jewellery",
                       "sneakers", "grwm"],
    "food": ["street food", "food recipes", "cooking vlog", "baking", "food review", "vegan recipes",
             "healthy recipes", "mukbang", "restaurant reviews", "coffee", "indian recipes",
             "dessert recipes"],
    "travel": ["travel vlog", "budget travel", "backpacking", "road trip", "solo travel", "hotel review",
               "hiking", "van life", "travel tips", "trekking", "cruise"],
    "finance_business": ["personal finance", "stock market", "investing for beginners", "crypto",
                         "side hustle", "startup advice", "real estate investing", "small business tips",
                         "passive income", "trading", "dropshipping", "ecommerce"],
    "motivation_education": ["motivation", "self improvement", "productivity", "study tips",
                             "exam preparation", "english speaking", "book summaries", "career advice",
                             "upsc", "language learning", "mindfulness"],
    "entertainment": ["comedy skits", "stand up comedy", "memes compilation", "reaction videos",
                      "prank videos", "roast", "storytime", "movie review", "web series review", "anime",
                      "podcast clips", "dance", "music cover", "singing cover"],
    "lifestyle": ["lifestyle vlog", "daily vlog", "couple vlogs", "family vlog", "parenting", "home decor",
                  "room tour", "minimalism", "pet vlog", "dog training", "gardening", "diy crafts",
                  "organization"],
    "auto_sports": ["car review", "bike review", "supercars", "motorcycle vlog", "car modification",
                    "cricket analysis", "football highlights", "nba", "wwe", "f1", "sports news",
                    "fishing"],
    "creative": ["photography tips", "videography", "video editing tutorial", "vfx", "drawing tutorial",
                 "digital art", "graphic design", "canva tutorial", "photoshop", "filmmaking",
                 "shorts creator", "reels tips"],
}

# Different search "angles" return different channels for the same term
VARIANTS = [
    {"type": "channel", "order": "relevance"},
    {"type": "video", "order": "relevance", "videoDuration": "short"},   # Shorts / reel-style creators
    {"type": "channel", "order": "viewCount"},
    {"type": "video", "order": "date", "videoDuration": "short"},        # fresh small creators
    {"type": "video", "order": "viewCount", "videoDuration": "medium"},
]

# Region presets: use e.g. --regions asia,english,US  (codes and presets can be mixed)
REGION_PRESETS = {
    "english": ["US", "GB", "CA", "AU", "NZ", "IE", "ZA", "NG", "KE", "SG", "PH", "IN"],
    "asia": ["IN", "PK", "BD", "LK", "NP", "ID", "PH", "MY", "SG", "TH", "VN", "JP", "KR", "HK", "TW"],
    "europe": ["DE", "FR", "ES", "IT", "NL", "PL", "TR", "RU", "SE", "PT"],
    "latam": ["BR", "MX", "AR", "CO", "CL", "PE"],
    "mena": ["AE", "SA", "EG", "MA", "QA", "KW", "JO"],
    "africa": ["NG", "KE", "ZA", "GH"],
}
REGION_PRESETS["all"] = list(dict.fromkeys(c for v in REGION_PRESETS.values() for c in v))
DEFAULT_REGIONS = "IN,US,GB,CA,AU,AE,PK,BD,PH,ID,NG,ZA,BR,MX"


def parse_regions(spec):
    out = []
    for tok in (spec or "").split(","):
        tok = tok.strip()
        if not tok:
            continue
        out.extend(REGION_PRESETS.get(tok.lower(), [tok.upper()]))
    return list(dict.fromkeys(out))


# videos.list chart=mostPopular category IDs (None = overall)
POPULAR_CATEGORIES = [None, 2, 15, 17, 19, 20, 22, 23, 24, 26, 27, 28]

# ----------------------------------------------------------------------------
# HANDLE EXTRACTION
# ----------------------------------------------------------------------------
USER_RE = re.compile(r"^[a-z0-9._]{1,30}$")
RESERVED = {"p", "reel", "reels", "explore", "stories", "tv", "accounts", "directory", "about",
            "legal", "developer", "web", "challenge", "download", "direct", "topics", "locations",
            "tags", "press", "privacy", "help", "instagram", "share"}
IG_URL = re.compile(r"(?:instagram\.com|instagr\.am)/(?:_u/)?([A-Za-z0-9._]{1,30})", re.I)
IG_TEXT = re.compile(
    r"(?:\big\b|\binsta(?:gram)?\b)\s*(?:[:\-–|]\s*@?|\s@)([A-Za-z0-9._]{2,30})", re.I)
CHANNEL_ID_RE = re.compile(r"^UC[\w-]{22}$")


def norm_handle(s):
    if not s:
        return None
    s = str(s).strip()
    if "instagram.com" in s.lower():
        if not s.lower().startswith("http"):
            s = "https://" + s
        parts = [p for p in urlparse(s).path.split("/") if p]
        if not parts:
            return None
        s = parts[1] if parts[0] == "_u" and len(parts) > 1 else parts[0]
    s = s.lstrip("@").strip().lower().rstrip(".")
    if s in RESERVED or not USER_RE.match(s):
        return None
    return s


def extract_handles(text, limit=2):
    found = []
    for rx in (IG_URL, IG_TEXT):
        for m in rx.findall(text or ""):
            h = norm_handle(m)
            if h and h not in found:
                found.append(h)
    return found[:limit]


# ----------------------------------------------------------------------------
# STATE (SQLite)
# ----------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'pending');
CREATE INDEX IF NOT EXISTS idx_channels_state ON channels(state);
CREATE TABLE IF NOT EXISTS handles(username TEXT PRIMARY KEY, yt_channel TEXT, yt_subs INTEGER,
                                   source TEXT, exported INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


class DB:
    def __init__(self, path=DB_FILE):
        self.c = sqlite3.connect(path)
        self.c.executescript(SCHEMA)

    def get(self, k, default=None):
        r = self.c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def set(self, k, v):
        self.c.execute("INSERT OR REPLACE INTO kv(k, v) VALUES(?, ?)", (k, json.dumps(v)))

    def add_pending(self, ids):
        before = self.c.total_changes
        self.c.executemany("INSERT OR IGNORE INTO channels(id, state) VALUES(?, 'pending')",
                           [(i,) for i in ids])
        return self.c.total_changes - before

    def take_pending(self, n=50):
        return [r[0] for r in self.c.execute(
            "SELECT id FROM channels WHERE state='pending' LIMIT ?", (n,))]

    def mark_done(self, ids):
        self.c.executemany("UPDATE channels SET state='done' WHERE id=?", [(i,) for i in ids])

    def add_handle(self, username, channel, subs, source):
        before = self.c.total_changes
        self.c.execute("INSERT OR IGNORE INTO handles(username, yt_channel, yt_subs, source, exported) "
                       "VALUES(?, ?, ?, ?, 0)", (username, channel, subs, source))
        return self.c.total_changes - before

    def count(self, table, where=""):
        return self.c.execute(f"SELECT COUNT(*) FROM {table} {where}").fetchone()[0]

    def commit(self):
        self.c.commit()


def bootstrap(db):
    """One-time import of earlier results so nothing is collected twice."""
    if db.get("bootstrapped"):
        return
    n_ch = n_h = 0
    if os.path.exists(OLD_STATE):
        try:
            with open(OLD_STATE, encoding="utf-8") as f:
                seen = json.load(f).get("seen_channels", [])
            before = db.c.total_changes
            db.c.executemany("INSERT OR IGNORE INTO channels(id, state) VALUES(?, 'done')",
                             [(i,) for i in seen])
            n_ch = db.c.total_changes - before
        except (ValueError, OSError):
            pass
    for pattern in ("youtube_*.csv", "wikidata_youtube_*.csv"):
        for path in glob.glob(os.path.join(SEEDS_DIR, pattern)):
            try:
                with open(path, encoding="utf-8-sig") as f:
                    for row in csv.DictReader(f):
                        h = norm_handle(row.get("username"))
                        if h:
                            before = db.c.total_changes
                            db.c.execute("INSERT OR IGNORE INTO handles(username, source, exported) "
                                         "VALUES(?, 'previous', 1)", (h,))
                            n_h += db.c.total_changes - before
            except OSError:
                pass
    db.set("bootstrapped", True)
    db.commit()
    print(f"[bootstrap] imported {n_ch} channels and {n_h} handles from earlier runs")


def export_new(db):
    rows = db.c.execute("SELECT username, yt_channel, yt_subs, source FROM handles "
                        "WHERE exported=0 ORDER BY username").fetchall()
    if not rows:
        print("[export] no new handles this run")
        return
    os.makedirs(SEEDS_DIR, exist_ok=True)
    path = os.path.join(SEEDS_DIR, f"youtube_{datetime.now():%Y%m%d_%H%M%S}.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["username", "yt_channel", "yt_subs", "source"])
        w.writerows(rows)
    db.c.execute("UPDATE handles SET exported=1 WHERE exported=0")
    db.commit()
    print(f"[export] wrote {len(rows)} new handles -> {path}")


# ----------------------------------------------------------------------------
# YOUTUBE API
# ----------------------------------------------------------------------------
class QuotaExceeded(Exception):
    pass


def yt_get(endpoint, params, quiet=False):
    params = dict(params, key=YT_KEY)
    for i in range(3):
        try:
            r = requests.get(f"https://www.googleapis.com/youtube/v3/{endpoint}",
                             params=params, timeout=30)
        except requests.RequestException:
            time.sleep(3 * (i + 1))
            continue
        if r.status_code == 200:
            return r.json()
        if r.status_code == 403 and "quota" in r.text.lower():
            raise QuotaExceeded()
        if r.status_code in (429, 500, 503):
            time.sleep(5 * (i + 1))
            continue
        if not quiet:
            print("[youtube] API error", r.status_code, r.text[:160].replace("\n", " "))
        return None
    return None


class Budget:
    """Daily unit counter (YouTube's real quota resets at midnight Pacific time)."""

    def __init__(self, db, limit):
        self.db, self.limit = db, limit
        if db.get("date") != date.today().isoformat():
            db.set("date", date.today().isoformat())
            db.set("units", 0)
            db.commit()

    @property
    def units(self):
        return self.db.get("units", 0)

    def can(self, n):
        return self.units + n <= self.limit

    def spend(self, n):
        self.db.set("units", self.units + n)


def parse_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def fetch_channels(ids, budget):
    """channels.list: 1 unit for up to 50 channels, full description + featured channels."""
    j = yt_get("channels", {"part": "snippet,statistics,brandingSettings",
                            "id": ",".join(ids), "maxResults": 50})
    budget.spend(COST_LIST)
    if j is None:
        return None
    out = []
    for c in j.get("items", []):
        stats = c.get("statistics", {})
        subs = None if stats.get("hiddenSubscriberCount") else parse_int(stats.get("subscriberCount"))
        out.append({
            "id": c["id"],
            "title": c.get("snippet", {}).get("title", ""),
            "desc": c.get("snippet", {}).get("description", ""),
            "subs": subs,
            "featured": (c.get("brandingSettings", {}).get("channel", {}).get("featuredChannelsUrls") or []),
        })
    return out


# ----------------------------------------------------------------------------
# PHASES
# ----------------------------------------------------------------------------
def process_batch(db, budget, a):
    ids = db.take_pending(50)
    chans = fetch_channels(ids, budget)
    if chans is None:
        return None
    new_h = new_q = 0
    for c in chans:
        qualified = c["subs"] is None or (a.min_subs <= c["subs"] <= a.max_subs)
        if not qualified:
            continue
        for h in extract_handles(c["desc"]):
            new_h += db.add_handle(h, c["title"], c["subs"], "youtube")
        new_q += db.add_pending([f for f in c["featured"] if CHANNEL_ID_RE.match(str(f))])
    db.mark_done(ids)
    db.commit()
    return new_h, new_q


def build_plan(a):
    terms = [t for group in TERMS.values() for t in group] + (a.extra_term or [])
    regions = parse_regions(a.regions)
    variants = [VARIANTS[int(i)] for i in a.variants.split(",")]
    return [(v, r, t) for v in variants for t in terms for r in regions]


def run_search(db, budget, plan, a):
    """One search.list call (100 units). Returns number of new channels queued, or None if plan done."""
    idx = db.get("plan_idx", 0)
    if idx >= len(plan):
        return None
    variant, region, term = plan[idx]
    params = {"part": "snippet", "maxResults": 50, "q": term, "regionCode": region, **variant}
    if a.lang:
        params["relevanceLanguage"] = a.lang
    token = db.get("plan_token")
    if token:
        params["pageToken"] = token
    j = yt_get("search", params)
    budget.spend(COST_SEARCH)
    page = db.get("plan_page", 0) + 1
    if j is None:
        db.set("plan_idx", idx + 1)
        db.set("plan_token", None)
        db.set("plan_page", 0)
        db.commit()
        return 0
    ids = [it["snippet"]["channelId"] for it in j.get("items", [])
           if it.get("snippet", {}).get("channelId")]
    new = db.add_pending(ids)
    token = j.get("nextPageToken")
    if not token or page >= a.max_pages:
        db.set("plan_idx", idx + 1)
        token, page = None, 0
    db.set("plan_token", token)
    db.set("plan_page", page)
    db.commit()
    print(f"[search] ({idx + 1}/{len(plan)}) '{term}' {region} {variant['type']}/{variant['order']} "
          f"-> +{new} new channels")
    return new


def popular_phase(db, budget, a):
    regions = parse_regions(a.popular_regions or a.regions)
    combos = [(r, c) for r in regions for c in POPULAR_CATEGORIES]
    start_units = budget.units
    idx = db.get("pop_idx", 0)
    if idx >= len(combos):
        idx = 0  # finished a full sweep earlier: charts change daily, so start another
    while idx < len(combos) and budget.units - start_units < a.popular_budget and budget.can(2):
        region, cat = combos[idx]
        token, added = None, 0
        for _ in range(a.popular_pages):
            params = {"part": "snippet", "chart": "mostPopular", "regionCode": region, "maxResults": 50}
            if cat:
                params["videoCategoryId"] = cat
            if token:
                params["pageToken"] = token
            j = yt_get("videos", params, quiet=True)
            budget.spend(COST_LIST)
            if j is None:
                break
            added += db.add_pending([it["snippet"]["channelId"] for it in j.get("items", [])
                                     if it.get("snippet", {}).get("channelId")])
            token = j.get("nextPageToken")
            if not token:
                break
        idx += 1
        db.set("pop_idx", idx)
        db.commit()
        print(f"[popular] {region} cat={cat} -> +{added} new channels")


def pending_count(db):
    return db.count("channels", "WHERE state='pending'")


def done_count(db):
    return db.count("channels", "WHERE state='done'")


def print_stats(db, budget=None):
    print(f"handles total      : {db.count('handles')} "
          f"(new this session not yet exported: {db.count('handles', 'WHERE exported=0')})")
    print(f"channels pending   : {pending_count(db)}")
    print(f"channels processed : {done_count(db)}")
    print(f"search plan index  : {db.get('plan_idx', 0)}")
    if budget:
        print(f"units used today   : {budget.units}/{budget.limit}")


def cmd_run(a):
    if not YT_KEY:
        sys.exit("Set YOUTUBE_API_KEY first.")
    db = DB()
    if a.reset_plan:
        db.set("plan_idx", 0)
        db.set("plan_token", None)
        db.set("plan_page", 0)
        db.commit()
    bootstrap(db)
    budget = Budget(db, a.budget)
    plan = build_plan(a)
    print(f"Start: {db.count('handles')} handles, {pending_count(db)} queued, "
          f"search plan {db.get('plan_idx', 0)}/{len(plan)}, budget {budget.units}/{a.budget} units used today")
    try:
        if a.popular:
            popular_phase(db, budget, a)
        while db.count("handles") < a.target:
            pending = pending_count(db)
            if pending >= 50 and budget.can(COST_LIST):
                res = process_batch(db, budget, a)
            elif budget.can(COST_SEARCH) and db.get("plan_idx", 0) < len(plan):
                run_search(db, budget, plan, a)
                continue
            elif pending > 0 and budget.can(COST_LIST):
                res = process_batch(db, budget, a)
            else:
                print("[stop] nothing left to do within today's budget "
                      "(or search plan finished: add --extra-term / --regions / --reset-plan).")
                break
            if res is None:
                print("[stop] YouTube API call failed; check key/quota and re-run.")
                break
            print(f"[batch] +{res[0]} handles, +{res[1]} queued | handles={db.count('handles')} "
                  f"pending={pending_count(db)} "
                  f"units={budget.units}/{a.budget}")
    except QuotaExceeded:
        print("[youtube] quota exhausted for today; progress saved.")
    except KeyboardInterrupt:
        print("\nInterrupted, saving progress ...")
    finally:
        db.set("units", budget.units)
        db.commit()
        export_new(db)
        print_stats(db, budget)
        if db.count("handles") >= a.target:
            print(f"Target of {a.target} handles reached. Now run: python influencer_finder.py")
        else:
            print("Re-run tomorrow to continue (quota resets daily), or run influencer_finder.py now.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", type=int, default=5000, help="stop when this many handles are collected in total")
    ap.add_argument("--regions", default=DEFAULT_REGIONS,
                    help="ISO country codes and/or presets (all, asia, english, europe, latam, mena, africa)")
    ap.add_argument("--lang", help="relevanceLanguage for search, e.g. en, hi")
    ap.add_argument("--min-subs", type=int, default=10000, help="ignore channels with fewer subscribers")
    ap.add_argument("--max-subs", type=int, default=5_000_000, help="ignore mega channels (celebrity-like)")
    ap.add_argument("--budget", type=int, default=9500, help="max quota units to spend per day")
    ap.add_argument("--max-pages", type=int, default=2, help="result pages per search (50 channels each)")
    ap.add_argument("--variants", default="0,1,2,3,4", help="which search variants to use (indexes)")
    ap.add_argument("--extra-term", action="append", help="add your own search term (repeatable)")
    ap.add_argument("--reset-plan", action="store_true", help="restart the search plan from the beginning")
    ap.add_argument("--popular", action="store_true", help="also sweep most-popular charts (cheap)")
    ap.add_argument("--popular-regions", help="countries for popular charts (default: same as --regions)")
    ap.add_argument("--popular-pages", type=int, default=2)
    ap.add_argument("--popular-budget", type=int, default=1500, help="max units for the popular phase")
    ap.add_argument("--stats", action="store_true", help="show progress and exit")
    a = ap.parse_args()
    if a.stats:
        db = DB()
        bootstrap(db)
        print_stats(db, Budget(db, a.budget))
        return
    cmd_run(a)


if __name__ == "__main__":
    main()