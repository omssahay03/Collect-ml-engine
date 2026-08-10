"""
Standalone dummy-data generator for the case-allocation / route-optimisation ML engine.

IMPORTANT: this script is fully independent of the app's Postgres database —
it never imports app.core.database / app.models and never opens a DB connection.
It only writes CSVs into ./data/. Safe to run any number of times.

Fixes applied vs. the current Postgres seed (found during EDA):
  1. Agents have a `gender` field (mix of MALE/FEMALE) — the live schema has no
     gender column anywhere for agents. `requires_female_agent` was dropped from
     customers entirely rather than kept as an unsatisfiable constraint.
  2. Customers are scattered across the whole NCR bounding box (not clustered into
     one exclusive zone per agent), so several agents are genuinely competing by
     distance for most customers — the live data had the assigned agent as the
     nearest available agent only 5.8% of the time, with no real geographic choice.
  3. Case status is driven by case age relative to "today" — older cases resolve,
     recent ones stay open — giving a much larger usable labeled set for training
     (~60%+ terminal) instead of the ~25% terminal rate found in the live data.
  4. agent_performance starts one month before the first case allocation, so every
     case has trailing-window agent history available (no cold-start gap).
  5. Recovery outcome is generated as a function of recovery_potential x agent
     tier/skill x distance, so there is genuine learnable signal for both the
     allocation model and a sanity-checkable ground truth.

Run: python generate_dummy_data.py
Output: ./data/{agents,customers,loans,cases,visits,payments,ptps,agent_performance,beats}.csv
"""
import os
import math
import random
import uuid
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

random.seed(42)
np.random.seed(42)

OUT_DIR = os.path.join(os.path.dirname(__file__), "data")
os.makedirs(OUT_DIR, exist_ok=True)

TODAY = date(2026, 7, 7)
SIM_MONTHS = 6
SIM_START = TODAY - timedelta(days=182)          # ~6 months of case history

N_AGENTS = 18
N_CUSTOMERS = 5000
N_LOANS = 6200
N_CASES = 780   # legacy, unused by the installment-driven generator — MAX_CASES below is the real cap

# ─── Reference data ──────────────────────────────────────────────────────────
FIRST_NAMES_M = ["Arjun", "Rajesh", "Nitesh", "Mohammed", "Anil", "Suresh", "Karan",
                 "Deepak", "Sunil", "Vivek", "Pankaj", "Rahul", "Mohan", "Akash",
                 "Sanjay", "Devraj", "Rohit", "Vikram", "Amit", "Sandeep"]
FIRST_NAMES_F = ["Priya", "Neha", "Anita", "Kavita", "Sunita", "Pooja", "Meena",
                  "Divya", "Kirti", "Ritu", "Shalini", "Anjali", "Swati", "Nisha"]
LAST_NAMES = ["Sharma", "Verma", "Kumar", "Gupta", "Khan", "Mishra", "Tiwari",
              "Singh", "Joshi", "Yadav", "Dubey", "Sinha", "Pandey", "Nair",
              "Chauhan", "Rawat", "Agarwal", "Kapoor", "Saxena", "Malhotra"]

def _name(gender):
    fn = random.choice(FIRST_NAMES_M if gender == "MALE" else FIRST_NAMES_F)
    return f"{fn} {random.choice(LAST_NAMES)}"

def _uid(prefix, n, width=6):
    return f"{prefix}{n:0{width}d}"

def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))

def jitter(lat, lon, radius_km):
    dx = random.uniform(-radius_km, radius_km) / 111.0
    dy = random.uniform(-radius_km, radius_km) / (111.0 * math.cos(math.radians(lat)))
    return round(lat + dx, 6), round(lon + dy, 6)

def rand_dt(d: date, h_lo=9, h_hi=18):
    return datetime(d.year, d.month, d.day, random.randint(h_lo, h_hi), random.randint(0, 59))

# NCR bounding box customers scatter across (independent of agent home zones)
NCR_LAT_RANGE = (28.35, 28.75)
NCR_LON_RANGE = (76.95, 77.55)

CITY_BOUNDS = [
    ("Delhi",         "Delhi",          28.55, 28.75, 77.05, 77.30),
    ("Gurugram",      "Haryana",        28.35, 28.50, 76.95, 77.12),
    ("Noida",         "Uttar Pradesh",  28.50, 28.65, 77.30, 77.45),
    ("Greater Noida", "Uttar Pradesh",  28.42, 28.50, 77.45, 77.55),
]

def city_for(lat, lon):
    for city, state, lat_lo, lat_hi, lon_lo, lon_hi in CITY_BOUNDS:
        if lat_lo <= lat <= lat_hi and lon_lo <= lon <= lon_hi:
            return city, state
    return "Delhi", "Delhi"

AGENT_HOMES = [
    ("Lajpat Nagar III, New Delhi", 28.5641, 77.2432),
    ("Sector 44, Gurugram",         28.4552, 77.0716),
    ("DLF Phase 2, Gurugram",       28.4793, 77.0861),
    ("Rohini Sector 11, New Delhi", 28.7008, 77.1162),
    ("Sector 18, Noida",            28.5677, 77.3285),
    ("Sohna Road, Gurugram",        28.4310, 77.0380),
    ("Dwarka Sector 6, New Delhi",  28.5921, 77.0460),
    ("Sector 62, Noida",            28.6265, 77.3667),
    ("Sector 15, Gurugram",         28.4836, 77.0487),
    ("Saket, New Delhi",            28.5225, 77.2112),
    ("Sector 44, Noida",            28.5573, 77.3478),
    ("Sector 56, Gurugram",         28.4230, 77.0945),
    ("Janakpuri, New Delhi",        28.6219, 77.0855),
    ("Sector 12, Greater Noida",    28.4744, 77.5040),
    ("Palam Vihar, Gurugram",       28.5143, 77.0345),
    ("Sector 37, Noida",            28.5730, 77.3262),
    ("Golf Course Rd, Gurugram",    28.4620, 77.1059),
    ("Mayur Vihar Phase 1, Delhi",  28.6080, 77.2958),
]
LANGUAGES = ["HINDI", "ENGLISH", "PUNJABI", "URDU", "HARYANVI"]
SPECIALIZATIONS = ["GENERAL", "LEGAL", "NPA"]
VEHICLES = ["TWO_WHEELER", "FOUR_WHEELER", "PUBLIC_TRANSPORT"]
LOAN_TYPES = ["PERSONAL", "HOME", "AUTO", "GOLD", "BUSINESS", "CREDIT_CARD"]
SECURED_TYPES = {"HOME", "AUTO", "GOLD"}
SEGMENTS = ["SALARIED", "SELF_EMPLOYED", "BUSINESS_OWNER", "RETIRED", "HOMEMAKER"]

