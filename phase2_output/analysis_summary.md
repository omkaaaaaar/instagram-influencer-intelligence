# Phase 2 analysis summary

Accounts analysed: 3027

## Ranking formula
engagement 35%, vs_expected 15%, activity 20%, reach 15%, automation 15%. Each part is a 0 to 1 percentile score, so the final score runs from 0 to 100. Engagement is compared inside each follower tier so larger accounts are not penalised for the natural drop in engagement as an audience grows.

## Model results
```
{
  "category_classifier": {
    "cv_accuracy": 0.746,
    "cv_macro_f1": 0.674,
    "trained_on_accounts": 2206,
    "note": "Labels came from keyword rules, so this measures how well text reproduces that tagging.",
    "other_accounts_reassigned": 378,
    "other_accounts_total": 808
  },
  "top_terms_per_category": {
    "Fashion": "fashion, saree, outfit, style, grwm, ootd, styled, jewellery, wearing, dress",
    "Fitness": "gym, health, fitness, athlete, workout, protein, diet, running, gymmotivation, bodybuilding",
    "Lifestyle": "creator, beauty, moment, couple, makeup, moments, food, vlog, mom, lifestyle",
    "Tech": "iphone, tech, chatgpt, technology, pro, laptop, techtips, startup, techreels, iphone pro",
    "Travel": "travel, traveller, traveling, traveldiaries, travelling, vacation, trek, tourism, trip, explorer"
  },
  "engagement_model": {
    "model": "RandomForestRegressor (target: log engagement rate)",
    "trained_on_accounts": 3020,
    "cv_r2": 0.032,
    "cv_mae_pct_points": 7.191,
    "baseline_mae_pct_points": 8.036,
    "features_used": [
      "log_followers",
      "posting_per_month",
      "gap_cv",
      "hashtag_diversity",
      "hashtag_entropy",
      "avg_hashtags_per_post",
      "video_share",
      "carousel_share",
      "avg_caption_words",
      "cta_share",
      "question_share",
      "emoji_per_post",
      "mention_share",
      "sentiment",
      "log_ff_ratio",
      "verified",
      "business",
      "final_category",
      "account_type",
      "content_type"
    ]
  },
  "automation_model": {
    "model": "Logistic regression on hashtags, posting pattern, content mix, category",
    "trained_on_accounts": 3021,
    "positive_accounts": 196,
    "negative_accounts": 2825,
    "cv_roc_auc": 0.806,
    "cv_average_precision": 0.242,
    "baseline_positive_rate": 0.065,
    "note": "Labels are the rule-based automation rating (High or Medium = 1, Low = 0), not confirmed facts."
  },
  "hashtags_linked_to_automation": [
    "#\u3042\u3089\u3086\u308b\u8ffd\u3044\u304b\u3051\u3063\u3053\u3092\u7e70\u308a\u5e83\u3052\u308b",
    "#aitools",
    "#skincare",
    "#fyp\u30b7",
    "#couplegoals",
    "#cbse",
    "#reelindia",
    "#selfimprovement",
    "#model",
    "#ai"
  ]
}
```

## By category
| final_category | accounts | median_followers | median_engagement_pct | median_posts_per_month | avg_automation_prob |
|---|---|---|---|---|---|
| Fashion | 402 | 304891.0 | 3.48 | 5.35 | 0.49 |
| Fitness | 274 | 305904.5 | 4.24 | 4.3 | 0.23 |
| Lifestyle | 1514 | 218889.5 | 6.22 | 7.2 | 0.29 |
| Other | 440 | 217307.0 | 4.2 | 7.9 | 0.11 |
| Tech | 266 | 256268.0 | 2.66 | 7.05 | 0.57 |
| Travel | 131 | 267361.0 | 4.16 | 3.7 | 0.44 |

## Top 5 per category

### Fashion
| category_rank | instagram_handle | followers | engagement_rate_pct | posting_per_month | automation_tier | final_score |
|---|---|---|---|---|---|---|
| 1 | @rowhi_rai | 794975 | 21.51 | 31.8 | High | 91.99 |
| 2 | @sabazad | 539103 | 40.2 | 11.5 | High | 89.29 |
| 3 | @shubhangi_jaiswal_ | 584597 | 31.1 | 4.4 | High | 88.04 |
| 4 | @siwettomar_ | 500359 | 23.23 | 30.7 | Medium | 87.55 |
| 5 | @amolparashar | 570067 | 30.43 | 2.5 | High | 85.81 |

### Fitness
| category_rank | instagram_handle | followers | engagement_rate_pct | posting_per_month | automation_tier | final_score |
|---|---|---|---|---|---|---|
| 1 | @urvil_patel_37 | 811479 | 59.03 | 1.9 | Medium | 82.09 |
| 2 | @suyashsharma_5 | 844583 | 28.35 | 2.9 | Medium | 81.3 |
| 3 | @sahilmehtaa_ | 152836 | 28.26 | 13.0 | High | 80.76 |
| 4 | @fitness_anup | 156541 | 24.34 | 104.2 | Medium | 79.82 |
| 5 | @lakshayjaggi | 437649 | 19.08 | 12.6 | Medium | 79.03 |

