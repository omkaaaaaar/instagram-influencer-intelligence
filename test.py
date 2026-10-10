# pip install -U apify-client python-dotenv
import os, json, csv, re, inspect
from dotenv import load_dotenv
from apify_client import ApifyClient

load_dotenv()                                # reads .env from the folder you run the script in
TOKEN = os.getenv("APIFY_TOKEN")
if not TOKEN:
    raise SystemExit("APIFY_TOKEN not found. Check your .env file (APIFY_TOKEN=your_token, no quotes/spaces).")
TOKEN_ID = TOKEN[-6:]

ACTOR = "apify/instagram-profile-scraper"
PRICE_PER_PROFILE = 0.0016                   # confirm in Apify billing after a test run
BUDGET_USD = 9.0                             # per account/token
TARGET = 3500
MIN_FOLLOWERS, MAX_FOLLOWERS = 10_000, 1_000_000
BATCH = 100                                  # profiles per Apify run
STATE = "state.json"
OUT_CSV = "influencers.csv"
STRICT_NICHE = False         # False = expand (snowball) from EVERY account, any niche
KEEP_OFF_NICHE = True        # keep every public account in the follower range, any niche
CHECK_AFTER_LOOKUPS = 300    # auto-stop check: after this many lookups...
MIN_PROJECTED = 1500         # ...stop if projected total at budget is below this (set 0 to disable)
PER_NICHE_CAP = None        # no per-niche cap

ENABLED = ["tech", "fashion", "travel", "photography", "vlog_lifestyle"]

NICHES = {
    "tech": [
        "tech", "gadget", "smartphone", "android", "iphone", "laptop", "unbox",
        "coding", "programming", "developer", "software", "python", "dsa",
        "leetcode", "chatgpt", "machine learning", "data science", "cyber",
        "startup", "electronics", "technology",
    ],
    "fashion": [
        "fashion", "style", "stylist", "outfit", "ootd", "clothing", "clothes",
        "streetwear", "thrift", "ethnic", "saree", "lehenga", "menswear",
        "womenswear", "designer", "boutique", "wardrobe", "lookbook", "grwm",
    ],
    "travel": [
        "travel", "traveller", "traveler", "wanderlust", "explorer", "backpack",
        "trekking", "trek", "solo trip", "nomad", "itinerary", "ghumakkad",
        "roadtrip", "road trip", "himalaya", "destination", "tourism",
    ],
    "photography": [
        "photographer", "photography", "photo", "lens", "canon", "nikon", "sony alpha",
        "portrait", "wedding photo", "cinematograph", "videographer", "mobile photography",
        "lightroom", "street photo", "wildlife",
    ],
    "vlog_lifestyle": [
        "vlog", "vlogger", "blogger", "content creator", "creator", "lifestyle",
        "daily life", "day in my life", "youtuber", "influencer", "food blog",
        "foodie", "fitness", "home decor", "beauty", "makeup", "skincare",
    ],
}

# Seeds from memory: dead handles are simply skipped. Replace with verified mid-size creators if needed.
SEEDS = {
    "tech": ["tech._snack", "technicalguruji", "trakintech", "techburner",
             "geekyranjit", "codewithharry", "apnacollegeofficial", "shradhakhapra"],
    "fashion": ["komalpandeyofficial", "masoomminawala", "aashnashroff",
                "diipakhosla", "kritikakhurana", "thatbohogirl", "styledbyaakriti"],
    "travel": ["kamiyajani", "curlytales", "nomadic_samuel", "thewanderingdave",
               "indiapictures", "travelwithsami", "the_roaming_soul"],
    "photography": ["humansofbombay", "indiaphotographyclub", "streetphotographyindia",
                    "shotonmobileindia", "weddingsutra", "wedding_photography_india"],
    "vlog_lifestyle": ["souravjoshivlogs", "mostlysane", "kushakapila",
                       "ranveerallahbadia", "thesmartindianwoman", "lifestyle_with_dhara"],
}

patterns = {n: re.compile("|".join(r"\b" + re.escape(k) for k in NICHES[n]), re.I)
            for n in ENABLED}


# ONE-TIME: paste the run ID of your finished test run so its 10 profiles aren't paid for again.
# The script clears it after use. Set to None afterwards (or leave: it's only used once per execution).
REUSE_RUN_ID = None


def dataset_id_of(run):
    """apify-client v1 returns a dict, v2 returns a Run object."""
    if isinstance(run, dict):
        return run["defaultDatasetId"]
    return getattr(run, "default_dataset_id", None) or getattr(run, "defaultDatasetId")


def norm(u):
    return str(u).strip().lstrip("@").lower()


def classify(it):
    text = " ".join(str(it.get(k) or "") for k in
                    ("biography", "fullName", "businessCategoryName", "username"))
    hits = {n: len(p.findall(text)) for n, p in patterns.items()}
    best = max(hits, key=hits.get)
    return best if hits[best] > 0 else None


# ---------------- state (resume-safe) ----------------
if os.path.exists(STATE):
    with open(STATE, encoding="utf-8") as f:
        s = json.load(f)
    queue, seen = s["queue"], set(s["seen"])
    # "profiles" stores EVERY public profile ever looked up (any size), so changing the
    # follower range later never loses data: results are just a filtered view of it.
    profiles = s.get("profiles", {})
    for u, v in s.get("results", {}).items():          # migrate older state files
        profiles.setdefault(u, v)
    results = {u: v for u, v in profiles.items() if MIN_FOLLOWERS <= v["followers"] < MAX_FOLLOWERS}
    print(f"Loaded {len(profiles)} stored profiles, {len(results)} in range "
          f"{MIN_FOLLOWERS:,}-{MAX_FOLLOWERS:,}.")
    total_spent = s.get("total_spent", 0.0)
    if s.get("token_id") == TOKEN_ID:
        spent = s.get("spent", 0.0)
    else:
        spent = 0.0
        print("New API token detected: per-account budget counter reset to $0.")