# ─── 1. Agents ────────────────────────────────────────────────────────────────
def generate_agents():
    rows = []
    genders = ["FEMALE"] * 6 + ["MALE"] * (N_AGENTS - 6)
    random.shuffle(genders)
    for i in range(N_AGENTS):
        territory, lat, lon = AGENT_HOMES[i]
        tier = random.choices(["TIER_1", "TIER_2", "TIER_3"], weights=[25, 40, 35])[0]
        ranking = {"TIER_1": random.uniform(72, 100),
                   "TIER_2": random.uniform(45, 72),
                   "TIER_3": random.uniform(15, 45)}[tier]
        rows.append({
            "id": _uid("AGT", i + 1, 3),
            "user_id": _uid("USR_AGT", i + 1, 3),
            "employee_code": f"EMP{i+1:04d}",
            "id_card_number": f"TIQID{i+1:05d}",
            "agency_id": "AGENCY-TIQ-001",
            "full_name": _name(genders[i]),
            "gender": genders[i],
            "base_latitude": lat, "base_longitude": lon,
            "last_known_latitude": lat, "last_known_longitude": lon,
            "last_location_update": datetime.now().isoformat(),
            "territory": territory,
            "languages_spoken": random.sample(LANGUAGES, random.randint(1, 3)),
            "specialization": random.choice(SPECIALIZATIONS),
            "max_cases_per_day": random.randint(10, 18),
            "vehicle_type": random.choice(VEHICLES),
            "status": "ON_DUTY" if random.random() > 0.1 else "OFF_DUTY",
            "tier": tier,
            "ranking_score": round(ranking, 2),
            "lifetime_collection_rate": round(random.uniform(0.2, 0.7), 3),
            "current_month_visits": 0, "current_month_collections": 0.0,
            "current_month_ptps_set": 0, "current_month_ptps_honored": 0,
            "sos_active": False, "sos_triggered_at": None,
            "fcm_token": None, "manager_user_id": None,
            "created_at": datetime.combine(SIM_START, datetime.min.time()).isoformat(),
            "updated_at": datetime.now().isoformat(),
        })
    return pd.DataFrame(rows)

# ─── 2. Customers ─────────────────────────────────────────────────────────────
def generate_customers():
    rows = []
    for i in range(N_CUSTOMERS):
        lat = random.uniform(*NCR_LAT_RANGE)
        lon = random.uniform(*NCR_LON_RANGE)
        city, state = city_for(lat, lon)
        gender = random.choice(["MALE", "MALE", "FEMALE"])
        cibil = random.randint(300, 700)
        dpd_hint = random.choices(
            [35, 45, 55, 65, 75, 85, 95, 110, 140, 180, 240],
            weights=[10, 9, 8, 8, 8, 7, 7, 6, 5, 4, 3])[0]
        risk_base = min(dpd_hint / 90 * 55 + (750 - cibil) / 750 * 45, 100)
        risk_score = round(min(100, max(25, risk_base + random.uniform(-8, 8))), 1)
        risk_cat = ("CRITICAL" if risk_score >= 80 else
                    "HIGH" if risk_score >= 60 else
                    "MEDIUM" if risk_score >= 35 else "LOW")
        rows.append({
            "id": _uid("CUST", i + 1),
            "customer_ref": f"CUST{i+1:06d}",
            "full_name": _name(gender),
            "date_of_birth": (date(1963, 1, 1) + timedelta(days=random.randint(0, 13500))).isoformat(),
            "gender": gender,
            "pan_masked": f"XXXXX{random.randint(1000,9999)}X",
            "aadhaar_masked": f"XXXXXXXX{random.randint(1000,9999)}",
            "phone_primary": f"9{random.randint(100000000,999999999)}",
            "phone_alternate": f"8{random.randint(100000000,999999999)}" if random.random() > 0.45 else None,
            "email": None,
            "address_line1": f"House {random.randint(1,999)}, {territory}" if (territory := random.choice(AGENT_HOMES)[0]) else None,
            "address_line2": None,
            "city": city, "state": state, "pincode": str(random.randint(110001, 201310)),
            "latitude": round(lat, 6), "longitude": round(lon, 6),
            "risk_category": risk_cat, "risk_score": risk_score, "cibil_score": cibil,
            "preferred_contact_start": random.choice([8, 9, 10, 14, 16]),
            "preferred_contact_end": random.choice([12, 13, 18, 19, 20]),
            "language_preference": random.choice(LANGUAGES),
            "customer_segment": random.choice(SEGMENTS),
            "is_hostile": random.random() < 0.08,
            "do_not_contact": random.random() < 0.03,
            "fraud_flag": random.random() < 0.02,
            "complaints_raised": np.random.poisson(0.3),
            "tags": [],
            "created_at": datetime.combine(SIM_START, datetime.min.time()).isoformat(),
            "updated_at": datetime.now().isoformat(),
        })
    return pd.DataFrame(rows)

# ─── 3. Loans ─────────────────────────────────────────────────────────────────
def recovery_potential(dpd, loan_type, risk_score):
    if dpd <= 60:
        w = [50, 30, 20]
    elif dpd <= 90:
        w = [20, 45, 35]
    else:
        w = [8, 22, 70]
    if loan_type in SECURED_TYPES:
        w[0] += 8; w[2] -= 8
    if risk_score >= 75:
        w[0] -= 12; w[2] += 12
    elif risk_score <= 45:
        w[0] += 8; w[2] -= 8
    w = [max(1, x) for x in w]
    return random.choices(["HIGH", "MEDIUM", "LOW"], weights=w)[0]

def plan_installments(overdue_amount):
    """Bank splits the outstanding amount into 1-6 installments, scaled by size —
    each installment is what gets sent to the agency as one case. The list always
    sums exactly to overdue_amount."""
    if overdue_amount < 20000:
        n = 3
    elif overdue_amount < 45000:
        n = 4
    elif overdue_amount < 80000:
        n = 5
    elif overdue_amount < 150000:
        n = 6
    else:
        n = 8
    if n == 1:
        return [round(overdue_amount, -2)]
    parts = [round(overdue_amount / n * random.uniform(0.85, 1.15), -2) for _ in range(n - 1)]
    parts.append(round(overdue_amount - sum(parts), -2))
    parts[-1] = max(500.0, parts[-1])
    return parts

