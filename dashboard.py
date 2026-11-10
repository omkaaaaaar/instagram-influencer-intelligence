# Streamlit dashboard for Phase 2.
#   pip install streamlit plotly pandas
#   streamlit run dashboard.py
import json
import os

import pandas as pd
import plotly.express as px
import streamlit as st

OUT = "phase2_output"
st.set_page_config(page_title="Instagram Influencer Insights", layout="wide")


@st.cache_data
def load():
    df = pd.read_csv(f"{OUT}/ranked_influencers.csv", encoding="utf-8-sig")
    imp = pd.read_csv(f"{OUT}/feature_importance.csv") if os.path.exists(f"{OUT}/feature_importance.csv") else None
    met = json.load(open(f"{OUT}/model_metrics.json", encoding="utf-8")) if os.path.exists(f"{OUT}/model_metrics.json") else {}
    return df, imp, met


if not os.path.exists(f"{OUT}/ranked_influencers.csv"):
    st.error("Run `python analyze.py` first. It creates phase2_output/ranked_influencers.csv.")
    st.stop()

df, imp, met = load()
df["engagement_capped"] = df["engagement_rate_pct"].clip(upper=30)

st.title("Instagram Influencer Insights")
st.caption("Ranked influencers (under 1M followers) with engagement, content and automation predictions.")

# ---------------- sidebar filters ----------------
st.sidebar.header("Filters")
cats = st.sidebar.multiselect("Category", sorted(df["final_category"].unique()), default=sorted(df["final_category"].unique()))
tiers = st.sidebar.multiselect("Follower tier", sorted(df["follower_tier"].unique()), default=sorted(df["follower_tier"].unique()))
acts = st.sidebar.multiselect("Activity", sorted(df["activity_status"].unique()), default=sorted(df["activity_status"].unique()))
only_contact = st.sidebar.checkbox("Only accounts with a public contact")
auto_tiers = st.sidebar.multiselect("Automation tier", ["High", "Medium", "Low"], default=["High", "Medium", "Low"])
fmin, fmax = int(df["followers"].min()), int(df["followers"].max())
frange = st.sidebar.slider("Followers", fmin, fmax, (fmin, fmax), step=1000)
search = st.sidebar.text_input("Search handle or name")

f = df[df["final_category"].isin(cats) & df["follower_tier"].isin(tiers) & df["activity_status"].isin(acts)
       & df["automation_tier"].isin(auto_tiers) & df["followers"].between(*frange)]
if only_contact:
    f = f[f["has_contact"] == "Yes"]
if search:
    s = search.lower()
    f = f[f["instagram_handle"].str.lower().str.contains(s) | f["name"].astype(str).str.lower().str.contains(s)]

# ---------------- KPIs ----------------
c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Influencers", f"{len(f):,}")
c2.metric("Median followers", f"{int(f['followers'].median()):,}" if len(f) else "0")
c3.metric("Median engagement", f"{f['engagement_rate_pct'].median():.2f}%" if len(f) else "0")
c4.metric("With public contact", f"{int((f['has_contact'] == 'Yes').sum()):,}")
c5.metric("High automation tier", f"{int((f['automation_tier'] == 'High').sum()):,}")

tab1, tab2, tab3, tab4 = st.tabs(["Rankings", "Insights", "Automation", "Model quality"])

with tab1:
    st.subheader("Top influencers per category")
    n = st.slider("Show top N per category", 3, 25, 10)
    top = f.sort_values("final_score", ascending=False).groupby("final_category").head(n)
    cols = ["overall_rank", "category_rank", "instagram_handle", "name", "final_category", "followers",
            "engagement_rate_pct", "posting_per_month", "automation_tier", "final_score", "contact_email"]
    st.dataframe(top.sort_values(["final_category", "final_score"], ascending=[True, False])[cols],
                 hide_index=True)
    st.download_button("Download filtered list (CSV)", f.to_csv(index=False).encode("utf-8-sig"),
                       "ranked_influencers_filtered.csv", "text/csv")

with tab2:
    a, b = st.columns(2)
    a.plotly_chart(px.box(f, x="final_category", y="engagement_capped", color="final_category",
                          title="Engagement rate by category", points=False))
    b.plotly_chart(px.scatter(f, x="followers", y="engagement_capped", color="final_category", log_x=True,
                              hover_name="instagram_handle", opacity=0.6,
                              title="Followers vs engagement rate"))
    c, d = st.columns(2)
    c.plotly_chart(px.histogram(f, x="final_category", color="content_type", barmode="group",
                                title="Dominant content type by category"))
    d.plotly_chart(px.scatter(f, x="posting_per_month", y="engagement_capped", color="final_category",
                              hover_name="instagram_handle", opacity=0.6,
                              title="Posting frequency vs engagement"))
    st.plotly_chart(px.histogram(f, x="final_score", nbins=40, color="final_category",
                                 title="Distribution of final score"))

with tab3:
    st.write("Accounts that look most likely to use or adopt Instagram automation tools "
             "(predicted from hashtags, posting pattern, content mix and category).")
    a, b = st.columns(2)
    a.plotly_chart(px.histogram(f, x="automation_adoption_prob", nbins=30, color="final_category",
                                title="Predicted automation adoption likelihood"))
    b.plotly_chart(px.histogram(f, x="final_category", color="automation_tier", barmode="group",
                                title="Automation tier by category"))
    leads = f.sort_values("automation_adoption_prob", ascending=False).head(25)
    st.dataframe(leads[["instagram_handle", "name", "final_category", "followers", "automation_likelihood",
                        "automation_adoption_prob", "contact_email", "website"]],
                 hide_index=True)

with tab4:
    em, am, cm = met.get("engagement_model", {}), met.get("automation_model", {}), met.get("category_classifier", {})
    x, y, z = st.columns(3)
    x.markdown("**Engagement model**")
    x.write(em or "Not available")
    y.markdown("**Automation model**")
    y.write(am or "Not available")
    z.markdown("**Category classifier**")
    z.write(cm or "Not available")
    if imp is not None:
        st.plotly_chart(px.bar(imp.head(12).iloc[::-1], x="importance", y="feature", orientation="h",
                               title="What drives engagement (feature importance)"))
    if met.get("ranking_weights"):
        st.markdown("**Ranking weights:** " + ", ".join(f"{k} {int(v * 100)}%" for k, v in met["ranking_weights"].items()))
    if met.get("hashtags_linked_to_automation"):
        st.markdown("**Hashtags most linked to automation signals:** " + " ".join(met["hashtags_linked_to_automation"]))