### Lifestyle
| category_rank | instagram_handle | followers | engagement_rate_pct | posting_per_month | automation_tier | final_score |
|---|---|---|---|---|---|---|
| 1 | @aasifkhan_1 | 604622 | 96.2 | 114.1 | Medium | 91.33 |
| 2 | @nambyaar | 921072 | 21.74 | 19.3 | High | 90.67 |
| 3 | @saniaamistryy | 901617 | 20.74 | 30.7 | Medium | 88.69 |
| 4 | @yaaraanchal | 535138 | 48.6 | 21.1 | Medium | 88.67 |
| 5 | @k9_wiithherr | 726042 | 38.88 | 27.3 | Medium | 88.26 |

### Other
| category_rank | instagram_handle | followers | engagement_rate_pct | posting_per_month | automation_tier | final_score |
|---|---|---|---|---|---|---|
| 1 | @madcap_alive | 726527 | 40.14 | 7.2 | Low | 83.48 |
| 2 | @namanarorax | 550113 | 58.21 | 4.2 | Medium | 82.88 |
| 3 | @rantingjiji | 684320 | 10.89 | 118.4 | Low | 78.37 |
| 4 | @counting.unique | 370880 | 44.18 | 2.7 | Medium | 77.75 |
| 5 | @ig.sheek | 213405 | 49.03 | 13.6 | Low | 76.81 |

### Tech
| category_rank | instagram_handle | followers | engagement_rate_pct | posting_per_month | automation_tier | final_score |
|---|---|---|---|---|---|---|
| 1 | @professorof.si | 361922 | 40.16 | 12.1 | High | 86.73 |
| 2 | @official_savagesiblings | 594319 | 50.0 | 5.9 | Medium | 86.37 |
| 3 | @adipranks | 673589 | 24.24 | 14.4 | Medium | 82.87 |
| 4 | @vikanshuh | 684539 | 26.1 | 1.6 | High | 82.6 |
| 5 | @sachhsin_ | 101764 | 121.48 | 27.2 | High | 82.53 |

### Travel
| category_rank | instagram_handle | followers | engagement_rate_pct | posting_per_month | automation_tier | final_score |
|---|---|---|---|---|---|---|
| 1 | @rudy_willingham | 627653 | 215.21 | 3.0 | High | 87.93 |
| 2 | @kullubaaazi | 688517 | 9.52 | 24.6 | High | 83.58 |
| 3 | @safamirza_official | 544430 | 28.59 | 2.6 | High | 83.35 |
| 4 | @jholachapfoodiee | 435401 | 14.85 | 31.0 | High | 82.37 |
| 5 | @deeptanshusainii | 576427 | 17.74 | 7.0 | Medium | 81.6 |

## Most important engagement drivers
| feature | importance |
|---|---|
| posting_per_month | 0.214 |
| log_followers | 0.138 |
| avg_caption_words | 0.101 |
| log_ff_ratio | 0.071 |
| sentiment | 0.065 |
| gap_cv | 0.064 |
| emoji_per_post | 0.055 |
| hashtag_diversity | 0.048 |

## Top 15 overall
| overall_rank | instagram_handle | final_category | followers | engagement_rate_pct | automation_tier | final_score |
|---|---|---|---|---|---|---|
| 1 | @rowhi_rai | Fashion | 794975 | 21.51 | High | 91.99 |
| 2 | @aasifkhan_1 | Lifestyle | 604622 | 96.2 | Medium | 91.33 |
| 3 | @nambyaar | Lifestyle | 921072 | 21.74 | High | 90.67 |
| 4 | @sabazad | Fashion | 539103 | 40.2 | High | 89.29 |
| 5 | @saniaamistryy | Lifestyle | 901617 | 20.74 | Medium | 88.69 |
| 6 | @yaaraanchal | Lifestyle | 535138 | 48.6 | Medium | 88.67 |
| 7 | @k9_wiithherr | Lifestyle | 726042 | 38.88 | Medium | 88.26 |
| 8 | @shubhangi_jaiswal_ | Fashion | 584597 | 31.1 | High | 88.04 |
| 9 | @rudy_willingham | Travel | 627653 | 215.21 | High | 87.93 |
| 10 | @siwettomar_ | Fashion | 500359 | 23.23 | Medium | 87.55 |
| 11 | @nakch_panwar | Lifestyle | 565542 | 63.65 | Low | 87.44 |
| 12 | @shivam__r_1 | Lifestyle | 362162 | 32.67 | Medium | 87.32 |
| 13 | @professorof.si | Tech | 361922 | 40.16 | High | 86.73 |
| 14 | @official_savagesiblings | Tech | 594319 | 50.0 | Medium | 86.37 |
| 15 | @shivavlogz_ | Lifestyle | 417964 | 48.36 | Medium | 86.27 |
