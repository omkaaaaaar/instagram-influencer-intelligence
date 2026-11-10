# Phase 2: AI-Powered Analysis and Ranking
#
#   pip install pandas numpy scikit-learn nltk plotly openpyxl
#   python analyze.py
#
# Inputs (same folder):
#   influencers_cleaned.csv   cleaned Phase 1 table
#   enrich_cache.json         raw per-post data saved by enrich.py (captions, hashtags, post types)
#
# Outputs (folder phase2_output/):
#   ranked_influencers.csv         the main deliverable
#   ranked_influencers.xlsx        same table for Excel
#   top_per_category.csv           top 10 per category
#   model_metrics.json             cross-validated scores for each model
#   feature_importance.csv         what drives engagement in the model
#   analysis_summary.md            numbers and tables for the written report
#   fig_*.html                     interactive Plotly charts
import os, re, json, math, warnings
from collections import Counter
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

from sklearn.compose import ColumnTransformer
from sklearn.dummy import DummyRegressor
from sklearn.ensemble import RandomForestRegressor
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (accuracy_score, average_precision_score, f1_score, mean_absolute_error,
                             r2_score, roc_auc_score)
from sklearn.model_selection import KFold, StratifiedKFold, cross_val_predict
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

# ------------------------------------------------------------------ settings
CLEAN_CSV = "influencers_cleaned.csv"
CACHE = "enrich_cache.json"
OUT = "phase2_output"
SEED = 42
CATS = ["Tech", "Fashion", "Fitness", "Travel", "Lifestyle"]
CATEGORY_CONFIDENCE = 0.50       # min probability to move an "Other" account into a category
ER_CAP = 30.0                    # engagement rates are capped here for modelling and scoring
RECENT_POSTS = 10

# ranking weights (must add up to 1.0), change them freely
WEIGHTS = {"engagement": 0.35, "vs_expected": 0.15, "activity": 0.20, "reach": 0.15, "automation": 0.15}

os.makedirs(OUT, exist_ok=True)
metrics = {}


def log(msg):
    print(msg, flush=True)


# ------------------------------------------------------------------ NLP setup (NLTK)
try:
    import nltk
    from nltk.corpus import stopwords
    try:
        STOP = set(stopwords.words("english"))
    except LookupError:
        nltk.download("stopwords", quiet=True)
        STOP = set(stopwords.words("english"))
except Exception:
    STOP = set()
# filler words and generic growth hashtags carry no topic information
STOP |= set("""hai hain ka ki ke ko se aur nahi nahin mein bhi hum tum aap kya yeh woh ye wo toh
    reel reels explorepage explore fyp viral trending instagram insta follow like likes comment comments
    share foryou foryoupage page post video new best top love day today link bio dm check""".split())

URL_RE = re.compile(r"https?://\S+|www\.\S+")
MENTION_RE = re.compile(r"@\w+")
NON_ALPHA = re.compile(r"[^a-z\s]")
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
CTA_RE = re.compile(r"\b(comment|dm|link in bio|follow|share|tag|save|subscribe|check out|swipe|click|"
                    r"giveaway|use code|discount)\b", re.I)


def clean_text(t):
    t = URL_RE.sub(" ", str(t).lower())
    t = MENTION_RE.sub(" ", t).replace("#", " ")
    t = NON_ALPHA.sub(" ", t)
    return " ".join(w for w in t.split() if len(w) > 2 and w not in STOP)


try:
    from nltk.sentiment.vader import SentimentIntensityAnalyzer
    try:
        SIA = SentimentIntensityAnalyzer()
    except LookupError:
        nltk.download("vader_lexicon", quiet=True)
        SIA = SentimentIntensityAnalyzer()
except Exception:
    SIA = None
    log("NOTE: NLTK VADER sentiment not available, sentiment set to 0.")

# ------------------------------------------------------------------ load data
if not os.path.exists(CLEAN_CSV):
    raise SystemExit(f"{CLEAN_CSV} not found. Run clean.py first.")
df = pd.read_csv(CLEAN_CSV, encoding="utf-8-sig")
df["username"] = df["instagram_handle"].str.lstrip("@").str.lower()
log(f"Loaded {len(df)} cleaned profiles.")

cache = {}
if os.path.exists(CACHE):
    with open(CACHE, encoding="utf-8") as f:
        cache = json.load(f).get("profiles", {})
