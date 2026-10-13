# Cleans influencers_enriched.csv and writes the final deliverable files.
#
#   pip install pandas openpyxl
#   python clean.py
#
# Outputs:
#   influencers_cleaned.csv   final table, all columns filled
#   influencers_cleaned.xlsx  same table, formatted for Excel
#   removed_rows.csv          every row that was dropped, with the reason
#   cleaning_summary.txt      the numbers to quote in the Week 2 report
import re
import pandas as pd

INPUT = "influencers_enriched.csv"
MIN_FOLLOWERS, MAX_FOLLOWERS = 10_000, 1_000_000
ENGAGEMENT_OUTLIER_PCT = 30          # flagged, not removed
DROP_OTHER_CATEGORY = False          # True = drop accounts that matched none of the 5 categories

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
NOT_PUBLIC = "Not publicly available"

log = []
removed = []


def note(msg):
    log.append(msg)
    print(msg)


def drop(df, mask, reason):
    gone = df[mask].copy()
    if len(gone):
        gone["removal_reason"] = reason
        removed.append(gone)
    note(f"{reason}: removed {len(gone)}")
    return df[~mask].copy()


df = pd.read_csv(INPUT, encoding="utf-8-sig", dtype=str, keep_default_na=False)
df.columns = [c.strip() for c in df.columns]
note(f"Rows loaded: {len(df)}")
raw_rows = len(df)

# ---- 1. basic text cleanup ----
for col in df.columns:
    df[col] = (df[col].astype(str)
               .str.replace(r"[\r\n\t]+", " ", regex=True)
               .str.replace(r"\s{2,}", " ", regex=True)
               .str.strip())
df["instagram_handle"] = "@" + df["instagram_handle"].str.lstrip("@").str.lower()

# ---- 2. numeric columns ----
num_cols = ["followers", "engagement_rate_pct", "influence_score", "share_of_dataset_followers_pct",
            "posting_per_month", "days_since_last_post", "posts_analyzed"]
for c in num_cols:
    df[c] = pd.to_numeric(df[c], errors="coerce")

# ---- 3. duplicates ----
df = df.sort_values("posts_analyzed", ascending=False, na_position="last")
dups = df.duplicated("instagram_handle", keep="first")
df = drop(df, dups, "Duplicate handle")

# ---- 4. rows that cannot be used ----
df = drop(df, df["status"].str.lower() != "ok", "Profile private, missing or not returned")
df = drop(df, df["followers"].isna(), "No follower count")
df = drop(df, (df["followers"] < MIN_FOLLOWERS) | (df["followers"] >= MAX_FOLLOWERS),
          f"Followers outside {MIN_FOLLOWERS:,} to {MAX_FOLLOWERS:,} at scrape time")
df = drop(df, df["posts_analyzed"].fillna(0) < 1, "No recent posts available")
if DROP_OTHER_CATEGORY:
    df = drop(df, df["category"] == "Other", "Did not match any of the five categories")

# ---- 5. engagement rate ----
df["engagement_imputed"] = "No"
missing_er = df["engagement_rate_pct"].isna()
cat_median = df.groupby("category")["engagement_rate_pct"].transform("median")
overall_median = df["engagement_rate_pct"].median()
fill = cat_median.fillna(overall_median)
df.loc[missing_er, "engagement_rate_pct"] = fill[missing_er]
df.loc[missing_er, "engagement_imputed"] = "Yes (likes hidden, category median used)"
df["engagement_outlier"] = (df["engagement_rate_pct"] > ENGAGEMENT_OUTLIER_PCT).map({True: "Yes", False: "No"})
note(f"Engagement rate filled with category median: {int(missing_er.sum())}")
note(f"Engagement outliers flagged (> {ENGAGEMENT_OUTLIER_PCT}%): {int((df['engagement_outlier'] == 'Yes').sum())}")

# ---- 6. posting frequency and activity ----
df["posting_per_month"] = df["posting_per_month"].fillna(0)
df["days_since_last_post"] = df["days_since_last_post"].fillna(df["days_since_last_post"].max())
df["activity_status"] = pd.cut(df["days_since_last_post"], bins=[-1, 30, 90, 10**6],
                               labels=["Active (last 30 days)", "Moderate (31 to 90 days)", "Inactive (90+ days)"]).astype(str)

# ---- 7. follower tier ----
df["follower_tier"] = pd.cut(df["followers"], bins=[0, 100_000, 500_000, MAX_FOLLOWERS],
                             labels=["Micro (10k to 100k)", "Mid (100k to 500k)", "Macro (500k to 1M)"],
                             right=False).astype(str)


# ---- 8. contact details ----
def clean_emails(v):
    good = [e.strip().lower().rstrip(".,;") for e in re.split(r"[;,\s]+", v) if e.strip()]
    good = [e for e in dict.fromkeys(good) if EMAIL_RE.match(e)]
    return "; ".join(good)