def generate_loans(customers):
    rows = []
    cust_ids = customers["id"].tolist()
    # every customer gets >=1 loan, remainder distributed randomly for a few multi-loan customers
    loan_customer_ids = cust_ids.copy()
    extra = N_LOANS - len(cust_ids)
    loan_customer_ids += random.choices(cust_ids, k=max(0, extra))
    random.shuffle(loan_customer_ids)
    cust_lookup = customers.set_index("id")
    for i, cid in enumerate(loan_customer_ids[:N_LOANS]):
        cust_risk = cust_lookup.loc[cid, "risk_score"]
        dpd = random.choices(
            [35, 45, 55, 65, 75, 85, 95, 110, 140, 180, 240],
            weights=[10, 9, 8, 8, 8, 7, 7, 6, 5, 4, 3])[0]
        bucket = "BUCKET_2" if dpd <= 60 else "BUCKET_3" if dpd <= 90 else "NPA"
        loan_type = random.choice(LOAN_TYPES)
        sanctioned = round(random.uniform(50000, 1500000), -3)
        outstanding_principal = round(sanctioned * random.uniform(0.3, 0.85), -2)
        overdue = round(outstanding_principal * random.uniform(0.05, 0.35), -2)
        emi = round(sanctioned / random.randint(12, 60), -1)
        rp = recovery_potential(dpd, loan_type, cust_risk)
        rows.append({
            "id": _uid("LOAN", i + 1),
            "loan_account_number": f"LN{i+1:08d}",
            "customer_id": cid,
            "loan_type": loan_type,
            "bank_name": "ABC Bank",
            "branch_code": f"BR{random.randint(100,999)}",
            "sanctioned_amount": sanctioned,
            "disbursed_amount": sanctioned,
            "outstanding_principal": outstanding_principal,
            "total_outstanding": round(outstanding_principal + overdue * 0.15, -2),
            "overdue_amount": overdue,
            "emi_amount": emi,
            "disbursement_date": (SIM_START - timedelta(days=random.randint(200, 1500))).isoformat(),
            "maturity_date": (SIM_START + timedelta(days=random.randint(200, 1800))).isoformat(),
            "last_payment_date": (SIM_START - timedelta(days=dpd)).isoformat(),
            "next_due_date": (SIM_START - timedelta(days=dpd - 30)).isoformat(),
            "dpd": dpd, "dpd_bucket": bucket,
            "status": "DEFAULT" if dpd > 90 else "OVERDUE",
            "interest_rate": round(random.uniform(9, 18), 2),
            "outstanding_interest": round(overdue * 0.1, -1),
            "penal_charges": round(overdue * 0.03, -1),
            "tenure_months": random.randint(12, 60),
            "last_payment_amount": emi,
            "npa_flag": dpd > 90,
            "legal_status": "NONE" if dpd <= 120 else random.choice(["NONE", "NOTICE_SENT"]),
            "settlement_status": "NONE",
            "bank_risk_score": round(min(100, cust_risk + random.uniform(-5, 5)), 1),
            "collection_priority_score": round(min(100, (dpd / 240 * 60) + (overdue / 300000 * 40)), 1),
            "recovery_potential": rp,
            "installment_plan": plan_installments(overdue),   # bank's own installment split — each entry becomes one case
            "created_at": datetime.combine(SIM_START, datetime.min.time()).isoformat(),
            "updated_at": datetime.now().isoformat(),
        })
    return pd.DataFrame(rows)

# ─── 4/5. Cases + Visits, generated together (installment-driven, event-based) ──
# Each loan has a bank-set installment_plan (see generate_loans). Installment 1
# arrives on its own schedule; installment N+1 is only created once installment
# N's case has actually played out — timed off the agent's own last reported
# PTP date if one exists, otherwise off the bank's own ~30-day fallback cadence.
# Case creation and visit simulation therefore have to happen in one
# chronological pass — installment N+1's arrival date depends on what
# happened during installment N's visits, which didn't exist yet under the
# old two-phase (all cases, then all visits) design.
TIER_MULT = {"TIER_1": 1.18, "TIER_2": 1.0, "TIER_3": 0.8}
BAD_OUTCOMES = {"RTP", "DISPUTE"}   # the only outcomes that count as a failed pairing
NOT_MET_OUTCOMES = ["NOT_AVAILABLE", "ADDRESS_ISSUE", "REVISIT"]

def _next_visit_date(prev_visit_date, prev_outcome, prev_committed_date):
    """How long until the next visit, given what happened at the last one."""
    if prev_outcome in ("PTP", "PART_PAID_PTP") and prev_committed_date is not None:
        # follow up right around the promised date, not on some unrelated schedule
        gap = (prev_committed_date - prev_visit_date).days + random.randint(0, 2)
        return prev_visit_date + timedelta(days=max(1, gap))
    if prev_outcome == "PART_PAID":
        # customer is engaged and already paying — chase the remainder soon
        return prev_visit_date + timedelta(days=random.randint(3, 7))
    if prev_outcome in ("RTP", "DISPUTE"):
        # case was just reassigned — the new agent starts fresh, fairly soon
        return prev_visit_date + timedelta(days=random.randint(3, 10))
    if prev_outcome == "NOT_AVAILABLE":
        # nothing learned yet — retry again before too long
        return prev_visit_date + timedelta(days=random.randint(2, 5))
    if prev_outcome == "REVISIT":
        # customer asked for a specific later time (docs not ready, etc.)
        return prev_visit_date + timedelta(days=random.randint(3, 7))
    return prev_visit_date + timedelta(days=random.randint(3, 10))

def next_business_day(d):
    while d.weekday() == 6:
        d += timedelta(days=1)
    return d

# ─── Agent skill walk: an independent weekly time series that DRIVES outcomes ──
# (rather than being derived from them afterward — that would be circular: a
# case's outcome can't be caused by a performance number that's itself computed
# from that same case's outcome). Case simulation looks an agent's skill up
# as-of the relevant date; agent_performance later just reports this same walk
# alongside the visit activity it produced, so the two are always consistent.
PERF_START = SIM_START - timedelta(weeks=5)

def build_weeks():
    week0 = PERF_START - timedelta(days=PERF_START.weekday())
    last_week = TODAY - timedelta(days=TODAY.weekday())
    weeks, w = [], week0
    while w <= last_week:
        weeks.append(w)
        w += timedelta(days=7)
    return weeks

def build_days(end=None):
    end = end or TODAY
    days, d = [], SIM_START
    while d <= end:
        if d.weekday() != 6:   # skip Sunday
            days.append(d)
        d += timedelta(days=1)
    return days

FUTURE_LEAVE_HORIZON = 14   # planned-leave visibility beyond TODAY — already-approved requests, not predictions

def week_of(d):
    return d - timedelta(days=d.weekday())

def tier_for(score):
    return "TIER_1" if score >= 72 else "TIER_2" if score >= 45 else "TIER_3"

def build_skill_walks(agents_df, weeks):
    walks = {}
    for a in agents_df.to_dict("records"):
        score = a["ranking_score"]
        drift = np.random.normal(0, 0.3)   # a slow personal trend, fixed per agent — genuinely improving or declining
        walk = {}
        for wk in weeks:
            score = float(np.clip(score + drift + np.random.normal(0, 2.5), 5, 100))
            walk[wk] = score
        walks[a["id"]] = walk
    return walks

def build_attendance(agents_df, days):
    """Day-varying attendance, not a fixed on/off for the whole simulation.
    2-state Markov chain per agent (present/absent) calibrated so ~15/18 agents
    are present on a typical day, with absences clustering in short blocks
    (~2.5 days) rather than isolated random days.
    """
    P_STAY_ABSENT_TO_PRESENT = 0.40   # ~2.5-day average absence block
    P_PRESENT_TO_ABSENT = 0.08        # ~12.5-day average present streak -> ~17% absent overall
    attendance = {}
    for a in agents_df.to_dict("records"):
        present = random.random() < 0.833   # start near the long-run average
        day_map = {}
        for d in days:
            if present:
                present = random.random() >= P_PRESENT_TO_ABSENT
            else:
                present = random.random() < P_STAY_ABSENT_TO_PRESENT
            day_map[d] = present
        attendance[a["id"]] = day_map
    return attendance

def is_present(attendance, agent_id, d):
    return attendance[agent_id].get(d, True)

def skill_at(walks, agent_id, d):
    wk = week_of(d)
    agent_walk = walks[agent_id]
    if wk not in agent_walk:
        known = sorted(agent_walk)
        wk = known[0] if wk < known[0] else known[-1]
    score = agent_walk[wk]
    return score, tier_for(score)

