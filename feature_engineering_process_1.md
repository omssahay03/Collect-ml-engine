# Feature Engineering Process — Case Allocation Model

This document summarizes the complete feature engineering pipeline built in `ml_engine.ipynb`, from raw tables to the final model-ready `X_train`/`X_test`. It covers every method applied, every feature taken or derived, and why each decision was made.

---

## 1. Goal and grain

**Prediction target:** `recovery_rate` — how much of a case's `target_amount` gets collected, for a given customer/loan/agent allocation.

**Row = one case (one loan installment episode).** A loan can have 1–8 episodes (installments), each episode being a separate allocation to an agent with its own outcome. This grain matters throughout — several bugs (see Section 7) came from forgetting that a *loan* and a *case* are not the same thing.

**Row selection:** only **terminal** (resolved) cases are used for training — cases still open (`ASSIGNED`/`IN_PROGRESS`/`PTP_SET`) have no outcome yet, so they're excluded:
```python
train_df = cases[cases['resolved_at'].notna()].copy()
```
This kept 19,573 of 21,281 total cases (92% terminal rate).

---

## 2. Label

```python
recovery_rate = (collected_amount / target_amount).clip(0, 1)
```
A continuous 0–1 value — the fraction of the case's target that was actually recovered. Clipped to guard against any edge-case overshoot from partial-payment rounding.

---

## 3. Features taken directly from each table

### 3a. From `cases` (the row's own table)
| Feature | Why kept |
|---|---|
| `priority` | Bank-assigned urgency tag on the case |
| `target_amount` | The amount this specific episode is trying to recover |
| `installment_number` | Which episode of the loan this is (1 = brand new, 2+ = reentry) |
| `allocation_date` / `week_start` | Used to join time-correct agent performance, and originally for the (later replaced) time-based split |

`reassignment_count` and `territory` were **initially** kept here but later dropped — see Section 7.

### 3b. From `customers` (joined on `customer_id`)
| Feature | Why kept |
|---|---|
| `risk_category`, `risk_score` | Bank's own risk assessment of the customer |
| `cibil_score` | Credit score — independent signal from bank risk tags |
| `customer_segment` | Occupation type (salaried/self-employed/retired/homemaker) |
| `is_hostile`, `do_not_contact`, `fraud_flag` | Behavioral/compliance flags that affect how collectible a case is |
| `complaints_raised` | Prior friction with the agency |
| `language_preference` | Used to derive `language_match` (Section 4) |
| `latitude`, `longitude` | Used to derive `distance_km`, then dropped (raw coordinates aren't a feature, distance is) |

### 3c. From `loans` (joined on `loan_id`)
| Feature | Why kept |
|---|---|
| `loan_type`, `dpd`, `dpd_bucket` | Loan category and how overdue it is |
| `overdue_amount`, `total_outstanding` | Size of the debt |
| `recovery_potential` | Bank's own recoverability estimate — turned out to be the single strongest signal in EDA (HIGH 0.700 vs LOW 0.227 mean recovery_rate) |
| `collection_priority_score`, `bank_risk_score` | Additional bank-side scoring, checked for redundancy against `risk_score`/`cibil_score` (correlation matrix, Section 6) — kept since not fully redundant |
| `npa_flag`, `legal_status` | Legal/NPA status of the loan |

### 3d. From `agents` (joined on `original_agent_id`, **not** `agent_id`)
This join is deliberate: `original_agent_id` is the agent the case was *allocated to* — which is what a real allocation model needs to predict for. `agent_id` (the final agent after any mid-case reassignment) would be leakage, since a reassignment only happens *after* allocation, as a result of how the case went.

| Feature | Why kept |
|---|---|
| `specialization` | Agent's specialty (e.g. LEGAL) — used to derive `specialization_match` |
| `vehicle_type` | Affects effective travel radius/route capacity |
| `max_cases_per_day` | Agent's daily capacity |
| `base_latitude`, `base_longitude`, `languages_spoken` | Used to derive `distance_km` and `language_match`, then dropped (same reasoning as customer lat/lon) |

`territory` was also pulled from here initially, then dropped (Section 7).

### 3e. From `agent_performance` (time-correct join on `original_agent_id` + `week_start`)
This is the most important join to get right: an agent's `tier`/`ranking_score` **changes week to week** (skill isn't static). Joining on `week_start` — the week the case was actually allocated — instead of the agent's *current* tier ensures the model sees the agent's skill *as it was at allocation time*, not as it is today. Using today's tier for a case allocated 3 months ago would be leakage (using future information).

