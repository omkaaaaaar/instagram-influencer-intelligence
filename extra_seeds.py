#!/usr/bin/env python3
"""
extra_seeds.py - collect Instagram handles from free sources and drop them into ./seeds/
so influencer_finder.py picks them up automatically (it loads every NEW file in ./seeds/).

Commands
  youtube           Search YouTube channels by niche, read channel descriptions, extract Instagram handles
  wikidata-youtube  Wikidata creators -> their YouTube channels -> Instagram handles in descriptions (cheap)
  kaggle            Search + download Kaggle datasets about Instagram influencers, extract handles
  url URL [URL ..]  Download CSV/JSON files from the web (e.g. raw GitHub links) and extract handles

Setup
  pip install requests kaggle            (kaggle only needed for the kaggle command)
  YOUTUBE_API_KEY   env var, from Google Cloud Console (enable "YouTube Data API v3")
  Kaggle            put kaggle.json in ~/.kaggle/ (or set KAGGLE_USERNAME / KAGGLE_KEY)

Examples
  python extra_seeds.py youtube --region IN --min-subs 10000
  python extra_seeds.py wikidata-youtube
  python extra_seeds.py kaggle
  python extra_seeds.py url https://raw.githubusercontent.com/user/repo/main/file.csv

Each run writes a NEW timestamped file in ./seeds/. Then run: python influencer_finder.py
YouTube quota is tracked in yt_state.json, so you can run the youtube command daily until it
finishes the query list.
"""
import argparse
import csv
import io
import json
import os
import re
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

SEEDS_DIR = "seeds"
YT_STATE_FILE = "yt_state.json"
YT_KEY = os.environ.get("YOUTUBE_API_KEY", "")
DEFAULT_DAILY_UNITS = 9500  # free quota is ~10,000 units/day; search=100, channels=1
csv.field_size_limit(10 ** 8)

# ----------------------------------------------------------------------------
# SEARCH TERMS (edit freely)
# ----------------------------------------------------------------------------
YOUTUBE_QUERIES = [
    "tech review", "smartphone review", "gadgets unboxing", "coding tutorial", "ai tools",
    "gaming channel", "mobile gaming", "fitness workout", "gym vlog", "yoga",
    "fashion haul", "mens fashion", "makeup tutorial", "skincare routine", "hair care",
    "street food", "food recipes", "cooking vlog", "travel vlog", "budget travel",
    "personal finance", "stock market", "investing for beginners", "motivation",
    "comedy skits", "memes compilation", "photography tips", "lifestyle vlog",
    "daily vlog", "car review", "bike review", "cricket analysis", "football highlights",
    "study tips", "home decor", "parenting vlog", "couple vlogs", "reaction videos",
]
WIKIDATA_LABELS = [
    "blogger", "vlogger", "YouTuber", "TikToker", "internet celebrity",
    "social media personality", "social media influencer", "influencer",
    "fashion blogger", "travel blogger", "food blogger", "beauty influencer",
    "fitness influencer", "streamer", "Twitch streamer",
]
KAGGLE_SEARCH_TERMS = ["instagram influencers", "social media influencers", "instagram accounts",
                       "top instagram", "influencer marketing"]

# ----------------------------------------------------------------------------
# HELPERS
# ----------------------------------------------------------------------------
USER_RE = re.compile(r"^[a-z0-9._]{1,30}$")
RESERVED = {"p", "reel", "reels", "explore", "stories", "tv", "accounts", "directory", "about",
            "legal", "developer", "web", "challenge", "download", "direct", "topics",
            "locations", "tags", "press", "privacy", "help", "instagram", "share"}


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


def parse_count(value):
    """'12,345' / '1.2M' / '85k' / 12345 -> int, or None."""
    if value is None or value == "":
        return None
    m = re.match(r"^\s*([\d][\d.,]*)\s*([KMBkmb]?)", str(value))
    if not m:
        return None
    try:
        n = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    return int(n * {"": 1, "k": 1e3, "m": 1e6, "b": 1e9}[m.group(2).lower()])