else:
    log(f"NOTE: {CACHE} not found. Caption-level features will be empty; only bio text is used for NLP.")


# ------------------------------------------------------------------ 1. feature engineering
def post_features(rec):
    posts = []
    for p in rec.get("posts", []):
        t = pd.to_datetime(p.get("ts"), utc=True, errors="coerce")
        if pd.notna(t):
            posts.append({**p, "_t": t})
    posts.sort(key=lambda p: p["_t"], reverse=True)
    posts = posts[:RECENT_POSTS]
    n = len(posts)
    f = {"n_posts_used": n}
    types = Counter(p.get("type") for p in posts)
    f["video_share"] = types.get("Video", 0) / n if n else np.nan
    f["carousel_share"] = types.get("Sidecar", 0) / n if n else np.nan
    f["image_share"] = types.get("Image", 0) / n if n else np.nan
    dom = types.most_common(1)[0][0] if types else None
    f["content_type"] = {"Video": "Reels/Video", "Sidecar": "Carousel", "Image": "Image"}.get(dom, "Unknown")

    tags = [re.sub(r"[^\w]+$", "", str(h)).lower() for p in posts for h in p.get("hashtags", [])]
    tags = [h for h in tags if h]
    cnt = Counter(tags)
    f["avg_hashtags_per_post"] = len(tags) / n if n else np.nan
    f["hashtag_diversity"] = len(cnt) / len(tags) if tags else 0.0
    if len(cnt) > 1:
        probs = np.array(list(cnt.values())) / len(tags)
        f["hashtag_entropy"] = float(-(probs * np.log(probs)).sum() / math.log(len(cnt)))
    else:
        f["hashtag_entropy"] = 0.0
    f["hashtag_text"] = " ".join(tags)

    caps = [p.get("caption") or "" for p in posts]
    f["avg_caption_words"] = np.mean([len(c.split()) for c in caps]) if caps else np.nan
    f["question_share"] = np.mean(["?" in c for c in caps]) if caps else np.nan
    f["cta_share"] = np.mean([bool(CTA_RE.search(c)) for c in caps]) if caps else np.nan
    f["mention_share"] = np.mean(["@" in c for c in caps]) if caps else np.nan
    f["emoji_per_post"] = np.mean([len(EMOJI_RE.findall(c)) for c in caps]) if caps else np.nan
    if SIA and caps:
        f["sentiment"] = float(np.mean([SIA.polarity_scores(c)["compound"] for c in caps]))
    else:
        f["sentiment"] = 0.0

    times = sorted(p["_t"] for p in posts)
    gaps = [(b - a).total_seconds() / 86400 for a, b in zip(times, times[1:])]
    f["gap_cv"] = (np.std(gaps) / np.mean(gaps)) if len(gaps) >= 3 and np.mean(gaps) > 0 else np.nan
    f["caption_text"] = " ".join(caps)
    f["verified"] = int(bool(rec.get("verified")))
    f["business"] = int(bool(rec.get("business")))
    fol, fing = rec.get("followers"), rec.get("following")
    f["follower_following_ratio"] = (fol / max(fing, 1)) if fol and fing is not None else np.nan
    return f


feat = pd.DataFrame([{"username": u, **post_features(cache.get(u, {}))} for u in df["username"]])
df = df.merge(feat, on="username", how="left")
df["log_followers"] = np.log10(df["followers"].clip(lower=1))
df["log_ff_ratio"] = np.log1p(df["follower_following_ratio"].clip(lower=0))
num_defaults = ["video_share", "carousel_share", "image_share", "avg_hashtags_per_post", "avg_caption_words",
                "question_share", "cta_share", "mention_share", "emoji_per_post", "gap_cv", "log_ff_ratio"]
for c in num_defaults:
    df[c] = df[c].fillna(df[c].median())
df["content_type"] = df["content_type"].fillna("Unknown")
df["hashtag_text"] = df["hashtag_text"].fillna("")
df["caption_text"] = df["caption_text"].fillna("")
df["bio"] = df["bio"].fillna("").astype(str).replace("No bio", "")
log("Feature engineering done (engagement, posting rhythm, hashtag diversity, content type, caption style).")

# ------------------------------------------------------------------ 2. NLP: content classification
df["nlp_text"] = (df["bio"] + " " + df["caption_text"] + " " + df["hashtag_text"]).apply(clean_text)
df["final_category"] = df["category"]
df["category_confidence"] = np.nan
df["category_source"] = np.where(df["category"].isin(CATS), "keyword rules", "unassigned")