def simulate_case_visits(case, cust, agent_rows, agent_lookup, v_ctr, walks, attendance):
    """Runs one case's full visit sequence (mid-case reassignment on a failed
    pairing, outcome-driven spacing). Returns (visit_rows, new_v_ctr, patch,
    last_ptp_committed_date) — the last value is what schedules the loan's
    next installment, if any.
    """
    n_visits = case["visit_count"]
    original_agent_id = case["agent_id"]
    if n_visits == 0:
        return [], v_ctr, {"original_agent_id": original_agent_id, "reassignment_count": 0}, None

    span_end = case["_resolution_date"] if case["_is_resolved"] else TODAY
    visits = []
    active_agent_id = case["agent_id"]
    effective_final_collected = case["collected_amount"]
    trigger_used = False
    switched = False
    collected_so_far = 0.0
    empty_ptp_streak = 0

    visit_date = min(case["_allocation_dt"] + timedelta(days=random.randint(1, 5)), span_end)
    prev_outcome = None
    prev_committed_date = None
    prev_check_in = None
    committed_date = None

    for vi in range(n_visits):
        if vi > 0:
            visit_date = min(_next_visit_date(visit_date, prev_outcome, prev_committed_date), span_end)
        is_last = vi == n_visits - 1

        if is_last and case["_is_resolved"]:
            if case["status"] == "PAID":
                outcome = "PAID_FULL"
            elif case["status"] == "PARTIALLY_PAID":
                outcome = random.choice(["PART_PAID", "PART_PAID_PTP"])
            elif case["status"] == "ESCALATED":
                outcome = random.choice(["RTP", "DISPUTE"])
            else:
                outcome = "PAID_FULL"
        else:
            weights_ok = [18, 23, 33, 17, 13, 4]
            outcome = random.choices(
                ["PART_PAID", "PTP", "PART_PAID_PTP", "REVISIT", "NOT_AVAILABLE", "DISPUTE"],
                weights=weights_ok)[0] if case["_recovery_prob"] > 0.3 else random.choices(
                ["NOT_AVAILABLE", "REVISIT", "PTP", "RTP"], weights=[48, 27, 20, 5])[0]

        customer_met = outcome not in ("NOT_AVAILABLE", "ADDRESS_ISSUE")
        clat, clon = jitter(cust["latitude"], cust["longitude"], 0.15)
        if prev_check_in is not None and visit_date == prev_check_in.date():
            # clamped onto the same day as the previous visit — keep it strictly later,
            # don't draw an independent random hour (that can scramble visit order)
            check_in = min(prev_check_in + timedelta(minutes=random.randint(30, 180)),
                            datetime.combine(visit_date, datetime.max.time().replace(microsecond=0)))
        else:
            check_in = rand_dt(visit_date)
        check_out = check_in + timedelta(minutes=random.randint(10, 40))
        prev_check_in = check_in
        visit_agent_id = active_agent_id

        visit_id = _uid("VISIT", v_ctr + 1, 7)
        visit_row = {
            "id": visit_id, "case_id": case["id"], "agent_id": visit_agent_id,
            "check_in_latitude": clat, "check_in_longitude": clon,
            "check_in_time": check_in.isoformat(), "check_out_time": check_out.isoformat(),
            "distance_from_customer_metres": round(random.uniform(15, 250), 1),
            "geo_verified": random.random() < 0.95,
            "within_contact_hours": cust["preferred_contact_start"] <= check_in.hour <= cust["preferred_contact_end"],
            "customer_met": customer_met,
            "outcome": outcome,
            "person_met": ("BORROWER" if customer_met and random.random() < 0.75 else
                           "FAMILY_MEMBER" if customer_met else None),
            "default_reason": None,
            "not_met_reason": random.choice(["LOCKED_HOUSE", "OUT_OF_STATION", "AT_WORK"]) if outcome in NOT_MET_OUTCOMES else None,
            "visit_number": vi + 1,
            "selfie_photo_key": f"visits/{visit_id}/selfie.jpg" if customer_met else None,
            "agent_photo_key": f"visits/{visit_id}/agent.jpg" if customer_met else None,
            "borrower_photo_key": f"visits/{visit_id}/borrower.jpg" if customer_met else None,
            "object_photo_key": f"visits/{visit_id}/object.jpg" if customer_met else None,
            "agent_photo_lat": clat if customer_met else None,
            "agent_photo_lon": clon if customer_met else None,
            "agent_photo_accuracy": round(random.uniform(3, 15), 1) if customer_met else None,
            "agent_photo_altitude": round(random.uniform(190, 260), 1) if customer_met else None,
            "agent_photo_captured_at": check_in.isoformat() if customer_met else None,
            "borrower_photo_lat": clat if customer_met else None,
            "borrower_photo_lon": clon if customer_met else None,
            "borrower_photo_accuracy": round(random.uniform(3, 15), 1) if customer_met else None,
            "borrower_photo_altitude": round(random.uniform(190, 260), 1) if customer_met else None,
            "borrower_photo_captured_at": check_in.isoformat() if customer_met else None,
            "object_photo_lat": clat if customer_met else None,
            "object_photo_lon": clon if customer_met else None,
            "object_photo_accuracy": round(random.uniform(3, 15), 1) if customer_met else None,
            "object_photo_altitude": round(random.uniform(190, 260), 1) if customer_met else None,
            "object_photo_captured_at": check_in.isoformat() if customer_met else None,
            "agent_photo_sha256": uuid.uuid4().hex + uuid.uuid4().hex if customer_met else None,
            "borrower_photo_sha256": uuid.uuid4().hex + uuid.uuid4().hex if customer_met else None,
            "object_photo_sha256": uuid.uuid4().hex + uuid.uuid4().hex if customer_met else None,
            "device_id": f"DEVICE-{visit_agent_id}",
            "agent_recording_key": f"visits/{visit_id}/agent_audio.m4a" if customer_met else None,
            "borrower_recording_key": f"visits/{visit_id}/borrower_audio.m4a" if customer_met else None,
            "agent_recording_transcript": None,
            "borrower_recording_transcript": None,
            "property_type": random.choice(["APARTMENT", "INDEPENDENT_HOUSE", "COMMERCIAL", "SHOP"]) if customer_met else None,
            "occupancy_status": random.choice(["OWNER_OCCUPIED", "RENTED", "VACANT"]) if customer_met else None,
            "vehicle_present": random.random() < 0.4 if customer_met else None,
            "business_running": random.random() < 0.3 if customer_met else None,
            "ai_visit_note": None,
            "payment_amount": None, "payment_mode": None, "payment_status": None,
            "payment_receipt_number": None, "payment_upi_reference": None,
            "payment_cheque_number": None, "payment_bank_reference": None,
            "payment_receipt_photo_key": None, "payment_date": None,
            "payment_verified_at": None, "payment_verified_by_id": None,
            "payment_receipt_sms_sent": None,
            "ptp_committed_amount": None, "ptp_committed_date": None,
            "ptp_actual_paid_amount": None, "ptp_status": None,
            "ptp_customer_reason": None, "ptp_agent_notes": None,
            "ptp_follow_up_date": None, "ptp_reminder_sent": None,
            "ptp_reminder_sent_at": None, "ptp_reschedule_count": None,
            "ptp_parent_ptp_id": None,
            "created_at": check_in.isoformat(), "updated_at": check_in.isoformat(),
        }
        visits.append(visit_row)
        v_ctr += 1

        if outcome in ("PAID_FULL", "PART_PAID", "PART_PAID_PTP"):
            if outcome == "PAID_FULL":
                amount = round(case["target_amount"] - collected_so_far, -1)
            else:
                remaining = effective_final_collected - collected_so_far
                amount = round(max(500, remaining * (1.0 if is_last else random.uniform(0.4, 0.9))), -1)
            amount = max(0, min(amount, case["target_amount"] - collected_so_far))
            collected_so_far += amount
            pay_date = check_in
            pay_mode = random.choice(["CASH", "UPI", "CHEQUE"])
            is_verified = (TODAY - visit_date).days > 3
            visit_row.update({
                "payment_amount": amount,
                "payment_mode": pay_mode,
                "payment_status": "VERIFIED" if is_verified else "PENDING_VERIFICATION",
                "payment_receipt_number": f"RCPT{v_ctr:07d}",
                "payment_upi_reference": f"UPI{random.randint(10**9,10**10-1)}" if pay_mode == "UPI" else None,
                "payment_cheque_number": str(random.randint(100000, 999999)) if pay_mode == "CHEQUE" else None,
                "payment_bank_reference": None, "payment_receipt_photo_key": None,
                "payment_date": pay_date.isoformat(),
                "payment_verified_at": (pay_date + timedelta(days=1)).isoformat() if is_verified else None,
                "payment_verified_by_id": "ML_ENGINE_V1" if is_verified else None,
                "payment_receipt_sms_sent": True,
            })

        if outcome in ("PTP", "PART_PAID_PTP"):
            committed_amount = round(case["target_amount"] - collected_so_far, -1)
            committed_date = visit_date + timedelta(days=random.randint(3, 15))
            if committed_date < TODAY:
                honored = case["status"] in ("PAID", "PARTIALLY_PAID") and case["_collected_fraction_final"] > 0.5
                ptp_status = "HONORED" if honored else "BROKEN"
            else:
                ptp_status = "ACTIVE"
            visit_row.update({
                "ptp_committed_amount": committed_amount,
                "ptp_committed_date": committed_date.isoformat(),
                "ptp_actual_paid_amount": committed_amount if ptp_status == "HONORED" else 0.0,
                "ptp_status": ptp_status,
                "ptp_customer_reason": None, "ptp_agent_notes": None,
                "ptp_follow_up_date": (committed_date + timedelta(days=3)).isoformat(),
                "ptp_reminder_sent": True,
                "ptp_reminder_sent_at": (committed_date - timedelta(days=1)).isoformat(),
                "ptp_reschedule_count": 1 if ptp_status == "BROKEN" and random.random() < 0.3 else 0,
                "ptp_parent_ptp_id": None,
            })

        if outcome == "PTP":
            empty_ptp_streak += 1
        elif outcome in ("PAID_FULL", "PART_PAID", "PART_PAID_PTP"):
            empty_ptp_streak = 0

        trigger = (not trigger_used) and (not is_last) and (
            outcome in BAD_OUTCOMES or empty_ptp_streak >= 3)
        if trigger:
            trigger_used = True
            candidates = [a for a in agent_rows if a["id"] != active_agent_id and is_present(attendance, a["id"], visit_date)]
            if candidates:
                old_score, old_tier = skill_at(walks, active_agent_id, visit_date)
                old_tier_mult = TIER_MULT[old_tier]
                dists = [haversine_km(cust["latitude"], cust["longitude"], a["base_latitude"], a["base_longitude"]) for a in candidates]
                cand_skill = [skill_at(walks, a["id"], visit_date) for a in candidates]
                weights = np.array([TIER_MULT[tier] * (score / 100) * 100 - d * 1.2
                                    for (score, tier), d in zip(cand_skill, dists)])
                weights = np.clip(weights, 0.01, None)
                new_agent = candidates[np.random.choice(len(candidates), p=weights / weights.sum())]
                new_tier_mult = TIER_MULT[skill_at(walks, new_agent["id"], visit_date)[1]]
                multiplier = float(np.clip(0.6 + 0.9 * (new_tier_mult / old_tier_mult) + np.random.normal(0, 0.1), 0.4, 1.8))
                active_agent_id = new_agent["id"]
                switched = True
            else:
                multiplier = float(np.clip(0.7 + np.random.normal(0, 0.1), 0.3, 1.1))

            remaining_original = max(0.0, case["collected_amount"] - collected_so_far)
            effective_final_collected = min(case["target_amount"], collected_so_far + remaining_original * multiplier)

        prev_outcome = outcome
        prev_committed_date = committed_date if outcome in ("PTP", "PART_PAID_PTP") else None

    last_ptp_committed_date = prev_committed_date

    if trigger_used:
        final_fraction = collected_so_far / case["target_amount"]
        if case["_is_resolved"]:
            if final_fraction >= 0.92:
                new_status, new_escalated = "PAID", False
            elif final_fraction >= 0.08:
                new_status, new_escalated = "PARTIALLY_PAID", False
            else:
                new_status = "ESCALATED" if cust["risk_score"] >= 55 else "CLOSED"
                new_escalated = new_status == "ESCALATED"
        else:
            new_status, new_escalated = case["status"], case["is_escalated"]
        patch = {
            "collected_amount": round(collected_so_far, 1),
            "status": new_status,
            "is_escalated": new_escalated,
            "agent_id": active_agent_id,
            "original_agent_id": original_agent_id,
            "reassignment_count": 1 if switched else 0,
        }
    else:
        patch = {"original_agent_id": original_agent_id, "reassignment_count": 0}

    return visits, v_ctr, patch, last_ptp_committed_date