def clean_phones(v):
    out = []
    for p in re.split(r";", v):
        digits = re.sub(r"\D", "", p)
        if len(digits) == 10 and digits[0] in "6789":
            out.append("+91" + digits)
        elif len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
            out.append("+" + digits)
        elif 10 <= len(digits) <= 13 and p.strip().startswith("+"):
            out.append("+" + digits)
    return "; ".join(dict.fromkeys(out))


df["contact_email"] = df["contact_email"].apply(clean_emails)
df["contact_phone"] = df["contact_phone"].apply(clean_phones)
df["has_contact"] = ((df["contact_email"] != "") | (df["contact_phone"] != "") |
                     (df["contact_links"] != "")).map({True: "Yes", False: "No"})
for c in ["contact_email", "contact_phone", "contact_links", "website"]:
    df[c] = df[c].replace("", NOT_PUBLIC)
df["contact_hint"] = df["contact_hint"].replace("", "None in bio")

# ---- 9. hashtags, themes, text columns ----
def clean_tags(v):
    tags = [t.lower().rstrip(",.;") for t in v.split() if t.startswith("#")]
    return " ".join(dict.fromkeys(tags))


df["top_hashtags"] = df["top_hashtags"].apply(clean_tags).replace("", "None used")
df["content_themes"] = df.apply(lambda r: r["content_themes"] or r["category"], axis=1)
df["name"] = df.apply(lambda r: r["name"] or r["instagram_handle"].lstrip("@"), axis=1)
df["bio"] = df["bio"].replace("", "No bio")
df["notes"] = df["notes"].replace("", "No flags")
df["automation_signals"] = df["automation_signals"].replace("", "None found")

# ---- 10. recompute market share on the cleaned set ----
df["share_of_dataset_followers_pct"] = (100 * df["followers"] / df["followers"].sum()).round(4)
df["engagement_rate_pct"] = df["engagement_rate_pct"].round(2)
df["posting_per_month"] = df["posting_per_month"].round(1)

# ---- 11. final column order and checks ----
order = ["name", "instagram_handle", "profile_url", "followers", "follower_tier", "account_type",
         "category", "content_themes", "engagement_rate_pct", "engagement_imputed", "engagement_outlier",
         "influence_score", "share_of_dataset_followers_pct", "contact_email", "contact_phone",
         "website", "contact_links", "contact_hint", "has_contact", "posting_per_month",
         "days_since_last_post", "activity_status", "top_hashtags", "automation_likelihood",
         "automation_signals", "posts_analyzed", "notes", "bio"]
order = [c for c in order if c in df.columns]
df = df[order].sort_values("followers", ascending=False).reset_index(drop=True)

for c in ["followers", "posts_analyzed", "days_since_last_post"]:
    df[c] = df[c].round().astype(int)

empty_cells = int((df.astype(str).apply(lambda s: s.str.strip() == "")).sum().sum())
note(f"Rows in final dataset: {len(df)}")
note(f"Empty cells left: {empty_cells}")

df.to_csv("influencers_cleaned.csv", index=False, encoding="utf-8-sig")
with pd.ExcelWriter("influencers_cleaned.xlsx", engine="openpyxl") as xw:
    df.to_excel(xw, index=False, sheet_name="Influencers")
    ws = xw.sheets["Influencers"]
    ws.freeze_panes = "C2"
    for i, col in enumerate(df.columns, start=1):
        width = min(max(len(str(col)), int(df[col].astype(str).str.len().quantile(0.9))) + 2, 45)
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = width
if removed:
    pd.concat(removed).to_csv("removed_rows.csv", index=False, encoding="utf-8-sig")

# ---- summary for the report ----
summary = [
    f"Raw rows loaded: {raw_rows}",
    f"Final rows: {len(df)}",
    f"Rows removed: {raw_rows - len(df)}",
    f"Accounts with a public email: {int((df['contact_email'] != NOT_PUBLIC).sum())}",
    f"Accounts with a public phone: {int((df['contact_phone'] != NOT_PUBLIC).sum())}",
    f"Accounts with any contact route: {int((df['has_contact'] == 'Yes').sum())}",
    "Category counts: " + ", ".join(f"{k} {v}" for k, v in df["category"].value_counts().items()),
    "Activity: " + ", ".join(f"{k} {v}" for k, v in df["activity_status"].value_counts().items()),
    f"Median engagement rate: {df['engagement_rate_pct'].median():.2f}%",
    f"Median followers: {int(df['followers'].median()):,}",
]
with open("cleaning_summary.txt", "w", encoding="utf-8") as f:
    f.write("\n".join(log + [""] + summary))
print("\n" + "\n".join(summary))
print("\nSaved: influencers_cleaned.csv, influencers_cleaned.xlsx, removed_rows.csv, cleaning_summary.txt")