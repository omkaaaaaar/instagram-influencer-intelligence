import requests, time, csv

URL = "https://query.wikidata.org/sparql"
HEADERS = {"User-Agent": "influencer-discovery/1.0 (you@example.com)",
           "Accept": "application/sparql-results+json"}
MIN_FOLLOWERS = 20000

# People categories (occupation QIDs) - verify/adjust with find_qid() below
# PEOPLE = {
#     "influencer/blogger": ["Q4263842", "Q17125263"],   # blogger, YouTuber
#     "actor":              ["Q33999"],
#     "athlete":            ["Q2066131", "Q937857", "Q12299841", "Q3665646"],  # athlete, footballer, cricketer, basketball
#     "businessperson":     ["Q43845", "Q131524"],       # businessperson, entrepreneur
#     "model":              ["Q4610556"],
#     "musician":           ["Q177220", "Q2252262"],     # singer, rapper
# }

# # Organization categories (class QIDs, subclasses are included automatically)
# ORGS = {
#     "company":  ["Q783794"],   # company
#     "brand":    ["Q431289"],   # brand
#     # add e.g. clothing brand / fashion label / tech company QIDs here
# }

PEOPLE = {
    "influencer": ["Q4263842", "Q17125263"],  # blogger, YouTuber
    # add more after checking with find_qid(), e.g. "vlogger", "social media personality", "internet celebrity"
}
ORGS = {}  # no companies or brands

def run(query, retries=4):
    for i in range(retries):
        r = requests.get(URL, params={"query": query}, headers=HEADERS, timeout=90)
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(10 * (i + 1))
            continue
        r.raise_for_status()
        return r.json()["results"]["bindings"]
    return []

def people_query(qid, limit, offset):
    return f"""
    SELECT ?item ?itemLabel ?ig (MAX(?f) AS ?followers) WHERE {{
      ?item wdt:P31 wd:Q5; wdt:P106 wd:{qid}.
      ?item p:P2003 ?st.
      ?st ps:P2003 ?ig; pq:P3744 ?f.
      FILTER(?f >= {MIN_FOLLOWERS})
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
    }} GROUP BY ?item ?itemLabel ?ig
    ORDER BY DESC(?followers) LIMIT {limit} OFFSET {offset}
    """

def org_query(qid, limit, offset):
    return f"""
    SELECT ?item ?itemLabel ?ig (MAX(?f) AS ?followers) WHERE {{
      ?item wdt:P31/wdt:P279* wd:{qid}.
      ?item p:P2003 ?st.
      ?st ps:P2003 ?ig; pq:P3744 ?f.
      FILTER(?f >= {MIN_FOLLOWERS})
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
    }} GROUP BY ?item ?itemLabel ?ig
    ORDER BY DESC(?followers) LIMIT {limit} OFFSET {offset}
    """

def collect(groups, builder, accounts):
    for category, qids in groups.items():
        for qid in qids:
            offset = 0
            category_start_count = len(accounts)

            while True:
                print(
                    f"\n🔎 Fetching: {category} | QID: {qid} | "
                    f"Offset: {offset} | Current total: {len(accounts)}",
                    flush=True
                )

                rows = run(builder(qid, 500, offset))

                if not rows:
                    print(
                        f"   └─ No more results for {category} / {qid}",
                        flush=True
                    )
                    break

                added_this_batch = 0

                for row in rows:
                    u = row["ig"]["value"].lower().strip()

                    if u not in accounts:
                        accounts[u] = {
                            "username": u,
                            "name": row["itemLabel"]["value"],
                            "category": category,
                            "followers": int(float(row["followers"]["value"])),
                        }

                        added_this_batch += 1

                        # LIVE COUNT
                        print(
                            f"\r🚀 Accounts collected: {len(accounts):,} "
                            f"| +{added_this_batch} this batch "
                            f"| {category} "
                            f"| {u[:30]:<30}",
                            end="",
                            flush=True
                        )

                print(
                    f"\n   ✅ Batch complete: {len(rows)} rows | "
                    f"+{added_this_batch} new accounts | "
                    f"Total: {len(accounts):,}",
                    flush=True
                )

                offset += 500

                print(
                    f"   ⏳ Waiting 2s before next request...",
                    flush=True
                )

                time.sleep(2)

            category_added = len(accounts) - category_start_count

            print(
                f"\n📊 Finished {category} / {qid} "
                f"| Added: {category_added:,} "
                f"| Grand total: {len(accounts):,}\n",
                flush=True
            )

def find_qid(term):
    """Helper: look up Wikidata IDs by name, e.g. find_qid('cricketer')"""
    r = requests.get("https://www.wikidata.org/w/api.php", params={
        "action": "wbsearchentities", "search": term, "language": "en",
        "format": "json", "limit": 5}, headers=HEADERS, timeout=30)
    for x in r.json()["search"]:
        print(x["id"], "-", x.get("label"), "-", x.get("description"))

if __name__ == "__main__":
    accounts = {}
    collect(PEOPLE, people_query, accounts)
    collect(ORGS, org_query, accounts)

    with open("seed_accounts.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["username", "name", "category", "followers"])
        w.writeheader()
        w.writerows(sorted(accounts.values(), key=lambda a: -a["followers"]))
    print(f"Saved {len(accounts)} accounts with {MIN_FOLLOWERS}+ followers")