IG_URL = re.compile(r"instagram\.com/(?:_u/)?([A-Za-z0-9._]{1,30})", re.I)
IG_TEXT = re.compile(
    r"(?:\big\b|\binsta(?:gram)?\b)\s*(?:[:\-–|]\s*@?|\s@)([A-Za-z0-9._]{2,30})", re.I)


def extract_handles(text, limit=2):
    """Instagram handles mentioned in a YouTube channel description."""
    found = []
    for rx in (IG_URL, IG_TEXT):
        for m in rx.findall(text or ""):
            h = norm_handle(m)
            if h and h not in found:
                found.append(h)
    return found[:limit]


def write_seeds(name, rows):
    """rows: list of dicts that all contain 'username'. Writes a new timestamped CSV in ./seeds/."""
    if not rows:
        print("No handles found, nothing written.")
        return None
    os.makedirs(SEEDS_DIR, exist_ok=True)
    path = os.path.join(SEEDS_DIR, f"{name}_{datetime.now():%Y%m%d_%H%M%S}.csv")
    cols = ["username"] + sorted({k for r in rows for k in r if k != "username"})
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    print(f"Wrote {len(rows)} handles -> {path}")
    return path


# ----------------------------------------------------------------------------
# YOUTUBE
# ----------------------------------------------------------------------------
class QuotaExceeded(Exception):
    pass


def yt_get(endpoint, params):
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
        print("YouTube API error", r.status_code, r.text[:200])
        return None
    return None


def load_yt_state():
    st = {"date": "", "units": 0, "q": 0, "token": None, "page": 0, "seen_channels": []}
    if os.path.exists(YT_STATE_FILE):
        with open(YT_STATE_FILE, encoding="utf-8") as f:
            st.update(json.load(f))
    if st["date"] != date.today().isoformat():
        st["date"], st["units"] = date.today().isoformat(), 0
    return st


def save_yt_state(st):
    tmp = YT_STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f)
    os.replace(tmp, YT_STATE_FILE)


def fetch_channels(ids, st):
    """channels.list costs 1 unit per call (50 ids) and returns the FULL description."""
    out = []
    for i in range(0, len(ids), 50):
        j = yt_get("channels", {"part": "snippet,statistics", "id": ",".join(ids[i:i + 50]),
                                "maxResults": 50})
        st["units"] += 1
        for c in (j or {}).get("items", []):
            stats = c.get("statistics", {})
            subs = None if stats.get("hiddenSubscriberCount") else parse_count(stats.get("subscriberCount"))
            out.append({"id": c["id"], "title": c["snippet"].get("title", ""),
                        "desc": c["snippet"].get("description", ""), "subs": subs})
    return out


def channels_to_rows(channels, min_subs, max_subs, query, rows, seen_handles):
    for c in channels:
        if c["subs"] is not None and (c["subs"] < min_subs or (max_subs and c["subs"] > max_subs)):
            continue
        for h in extract_handles(c["desc"]):
            if h in seen_handles:
                continue
            seen_handles.add(h)
            rows.append({"username": h, "yt_channel": c["title"], "yt_subs": c["subs"] or "",
                         "query": query})


def cmd_youtube(a):
    if not YT_KEY:
        sys.exit("Set YOUTUBE_API_KEY first.")
    st = load_yt_state()
    if a.reset:
        st.update(q=0, token=None, page=0)
    queries = YOUTUBE_QUERIES + (a.extra_query or [])
    rows, seen_handles, seen_ch = [], set(), set(st["seen_channels"])
    try:
        while st["q"] < len(queries) and st["units"] + 101 <= a.budget:
            q = queries[st["q"]]
            params = {"part": "snippet", "type": "channel", "q": q, "maxResults": 50}
            if a.region:
                params["regionCode"] = a.region
            if st["token"]:
                params["pageToken"] = st["token"]
            j = yt_get("search", params)
            st["units"] += 100
            if j is None:
                break
            ids = [it["id"]["channelId"] for it in j.get("items", [])
                   if it.get("id", {}).get("channelId") and it["id"]["channelId"] not in seen_ch]
            seen_ch.update(ids)
            channels_to_rows(fetch_channels(ids, st), a.min_subs, a.max_subs, q, rows, seen_handles)
            st["token"] = j.get("nextPageToken")
            st["page"] += 1
            if not st["token"] or st["page"] >= a.max_pages:
                st["q"] += 1
                st["token"], st["page"] = None, 0
            st["seen_channels"] = list(seen_ch)
            save_yt_state(st)
            print(f"[youtube] '{q}' -> {len(rows)} handles so far, units used {st['units']}/{a.budget}")
    except QuotaExceeded:
        print("[youtube] quota exhausted for today; progress saved.")
    finally:
        st["seen_channels"] = list(seen_ch)
        save_yt_state(st)
        write_seeds("youtube", rows)
    if st["q"] >= len(queries):
        print("All queries done. Add more with --extra-query or run with --reset.")


