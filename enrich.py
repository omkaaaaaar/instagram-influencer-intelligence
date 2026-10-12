# Enriches influencers.csv with profile details from apify/instagram-profile-scraper.
#
#   pip install -U apify-client python-dotenv
#   python enrich.py
#
# Stage A (FREE): reuses data from your earlier Apify runs when those datasets still exist.
# Stage B (PAID): scrapes only the usernames that Stage A could not cover.
# Resume-safe: progress is stored in enrich_cache.json, and re-running never pays twice
# for a username already in the cache.
import os, re, json, csv, math, inspect
from collections import Counter
from datetime import datetime, timezone

# ------------------------------------------------------------------ settings
INPUT_CSV = "influencers.csv"            # needs a 'username' column (and optionally followers, niche)
OUTPUT_CSV = "influencers_enriched.csv"
CACHE = "enrich_cache.json"
ACTOR = "apify/instagram-profile-scraper"
PRICE_PER_PROFILE = 0.00217              # your quoted price; Apify's page lists $2.60/1k on the Free plan
BUDGET_USD = 6.0                         # hard stop for this token (covers 2,100 profiles even at $2.60/1k)
BATCH = 100
POSTS_N = 10                             # engagement/frequency use the most recent N posts
USE_PAST_RUNS = False                    # Stage A: reuse earlier runs' datasets (off: they belong to another account)
LIMIT = None                               # TRIAL: only process the first N usernames. Set to None for all
RETRY_MISSING = False                    # True = retry usernames previously marked missing
FREE_ONLY = False                        # True = only read old datasets (Stage A); NEVER start a paid run

# ------------------------------------------------------------------ category keywords
CATEGORIES = {
    "Tech": ["tech", "gadget", "smartphone", "android", "iphone", "laptop", "unboxing", "coding",
             "programming", "developer", "software", "python", "javascript", "dsa", "leetcode",
             "chatgpt", "machine learning", "data science", "cyber", "startup", "electronics",
             "technology", "pc build", "web dev", "artificial intelligence", "ai tools"],
    "Fashion": ["fashion", "style", "stylist", "outfit", "ootd", "clothing", "clothes", "streetwear",
                "thrift", "ethnic", "saree", "lehenga", "menswear", "womenswear", "designer",
                "boutique", "wardrobe", "lookbook", "grwm", "sneakers", "jewellery", "jewelry"],
    "Fitness": ["fitness", "gym", "workout", "bodybuilding", "yoga", "trainer", "personal trainer",
                "nutrition", "diet", "weight loss", "crossfit", "calisthenics", "running",
                "marathon", "health", "wellness", "protein", "athlete"],
    "Travel": ["travel", "traveller", "traveler", "wanderlust", "explorer", "backpack", "trekking",
               "trek", "solo trip", "nomad", "itinerary", "roadtrip", "road trip", "himalaya",
               "destination", "tourism", "hotel", "resort", "vacation", "ghumakkad"],
    "Lifestyle": ["lifestyle", "vlog", "vlogger", "blogger", "daily life", "day in my life",
                  "youtuber", "food", "foodie", "recipe", "beauty", "makeup", "skincare",
                  "home decor", "mom", "dad", "couple", "photographer", "photography",
                  "content creator", "creator"],
}
CSV_NICHE_TO_CATEGORY = {"tech": "Tech", "fashion": "Fashion", "travel": "Travel",
                         "photography": "Lifestyle", "vlog_lifestyle": "Lifestyle"}
CAT_PATTERNS = {c: re.compile("|".join(r"\b" + re.escape(k) for k in kws), re.I)
                for c, kws in CATEGORIES.items()}

# ------------------------------------------------------------------ contact / automation patterns
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
PHONE_IN_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
PHONE_INTL_RE = re.compile(r"(?<!\w)\+\d{1,3}[\s-]?\d[\d\s-]{7,12}\d")
CONTACT_HINT_RE = re.compile(r"\b(collabs?|collaborations?|business|enquir\w*|inquir\w*|promo\w*|"
                             r"dm for|contact|bookings?|pr)\b", re.I)
CONTACT_LINK_RE = re.compile(r"(wa\.me|whatsapp|t\.me|telegram|linktr\.ee|beacons\.ai|bio\.link|"
                             r"stan\.store|lnk\.bio|taplink)", re.I)
DM_FUNNEL_RE = re.compile(r"comment\s+[\"'“‘]?\w{2,15}[\"'”’]?\s*(?:and|to|&|below|for)?.{0,50}"
                          r"(?:dm|link|send|get|receive)|manychat|chatfuel|auto[\s-]?dm", re.I)