def generate_cases_and_visits(customers, loans, agents, walks, attendance, days):
    cust_lookup = customers.set_index("id")
    loan_lookup = loans.set_index("id").to_dict("index")
    for lid, l in loan_lookup.items():
        l["id"] = lid
    agent_rows = agents.to_dict("records")
    agent_lookup = agents.set_index("id")

    # seed each loan's installment-1 arrival on some business day across the window
    pending = []
    for loan_id in loan_lookup:
        pending.append({"day": random.choice(days), "loan_id": loan_id, "installment_idx": 0})

    loan_case_history = {}
    cases = []
    all_visits = []
    v_ctr = 0
    case_counter = 0
    MAX_CASES = 45000   # safety valve — real volume is driven by loans x installments now

    def new_assignments_today(as_of_day):
        # max_cases_per_day caps how many NEW cases an agent can be handed on
        # a single day — not their total standing open caseload (which can be
        # much larger, built up over many days of assignments)
        oc = {a["id"]: 0 for a in agent_rows}
        for c in cases:
            if c["_allocation_dt"] == as_of_day:
                oc[c["agent_id"]] += 1
        return oc

    for day in days:
        if case_counter >= MAX_CASES:
            break
        todays_pending = [p for p in pending if p["day"] == day]
        if not todays_pending:
            continue
        oc = new_assignments_today(day)

        for p in todays_pending:
            if case_counter >= MAX_CASES:
                break
            loan = loan_lookup[p["loan_id"]]
            installment_idx = p["installment_idx"]
            target_amount = loan["installment_plan"][installment_idx]
            cust = cust_lookup.loc[loan["customer_id"]]

            hist = loan_case_history.get(loan["id"], [])
            prev_case = hist[-1] if hist else None
            prev_agent_id = prev_case["agent_id"] if prev_case else None
            prev_negative = prev_case is not None and prev_case["status"] == "ESCALATED"
            prev_positive = prev_case is not None and prev_case["status"] in ("PAID", "PARTIALLY_PAID", "CLOSED")

            priority = ("CRITICAL" if cust["risk_score"] >= 80 or loan["dpd"] > 150 else
                        "HIGH" if cust["risk_score"] >= 60 or loan["dpd"] > 90 else
                        "MEDIUM" if cust["risk_score"] >= 35 else "LOW")
            rp = loan["recovery_potential"]
            resolution_days = {"HIGH": random.randint(3, 9),
                                "MEDIUM": random.randint(6, 14),
                                "LOW": random.randint(10, 20)}[rp]
            resolution_date = day + timedelta(days=resolution_days)

            eligible = []
            for a in agent_rows:
                if not is_present(attendance, a["id"], day):
                    continue
                if oc[a["id"]] >= a["max_cases_per_day"]:
                    continue
                if prev_negative and a["id"] == prev_agent_id:
                    continue   # this agent-customer pairing already failed once — don't repeat it
                dist = haversine_km(cust["latitude"], cust["longitude"], a["base_latitude"], a["base_longitude"])
                lang_ok = cust["language_preference"] in a["languages_spoken"]
                skill_score, skill_tier = skill_at(walks, a["id"], day)
                tier_mult = {"TIER_1": 1.15, "TIER_2": 1.0, "TIER_3": 0.85}[skill_tier]
                lang_bonus = 1.05 if lang_ok else 0.95
                continuity_bonus = 1.6 if (prev_positive and a["id"] == prev_agent_id) else 1.0
                score = tier_mult * lang_bonus * continuity_bonus * (skill_score / 100) * 100 - dist * 1.2
                eligible.append((a, dist, score))
            if not eligible:
                continue

            eligible.sort(key=lambda x: -x[2])
            top = eligible[:min(5, len(eligible))]
            weights = np.array([max(0.01, s) for _, _, s in top])
            probs = weights / weights.sum()
            agent, dist, score = top[np.random.choice(len(top), p=probs)]

            base_prob = {"HIGH": 0.72, "MEDIUM": 0.42, "LOW": 0.15}[rp]
            _, agent_tier_now = skill_at(walks, agent["id"], day)
            tier_mult = {"TIER_1": 1.18, "TIER_2": 1.0, "TIER_3": 0.8}[agent_tier_now]
            dist_factor = 1.0 if dist <= 15 else max(0.75, 1 - (dist - 15) * 0.01)
            recovery_prob = float(np.clip(base_prob * tier_mult * dist_factor + np.random.normal(0, 0.08), 0.02, 0.97))
            collected_fraction_final = float(np.clip(
                np.random.beta(recovery_prob * 8 + 0.5, (1 - recovery_prob) * 8 + 0.5), 0, 1))

            days_elapsed = (TODAY - day).days
            is_resolved = TODAY >= resolution_date
            progress = min(1.0, days_elapsed / max(1, resolution_days))
            collected_fraction_now = (collected_fraction_final if is_resolved
                                       else collected_fraction_final * progress * random.uniform(0.7, 1.0))
            collected_amount = round(collected_fraction_now * target_amount, -1)

            if is_resolved:
                if collected_fraction_final >= 0.92:
                    status = "PAID"
                elif collected_fraction_final >= 0.08:
                    status = "PARTIALLY_PAID"
                else:
                    status = "ESCALATED" if cust["risk_score"] >= 55 else "CLOSED"
            else:
                if days_elapsed < 3:
                    status = "ASSIGNED"
                elif collected_fraction_now > 0.05:
                    status = random.choice(["IN_PROGRESS", "PTP_SET", "PARTIALLY_PAID"])
                else:
                    status = random.choice(["IN_PROGRESS", "PTP_SET"])
                if priority == "CRITICAL" and days_elapsed > 20 and random.random() < 0.3:
                    status = "ESCALATED"

            is_escalated = status == "ESCALATED"
            visit_count = 0 if status == "ASSIGNED" else min(5, max(1, int(days_elapsed / max(4, resolution_days / 4))))

            case_id = _uid("CASE", case_counter + 1, 7)
            case = {
                "id": case_id,
                "case_number": f"CASE-{day.strftime('%Y%m')}-{case_counter+1:05d}",
                "customer_id": cust.name,
                "loan_id": loan["id"],
                "agent_id": agent["id"],
                "assigned_by_id": "ML_ENGINE_V1",
                "status": status,
                "priority": priority,
                "installment_number": installment_idx + 1,
                "target_amount": target_amount,
                "collected_amount": collected_amount,
                "waiver_approved": 0.0,
                "allocation_date": day.isoformat(),
                "allocation_score": round(recovery_prob * 100 + np.random.normal(0, 5), 1),
                "is_ml_allocated": True,
                "visit_count": visit_count,
                "max_visits_allowed": 6,
                "resolved_at": datetime.combine(resolution_date, datetime.min.time()).isoformat() if is_resolved else None,
                "resolution_notes": None,
                "collection_stage": ("FIELD" if loan["dpd"] <= 60 else
                                      "PRE_LEGAL" if loan["dpd"] <= 90 else "NPA_RECOVERY"),
                "bank_ptp_date": None, "bank_ptp_amount": None, "bank_ptp_status": None,
                "bank_agent_remarks": None, "handover_notes": None,
                "is_escalated": is_escalated,
                "escalation_reason": random.choice(["NON_COOPERATION", "BROKEN_PTP", "DISPUTE"]) if is_escalated else None,
                "escalated_at": datetime.combine(resolution_date, datetime.min.time()).isoformat() if is_escalated else None,
                "escalation_notes": None,
                "created_at": datetime.combine(day, datetime.min.time()).isoformat(),
                "updated_at": datetime.now().isoformat(),
                "_allocation_dt": day, "_resolution_date": resolution_date,
                "_recovery_prob": recovery_prob, "_dist_km": round(dist, 2),
                "_collected_fraction_final": collected_fraction_final,
                "_is_resolved": is_resolved,
            }

            visit_rows, v_ctr, patch, last_ptp_date = simulate_case_visits(case, cust, agent_rows, agent_lookup, v_ctr, walks, attendance)
            case.update(patch)
            all_visits.extend(visit_rows)

            cases.append(case)
            loan_case_history.setdefault(loan["id"], []).append(case)
            oc[agent["id"]] += 1
            case_counter += 1

            # schedule the next installment, if any — timed off the agent's last
            # reported PTP date, or the bank's own ~3-week fallback if there wasn't one.
            # Only schedule once this episode has actually resolved — a real bank
            # wouldn't send the next installment while this one is still being worked.
            if installment_idx + 1 < len(loan["installment_plan"]) and case["_is_resolved"]:
                if last_ptp_date is not None:
                    next_day = last_ptp_date + timedelta(days=random.randint(0, 3))
                else:
                    next_day = case["_resolution_date"] + timedelta(days=random.randint(6, 14))
                next_day = next_business_day(next_day)
                if next_day <= TODAY:
                    pending.append({"day": next_day, "loan_id": loan["id"], "installment_idx": installment_idx + 1})

    return cases, pd.DataFrame(all_visits)

