#!/usr/bin/env python3
"""
Instagram influencer / theme-page discovery pipeline (free, official APIs only)

Stages
  1. Seeds   : Wikidata (creator occupations only) + Google Programmable Search
               (instagram.com only, follower count parsed from snippet to pre-filter)
               + any CSV files you drop into ./seeds/ (e.g. Kaggle datasets)
  2. Crawl   : Instagram Graph API "Business Discovery" -> real follower count,
               bio, last 30 posts. Snowballs through @mentions of ACCEPTED accounts,
               most-mentioned accounts first.
  3. Filter  : followers >= MIN, creator/page bio score, hard-reject brands/celebrities,
               recent activity, tiered engagement rate.
  4. Output  : influencers.csv (rewritten regularly) + crawl_state.json (resumable)

Setup (environment variables)
  IG_TOKEN        long-lived access token (instagram_basic; Business Discovery)
  IG_USER_ID      your Instagram Business/Creator account ID
  GRAPH_VERSION   optional, default v23.0 (use the latest listed in Meta's docs)
  GOOGLE_API_KEY  optional  } Programmable Search Engine restricted to instagram.com
  GOOGLE_CX       optional  }

Run:  python influencer_finder.py --target 5000 --min-followers 20000
Safe to stop (Ctrl+C) and re-run any time; it resumes from crawl_state.json.
"""
import argparse
import csv
import glob
import heapq
import itertools
import json
import os
import re
import sys
import time
from collections import deque
from datetime import date, datetime, timezone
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

# ----------------------------------------------------------------------------
# CONFIG
# ----------------------------------------------------------------------------
IG_TOKEN = os.environ.get("IG_TOKEN", "")
IG_USER_ID = os.environ.get("IG_USER_ID", "")
GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v23.0")
GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY", "")
GOOGLE_CX = os.environ.get("GOOGLE_CX", "")

STATE_FILE = "crawl_state.json"
OUTPUT_FILE = "influencers.csv"
SEEDS_DIR = "seeds"

HOURLY_CALL_LIMIT = int(os.environ.get("HOURLY_CALL_LIMIT", "190"))  # stay under ~200/hr
GOOGLE_DAILY_LIMIT = int(os.environ.get("GOOGLE_DAILY_LIMIT", "95"))  # free tier = 100/day
GOOGLE_PAGES_PER_QUERY = 3  # 10 results per page, max 10 pages

MAX_FOLLOWERS = None      # e.g. 5_000_000 to drop mega-celebrities; None = no cap
MIN_POSTS = 30            # total posts on the account
MAX_DAYS_SINCE_POST = 45  # account must have posted recently
SCORE_MIN = 3             # bio score needed to count as influencer/page
# Minimum engagement rate ((likes+comments)/followers), by follower tier
ENGAGEMENT_TIERS = [(100_000, 0.010), (1_000_000, 0.005), (float("inf"), 0.0025)]

# Wikidata: occupations matched by English label (wrong/missing labels are harmless)
WIKIDATA_LABELS = [
    "blogger", "vlogger", "YouTuber", "TikToker", "internet celebrity",
    "social media personality", "social media influencer", "influencer",
    "Instagram influencer", "fashion blogger", "travel blogger", "food blogger",
    "beauty influencer", "fitness influencer", "streamer", "Twitch streamer",
]

# Google queries = kinds x niches x regions
QUERY_KINDS = ["content creator", "influencer", "blogger", "meme page",
               "theme page", "reels creator", "collab"]
QUERY_NICHES = ["tech", "gadgets", "gaming", "coding", "fitness", "fashion", "beauty",
                "food", "travel", "finance", "motivation", "comedy", "photography",
                "lifestyle", "cars", "sports"]
REGIONS = [""]  # e.g. ["", "India", "Mumbai", "Delhi", "USA"]

# ----------------------------------------------------------------------------
# CLASSIFIER
# ----------------------------------------------------------------------------
NICHES = {
    "tech": r"tech|gadgets?|smartphones?|android|iphone|coding|programming|developers?|software|ai tools|chatgpt|startups?",
    "gaming": r"gaming|gamer|esports|streamer|pubg|minecraft|valorant|bgmi",
    "fitness": r"fitness|gym|workout|bodybuilding|yoga|calisthenics|health",
    "fashion": r"fashion|outfits?|style|streetwear|ootd|menswear|womenswear",
    "beauty": r"beauty|makeup|skincare|hair|nails",
    "food": r"food|foodie|recipes?|cooking|chef|baking|restaurants?",
    "travel": r"travel|traveller|traveler|wanderlust|explore|backpacker|trips?",
    "finance": r"finance|investing|stocks?|trading|crypto|money|wealth|business tips",
    "motivation": r"motivation|motivational|quotes|mindset|success|self improvement",
    "comedy": r"memes?|comedy|funny|humou?r|jokes|skits?|roast",
    "photography": r"photography|photographer|photos?|cinematic|videography",
    "cars": r"cars?|bikes?|automobile|supercars?|motorcycles?|biker",
    "sports": r"cricket|football|soccer|basketball|nba|f1|sports",
    "lifestyle": r"lifestyle|vlogs?|daily life|home decor|parenting|couple",
    "education": r"education|study|students?|exam|upsc|tutorials?|learning",
}
NICHE_RE = {k: re.compile(rf"\b({v})\b", re.I) for k, v in NICHES.items()}