labeled = df["category"].isin(CATS) & (df["nlp_text"].str.len() > 0)
class_counts = df.loc[labeled, "category"].value_counts()
if len(class_counts) >= 2 and class_counts.min() >= 5:
    n_splits = int(min(5, class_counts.min()))
    tfidf_cat = Pipeline([
        ("tfidf", TfidfVectorizer(ngram_range=(1, 2), min_df=3, max_features=6000, sublinear_tf=True)),
        ("clf", LogisticRegression(max_iter=2000, C=3.0, class_weight="balanced")),
    ])
    Xc, yc = df.loc[labeled, "nlp_text"], df.loc[labeled, "category"]
    oof = cross_val_predict(tfidf_cat, Xc, yc, cv=StratifiedKFold(n_splits, shuffle=True, random_state=SEED))
    metrics["category_classifier"] = {
        "cv_accuracy": round(accuracy_score(yc, oof), 3),
        "cv_macro_f1": round(f1_score(yc, oof, average="macro"), 3),
        "trained_on_accounts": int(labeled.sum()),
        "note": "Labels came from keyword rules, so this measures how well text reproduces that tagging.",
    }
    tfidf_cat.fit(Xc, yc)
    classes = tfidf_cat.named_steps["clf"].classes_
    other = (df["category"] == "Other") & (df["nlp_text"].str.len() > 0)
    if other.any():
        proba = tfidf_cat.predict_proba(df.loc[other, "nlp_text"])
        best, conf = classes[proba.argmax(1)], proba.max(1)
        df.loc[other, "category_confidence"] = conf
        move = pd.Series(conf >= CATEGORY_CONFIDENCE, index=df.index[other])
        idx = move[move].index
        df.loc[idx, "final_category"] = pd.Series(best, index=df.index[other])[idx]
        df.loc[idx, "category_source"] = "NLP classifier"
        metrics["category_classifier"]["other_accounts_reassigned"] = int(len(idx))
        metrics["category_classifier"]["other_accounts_total"] = int(other.sum())
    # top words per category
    terms = np.array(tfidf_cat.named_steps["tfidf"].get_feature_names_out())
    coefs = tfidf_cat.named_steps["clf"].coef_
    top_terms = {c: ", ".join(terms[np.argsort(coefs[i])[-10:][::-1]]) for i, c in enumerate(classes)}
    metrics["top_terms_per_category"] = top_terms
    log(f"Category classifier: accuracy {metrics['category_classifier']['cv_accuracy']}, "
        f"macro F1 {metrics['category_classifier']['cv_macro_f1']}. "
        f"Reassigned {metrics['category_classifier'].get('other_accounts_reassigned', 0)} 'Other' accounts.")
else:
    log("NOTE: not enough labelled accounts per category for the NLP classifier; skipped.")
df.loc[df["category_source"] == "keyword rules", "category_confidence"] = 1.0

# ------------------------------------------------------------------ 3. model: predict engagement
df["er_capped"] = df["engagement_rate_pct"].clip(upper=ER_CAP)
trainable = df["engagement_imputed"].astype(str).str.startswith("No") & df["er_capped"].notna()
num_cols = ["log_followers", "posting_per_month", "gap_cv", "hashtag_diversity", "hashtag_entropy",
            "avg_hashtags_per_post", "video_share", "carousel_share", "avg_caption_words", "cta_share",
            "question_share", "emoji_per_post", "mention_share", "sentiment", "log_ff_ratio",
            "verified", "business"]
cat_cols = ["final_category", "account_type", "content_type"]
cat_cols = [c for c in cat_cols if c in df.columns]
pre = ColumnTransformer([
    ("num", SimpleImputer(strategy="median"), num_cols),
    ("cat", OneHotEncoder(handle_unknown="ignore"), cat_cols),
])
eng_model = Pipeline([("pre", pre), ("rf", RandomForestRegressor(
    n_estimators=300, min_samples_leaf=5, max_features=0.5, random_state=SEED, n_jobs=-1))])