else:
    queue = list(dict.fromkeys(norm(u) for n in ENABLED for u in SEEDS.get(n, [])))
    seen, results, profiles, spent, total_spent = set(queue), {}, {}, 0.0, 0.0


def save():
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"queue": queue, "seen": list(seen), "results": results, "profiles": profiles,
                   "spent": spent, "total_spent": total_spent, "token_id": TOKEN_ID}, f)
    os.replace(tmp, STATE)          # atomic: state file can't be left half-written


def write_csv():
    with open(OUT_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["username", "followers", "niche"])
        for u, v in sorted(results.items(), key=lambda x: -x[1]["followers"])[:TARGET]:
            w.writerow([u, v["followers"], v["niche"]])
    print(f"Saved {min(len(results), TARGET)} rows to {OUT_CSV}")


def niche_count(n):
    return sum(1 for v in results.values() if v["niche"] == n)


def is_capped(niche):
    return bool(niche and PER_NICHE_CAP is not None and niche_count(niche) >= PER_NICHE_CAP)


# ---------------- main loop ----------------
client = ApifyClient(TOKEN)
warned_no_cap = False
rej = {"private": 0, "too_big": 0, "too_small": 0, "off_niche": 0, "niche_cap": 0}
try:
    while queue and len(results) < TARGET:
        batch = queue[:BATCH]
        batch_cost = len(batch) * PRICE_PER_PROFILE
        if spent + batch_cost > BUDGET_USD:
            print(f"Budget guard hit at ~${spent:.2f}. Stopping.")
            break

        try:
            if REUSE_RUN_ID:
                # reuse an already-paid run instead of paying for the same batch twice
                run = client.run(REUSE_RUN_ID).get()
                print(f"Reusing existing run {REUSE_RUN_ID} (no new charge).")
                REUSE_RUN_ID = None
            else:
                actor_client = client.actor(ACTOR)
                params = inspect.signature(actor_client.call).parameters
                kwargs = {"run_input": {"usernames": batch}}
                if "max_total_charge_usd" in params:
                    kwargs["max_total_charge_usd"] = batch_cost + 0.05   # hard cap enforced by Apify
                elif not warned_no_cap:
                    print("NOTE: this apify-client has no max_total_charge_usd; relying on the script's budget guard only.")
                    warned_no_cap = True
                if "logger" in params:
                    kwargs["logger"] = None                              # silence the live log spam
                run = actor_client.call(**kwargs)
            items = list(client.dataset(dataset_id_of(run)).iterate_items())
        except Exception as e:
            print(f"Apify call failed: {e}\nNothing was removed from the queue. Re-run to retry.")
            break

        # sanity check: wrong field names would waste the whole budget
        if items and not any(it.get("followersCount") is not None for it in items):
            print("WARNING: no 'followersCount' in output. Fields available:",
                  sorted(items[0].keys()))
            print("Fix the field names in the script before continuing.")
            break

        queue = queue[BATCH:]                      # only drop the batch after a successful call
        cost = len(items) * PRICE_PER_PROFILE
        spent += cost
        total_spent += cost

        for it in items:
            uname, fc = it.get("username"), it.get("followersCount")
            if not uname or fc is None:
                continue
            uname = norm(uname)
            niche = classify(it)
            on_niche = niche is not None or not STRICT_NICHE

            if not it.get("private"):
                profiles[uname] = {"followers": fc, "niche": niche or "other"}

            if it.get("private"):
                rej["private"] += 1
            elif fc >= MAX_FOLLOWERS:
                rej["too_big"] += 1
            elif fc < MIN_FOLLOWERS:
                rej["too_small"] += 1
            elif niche is None and not KEEP_OFF_NICHE:
                rej["off_niche"] += 1
            elif is_capped(niche):
                rej["niche_cap"] += 1
            else:
                results[uname] = {"followers": fc, "niche": niche or "other"}

            # only snowball from on-niche accounts whose niche still has room
            if on_niche and not is_capped(niche):
                for rp in it.get("relatedProfiles") or []:
                    ru = rp.get("username")
                    if ru:
                        ru = norm(ru)
                        if ru not in seen:
                            seen.add(ru)
                            queue.append(ru)

        save()

        lookups = max(total_spent / PRICE_PER_PROFILE, 1)
        rate = len(results) / lookups
        print(f"got {len(items)}/{len(batch)} profiles | results={len(results)} "
              f"queue={len(queue)} spent≈${spent:.2f} | "
              f"hit rate {rate:.0%}, projected at budget ≈ {int(BUDGET_USD / PRICE_PER_PROFILE * rate)} "
              f"| {{{', '.join(f'{n}:{niche_count(n)}' for n in ENABLED)}, other:{niche_count('other')}}}")
        print(f"   rejected so far: {rej}")

        if (MIN_PROJECTED and total_spent / PRICE_PER_PROFILE >= CHECK_AFTER_LOOKUPS
                and BUDGET_USD / PRICE_PER_PROFILE * rate < MIN_PROJECTED):
            print(f"AUTO-STOP: projected only ~{int(BUDGET_USD / PRICE_PER_PROFILE * rate)} results at this hit rate. "
                  "Look at the 'rejected so far' counts, fix the cause, then re-run (progress is saved). "
                  "Set MIN_PROJECTED = 0 to disable this check.")
            break

    if not queue and len(results) < TARGET:
        print("Queue is empty before reaching target. Add more seeds or set STRICT_NICHE=False.")
finally:
    save()
    write_csv()      # always writes the CSV, even after Ctrl+C or an error