STRONG = re.compile(
    r"\b(content creator|creator|influencer|blogger|vlogger|youtuber|"
    r"(?:meme|fan|theme|quotes?|facts?|edits?|motivation(?:al)?|comedy|travel|food|tech|"
    r"fashion|fitness|gaming) page|page admin|admin|"
    r"collabs?|collaborations?|paid promotions?|promotions?|promo|"
    r"brand (?:collabs?|deals?|partnerships?)|business (?:inquiries|enquiries)|"
    r"dm (?:for )?(?:credit|removal|collab|promo|ads)|credits? (?:to|goes to) (?:the )?owners?)\b",
    re.I,
)
WEAK = re.compile(
    r"\b(memes?|quotes|facts|daily|tips|tutorials?|reviews?|unboxing|vlogs?|reels?|"
    r"edits?|shayari|vibes|content|niche)\b",
    re.I,
)
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|📩|📧|✉|\bdm (?:me|us)\b|\binquiries\b|\benquiries\b", re.I)
PENALTY = re.compile(r"\b(founder|co-?founder|ceo|owner|entrepreneur|official)\b", re.I)

# Anything matching this is dropped outright: celebrities, shops, companies, local businesses
HARD_REJECT = re.compile(
    r"\b(actors?|actress|cricketers?|footballers?|athletes?|olympian|singers?|rapper|"
    r"musicians?|politician|mla|member of parliament|minister|"
    r"shop now|shop online|free shipping|order now|orders? (?:open|dm|on)|cod available|"
    r"cash on delivery|pvt\.? ?ltd|private limited|ltd|inc|llc|boutique|restaurant|"
    r"cafe|salon|clinic|hospital|academy|institute|college|university|real estate|"
    r"properties|our (?:products?|store|collection|services)|(?:clothing|fashion|jewell?ery|"
    r"skincare|beauty) (?:brand|store|label))\b",
    re.I,
)
PAGE_TEXT = re.compile(r"\b(memes?|page|fan|facts|quotes|daily|edits?|updates|vibes|shayari|hub|community)\b", re.I)
PAGE_USERNAME = re.compile(r"meme|facts|quotes|daily|edits|vibes|hub|fanpage|page|updates|world")
MENTION_RE = re.compile(r"@([A-Za-z0-9._]{2,30})")

USER_RE = re.compile(r"^[a-z0-9._]{1,30}$")
RESERVED = {"p", "reel", "reels", "explore", "stories", "tv", "accounts", "directory",
            "about", "legal", "developer", "web", "challenge", "download", "direct",
            "topics", "locations", "tags", "press", "privacy", "help"}


def norm(s):
    """Turn '@Name', a URL, or a raw handle into a clean lowercase username (or None)."""
    if not s:
        return None
    s = str(s).strip()
    if "instagram.com" in s.lower():
        if not s.lower().startswith("http"):
            s = "https://" + s
        parts = [p for p in urlparse(s).path.split("/") if p]
        if not parts:
            return None
        s = parts[0]
    s = s.lstrip("@").strip().lower().rstrip(".")
    if s in RESERVED or not USER_RE.match(s):
        return None
    return s


def parse_count(num, suffix=""):
    try:
        n = float(num.replace(",", ""))
    except ValueError:
        return None
    return int(n * {"": 1, "k": 1e3, "m": 1e6, "b": 1e9}[suffix.lower()])


def min_engagement(followers):
    for limit, rate in ENGAGEMENT_TIERS:
        if followers < limit:
            return rate
    return ENGAGEMENT_TIERS[-1][1]


def parse_ts(ts):
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z")
    except (TypeError, ValueError):
        return None