X_all = df[num_cols + cat_cols]
y_log = np.log1p(df.loc[trainable, "er_capped"])
kf = KFold(5, shuffle=True, random_state=SEED)
oof_log = cross_val_predict(eng_model, X_all[trainable], y_log, cv=kf)
base_log = cross_val_predict(Pipeline([("pre", pre), ("d", DummyRegressor(strategy="median"))]),
                             X_all[trainable], y_log, cv=kf)
y_true = df.loc[trainable, "er_capped"].values
oof_pct, base_pct = np.expm1(oof_log), np.expm1(base_log)
metrics["engagement_model"] = {
    "model": "RandomForestRegressor (target: log engagement rate)",
    "trained_on_accounts": int(trainable.sum()),
    "cv_r2": round(r2_score(y_true, oof_pct), 3),
    "cv_mae_pct_points": round(mean_absolute_error(y_true, oof_pct), 3),
    "baseline_mae_pct_points": round(mean_absolute_error(y_true, base_pct), 3),
    "features_used": num_cols + cat_cols,
}
eng_model.fit(X_all[trainable], y_log)
df["predicted_engagement_pct"] = np.expm1(eng_model.predict(X_all))
df.loc[trainable, "predicted_engagement_pct"] = oof_pct          # out-of-fold, so no self-prediction
df["engagement_vs_expected"] = df["er_capped"] - df["predicted_engagement_pct"]
names = eng_model.named_steps["pre"].get_feature_names_out()
imp = pd.DataFrame({"feature": [n.split("__", 1)[1] for n in names],
                    "importance": eng_model.named_steps["rf"].feature_importances_})
# merge one-hot columns back to their parent feature
imp["feature"] = imp["feature"].apply(lambda s: next((c for c in cat_cols if s.startswith(c + "_")), s))
imp = imp.groupby("feature", as_index=False)["importance"].sum().sort_values("importance", ascending=False)
imp.to_csv(f"{OUT}/feature_importance.csv", index=False)
log(f"Engagement model: CV R2 {metrics['engagement_model']['cv_r2']}, "
    f"MAE {metrics['engagement_model']['cv_mae_pct_points']} pts "
    f"(baseline {metrics['engagement_model']['baseline_mae_pct_points']}).")

# ------------------------------------------------------------------ 4. model: automation adoption likelihood
label_map = {"High": 1, "Medium": 1, "Low": 0}
df["automation_label"] = df["automation_likelihood"].map(label_map)
lab = df["automation_label"].notna()
pos, neg = int((df.loc[lab, "automation_label"] == 1).sum()), int((df.loc[lab, "automation_label"] == 0).sum())
heur = df["automation_likelihood"].map({"High": 0.9, "Medium": 0.6, "Low": 0.1, "Unknown": 0.2}).fillna(0.2)
if pos >= 20 and neg >= 20:
    a_num = ["log_followers", "posting_per_month", "gap_cv", "hashtag_diversity", "avg_hashtags_per_post",
             "video_share", "carousel_share", "log_ff_ratio", "verified", "business"]
    a_cat = ["final_category", "account_type"]
    a_cat = [c for c in a_cat if c in df.columns]
    df["has_contact_flag"] = (df["has_contact"].astype(str) == "Yes").astype(int)
    a_num.append("has_contact_flag")
    a_pre = ColumnTransformer([
        ("num", Pipeline([("imp", SimpleImputer(strategy="median")), ("sc", StandardScaler())]), a_num),
        ("cat", OneHotEncoder(handle_unknown="ignore"), a_cat),
        ("tags", TfidfVectorizer(min_df=5, max_features=400, token_pattern=r"\S+"), "hashtag_text"),
    ])
    auto_model = Pipeline([("pre", a_pre),
                           ("clf", LogisticRegression(max_iter=3000, C=0.5, class_weight="balanced"))])
    Xa, ya = df.loc[lab, a_num + a_cat + ["hashtag_text"]], df.loc[lab, "automation_label"].astype(int)
    n_splits = int(min(5, pos, neg))
    oof_p = cross_val_predict(auto_model, Xa, ya, method="predict_proba",
                              cv=StratifiedKFold(n_splits, shuffle=True, random_state=SEED))[:, 1]
    metrics["automation_model"] = {
        "model": "Logistic regression on hashtags, posting pattern, content mix, category",
        "trained_on_accounts": int(lab.sum()), "positive_accounts": pos, "negative_accounts": neg,
        "cv_roc_auc": round(roc_auc_score(ya, oof_p), 3),
        "cv_average_precision": round(average_precision_score(ya, oof_p), 3),
        "baseline_positive_rate": round(float(ya.mean()), 3),
        "note": "Labels are the rule-based automation rating (High or Medium = 1, Low = 0), not confirmed facts.",
    }
    auto_model.fit(Xa, ya)
    df["automation_adoption_prob"] = auto_model.predict_proba(
        df[a_num + a_cat + ["hashtag_text"]])[:, 1]
    df.loc[lab, "automation_adoption_prob"] = oof_p
    tag_names = auto_model.named_steps["pre"].named_transformers_["tags"].get_feature_names_out()
    tag_coef = auto_model.named_steps["clf"].coef_[0][-len(tag_names):]
    metrics["hashtags_linked_to_automation"] = [f"#{t}" for t in tag_names[np.argsort(tag_coef)[-10:][::-1]]]
    log(f"Automation model: CV ROC-AUC {metrics['automation_model']['cv_roc_auc']} "
        f"(positives {pos}, negatives {neg}).")