| Feature | Why kept |
|---|---|
| `tier`, `ranking_score` | Agent's skill tier/score for that specific week |
| `trailing_collection_rate` | 4-week rolling average of `collection_rate`, **excluding the current week** (`shift(1).rolling(4)`) — avoids leaking the current week's own outcome into its own feature |
| `trailing_ptp_honor_rate` | Same trailing-window logic, computed as `sum(ptps_honored) / sum(ptps_set)` over the prior 4 weeks |

---

## 4. Engineered / derived features

| Feature | Formula / logic | Why |
|---|---|---|
| `distance_km` | Haversine distance between customer (lat/lon) and agent's base (lat/lon) | Direct distance signal, replacing raw coordinates which aren't usable as-is |
| `language_match` | `customer.language_preference in agent.languages_spoken` | Communication fit |
| `specialization_match` | `loan.legal_status != 'NONE' AND agent.specialization == 'LEGAL'` | Whether a legal-track case is matched to a legal specialist |
| `is_repeat_installment` | `installment_number > 1` | Cheap new-vs-reentry flag |
| `agent_open_caseload_at_allocation` | Count of the agent's other cases that were open (`allocation_date < as_of` and not yet resolved) *at the moment this case was allocated* | Captures agent workload pressure at decision time — computed as an as-of-date query against the full `cases` table, not just this row, and not leaking any future caseload |
| `prior_episode_positive` | Whether the loan's **previous** episode (by `installment_number`, same `loan_id`) had `status` in `{PAID, PARTIALLY_PAID, CLOSED}` | Captures "did the customer's last round go well" — known in advance since the prior episode already resolved before this one started |
| `prior_episode_reassignment_count` | The loan's previous episode's `reassignment_count` (see Section 7) | Captures "was the customer's last round rocky (needed an agent switch) even if it ultimately worked out" — a finer-grained signal than the plain positive/negative flag |

---

## 5. Missing value check

Ran `train_df.isna().sum()` across all columns before finalizing. The only structural nulls found: `prior_episode_positive`/`prior_episode_reassignment_count` are null exactly for installment-1 (brand-new) cases, since there is no prior episode to look up — 5,826 rows, matching the count of first-installment cases. No imputation was needed; this is a legitimate "not applicable" null, not missing data, and downstream one-hot/model handling treats it as its own signal (a case with no history at all).

---

## 6. Categorical encoding + redundancy check

**Redundancy check (numeric):** correlation matrix across `risk_score`, `cibil_score`, `collection_priority_score`, `bank_risk_score` — none were highly collinear enough to drop.

**Categorical encoding:** one-hot encoding (`pd.get_dummies(..., drop_first=True)`) applied to:
```
risk_category, customer_segment, loan_type, dpd_bucket, recovery_potential,
priority, specialization, vehicle_type, language_preference
```
`legal_status` and `tier` were intentionally **not** one-hot encoded at this stage (kept as raw category columns feeding into `specialization_match` / already captured via `ranking_score`).

---

## 7. Leakage and redundancy corrections

Two rounds of correction were made after initial EDA/feature review, both **insert-only** (nothing deleted, explained inline in the notebook):

### 7a. `reassignment_count` (of the case being scored) — dropped, leakage
This column is only set to a nonzero value *during* the case's own lifecycle, after a bad visit outcome triggers a mid-case agent switch. At allocation time (before any visits happen), this hasn't occurred yet — it's not knowable in advance. Verified via correlation with `recovery_rate` (0.196) that it does carry real signal, which confirmed it *would* leak if left in.