def score_bio(text):
    strong = {m.lower() for m in STRONG.findall(text)}
    weak = {m.lower() for m in WEAK.findall(text)}
    niche_hits = sum(1 for rx in NICHE_RE.values() if rx.search(text))
    score = min(len(strong) * 3, 6)
    score += min(len(weak) + niche_hits, 3)
    if CONTACT.search(text):
        score += 1
    if PENALTY.search(text):
        score -= 2
    return score


def detect_niche(text):
    hits = sorted(((len(rx.findall(text)), k) for k, rx in NICHE_RE.items()), reverse=True)
    top = [k for n, k in hits if n > 0][:2]
    return "|".join(top) if top else "general"


def evaluate(data, min_followers):
    """Return (accepted: bool, reason: str, record: dict|None)."""
    followers = data.get("followers_count", 0) or 0
    if followers < min_followers:
        return False, "followers<min", None
    if MAX_FOLLOWERS and followers > MAX_FOLLOWERS:
        return False, "followers>max", None

    bio = (data.get("biography") or "").replace("\n", " ")
    name = data.get("name") or ""
    username = data.get("username", "")
    text = f"{bio} {name}"

    m = HARD_REJECT.search(text)
    if m:
        return False, f"hard_reject:{m.group(0).lower()}", None

    if (data.get("media_count") or 0) < MIN_POSTS:
        return False, "too_few_posts", None

    score = score_bio(text)
    if score < SCORE_MIN:
        return False, f"low_score:{score}", None

    posts = (data.get("media") or {}).get("data", [])
    stamps = [t for t in (parse_ts(p.get("timestamp")) for p in posts) if t]
    last_post = max(stamps) if stamps else None
    if last_post is None:
        return False, "no_recent_posts", None
    if (datetime.now(timezone.utc) - last_post).days > MAX_DAYS_SINCE_POST:
        return False, "inactive", None

    interactions = [(p["like_count"] or 0) + (p.get("comments_count") or 0)
                    for p in posts if p.get("like_count") is not None]
    er = None
    if len(interactions) >= 5:
        er = sum(interactions) / len(interactions) / followers
        if er < min_engagement(followers):
            return False, f"low_engagement:{er:.4f}", None

    kind = "page" if (PAGE_TEXT.search(text) or PAGE_USERNAME.search(username)) else "influencer"
    record = {
        "username": username,
        "profile_url": f"https://www.instagram.com/{username}/",
        "name": name,
        "type": kind,
        "niche": detect_niche(text),
        "followers": followers,
        "posts": data.get("media_count"),
        "engagement_rate": round(er, 5) if er is not None else "",
        "last_post": last_post.date().isoformat(),
        "score": score,
        "website": data.get("website") or "",
        "bio": bio,
    }
    return True, "ok", record


# ----------------------------------------------------------------------------
# STATE (resumable)
# ----------------------------------------------------------------------------
class Store:
    def __init__(self, path=STATE_FILE):
        self.path = path
        self.d = {"results": {}, "rejected": {}, "pending": {}, "sources": {},
                  "wikidata_done": False, "csv_loaded": [],
                  "google": {"date": "", "used": 0, "q": 0, "page": 0}}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.d.update(json.load(f))
        self.heap, self.seq = [], itertools.count()
        for u, c in self.pending.items():
            heapq.heappush(self.heap, (-c, next(self.seq), u))

    results = property(lambda s: s.d["results"])
    rejected = property(lambda s: s.d["rejected"])
    pending = property(lambda s: s.d["pending"])
    sources = property(lambda s: s.d["sources"])

    def add(self, user, source, weight=1):
        u = norm(user)
        if not u or u in self.results or u in self.rejected:
            return False
        is_new = u not in self.pending
        c = self.pending.get(u, 0) + weight
        self.pending[u] = c
        self.sources.setdefault(u, source)
        heapq.heappush(self.heap, (-c, next(self.seq), u))
        return is_new

    def pop(self):
        """Most-mentioned pending account first."""
        while self.heap:
            negc, _, u = heapq.heappop(self.heap)
            if self.pending.get(u) == -negc:
                return u
        return None

    def requeue(self, u):
        heapq.heappush(self.heap, (-self.pending[u], next(self.seq), u))

    def accept(self, u, rec):
        rec["source"] = self.sources.get(u, "")
        self.results[u] = rec
        self.pending.pop(u, None)

    def reject(self, u, reason):
        self.rejected[u] = reason
        self.pending.pop(u, None)

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.d, f)
        os.replace(tmp, self.path)

    def export(self, path=OUTPUT_FILE):
        cols = ["username", "profile_url", "name", "type", "niche", "followers", "posts",
                "engagement_rate", "last_post", "score", "website", "source", "bio"]
        rows = sorted(self.results.values(), key=lambda r: -r["followers"])
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)