else:
    log(f"NOTE: only {pos} positive / {neg} negative automation labels, too few to train. "
        "Using the rule-based rating as the probability instead.")
    df["automation_adoption_prob"] = heur
    metrics["automation_model"] = {"note": "Not enough labelled accounts; rule-based rating used."}
df["automation_tier"] = pd.cut(df["automation_adoption_prob"], [-0.01, 0.30, 0.60, 1.01],
                               labels=["Low", "Medium", "High"]).astype(str)

# ------------------------------------------------------------------ 5. ranking
def pct(s, by=None):
    return (s.groupby(by).rank(pct=True) if by is not None else s.rank(pct=True))


df["engagement_used"] = df["er_capped"]
df.loc[~trainable, "engagement_used"] = df.loc[~trainable, "predicted_engagement_pct"]
df["s_engagement"] = pct(df["engagement_used"], by=df["follower_tier"])      # fair within follower tier
df["s_vs_expected"] = pct(df["engagement_vs_expected"].fillna(0))
recency = 1 - df["days_since_last_post"].clip(upper=90) / 90
df["s_activity"] = 0.6 * pct(df["posting_per_month"].clip(upper=30)) + 0.4 * recency
df["s_reach"] = pct(df["followers"])
df["s_automation"] = pct(df["automation_adoption_prob"])
df["final_score"] = 100 * (WEIGHTS["engagement"] * df["s_engagement"] + WEIGHTS["vs_expected"] * df["s_vs_expected"]
                           + WEIGHTS["activity"] * df["s_activity"] + WEIGHTS["reach"] * df["s_reach"]
                           + WEIGHTS["automation"] * df["s_automation"])
df["final_score"] = df["final_score"].round(2)
df = df.sort_values("final_score", ascending=False).reset_index(drop=True)
df["overall_rank"] = np.arange(1, len(df) + 1)
df["category_rank"] = df.groupby("final_category")["final_score"].rank(ascending=False, method="first").astype(int)

for c in ["predicted_engagement_pct", "engagement_vs_expected", "engagement_used", "hashtag_diversity",
          "hashtag_entropy", "video_share", "carousel_share", "image_share", "avg_hashtags_per_post",
          "avg_caption_words", "cta_share", "question_share", "mention_share", "emoji_per_post", "sentiment",
          "automation_adoption_prob", "category_confidence", "gap_cv", "s_engagement", "s_vs_expected",
          "s_activity", "s_reach", "s_automation"]:
    df[c] = df[c].astype(float).round(3)

out_cols = ["overall_rank", "category_rank", "name", "instagram_handle", "profile_url", "followers",
            "follower_tier", "final_category", "category", "category_source", "category_confidence",
            "final_score", "engagement_rate_pct", "predicted_engagement_pct", "engagement_vs_expected",
            "posting_per_month", "days_since_last_post", "activity_status", "content_type", "video_share",
            "carousel_share", "image_share", "hashtag_diversity", "hashtag_entropy", "avg_hashtags_per_post",
            "top_hashtags", "sentiment", "automation_likelihood", "automation_adoption_prob", "automation_tier",
            "contact_email", "contact_phone", "website", "has_contact", "notes",
            "s_engagement", "s_vs_expected", "s_activity", "s_reach", "s_automation"]