def cmd_wikidata_youtube(a):
    if not YT_KEY:
        sys.exit("Set YOUTUBE_API_KEY first.")
    values = " ".join(f'"{l}"@en' for l in WIKIDATA_LABELS)
    headers = {"User-Agent": "influencer-discovery/2.0 (contact: you@example.com)",
               "Accept": "application/sparql-results+json"}
    channel_ids, offset = set(), 0
    while True:
        query = f"""
        SELECT DISTINCT ?yt WHERE {{
          VALUES ?lbl {{ {values} }}
          ?occ rdfs:label ?lbl.
          ?person wdt:P106 ?occ; wdt:P2397 ?yt.
        }} ORDER BY ?yt LIMIT 1000 OFFSET {offset}"""
        r = None
        for i in range(4):
            try:
                r = requests.get("https://query.wikidata.org/sparql", params={"query": query},
                                 headers=headers, timeout=90)
            except requests.RequestException:
                r = None
            if r is not None and r.status_code == 200:
                break
            time.sleep(10 * (i + 1))
        if r is None or r.status_code != 200:
            print("Wikidata request failed; continuing with what we have.")
            break
        rows_ = r.json()["results"]["bindings"]
        if not rows_:
            break
        channel_ids.update(x["yt"]["value"] for x in rows_)
        offset += 1000
        time.sleep(2)
    print(f"[wikidata] {len(channel_ids)} YouTube channels")

    st = load_yt_state()
    ids = [c for c in channel_ids if c not in set(st["seen_channels"])]
    rows, seen_handles = [], set()
    try:
        for i in range(0, len(ids), 50):
            if st["units"] + 1 > a.budget:
                print("Daily unit budget reached.")
                break
            batch = ids[i:i + 50]
            channels_to_rows(fetch_channels(batch, st), a.min_subs, None, "wikidata", rows, seen_handles)
            st["seen_channels"].extend(batch)
    except QuotaExceeded:
        print("[youtube] quota exhausted; progress saved.")
    finally:
        save_yt_state(st)
        write_seeds("wikidata_youtube", rows)


# ----------------------------------------------------------------------------
# GENERIC DATASET INGESTION (Kaggle / URLs)
# ----------------------------------------------------------------------------
HANDLE_PRIORITY = [re.compile(p, re.I) for p in (
    r"user.?name|handle", r"insta", r"account|profile.?name|channel.?info", r"url|link|profile")]
SKIP_COL = re.compile(r"pic|image|photo|img|avatar|thumb|post|following", re.I)
FOLLOW_COL = re.compile(r"follower", re.I)


def ingest_rows(rows, min_followers):
    """list[dict] -> {handle: row_info}. Uses a handle column if one exists, else scans for IG URLs."""
    if not rows:
        return {}
    cols = list(rows[0].keys())
    handle_col = None
    for rx in HANDLE_PRIORITY:
        handle_col = next((c for c in cols if rx.search(str(c)) and not SKIP_COL.search(str(c))), None)
        if handle_col:
            break
    follow_col = next((c for c in cols if FOLLOW_COL.search(str(c))), None)
    out = {}
    for row in rows:
        if handle_col:
            h = norm_handle(row.get(handle_col))
        else:
            h = next((norm_handle(m) for v in row.values() if isinstance(v, str)
                      for m in IG_URL.findall(v) if norm_handle(m)), None)
        if not h:
            continue
        f = parse_count(row.get(follow_col)) if follow_col else None
        if f is not None and min_followers and f < min_followers:
            continue
        out.setdefault(h, {"username": h, "followers_in_dataset": f if f is not None else ""})
    return out