# ----------------------------------------------------------------------------
# SEED SOURCES
# ----------------------------------------------------------------------------
def http_get(url, params=None, headers=None, retries=4):
    for i in range(retries):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=90)
        except requests.RequestException:
            time.sleep(5 * (i + 1))
            continue
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(10 * (i + 1))
            continue
        return r
    return None


def seed_wikidata(store, min_followers):
    if store.d["wikidata_done"]:
        return
    print("[wikidata] fetching creator accounts ...")
    values = " ".join(f'"{l}"@en' for l in WIKIDATA_LABELS)
    headers = {"User-Agent": "influencer-discovery/2.0 (contact: you@example.com)",
               "Accept": "application/sparql-results+json"}
    offset, added = 0, 0
    while True:
        query = f"""
        SELECT DISTINCT ?ig ?f WHERE {{
          VALUES ?lbl {{ {values} }}
          ?occ rdfs:label ?lbl.
          ?person wdt:P106 ?occ; p:P2003 ?st.
          ?st ps:P2003 ?ig.
          OPTIONAL {{ ?st pq:P3744 ?f. }}
        }} ORDER BY ?ig LIMIT 1000 OFFSET {offset}"""
        r = http_get("https://query.wikidata.org/sparql", {"query": query}, headers)
        if r is None or r.status_code != 200:
            print("[wikidata] request failed, will retry on next run")
            store.save()
            return
        rows = r.json()["results"]["bindings"]
        if not rows:
            break
        for row in rows:
            f = row.get("f", {}).get("value")
            if f and float(f) < min_followers:
                continue  # Wikidata says too small
            added += store.add(row["ig"]["value"], "wikidata")
        offset += 1000
        time.sleep(2)
    store.d["wikidata_done"] = True
    store.save()
    print(f"[wikidata] added {added} seeds")


def seed_csv_files(store):
    for path in glob.glob(os.path.join(SEEDS_DIR, "*.csv")):
        if path in store.d["csv_loaded"]:
            continue
        added = 0
        with open(path, encoding="utf-8-sig", errors="ignore") as f:
            reader = csv.DictReader(f)
            cols = reader.fieldnames or []
            key = next((c for c in cols if re.search(r"user|handle|insta|account|url|link", c, re.I)),
                       cols[0] if cols else None)
            for row in reader:
                added += store.add(row.get(key), "csv")
        store.d["csv_loaded"].append(path)
        print(f"[csv] {path}: added {added} seeds")
    store.save()


def google_queries():
    for region in REGIONS:
        for niche in QUERY_NICHES:
            for kind in QUERY_KINDS:
                yield f'site:instagram.com "{kind}" {niche} {region}'.strip()


FOLLOWERS_RE = re.compile(r"([\d][\d.,]*)\s*([KMB]?)\s+Followers", re.I)


def google_stage(store, min_followers):
    """Spend today's free Google queries on new seeds. Returns number of new seeds."""
    if not (GOOGLE_API_KEY and GOOGLE_CX):
        return 0
    g = store.d["google"]
    today = date.today().isoformat()
    if g["date"] != today:
        g.update(date=today, used=0)
    queries = list(google_queries())
    added = 0
    while g["used"] < GOOGLE_DAILY_LIMIT and g["q"] < len(queries):
        q, start = queries[g["q"]], g["page"] * 10 + 1
        r = http_get("https://www.googleapis.com/customsearch/v1",
                     {"key": GOOGLE_API_KEY, "cx": GOOGLE_CX, "q": q, "start": start, "num": 10})
        g["used"] += 1
        if r is None or r.status_code != 200:
            print(f"[google] stopped (status {getattr(r, 'status_code', 'n/a')}); quota or config issue")
            break
        items = r.json().get("items", [])
        for it in items:
            user = norm(it.get("link", ""))
            if not user:
                continue
            blob = it.get("snippet", "") + " " + " ".join(
                m.get("og:description", "") for m in it.get("pagemap", {}).get("metatags", []))
            m = FOLLOWERS_RE.search(blob)
            if m:
                n = parse_count(m.group(1), m.group(2))
                if n is not None and n < min_followers:
                    continue  # snippet already shows it's too small: save an API call
            added += store.add(user, "google")
        g["page"] += 1
        if not items or g["page"] >= GOOGLE_PAGES_PER_QUERY:
            g["q"] += 1
            g["page"] = 0
        store.save()
        time.sleep(0.5)
    print(f"[google] used {g['used']}/{GOOGLE_DAILY_LIMIT} today, query {g['q']}/{len(queries)}, +{added} seeds")
    return added