ranked = df[[c for c in out_cols if c in df.columns]].rename(columns={"category": "keyword_category"})
ranked.to_csv(f"{OUT}/ranked_influencers.csv", index=False, encoding="utf-8-sig")
ranked.to_excel(f"{OUT}/ranked_influencers.xlsx", index=False)
top10 = ranked[ranked["category_rank"] <= 10].sort_values(["final_category", "category_rank"])
top10.to_csv(f"{OUT}/top_per_category.csv", index=False, encoding="utf-8-sig")
with open(f"{OUT}/model_metrics.json", "w", encoding="utf-8") as f:
    json.dump({**metrics, "ranking_weights": WEIGHTS}, f, indent=2)
log(f"Ranked {len(ranked)} influencers. Saved to {OUT}/ranked_influencers.csv")

# ------------------------------------------------------------------ 6. charts (Plotly)
try:
    import plotly.express as px
    d = ranked.copy()
    d["engagement_capped"] = d["engagement_rate_pct"].clip(upper=ER_CAP)
    figs = {
        "engagement_by_category": px.box(d, x="final_category", y="engagement_capped", color="final_category",
                                         title="Engagement rate by category", points=False),
        "followers_vs_engagement": px.scatter(d, x="followers", y="engagement_capped", color="final_category",
                                              log_x=True, hover_name="instagram_handle", opacity=0.6,
                                              title="Followers vs engagement rate"),
        "score_distribution": px.histogram(d, x="final_score", nbins=40, color="final_category",
                                           title="Distribution of final ranking score"),
        "automation_probability": px.histogram(d, x="automation_adoption_prob", nbins=30, color="final_category",
                                               title="Predicted automation adoption likelihood"),
        "feature_importance": px.bar(imp.head(12).iloc[::-1], x="importance", y="feature", orientation="h",
                                     title="What drives engagement (model feature importance)"),
        "content_type_mix": px.histogram(d, x="final_category", color="content_type", barmode="group",
                                         title="Dominant content type by category"),
    }
    for name, fig in figs.items():
        fig.write_html(f"{OUT}/fig_{name}.html", include_plotlyjs="cdn")
    log(f"Saved {len(figs)} interactive charts as {OUT}/fig_*.html")
except Exception as e:
    log(f"Charts skipped ({e}). Install plotly to create them.")

# ------------------------------------------------------------------ 7. summary for the written report
def md_table(frame):
    cols = list(frame.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in frame.iterrows():
        lines.append("| " + " | ".join(str(r[c]) for c in cols) + " |")
    return "\n".join(lines)


S = [f"# Phase 2 analysis summary\n\nAccounts analysed: {len(ranked)}\n"]
S.append("## Ranking formula\n" + ", ".join(f"{k} {int(v * 100)}%" for k, v in WEIGHTS.items()) +
         ". Each part is a 0 to 1 percentile score, so the final score runs from 0 to 100. "
         "Engagement is compared inside each follower tier so larger accounts are not penalised for the "
         "natural drop in engagement as an audience grows.\n")
S.append("## Model results\n```\n" + json.dumps(metrics, indent=2) + "\n```\n")
cat_stats = (ranked.groupby("final_category")
             .agg(accounts=("instagram_handle", "count"), median_followers=("followers", "median"),
                  median_engagement_pct=("engagement_rate_pct", "median"),
                  median_posts_per_month=("posting_per_month", "median"),
                  avg_automation_prob=("automation_adoption_prob", "mean")).round(2).reset_index())
S.append("## By category\n" + md_table(cat_stats) + "\n")
S.append("## Top 5 per category\n")
for cat, g in ranked.sort_values("category_rank").groupby("final_category"):
    t = g.head(5)[["category_rank", "instagram_handle", "followers", "engagement_rate_pct",
                   "posting_per_month", "automation_tier", "final_score"]]
    S.append(f"### {cat}\n" + md_table(t) + "\n")
S.append("## Most important engagement drivers\n" + md_table(imp.head(8).round(3)) + "\n")
S.append("## Top 15 overall\n" + md_table(ranked.head(15)[["overall_rank", "instagram_handle", "final_category",
         "followers", "engagement_rate_pct", "automation_tier", "final_score"]]) + "\n")
with open(f"{OUT}/analysis_summary.md", "w", encoding="utf-8") as f:
    f.write("\n".join(S))
log(f"Wrote {OUT}/analysis_summary.md. Next: streamlit run dashboard.py")