print("Generating agents, customers, loans, agent skill walks + attendance...")
agents_df = generate_agents()
customers_df = generate_customers()
loans_df = generate_loans(customers_df)
WEEKS = build_weeks()
DAYS = build_days()   # case generation + attendance stay bounded at TODAY; leave_requests is a separate, forward-looking generator
skill_walks = build_skill_walks(agents_df, WEEKS)   # independent time series — drives outcomes below, not derived from them
attendance = build_attendance(agents_df, DAYS)      # day-varying present/absent, not a fixed status for the whole run

print("Generating cases + visits (installment-driven, using time-varying agent skill + attendance)...")
cases_raw, visits_df = generate_cases_and_visits(customers_df, loans_df, agents_df, skill_walks, attendance, DAYS)
n_switched = sum(1 for c in cases_raw if c.get("reassignment_count") == 1)
print(f"  agents={len(agents_df)} customers={len(customers_df)} loans={len(loans_df)} cases={len(cases_raw)}")
print(f"  {n_switched} cases had their agent reassigned mid-case after an underperforming interaction")
print(f"  visits={len(visits_df)} ({visits_df['payment_amount'].notna().sum()} carry a payment, "
      f"{visits_df['ptp_status'].notna().sum()} carry a ptp)")

# agents.csv now reports each agent's CURRENT standing as the walk's last (this) week
# and today's actual attendance — so the static snapshot is always consistent with
# both its own performance history and its own attendance log
for a in agents_df.to_dict("records"):
    score, tier = skill_at(skill_walks, a["id"], TODAY)
    agents_df.loc[agents_df["id"] == a["id"], "ranking_score"] = round(score, 2)
    agents_df.loc[agents_df["id"] == a["id"], "tier"] = tier
    agents_df.loc[agents_df["id"] == a["id"], "status"] = "ON_DUTY" if is_present(attendance, a["id"], TODAY) else "OFF_DUTY"

