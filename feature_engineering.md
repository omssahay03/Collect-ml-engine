Here's the full scope, organized as a sequence you can work through. This consolidates everything we've established across the whole EDA process — including the leakage/confound lessons from the tier investigation.

## 1. Row selection & grain
Filter to cases[cases['resolved_at'].notna()] — terminal cases only (~19,573 rows). Still-open cases become your inference set later, not training rows.
Grain: one row = one historical case (a specific case-agent pairing outcome).

## 2. Label
recovery_rate = collected_amount / target_amount — continuous, primary target.
Sanity-clip to [0, 1] as a safety net (shouldn't be needed given prior checks, but cheap insurance).

## 3. Feature sources — what to pull from each table

From ***cases*** (keep): 
    
    priority, target_amount, installment_number, allocation_date (drop after deriving week_start)

    Exclude: collected_amount, status, resolved_at, visit_count (all outcomes — leakage), allocation_score (the old baseline model's own prediction — including it lets your new model just copy the old one instead of learning)

From ***customers (join on customer_id)***: 

    risk_category, risk_score, cibil_score, customer_segment, is_hostile, do_not_contact, fraud_flag, complaints_raised, language_preference, latitude/longitude (drop raw lat/lon after deriving distance)

    Exclude: all PII (full_name, phone_*, pan_masked, aadhaar_masked, address_*, email, pincode, tags)

From l***oans (join on loan_id)***: 
    
    loan_type, dpd, dpd_bucket, overdue_amount, total_outstanding, recovery_potential, collection_priority_score, bank_risk_score, npa_flag, legal_status

    Exclude: identifiers, raw dates, installment_plan (redundant — already captured via installment_number + target_amount)

From ***agents (static/structural only — join on original_agent_id, not agent_id, see #4 below)***: 
    
    base_latitude/base_longitude (drop after deriving distance), territory, specialization, languages_spoken, vehicle_type, max_cases_per_day

    Exclude: tier, ranking_score, lifetime_collection_rate (all current-snapshot — leakage), status (current attendance, irrelevant historically), gender (no live constraint uses it anymore)

From ***agent_performance (the critical time-correct join)***: 
    
    tier/ranking_score as of the week of allocation_date, joined on (agent_id, week_start) exactly like your EDA check. Also worth building a ***trailing 4-week rolling average of collection_rate/ptps_honored÷ptps_set, not just the single week*** — more stable, less noisy.

## 4. The confound you found — resolve it explicitly in feature design, not just note it

This is the important lesson from your tier investigation: for the ~37% of cases with reassignment_count == 1, cases.agent_id is the final agent, but the allocation-week tier lookup should describe who the case was originally matched with. So:

    Build the tier/skill/distance features off original_agent_id (the initial match), always temporally consistent.
    
    Keep reassignment_count as its own separate feature — this lets the model learn "initial match quality" and "was an intervention needed" as two distinct signals, instead of a muddled single feature that sometimes describes the wrong agent.

## 5. Engineered/derived features
    
    distance_km = haversine(customer, original agent's base location)
    
    language_match = customer.language_preference in agent.languages_spoken
    
    specialization_match = e.g. legal_status != 'NONE' and agent.specialization == 'LEGAL'
    
    agent_open_caseload_at_allocation = count of that agent's other cases open at allocation_date (capacity signal — compute only from cases already existing before this one, to stay leakage-safe)
    
    is_repeat_installment = installment_number > 1
    
    prior_episode_positive = for installment_number > 1, whether the prior episode for this loan ended positively (ties to the continuity-bonus mechanic — likely predictive)

## 6. Missing value handling
Check nulls on every selected column post-join (the agent_performance join is the one most likely to produce edge-case nulls — verify none exist given the 5-week warm-up buffer we built). Decide impute-vs-drop per column; most customer/loan risk fields should have zero nulls given how they were generated.

## 7. Categorical encoding
Most categoricals are low-cardinality (3-6 values: ***risk_category, customer_segment, loan_type, dpd_bucket, recovery_potential, priority, specialization, vehicle_type, language_preference***) — straightforward one-hot. 

Watch for redundancy among numeric risk fields (risk_score vs cibil_score vs collection_priority_score vs bank_risk_score) — check pairwise correlation before including all four; drop or combine ones that are near-duplicates.

## 8. Train/test split
Time-based split (train on earlier allocation_date, test on the most recent slice) — mirrors real deployment (predicting the future from the past), which is more honest than a random split for a sequential process like this. After splitting, verify no loan_id straddles both sides (a loan's episode 1 in train and episode 2 in test would leak information) — if you find leakage, adjust the cutoff or drop the straddling loans from whichever side.

## 9. Final assembly checks
Row count matches expectations (no silent row loss/duplication from joins — recheck cardinality post-merge, same technique as Phase 0).
Zero nulls in the label.
Correct dtypes (numeric vs categorical).
Quick correlation matrix across your final numeric feature set as a last multicollinearity check.
Once this table is built and passes these checks, you're genuinely ready to hand it to a model.