### 7b. `territory` — dropped, redundant
Checked directly against the data: 18 unique territories for 18 agents — a 1:1 mapping. Left in, it would let the model memorize "which specific agent" via a different column name, instead of learning transferable skill signals (`tier`, `ranking_score`) that generalize to new agents. `distance_km` already captures the actual location signal.

### 7c. `prior_episode_reassignment_count` — added, legitimate
Unlike 7a, this looks at the loan's **previous, already-resolved** episode — fully known in advance, not leakage. Adds a finer-grained "was the last round rocky" signal beyond the plain `prior_episode_positive` boolean.

### 7d. Bug found and fixed: correction didn't reach the trained features
The drop/add in 7a–7c was applied to `train_df`, but `train_encoded` (the one-hot-encoded frame `X_train`/`X_test` are actually built from) had already been created *before* that correction ran, as a separate copy. Verified directly against the real data that, uncorrected, `X_train` would have still contained the leaky `reassignment_count` and redundant `territory`, and would have been **missing** `prior_episode_reassignment_count` entirely — meaning the fix never reached the data the model would actually train on. Fixed by rebuilding `train_encoded` from the corrected `train_df` before any split cell runs.

### 7e. `X_train`/`X_test` still contained IDs, dates, and the label itself
Caught while building the train/test split: `train_encoded` (from one-hot encoding) had left every non-categorical column untouched — including `id`, `loan_id`, `customer_id`, `original_agent_id`, `allocation_date`, `week_start`, and **`recovery_rate` itself**. Left in, the label would have been sitting in the feature matrix — the model would trivially "predict" it by reading it off. Fixed via an explicit `non_feature_cols` exclusion list.

---

## 8. Train/test split — three iterations

| Version | Method | Result | Problem found |
|---|---|---|---|
| **v1 (flawed)** | Row-level date cutoff (`allocation_date < 80th percentile`) | — | A loan's episodes could straddle both train and test (2,333 loans did) — leakage, since the model could partially "recognize" a loan from training |
| **v2** | Loan-grouped: assign a loan's *entire* set of episodes to train/test based on its **first episode's** date, cutoff at the 80th percentile of loan start dates | 91.6% / 8.4% by row | Zero leakage, but early-starting loans have had more calendar time to accumulate episodes (avg 3.87) than late-starting loans (avg 1.38) — so an 80/20 split *by loan* becomes badly skewed *by row* |
| **v3** | Same loan-grouped rule, but cutoff picked at the loan-start-date where **cumulative row count** (not loan count) crosses 80% | 80.2% / 19.8% by row | Row ratio fixed, but test set ended up disproportionately full of brand-new (installment 1) cases and had **zero** installment-5+ examples — because loans starting late in the window simply hadn't had time to mature into later episodes yet |
| **v4 (final)** | Same loan-grouped rule (whole loan → one side, zero leakage), but the assignment of loans to train/test is **random** (`np.random.default_rng(42)` shuffle of `loan_id`s) instead of date-based | 80.3% / 19.7% by row | None — installment-number mix now matches closely between train and test at every level (e.g. installment 1: 29.7% train vs 30.2% test; installment 5: 7.6% vs 7.7%) |

**Why the final method works:** the zero-leakage guarantee only requires deciding *once per loan*, consistently, which side it goes to — it never required that decision to be based on a date. Randomizing the assignment removes the "recent loans are immature" artifact while keeping the no-split-loan rule intact. This was necessary because the model needs to handle **both completely new cases and old/reentry cases** well — a test set with no examples of late-stage repeat cases couldn't measure that at all.

---

## 9. Final feature set — 54 features, defined

Excluded from `X_train`/`X_test` (kept in `train_df` for bookkeeping only, not fed to the model): `id`, `loan_id`, `customer_id`, `original_agent_id`, `allocation_date`, `week_start`, `recovery_rate` (the label). These are identifiers/dates/label, not predictive signal — see Section 7e.

Note on one-hot columns below: each categorical column was encoded with `pd.get_dummies(..., drop_first=True)`, which drops one category as the implicit "baseline" (represented when every listed dummy for that column is 0). That's why, e.g., `risk_category` shows only 3 dummy columns for a 4-value field — the 4th is the all-zeros baseline case.