# ─── 6. Agent performance (weekly panel, starts ~5 weeks before first case) ──
def generate_agent_performance(agents, visits_df, walks, weeks):
    vdt = pd.to_datetime(visits_df["check_in_time"])
    visits_df = visits_df.assign(_week_start=(vdt - pd.to_timedelta(vdt.dt.weekday, unit="D")).dt.date)

    rows = []
    ctr = 0
    for a in agents.to_dict("records"):
        for wk in weeks:
            av = visits_df[(visits_df["agent_id"] == a["id"]) & (visits_df["_week_start"] == wk)]
            total_visits = len(av)
            customer_met = int(av["customer_met"].sum()) if total_visits else 0
            total_collected = float(av["payment_amount"].sum()) if total_visits else 0.0
            ptps_set = int(av["ptp_status"].notna().sum())
            ptps_honored = int((av["ptp_status"] == "HONORED").sum())
            collection_rate = round(min(1.0, total_collected / max(1.0, total_collected + random.uniform(500, 5000))), 3) \
                if total_visits > 0 else 0.0

            # report the SAME walk value that actually drove this week's case outcomes — not
            # re-derived from total_collected, so the two are guaranteed consistent
            score, tier = skill_at(walks, a["id"], wk)

            rows.append({
                "id": _uid("PERF", ctr + 1), "agent_id": a["id"],
                "week_start": wk.isoformat(), "week_end": (wk + timedelta(days=6)).isoformat(),
                "total_visits": total_visits, "customer_met": customer_met,
                "total_collected": round(total_collected, 1), "ptps_set": ptps_set,
                "ptps_honored": ptps_honored, "collection_rate": collection_rate,
                "ranking_score": round(score, 2),
                "tier": tier,
                "created_at": datetime.combine(wk, datetime.min.time()).isoformat(),
                "updated_at": datetime.combine(wk, datetime.min.time()).isoformat(),
            })
            ctr += 1
    return pd.DataFrame(rows)

print("Generating agent_performance...")
perf_df = generate_agent_performance(agents_df, visits_df, skill_walks, WEEKS)
print(f"  agent_performance={len(perf_df)}")

# ─── 7. Beats (daily routes, last 21 days, derived from actual visits) ───────
LEAVE_TYPES = ["SICK_LEAVE", "CASUAL_LEAVE", "EARNED_LEAVE"]
LEAVE_REMARKS = ["Not feeling well", "Personal work", "Family function", "Approved leave", "Medical appointment"]

def generate_leave_requests(agents_df, future_start, horizon_days):
    """One row per leave REQUEST — a date range with a single status — not
    one independent row per day. Matches how leave is actually requested:
    an agent asks for a block of days off, and it's approved/pending as one
    unit, not decided separately for each day inside it.
    """
    requests = []
    end = future_start + timedelta(days=horizon_days)
    for a in agents_df.to_dict("records"):
        agent_id = a["id"]
        d = future_start
        while d <= end:
            if random.random() < 0.07:   # ~1 new request per agent across the horizon on average
                duration = random.randint(1, 4)
                leave_from = d
                leave_to = min(d + timedelta(days=duration - 1), end)
                requested_at = leave_from - timedelta(days=random.randint(3, 14))
                days_until = (leave_from - TODAY).days
                p_approved = 0.9 if days_until <= 3 else 0.7 if days_until <= 7 else 0.45
                status = "APPROVED" if random.random() < p_approved else "PENDING"
                requests.append({
                    "agent_id": agent_id, "leave_from": leave_from, "leave_to": leave_to,
                    "leave_type": random.choice(LEAVE_TYPES),
                    "leave_remarks": random.choice(LEAVE_REMARKS),
                    "status": status, "requested_at": requested_at,
                })
                d = leave_to + timedelta(days=1)   # next scan starts after this block
            else:
                d += timedelta(days=1)
    return requests

def build_leave_requests_table(requests):
    rows = []
    for i, r in enumerate(requests):
        rows.append({
            "id": _uid("LEAVE", i + 1, 6),
            "agent_id": r["agent_id"],
            "leave_from": r["leave_from"].isoformat(),
            "leave_to": r["leave_to"].isoformat(),
            "leave_type": r["leave_type"],
            "leave_remarks": r["leave_remarks"],
            "status": r["status"],
            "requested_at": datetime.combine(r["requested_at"], datetime.min.time()).isoformat(),
            "created_at": datetime.combine(r["requested_at"], datetime.min.time()).isoformat(),
            "updated_at": datetime.combine(r["requested_at"], datetime.min.time()).isoformat(),
        })
    return pd.DataFrame(rows)