def read_table(text):
    """CSV or JSON text -> list[dict]."""
    s = text.lstrip()
    if s[:1] in "[{":
        try:
            data = json.loads(s)
            if isinstance(data, dict):
                data = next((v for v in data.values() if isinstance(v, list)), [data])
            return [r for r in data if isinstance(r, dict)]
        except ValueError:
            pass
    try:
        return list(csv.DictReader(io.StringIO(text)))
    except csv.Error:
        return []


def read_file(path):
    for enc in ("utf-8-sig", "latin-1"):
        try:
            with open(path, encoding=enc) as f:
                return read_table(f.read())
        except UnicodeDecodeError:
            continue
    return []


def cmd_url(a):
    seeds = {}
    for url in a.urls:
        try:
            r = requests.get(url, timeout=60)
            r.raise_for_status()
        except requests.RequestException as e:
            print(f"[url] failed {url}: {e}")
            continue
        found = ingest_rows(read_table(r.content.decode("utf-8-sig", errors="ignore")), a.min_followers)
        print(f"[url] {url}: {len(found)} handles")
        seeds.update(found)
    write_seeds("url", list(seeds.values()))


def cmd_kaggle(a):
    try:
        from kaggle.api.kaggle_api_extended import KaggleApi
    except ImportError:
        sys.exit("pip install kaggle   (and put kaggle.json in ~/.kaggle/)")
    api = KaggleApi()
    api.authenticate()
    seen_refs, seeds = set(), {}
    for term in (a.search or KAGGLE_SEARCH_TERMS):
        res = api.dataset_list(search=term)
        items = list(getattr(res, "datasets", res))[:a.max_datasets]
        for d in items:
            ref = getattr(d, "ref", None) or str(d)
            if ref in seen_refs:
                continue
            seen_refs.add(ref)
            folder = os.path.join("kaggle_downloads", ref.replace("/", "__"))
            try:
                api.dataset_download_files(ref, path=folder, unzip=True, quiet=True)
            except Exception as e:  # noqa: BLE001 - network/auth/size errors vary
                print(f"[kaggle] skip {ref}: {e}")
                continue
            n = 0
            for root, _, files in os.walk(folder):
                for fn in files:
                    if fn.lower().endswith((".csv", ".json")):
                        found = ingest_rows(read_file(os.path.join(root, fn)), a.min_followers)
                        n += len(found)
                        seeds.update(found)
            print(f"[kaggle] {ref}: {n} handles")
    write_seeds("kaggle", list(seeds.values()))


# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    y = sub.add_parser("youtube")
    y.add_argument("--region", help="ISO country code, e.g. IN, US")
    y.add_argument("--min-subs", type=int, default=10000, help="skip channels smaller than this")
    y.add_argument("--max-subs", type=int, default=None)
    y.add_argument("--max-pages", type=int, default=3, help="result pages per query (50 channels each)")
    y.add_argument("--budget", type=int, default=DEFAULT_DAILY_UNITS)
    y.add_argument("--extra-query", action="append", help="add your own search term (repeatable)")
    y.add_argument("--reset", action="store_true", help="restart from the first query")
    y.set_defaults(fn=cmd_youtube)

    w = sub.add_parser("wikidata-youtube")
    w.add_argument("--min-subs", type=int, default=0)
    w.add_argument("--budget", type=int, default=DEFAULT_DAILY_UNITS)
    w.set_defaults(fn=cmd_wikidata_youtube)

    k = sub.add_parser("kaggle")
    k.add_argument("--search", action="append", help="custom Kaggle search term (repeatable)")
    k.add_argument("--max-datasets", type=int, default=10, help="datasets per search term")
    k.add_argument("--min-followers", type=int, default=20000)
    k.set_defaults(fn=cmd_kaggle)

    u = sub.add_parser("url")
    u.add_argument("urls", nargs="+")
    u.add_argument("--min-followers", type=int, default=20000)
    u.set_defaults(fn=cmd_url)

    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()