### Case-level (2)
| Feature | Definition | Why it's used |
|---|---|---|
| `target_amount` | Rupee amount this specific episode is trying to recover | Size of the problem — a ₹5,000 episode and a ₹5,00,000 episode are different difficulty levels even with identical risk scores |
| `installment_number` | Which episode of the loan this is (1 = first ever allocation, 2–8 = reentry) | Directly encodes case "newness" — combined with the prior-episode features, this is what lets the model distinguish a fresh case from a repeat one |

### Customer (8 raw + 7 one-hot = 15 columns)
| Feature | Definition | Why it's used |
|---|---|---|
| `risk_score` | Bank's numeric risk assessment of the customer | Direct bank-side risk signal, independent of loan-side scores |
| `cibil_score` | Customer's credit bureau score | Credit history signal, distinct from the bank's internal risk model — checked for redundancy against `risk_score`/`collection_priority_score`/`bank_risk_score` (Section 6), not collinear enough to drop |
| `is_hostile` | Flag: customer has a history of hostile/aggressive interactions | Affects how visits go regardless of the case's financial profile |
| `do_not_contact` | Flag: contact restrictions on this customer | Constrains what kind of visit/contact strategy is even possible |
| `fraud_flag` | Flag: customer previously associated with fraud | Materially changes recovery likelihood and legal risk |
| `complaints_raised` | Count of prior complaints from this customer | Proxy for relationship friction / difficulty of collection |
| `risk_category_HIGH/LOW/MEDIUM` | One-hot of the customer's bank-assigned risk tier | Categorical version of `risk_score` — bank's risk *tiering* may carry threshold effects a raw score doesn't |
| `customer_segment_HOMEMAKER/RETIRED/SALARIED/SELF_EMPLOYED` | One-hot of customer occupation type | Income stability/type correlates with ability and willingness to pay |

### Loan (7 raw + 9 one-hot = 16 columns)
| Feature | Definition | Why it's used |
|---|---|---|
| `dpd` | Days past due on the loan | Core delinquency severity metric |
| `overdue_amount` | Amount currently overdue on the loan | Size of the debt driving the case |
| `total_outstanding` | Full remaining loan balance (may exceed `overdue_amount`) | Distinguishes "slightly overdue on a small loan" from "slightly overdue on a large loan" |
| `collection_priority_score` | Bank's internal score for how aggressively to pursue this loan | Bank's own prioritization signal, separate from raw risk |
| `bank_risk_score` | Bank's loan-level risk score | Loan-side risk, distinct from customer-side `risk_score` |
| `npa_flag` | Flag: loan classified as Non-Performing Asset | NPA status is a hard regulatory/behavioral threshold, not just "more overdue" |
| `legal_status` | Raw category: current legal action status on the loan (e.g. `NONE`, in-progress, etc.) | Feeds `specialization_match`; kept as a raw (non-one-hot) categorical since it's primarily used compositionally |
| `loan_type_BUSINESS/CREDIT_CARD/GOLD/HOME/PERSONAL` | One-hot of loan product type | Different loan types have structurally different recovery dynamics (e.g. secured GOLD vs unsecured CREDIT_CARD) |
| `dpd_bucket_BUCKET_3/NPA` | One-hot of the bank's DPD bucket classification | Bucketed version of `dpd` — captures threshold/policy effects (e.g. different collection protocols kick in at bucket boundaries) that the raw day-count alone doesn't |
| `recovery_potential_LOW/MEDIUM` | One-hot of the bank's own recoverability estimate (HIGH is the dropped baseline) | Strongest single signal found in EDA — HIGH/MEDIUM/LOW cases averaged 0.700/0.448/0.227 recovery_rate respectively |