# ----------------------------------------------------------------------------
# INSTAGRAM GRAPH API (Business Discovery)
# ----------------------------------------------------------------------------
FIELDS = ("business_discovery.username({u})"
          "{{username,name,biography,website,followers_count,media_count,"
          "media.limit(30){{caption,like_count,comments_count,timestamp}}}}")
RATE_CODES = {4, 17, 32, 613, 80004}
AUTH_CODES = {102, 190}


class RateLimiter:
    def __init__(self, per_hour):
        self.per_hour, self.calls = per_hour, deque()

    def wait(self):
        now = time.time()
        while self.calls and now - self.calls[0] > 3600:
            self.calls.popleft()
        if len(self.calls) >= self.per_hour:
            pause = self.calls[0] + 3600 - now + 1
            print(f"[rate] hourly budget used, sleeping {pause/60:.1f} min ...")
            time.sleep(max(pause, 1))
        time.sleep(1.0)
        self.calls.append(time.time())


def lookup(username):
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{IG_USER_ID}"
    try:
        r = requests.get(url, params={"fields": FIELDS.format(u=username),
                                      "access_token": IG_TOKEN}, timeout=30)
        j = r.json()
    except (requests.RequestException, ValueError):
        return "retry", None
    if r.status_code == 200 and "business_discovery" in j:
        return "ok", j["business_discovery"]
    code = (j.get("error") or {}).get("code")
    if code in RATE_CODES:
        return "rate", None
    if code in AUTH_CODES:
        return "auth", (j.get("error") or {}).get("message")
    return "not_found", None  # personal/private account, or doesn't exist


def crawl(store, target, min_followers, max_lookups):
    limiter, lookups = RateLimiter(HOURLY_CALL_LIMIT), 0
    while len(store.results) < target and (max_lookups is None or lookups < max_lookups):
        u = store.pop()
        if u is None:
            if google_stage(store, min_followers) == 0 and not store.pending:
                print("[crawl] no pending accounts left. Add more seeds "
                      "(CSV in ./seeds, more Google queries/regions) or re-run tomorrow.")
                break
            continue

        limiter.wait()
        status, data = lookup(u)
        lookups += 1

        if status == "auth":
            print(f"[auth] token problem: {data}. Refresh IG_TOKEN and re-run.")
            store.requeue(u)
            break
        if status in ("rate", "retry"):
            print(f"[rate] API asked us to slow down ({status}); sleeping 30 min ...")
            store.requeue(u)
            time.sleep(1800)
            continue
        if status == "not_found":
            store.reject(u, "not_business_or_not_found")
            continue

        ok, reason, rec = evaluate(data, min_followers)
        if not ok:
            store.reject(u, reason)
        else:
            store.accept(u, rec)
            print(f"[{len(store.results)}/{target}] @{u} {rec['followers']:,} "
                  f"{rec['type']} {rec['niche']} ER={rec['engagement_rate']}")
            # Snowball only from accounts that passed the filter
            texts = [data.get("biography") or ""] + [
                p.get("caption") or "" for p in (data.get("media") or {}).get("data", [])]
            for t in texts:
                for m in MENTION_RE.findall(t):
                    if norm(m) != u:
                        store.add(m, "mention")

        if lookups % 20 == 0:
            store.save()
            print(f"    lookups={lookups} accepted={len(store.results)} "
                  f"rejected={len(store.rejected)} pending={len(store.pending)}")
        if len(store.results) % 100 == 0 and status == "ok":
            store.export()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=int, default=5000)
    ap.add_argument("--min-followers", type=int, default=20000)
    ap.add_argument("--max-lookups", type=int, default=None, help="stop after N API calls this run")
    ap.add_argument("--skip-wikidata", action="store_true")
    ap.add_argument("--export-only", action="store_true")
    args = ap.parse_args()

    store = Store()
    if args.export_only:
        store.export()
        print(f"Exported {len(store.results)} accounts to {OUTPUT_FILE}")
        return
    if not (IG_TOKEN and IG_USER_ID):
        sys.exit("Set IG_TOKEN and IG_USER_ID environment variables first.")

    try:
        if not args.skip_wikidata:
            seed_wikidata(store, args.min_followers)
        seed_csv_files(store)
        google_stage(store, args.min_followers)
        print(f"Starting crawl: {len(store.pending)} pending, {len(store.results)} accepted so far")
        crawl(store, args.target, args.min_followers, args.max_lookups)
    except KeyboardInterrupt:
        print("\nInterrupted, saving progress ...")
    finally:
        store.save()
        store.export()
        print(f"Done for now: {len(store.results)} accounts in {OUTPUT_FILE}")


if __name__ == "__main__":
    main()