SCHEDULER_RE = re.compile(r"\b(hootsuite|buffer|planoly|later\.com|sprout\s?social|metricool|"
                          r"scheduled (?:via|with|using))\b", re.I)


# ------------------------------------------------------------------ helpers
def norm(u):
    return str(u).strip().lstrip("@").lower()


def parse_ts(ts):
    if not ts:
        return None
    try:
        if isinstance(ts, (int, float)):
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except Exception:
        return None


def field(obj, camel, snake):
    """apify-client v1 returns dicts, v2 returns model objects."""
    if isinstance(obj, dict):
        return obj.get(camel)
    return getattr(obj, snake, None)


def dataset_id_of(run):
    if isinstance(run, dict):
        return run["defaultDatasetId"]
    return getattr(run, "default_dataset_id", None) or getattr(run, "defaultDatasetId")


def compact(it, scraped_at):
    """Keep only what we need (raw items are huge: relatedProfiles, images, etc.)."""
    posts = []
    for p in it.get("latestPosts") or []:
        posts.append({
            "ts": p.get("timestamp"), "likes": p.get("likesCount"),
            "comments": p.get("commentsCount"), "type": p.get("type"),
            "hashtags": p.get("hashtags") or [], "pinned": bool(p.get("isPinned")),
            "caption": (p.get("caption") or "")[:400],
            "comments_off": bool(p.get("isCommentsDisabled")),
        })
    urls = [x.get("url") for x in (it.get("externalUrls") or []) if isinstance(x, dict) and x.get("url")]
    if it.get("externalUrl") and it["externalUrl"] not in urls:
        urls.insert(0, it["externalUrl"])
    return {
        "status": "private" if it.get("private") else "ok",
        "username": norm(it.get("username") or ""), "fullName": it.get("fullName"),
        "biography": it.get("biography") or "", "followers": it.get("followersCount"),
        "following": it.get("followsCount"), "postsCount": it.get("postsCount"),
        "verified": bool(it.get("verified")), "business": bool(it.get("isBusinessAccount")),
        "businessCategory": it.get("businessCategoryName"), "urls": urls,
        "emails": [it.get(k) for k in ("businessEmail", "publicEmail", "public_email", "email") if it.get(k)],
        "phones": [it.get(k) for k in ("businessPhoneNumber", "contactPhoneNumber",
                                         "publicPhoneNumber", "phone") if it.get(k)],
        "posts": posts, "scraped_at": scraped_at,
    }


# ------------------------------------------------------------------ metrics
def recent_posts(rec):
    posts = [p for p in rec.get("posts", []) if parse_ts(p.get("ts"))]
    posts.sort(key=lambda p: parse_ts(p["ts"]), reverse=True)
    return posts[:POSTS_N]


def engagement_rate(rec, posts):
    f = rec.get("followers") or 0
    vals = [(p["likes"] + (p.get("comments") or 0)) / f
            for p in posts if f > 0 and p.get("likes") is not None and p["likes"] >= 0]
    return (sum(vals) / len(vals)) if vals else None


def posting_frequency(posts):
    if len(posts) < 2:
        return None
    newest, oldest = parse_ts(posts[0]["ts"]), parse_ts(posts[-1]["ts"])
    span_days = max((newest - oldest).total_seconds() / 86400, 1.0)
    return (len(posts) - 1) / span_days * 30.44


def days_since_last(posts, rec):
    if not posts:
        return None
    ref = parse_ts(rec.get("scraped_at")) or datetime.now(timezone.utc)
    return max((ref - parse_ts(posts[0]["ts"])).days, 0)


def categorize(rec, posts, csv_niche):
    scores = Counter()
    bio = f"{rec.get('biography', '')} {rec.get('businessCategory') or ''} {rec.get('fullName') or ''}"
    tags = " ".join(h for p in posts for h in p["hashtags"])
    caps = " ".join(p["caption"] for p in posts)
    for cat, pat in CAT_PATTERNS.items():
        scores[cat] = 3 * len(pat.findall(bio)) + 2 * len(pat.findall(tags)) + len(pat.findall(caps))
    ranked = [c for c, s in scores.most_common() if s > 0]
    if ranked:
        return ranked[0], ranked[:3]
    fallback = CSV_NICHE_TO_CATEGORY.get((csv_niche or "").lower(), "Other")
    return fallback, ([fallback] if fallback != "Other" else [])