### Agent & agent performance (5 raw + 4 one-hot = 9 columns)
| Feature | Definition | Why it's used |
|---|---|---|
| `max_cases_per_day` | Agent's daily case capacity | Proxy for agent experience/seniority level and current workload ceiling |
| `tier` | Agent's skill tier **as of the allocation week** (time-correct, not current) | Core skill signal — but only meaningful once controlled for `recovery_potential` (see Simpson's Paradox note below) |
| `ranking_score` | Agent's numeric performance score for that week | Finer-grained than `tier`, same time-correct join |
| `trailing_collection_rate` | 4-week rolling average of the agent's `collection_rate`, excluding the current week | Recent track record without leaking the current week's own outcome into its own feature |
| `trailing_ptp_honor_rate` | `sum(ptps_honored) / sum(ptps_set)` over the trailing 4 weeks (excluding current) | Measures how often this agent's promises-to-pay actually get honored — a different skill dimension than raw collection rate |
| `specialization_LEGAL/NPA` | One-hot of the agent's specialization | Feeds `specialization_match` directly, but also kept standalone in case specialization matters independent of the match flag |
| `vehicle_type_PUBLIC_TRANSPORT/TWO_WHEELER` | One-hot of agent's vehicle (CAR is the dropped baseline) | Affects effective travel radius and visit frequency capacity |

> **Why `tier` needed EDA before trusting it:** a raw bivariate check showed `tier` had almost no relationship with `recovery_rate` (0.452/0.434/0.431 across tiers) — until a two-way breakdown against `recovery_potential` revealed this was Simpson's Paradox: TIER_3 agents were disproportionately given easier HIGH-`recovery_potential` cases (52.8% of their caseload vs TIER_1's 24.1%). Within each `recovery_potential` bucket, `tier` was cleanly monotonic. This is *why* both `tier` and `recovery_potential` are kept together — the model needs both to see the real, deconfounded effect of either one.

### Case/customer one-hot categoricals (7 columns)
| Feature | Definition | Why it's used |
|---|---|---|
| `priority_HIGH/LOW/MEDIUM` | One-hot of the case's bank-assigned priority (CRITICAL or similar is the dropped baseline) | Direct urgency signal set by the bank at case creation |
| `language_preference_HARYANVI/HINDI/PUNJABI/URDU` | One-hot of customer's preferred language | Standalone language signal, in addition to the derived `language_match` — lets the model learn if some languages are just harder to collect in general, separate from whether the assigned agent happens to match |

### Engineered / derived (7 columns)
| Feature | Definition | Why it's used |
|---|---|---|
| `distance_km` | Haversine distance between customer address and agent's base location | Direct travel-cost signal — EDA found a modest but real negative correlation (−0.067) with recovery_rate |
| `language_match` | Boolean: does the assigned agent speak the customer's preferred language | Communication quality directly affects negotiation/collection success |
| `specialization_match` | Boolean: is a legal-status case matched to a LEGAL-specialization agent | Whether the case's complexity was matched with the right agent skill |
| `is_repeat_installment` | Boolean: `installment_number > 1` | Cheapest possible new-vs-reentry signal, redundant with but simpler than `installment_number` itself — kept because tree-based models can split on it directly as a clean binary |
| `agent_open_caseload_at_allocation` | Count of the agent's other cases still open at the moment this case was allocated | Captures real-time workload pressure — an agent buried in 40 open cases likely gives this one less attention than one with 5 |
| `prior_episode_positive` | Boolean: did the loan's immediately-prior episode end in `PAID`/`PARTIALLY_PAID`/`CLOSED` | Coarse "did last round go well" signal, known in advance since the prior episode already resolved |
| `prior_episode_reassignment_count` | The loan's previous episode's `reassignment_count` value | Finer-grained than `prior_episode_positive` alone — flags cases that were rocky (needed an agent switch) even if they eventually succeeded, which `prior_episode_positive` alone would mask |

**Final shapes:** `X_train (15,713, 54)` / `X_test (3,860, 54)` — 19,573 total labeled rows, 80.3%/19.7% split, zero loan overlap, balanced new-vs-reentry mix, no ID/date/label leakage.

*(Note: an earlier notebook run reported 56 features — that count included the not-yet-corrected `reassignment_count`/`territory` and excluded `prior_episode_reassignment_count`, due to the bug described in Section 7d. 54 is the correct, post-fix count.)*