def generate_beats(agents, cases_raw, visits_df, attendance, days):
    """One row per agent per business day (last 21 days) — present days carry
    a real route (possibly empty if nothing was due that day); absent days
    are marked is_leave_day=True, using the same attendance that gated
    allocation eligibility. This is the attendance record — no separate table
    needed for HISTORY, since it's naturally one-row-per-agent-per-day
    already. Forward-looking leave requests live in their own table
    (leave_requests) instead — a date-range request doesn't fit this
    per-day, route-shaped table cleanly.
    """
    agent_lookup = agents.set_index("id")
    case_lookup = {c["id"]: c for c in cases_raw}
    v = visits_df.copy()
    v["_date"] = pd.to_datetime(v["check_in_time"]).dt.date
    window_start = TODAY - timedelta(days=21)
    window_days = [d for d in days if d >= window_start]
    visits_by_agent_day = {k: grp for k, grp in v.groupby(["agent_id", "_date"])}

    rows = []
    ctr = 0
    for a in agents.to_dict("records"):
        agent_id = a["id"]
        for day in window_days:
            if not is_present(attendance, agent_id, day):
                rows.append({
                    "id": _uid("BEAT", ctr + 1, 7), "agent_id": agent_id, "beat_date": day.isoformat(),
                    "beat_number": f"BEAT-{day.strftime('%Y%m%d')}-{agent_id[-3:]}",
                    "ordered_case_ids": [], "total_cases": 0,
                    "estimated_distance_km": 0.0, "estimated_duration_minutes": 0,
                    "total_target_amount": 0.0, "status": "CANCELLED",
                    "cases_completed": 0, "amount_collected": 0.0,
                    "is_ml_generated": True, "ml_model_version": "dummy-gen-v1",
                    "geo_cluster_id": 0, "manually_modified": False, "modified_by_id": None,
                    "is_leave_day": True, "leave_type": random.choice(LEAVE_TYPES),
                    "leave_remarks": random.choice(LEAVE_REMARKS),
                    "created_at": datetime.combine(day, datetime.min.time()).isoformat(),
                    "updated_at": datetime.combine(day, datetime.min.time()).isoformat(),
                })
                ctr += 1
                continue

            grp = visits_by_agent_day.get((agent_id, day))
            if grp is None:
                case_ids, est_dist, target_sum = [], 0.0, 0.0
            else:
                agent = agent_lookup.loc[agent_id]
                case_ids = grp.sort_values("check_in_time")["case_id"].tolist()
                pts = [(agent["base_latitude"], agent["base_longitude"])]
                for cid in case_ids:
                    r = grp[grp["case_id"] == cid].iloc[0]
                    pts.append((r["check_in_latitude"], r["check_in_longitude"]))
                est_dist = sum(haversine_km(*pts[i], *pts[i + 1]) for i in range(len(pts) - 1))
                target_sum = sum(case_lookup[cid]["target_amount"] for cid in case_ids if cid in case_lookup)

            rows.append({
                "id": _uid("BEAT", ctr + 1, 7), "agent_id": agent_id, "beat_date": day.isoformat(),
                "beat_number": f"BEAT-{day.strftime('%Y%m%d')}-{agent_id[-3:]}",
                "ordered_case_ids": case_ids, "total_cases": len(case_ids),
                "estimated_distance_km": round(est_dist, 2),
                "estimated_duration_minutes": len(case_ids) * 25 + int(est_dist * 2),
                "total_target_amount": round(target_sum, 1),
                "status": "COMPLETED" if day < TODAY else "IN_PROGRESS",
                "cases_completed": len(case_ids), "amount_collected": 0.0,
                "is_ml_generated": True, "ml_model_version": "dummy-gen-v1",
                "geo_cluster_id": 0, "manually_modified": False, "modified_by_id": None,
                "is_leave_day": False, "leave_type": None, "leave_remarks": None,
                "created_at": datetime.combine(day, datetime.min.time()).isoformat(),
                "updated_at": datetime.combine(day, datetime.min.time()).isoformat(),
            })
            ctr += 1
    return pd.DataFrame(rows)

print("Generating beats...")
beats_df = generate_beats(agents_df, cases_raw, visits_df, attendance, DAYS)
print(f"  beats={len(beats_df)}")

print("Generating leave_requests (forward-looking, date-range leave schedule)...")
leave_request_dicts = generate_leave_requests(agents_df, TODAY + timedelta(days=1), FUTURE_LEAVE_HORIZON)
leave_requests_df = build_leave_requests_table(leave_request_dicts)
print(f"  leave_requests={len(leave_requests_df)} "
      f"({(leave_requests_df['status']=='APPROVED').sum()} approved, {(leave_requests_df['status']=='PENDING').sum()} pending)")

# ─── 8. Call logs (pre-visit calls; carries timing intel for route re-optimization) ──
CALL_OUTCOMES = ["ANSWERED_TIMING", "ANSWERED_UNAVAILABLE", "ANSWERED_PTP_CONFIRM",
                  "ANSWERED_HOSTILE", "ANSWERED_PAYMENT_INTEL", "NO_ANSWER",
                  "SWITCHED_OFF", "BUSY", "DECLINED"]
CALL_OUTCOME_WEIGHTS = [22, 10, 10, 5, 10, 20, 10, 8, 5]
TIMING_REVEAL_OUTCOMES = {"ANSWERED_TIMING", "ANSWERED_PAYMENT_INTEL", "ANSWERED_PTP_CONFIRM"}

def generate_call_logs(visits_df):
    """One pre-visit call per ~35% of visits. `available_from`/`available_until`
    is the field a future route-optimizer would read as a hard time-window
    constraint on that stop (e.g. customer said 'come after 2 hours') —
    everything else here is context, that pair is the integration point.
    """
    rows = []
    ctr = 0
    for v in visits_df.to_dict("records"):
        if random.random() > 0.35:
            continue
        check_in = datetime.fromisoformat(v["check_in_time"])
        call_time = check_in - timedelta(hours=random.uniform(1, 6))
        outcome = random.choices(CALL_OUTCOMES, weights=CALL_OUTCOME_WEIGHTS)[0]
        answered = outcome.startswith("ANSWERED")

        available_from = available_until = preferred_visit_date = None
        if outcome in TIMING_REVEAL_OUTCOMES:
            available_from = (call_time + timedelta(hours=random.uniform(1, 4))).isoformat()
            available_until = (datetime.fromisoformat(available_from) + timedelta(hours=random.uniform(2, 4))).isoformat()
        elif outcome == "ANSWERED_UNAVAILABLE":
            preferred_visit_date = (call_time.date() + timedelta(days=random.randint(2, 10))).isoformat()

        rows.append({
            "id": _uid("CALL", ctr + 1, 7), "case_id": v["case_id"], "agent_id": v["agent_id"],
            "call_time": call_time.isoformat(), "outcome": outcome, "customer_answered": answered,
            "available_from": available_from, "available_until": available_until,
            "preferred_visit_date": preferred_visit_date,
            "created_at": call_time.isoformat(), "updated_at": call_time.isoformat(),
        })
        ctr += 1
    return pd.DataFrame(rows)

print("Generating call_logs...")
call_logs_df = generate_call_logs(visits_df)
print(f"  call_logs={len(call_logs_df)} ({call_logs_df['available_from'].notna().sum()} carry a usable time-window)")

# ─── 9. Write CSVs ────────────────────────────────────────────────────────────
cases_df = pd.DataFrame(cases_raw).drop(columns=[c for c in pd.DataFrame(cases_raw).columns if c.startswith("_")])

TABLES = {
    "agents": agents_df, "customers": customers_df, "loans": loans_df,
    "cases": cases_df, "visits": visits_df,
    "agent_performance": perf_df, "beats": beats_df, "call_logs": call_logs_df,
    "leave_requests": leave_requests_df,
}
for name, df in TABLES.items():
    path = os.path.join(OUT_DIR, f"{name}.csv")
    df.to_csv(path, index=False)
    print(f"  wrote {path}  ({len(df)} rows, {len(df.columns)} cols)")

print("\nDone. All CSVs are in ./data/ — Postgres was never touched.")