def top_hashtags(posts, k=10):
    c = Counter()
    for p in posts:
        for h in p["hashtags"]:
            h = re.sub(r"[^\w]+$", "", str(h)).lower()
            if h:
                c[h] += 1
    return [f"#{h}" for h, _ in c.most_common(k)]


def contact_info(rec):
    bio = rec.get("biography", "")
    emails = list(dict.fromkeys(rec.get("emails", []) + EMAIL_RE.findall(bio)))
    phones = [str(p) for p in rec.get("phones", [])]
    phones += [m.strip() for m in PHONE_IN_RE.findall(bio)] + [m.strip() for m in PHONE_INTL_RE.findall(bio)]
    phones = list(dict.fromkeys(phones))
    urls = rec.get("urls", [])
    website = urls[0] if urls else ""
    links = [u for u in urls if CONTACT_LINK_RE.search(u)]
    hint = "bio mentions collab/business contact" if CONTACT_HINT_RE.search(bio) else ""
    return emails, phones, website, links, hint


def automation(rec, posts):
    if len(posts) < 3:
        return "Unknown", ["fewer than 3 recent posts to judge"]
    signals = []
    funnel = sum(1 for p in posts if DM_FUNNEL_RE.search(p["caption"])) + (1 if DM_FUNNEL_RE.search(rec.get("biography", "")) else 0)
    if funnel:
        signals.append(f"comment-to-get-DM style wording in {funnel} place(s) (typical of DM-automation tools)")
    text = rec.get("biography", "") + " " + " ".join(p["caption"] for p in posts)
    if SCHEDULER_RE.search(text):
        signals.append("mentions a scheduling tool")
    if len(posts) >= 6:
        mins = [parse_ts(p["ts"]).hour * 60 + parse_ts(p["ts"]).minute for p in posts]
        center = sorted(mins)[len(mins) // 2]
        devs = [((m - center + 720) % 1440) - 720 for m in mins]
        if max(devs) - min(devs) <= 30:
            signals.append("posts at almost the same time of day (possible scheduler)")
    if funnel >= 2 or any("scheduling tool" in s for s in signals):
        return "High", signals
    if signals:
        return "Medium", signals
    return "Low", ["no automation signals found"]


PAGE_BIZ_RE = re.compile(r"(media|news|company|brand|shop|store|retail|product|service|website|magazine|"
                         r"community|organi[sz]ation|education|school|college|restaurant|app|software|"
                         r"entertainment|studio|agency|publisher)", re.I)
PAGE_TEXT_RE = re.compile(r"\b(official page|official|memes?|news|community|magazine|network|media|"
                          r"daily|updates|facts|quotes|store|shop|brand|pvt\.? ?ltd|ltd|agency|"
                          r"studios?|reviews page|fan ?page|page)\b", re.I)


def account_type(rec):
    """Heuristic: 'Page' for brands/media/community pages, else 'Influencer'."""
    biz = rec.get("businessCategory") or ""
    if biz and re.search(r"personal|digital creator|public figure|blogger|artist|musician|"
                         r"influencer|creator|athlete|actor|writer|photographer|video creator", biz, re.I):
        return "Influencer"
    if biz and PAGE_BIZ_RE.search(biz):
        return "Page"
    ident = f"{rec.get('fullName') or ''} {rec.get('username') or ''} {rec.get('biography') or ''}"
    return "Page" if PAGE_TEXT_RE.search(ident) else "Influencer"


def influence_score(followers, er, ppm, verified):
    fs = min(max((math.log10(max(followers or 1, 1)) - 4) / 2, 0), 1)   # 10k -> 0, 1M -> 1
    es = min((er or 0) / 0.06, 1)                                       # 6% treated as excellent
    cs = min((ppm or 0) / 12, 1)                                        # 12 posts/month = consistent
    return round(min(100 * (0.4 * fs + 0.4 * es + 0.2 * cs) + (3 if verified else 0), 100), 1)


def build_row(rec, csv_niche, total_followers):
    u = rec["username"]
    row = {"instagram_handle": f"@{u}", "name": rec.get("fullName") or "",
           "profile_url": f"https://www.instagram.com/{u}/", "status": rec["status"]}
    if rec["status"] != "ok" and rec["status"] != "private":
        row["notes"] = "profile not returned (deleted, renamed or blocked)"
        return row
    posts = recent_posts(rec)
    f = rec.get("followers") or 0
    er, ppm = engagement_rate(rec, posts), posting_frequency(posts)
    cat, themes = categorize(rec, posts, csv_niche)
    emails, phones, website, links, hint = contact_info(rec)
    auto, signals = automation(rec, posts)
    dsl = days_since_last(posts, rec)

    notes = []
    if rec["status"] == "private":
        notes.append("private account: no post data")
    if rec.get("verified"):
        notes.append("verified")
    if rec.get("business"):
        notes.append(f"business account ({rec.get('businessCategory') or 'no category'})")
    if posts and all(p.get("likes") in (None, -1) for p in posts):
        notes.append("likes hidden on recent posts: engagement unavailable")
    if dsl is not None and dsl > 90:
        notes.append(f"inactive: last post {dsl} days before scrape")
    if er is not None and er < 0.01:
        notes.append("low engagement (<1%)")
    if er is not None and er > 0.06:
        notes.append("high engagement (>6%)")
    if sum(1 for p in posts if p.get("comments_off")):
        notes.append("comments disabled on some posts")
    if rec.get("following") and f:
        notes.append(f"followers/following ratio {f / max(rec['following'], 1):.1f}")
    if len(posts) < POSTS_N and rec["status"] == "ok":
        notes.append(f"only {len(posts)} recent posts available")

    row.update({
        "followers": f, "account_type": account_type(rec), "category": cat,
        "engagement_rate_pct": round(er * 100, 2) if er is not None else "",
        "influence_score": influence_score(f, er, ppm, rec.get("verified")),
        "share_of_dataset_followers_pct": round(100 * f / total_followers, 4) if total_followers else "",
        "contact_email": "; ".join(emails), "contact_phone": "; ".join(phones),
        "website": website, "contact_links": "; ".join(links),
        "contact_hint": hint, "has_contact": "Yes" if (emails or phones or links) else "No",
        "posting_per_month": round(ppm, 1) if ppm is not None else "",
        "days_since_last_post": dsl if dsl is not None else "",
        "top_hashtags": " ".join(top_hashtags(posts)), "content_themes": ", ".join(themes),
        "automation_likelihood": auto, "automation_signals": "; ".join(signals),
        "posts_analyzed": len(posts), "notes": "; ".join(notes),
        "bio": rec.get("biography", "").replace("\n", " "),
    })
    return row


COLUMNS = ["instagram_handle", "name", "profile_url", "followers", "account_type", "category",
           "engagement_rate_pct",
           "influence_score", "share_of_dataset_followers_pct", "contact_email", "contact_phone",
           "website", "contact_links", "contact_hint", "has_contact", "posting_per_month",
           "days_since_last_post", "top_hashtags", "content_themes", "automation_likelihood",
           "automation_signals", "posts_analyzed", "notes", "bio", "status"]


# ------------------------------------------------------------------ io
def read_targets():
    # utf-8-sig strips the invisible BOM that Excel adds; header names are also cleaned
    with open(INPUT_CSV, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        reader.fieldnames = [(h or "").replace("\ufeff", "").strip().lower() for h in reader.fieldnames]
        rows = list(reader)
    if not rows:
        raise SystemExit(f"{INPUT_CSV} has no data rows.")
    name_col = next((c for c in rows[0] if c in ("username", "instagram_handle", "handle")), None)
    if not name_col:
        raise SystemExit(f"No username column in {INPUT_CSV}. Columns: {list(rows[0])}")
    targets, niche = [], {}
    for r in rows:
        u = norm(r[name_col] or "")
        if u and u not in niche:
            targets.append(u)
            niche[u] = r.get("niche", "")
    return targets, niche


def load_cache():
    if os.path.exists(CACHE):
        with open(CACHE, encoding="utf-8") as f:
            return json.load(f)
    return {"profiles": {}, "spent": {}}


def save_cache(cache):
    tmp = CACHE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f)
    os.replace(tmp, CACHE)


def export(cache, targets, niche):
    recs = [cache["profiles"][u] for u in targets if u in cache["profiles"]]
    total = sum((r.get("followers") or 0) for r in recs if r.get("status") in ("ok", "private"))
    rows = [build_row(r, niche.get(r["username"], ""), total) for r in recs]
    rows.sort(key=lambda r: -(r.get("followers") or 0))
    with open(OUTPUT_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    ok = sum(1 for r in rows if r["status"] == "ok")
    print(f"Wrote {len(rows)} rows to {OUTPUT_CSV} ({ok} fully scraped, "
          f"{len(targets) - len(recs)} usernames still pending).")


# ------------------------------------------------------------------ main
def main():
    from dotenv import load_dotenv
    from apify_client import ApifyClient

    load_dotenv()
    token = os.getenv("APIFY_TOKEN")
    if not token:
        raise SystemExit("APIFY_TOKEN not found in .env")
    token_id = token[-6:]
    client = ApifyClient(token)

    targets, niche = read_targets()
    if LIMIT:
        targets = targets[:LIMIT]
        print(f"LIMIT is set: processing only the first {len(targets)} usernames (trial mode).")
    cache = load_cache()
    prof = cache["profiles"]
    if RETRY_MISSING:
        for u in [u for u, r in prof.items() if r.get("status") == "missing"]:
            del prof[u]
    print(f"{len(targets)} usernames in {INPUT_CSV}; {sum(1 for u in targets if u in prof)} already cached.")

    try:
        # ---- Stage A: free reuse of earlier runs ----
        if USE_PAST_RUNS:
            wanted = set(u for u in targets if u not in prof)
            if wanted:
                try:
                    page = client.actor(ACTOR).runs().list(limit=1000, desc=True)
                    runs = page.items if hasattr(page, "items") else page["items"]
                    reused = 0
                    for r in runs:
                        if "SUCCEEDED" not in str(field(r, "status", "status")).upper():
                            continue
                        ds = field(r, "defaultDatasetId", "default_dataset_id")
                        fin = field(r, "finishedAt", "finished_at")
                        stamp = fin.isoformat() if hasattr(fin, "isoformat") else (str(fin) if fin else None)
                        if not ds:
                            continue
                        try:
                            for it in client.dataset(ds).iterate_items():
                                u = norm(it.get("username") or "")
                                if u in wanted and u not in prof and "latestPosts" in it and not it.get("error"):
                                    prof[u] = compact(it, stamp)
                                    reused += 1
                        except Exception as e:
                            print(f"  could not read dataset {ds}: {e}")
                    print(f"Stage A: reused {reused} profiles from earlier runs (no cost).")
                    save_cache(cache)
                except Exception as e:
                    print(f"Stage A skipped ({e}).")

        # ---- Stage B: paid scrape for the rest ----
        spent = cache["spent"].get(token_id, 0.0)
        debug_done = False
        todo = [u for u in targets if u not in prof]
        if FREE_ONLY:
            print(f"FREE_ONLY is on: skipping paid scraping. {len(todo)} usernames still need data.")
            todo = []
        print(f"Stage B: {len(todo)} usernames need scraping "
              f"(~${len(todo) * PRICE_PER_PROFILE:.2f} at ${PRICE_PER_PROFILE * 1000:.2f}/1k).")
        while todo:
            batch = todo[:BATCH]
            cost = len(batch) * PRICE_PER_PROFILE
            if spent + cost > BUDGET_USD:
                print(f"Budget guard hit at ~${spent:.2f} for this token. Stopping. "
                      f"Switch token in .env or raise BUDGET_USD, then re-run.")
                break
            actor_client = client.actor(ACTOR)
            params = inspect.signature(actor_client.call).parameters
            kwargs = {"run_input": {"usernames": batch}}
            if "max_total_charge_usd" in params:
                kwargs["max_total_charge_usd"] = round(cost * 1.3, 4)
            if "logger" in params:
                kwargs["logger"] = None
            try:
                run = actor_client.call(**kwargs)
                items = list(client.dataset(dataset_id_of(run)).iterate_items())
            except Exception as e:
                print(f"Apify call failed: {e}\nNothing was marked done. Re-run to retry.")
                break
            if not items:
                print("Run returned no items; not marking anything as done. Check Apify Console.")
                break
            if not debug_done:
                debug_done = True
                smp = items[0]
                print(f"First item check: username={smp.get('username')!r}, "
                      f"followersCount={smp.get('followersCount')}, "
                      f"latestPosts={len(smp.get('latestPosts') or [])} posts, "
                      f"bio={'yes' if smp.get('biography') else 'no'}")
            if not any("latestPosts" in it for it in items):
                print("WARNING: no 'latestPosts' in output. Fields:", sorted(items[0].keys()))
                break

            stamp = datetime.now(timezone.utc).isoformat()
            returned = set()
            for it in items:
                u = norm(it.get("username") or "")
                if u and not it.get("error"):
                    prof[u] = compact(it, stamp)
                    returned.add(u)
            for u in batch:
                if u not in returned:
                    prof[u] = {"status": "missing", "username": u, "scraped_at": stamp}
            spent += len(items) * PRICE_PER_PROFILE
            cache["spent"][token_id] = spent
            save_cache(cache)
            todo = [u for u in targets if u not in prof]
            print(f"scraped {len(returned)}/{len(batch)} | remaining {len(todo)} | spent≈${spent:.2f}")
    finally:
        save_cache(cache)
        export(cache, targets, niche)


if __name__ == "__main__":
    main()