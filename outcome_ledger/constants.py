"""Canonical vocabularies for the outcome ledger.

This file is the single source of truth for every enum-ish value that lands in
`outcome_ledger`. It is deliberately data, not prose: ranking "top fix types by
realized dollars" is a clean GROUP BY only if `finding_type` is a closed set, so
every writer validates against `FINDING_TYPES` before a row is created.

Adding a finding type is a code change on purpose. A typo that invents
`missed_clock_out` alongside `missed_clockout` splits a category in half and
quietly halves the number Chris quotes to a client.
"""

from __future__ import annotations

# --- agents -----------------------------------------------------------------
# The enum from the brief. Bindings to the shipped skills:
#   labor-leak            -> payroll_guard   (daily Toast time-entry audit)
#   labor-budget          -> digest          (Monday budget/report, Thursday gate)
#   betelgeuse-reputation -> reputation
#   prospect-scout        -> prospect_scout
#   concierge             -> reserved; no such skill exists yet
#   manual                -> a human logging an outcome directly
AGENTS = (
    "payroll_guard",
    "digest",
    "reputation",
    "prospect_scout",
    "concierge",
    "manual",
)

# --- load tiers (the §4a tier for the finding) --------------------------------
# The tier describes who does the RESOLVING work, not who found the problem.
# Every shipped skill is read-only today, so `auto` is legitimately empty: a
# human still opens Toast and retypes the punch.
LOAD_TIERS = ("auto", "approval", "manual")

# --- statuses ---------------------------------------------------------------
STATUSES = ("open", "approved", "applied", "dismissed", "expired")

#: Statuses that end a finding's life. Terminal rows are frozen — see
#: `trg_outcome_ledger_terminal_frozen` in schema.sql. Re-dating a resolution
#: would let the same dollars land in two reporting windows.
TERMINAL_STATUSES = ("applied", "dismissed", "expired")

# --- impact kind ------------------------------------------------------------
# What a finding is allowed to carry, and therefore which read query sees it.
# Enforced by CHECK constraint, not by convention.
#
#   money   -> impact_cents only.   Feeds savings-to-date / estimate accuracy /
#              top fix types. This is the guarantee number.
#   minutes -> minutes_saved only.  Feeds "load removed".
#   both    -> either or both.      Only `manual_entry`.
#   none    -> neither.             Informational or a projection that must
#              never be mistaken for a saving.
#
# The money/minutes split is the convention the whole ledger hangs on:
# minutes_saved means HUMAN OPERATOR minutes not spent (drafting, hunting).
# It never means employee clock minutes — a payroll leak is money, via the
# wage rate, with the raw minutes kept in finding_detail.
IMPACT_KINDS = ("money", "minutes", "both", "none")

#: Sign convention for *_impact_cents, documented once so a resolver cannot
#: guess it wrong: POSITIVE = money the restaurant did NOT spend (a saving).
#: NEGATIVE = money it did spend (a fix that cost). A payroll liability that
#: turns out to be wages genuinely owed is not a saving — resolve it dismissed
#: with a reason, or applied with a negative figure.
IMPACT_SIGN_CONVENTION = (
    "positive = money not spent (saving); negative = money spent"
)

# --- dismissal codes --------------------------------------------------------
# `outcome_reason` stays free text — it is the richest tuning signal we have.
# But free text does not GROUP BY: "owner said it was fine", "Owner says fine."
# and "chris ok'd it" are three rows and one reason. So a dismissal carries a
# code AND the prose. Query 5 ranks on the code and shows the prose as examples.
DISMISSAL_CODES = (
    "not_a_problem",       # the agent was wrong; the data was fine
    "already_handled",     # real, but a human had already fixed it
    "known_exception",     # real, but expected here (a standing arrangement)
    "bad_data",            # the source read was wrong/incomplete
    "duplicate",           # the same incident is on another row
    "not_worth_it",        # real, but the fix costs more than the finding
    "policy_decision",     # owner chose otherwise, deliberately
    "other",               # prose carries it; if this dominates, add a code
)


def _ft(
    finding_type: str,
    agent: str,
    load_tier: str,
    impact_kind: str,
    source_ref_shape: str,
    estimate_basis: str,
    meaning: str,
) -> dict:
    return {
        "finding_type": finding_type,
        "agent": agent,
        "load_tier": load_tier,
        "impact_kind": impact_kind,
        "source_ref_shape": source_ref_shape,
        "estimate_basis": estimate_basis,
        "meaning": meaning,
    }


# --- the canonical finding types --------------------------------------------
#
# `source_ref_shape` is load-bearing, not documentation. The dedup key is
# (org_id, restaurant_id, finding_type, source_ref), so a source_ref must be
# DETERMINISTIC: the same real-world incident, re-derived on tomorrow's
# trailing-window re-run, must produce a byte-identical string. Anything that
# embeds "now" breaks dedup and inflates the savings total.
_FINDING_TYPE_LIST = [
    # -- payroll_guard (labor-leak) -----------------------------------------
    _ft(
        "missed_clockout", "payroll_guard", "manual", "money",
        "toast_punch:<location>:<employee>:<business_date>:open",
        "F-PG1 = overpaid_minutes/60 * hourly_rate_cents; overpaid_minutes = "
        "recorded_out (auto-stamp or still-open) minus suggested_out (config "
        "expected_close). No wage basis -> impact NULL, minutes in detail.",
        "Clock-in with no clock-out past the location's close. The payroll "
        "meter ran on nobody.",
    ),
    _ft(
        "long_shift", "payroll_guard", "manual", "money",
        "toast_punch:<location>:<employee>:<business_date>:<punch_index>",
        "F-PG2 = (recorded_shift_hours - expected_shift_hours) * "
        "hourly_rate_cents. expected = scheduled length, else config.",
        "A closed shift at or past long_shift_hours (default 12h) — usually a "
        "forgotten clock-out a manager closed with a guess.",
    ),
    _ft(
        "midshift_gap", "payroll_guard", "manual", "none",
        "toast_punch_gap:<location>:<employee>:<business_date>:<gap_index>",
        "none — the gap is off the clock, so there is no payroll overage to "
        "compute. gap_minutes lives in finding_detail.",
        "Two punch blocks split by a short gap where breaks are not punched.",
    ),
    _ft(
        "clopen_turnaround", "payroll_guard", "manual", "none",
        "clopen:<location>:<employee>:<close_business_date>",
        "none — a fatigue and coverage signal with no payroll delta.",
        "Same person closed late and opened again under clopen_hours later.",
    ),
    _ft(
        "overtime_creep", "payroll_guard", "manual", "money",
        "ot_week:<location>:<employee>:<iso_week>",
        "F-PG4 = (projected_weekly_hours - 40) * hourly_rate_cents * 0.5 — the "
        "OT premium only; base hours are owed regardless. Projection must come "
        "from Toast weekly labor, never extrapolated from one day.",
        "An hourly employee's week is tracking past 40.",
    ),
    _ft(
        "early_in_late_out", "payroll_guard", "manual", "money",
        "schedule_shift:<location>:<employee>:<business_date>:<shift_index>",
        "F-PG3 = paid_variance_minutes/60 * hourly_rate_cents, summing only "
        "the sides where actual EXCEEDED scheduled. Working less costs nothing.",
        "Punched in early or out late against the published schedule — paid "
        "time nobody scheduled.",
    ),
    _ft(
        "scheduled_no_show", "payroll_guard", "manual", "none",
        "schedule_shift:<location>:<employee>:<business_date>:<shift_index>",
        "none — the SIGN is unknown until a human answers. A missing time "
        "entry is money owed OUT; a true no-show is money not spent. Guessing "
        "would corrupt savings-to-date, so neither estimate is written.",
        "On the published schedule with no punch at all.",
    ),
    _ft(
        "unscheduled_clockin", "payroll_guard", "manual", "money",
        "toast_punch:<location>:<employee>:<business_date>:<punch_index>",
        "F-PG5 = unscheduled_paid_minutes/60 * hourly_rate_cents, ONLY when "
        "the punch is not covering a same-role no-show. A swap cover carries "
        "no estimate — that labor was budgeted, just worked by another body.",
        "A punch with no matching scheduled shift.",
    ),
    _ft(
        "new_employee_unseen", "payroll_guard", "manual", "none",
        "toast_employee:<location>:<employee>:first_seen",
        "none — roster hygiene, no payroll delta.",
        "A punch from a name never seen in a prior audit.",
    ),
    _ft(
        "pseudo_employee_candidate", "payroll_guard", "manual", "none",
        "toast_employee:<location>:<employee>:pseudo_candidate",
        "none — the value is future noise suppression, which has no "
        "defensible per-row number.",
        "A new name matching a terminal/online-ordering/driver login pattern; "
        "propose adding it to the config exclusion list.",
    ),

    # -- digest (labor-budget) ----------------------------------------------
    _ft(
        "labor_over_pace", "digest", "manual", "money",
        "labor_gate:<location>:<iso_week>:<dept>",
        "F-DG1 = scheduled_cents - budget_cents for the department, from the "
        "Thursday gate. Bound to the GATE (still fixable), never to the Monday "
        "retrospective — that distinction is what stops double counting.",
        "The drafted schedule exceeds the Monday build-to-this budget while "
        "there is still time to trim it.",
    ),
    _ft(
        "labor_variance_week", "digest", "manual", "none",
        "labor_week:<location>:<iso_week>:hourly",
        "none — INFORMATIONAL. The week is over; nothing can be saved. The "
        "actionable sibling is labor_over_pace. Carrying dollars here would "
        "count the same week's labor twice.",
        "Monday retrospective: actual vs scheduled vs budget for the closed "
        "week.",
    ),
    _ft(
        "schedule_unpublished", "digest", "manual", "minutes",
        "labor_gate:<location>:<iso_week>:publish",
        "measured chase time from the digest's own log; NULL until measured.",
        "The week's schedule is still a draft past the publish deadline.",
    ),

    # -- reputation ----------------------------------------------------------
    _ft(
        "review_reply", "reputation", "approval", "minutes",
        "review:<platform>:<location>:<reviewer>:<review_date>:<hash12>",
        "measured median drafting minutes from the skill's own batch log. "
        "NULL until at least one batch has been timed — a plausible-sounding "
        "constant is exactly the invented number the guardrail forbids.",
        "A drafted reply to a 4-5 star review, awaiting human approval.",
    ),
    _ft(
        "review_reply_recovery", "reputation", "approval", "minutes",
        "review:<platform>:<location>:<reviewer>:<review_date>:<hash12>",
        "measured median drafting minutes; NULL until measured.",
        "A drafted reply to a 1-3 star review. Kept separate from praise "
        "because it resolves differently and its dismissal reasons differ.",
    ),
    _ft(
        "review_escalation", "reputation", "manual", "minutes",
        "review:<platform>:<location>:<reviewer>:<review_date>:<hash12>",
        "none — no draft is written; NULL.",
        "A review alleging illness, discrimination, safety or staff "
        "misconduct. No reply is drafted; it goes to Chris with a strategy.",
    ),
    _ft(
        "ops_complaint_from_review", "reputation", "manual", "minutes",
        "review:<platform>:<location>:<reviewer>:<review_date>:<hash12>:ops",
        "none — this is an ops signal, not a time saving; NULL.",
        "An operational complaint (waits, temperature, service) extracted from "
        "a review so it reaches the ops log, not just the reply queue.",
    ),
    _ft(
        "review_spam_report", "reputation", "approval", "minutes",
        "review:<platform>:<location>:<reviewer>:<review_date>:<hash12>",
        "measured median minutes to file a platform report; NULL until "
        "measured.",
        "A fake, spam or wrong-business review. Draft the platform report, "
        "not a reply.",
    ),
    _ft(
        "dm_reply", "reputation", "approval", "minutes",
        "dm:<platform>:<sender_handle>:<message_date>:<hash12>",
        "measured median drafting minutes; NULL until measured.",
        "A drafted reply to an Instagram or Facebook DM.",
    ),

    # -- prospect_scout ------------------------------------------------------
    # Every prospect type is impact_kind 'none'. The what-if savings math is a
    # RANGE projected from public TABC filings about someone else's business —
    # it is a sales argument, not a realized saving, and letting it near
    # savings-to-date would put hypothetical dollars in the guarantee number.
    # The projections live in finding_detail where they belong.
    _ft(
        "prospect_identified", "prospect_scout", "manual", "none",
        "tabc:<taxpayer_number>:<location_number>",
        "none — projections are ranges in finding_detail, never an estimate of "
        "savings. Deliberately no month in the key: the venue is the finding, "
        "so a monthly re-run UPDATES this row.",
        "A venue matching the geography and revenue band.",
    ),
    _ft(
        "prospect_new_entrant", "prospect_scout", "manual", "none",
        "tabc:<taxpayer_number>:<location_number>:first_seen",
        "none — see prospect_identified.",
        "A venue appearing in the filings for the first time.",
    ),
    _ft(
        "prospect_dropout", "prospect_scout", "manual", "none",
        "tabc:<taxpayer_number>:<location_number>:<filing_month>:dropout",
        "none — see prospect_identified.",
        "A previously-filing venue whose filing period came back empty.",
    ),
    _ft(
        "prospect_receipts_swing", "prospect_scout", "manual", "none",
        "tabc:<taxpayer_number>:<location_number>:<filing_month>:swing",
        "none — see prospect_identified.",
        "A material month-over-month move in a tracked venue's receipts.",
    ),
    _ft(
        "prospect_network_alert", "prospect_scout", "manual", "none",
        "tabc:<taxpayer_number>:<location_number>:<filing_month>:network",
        "none — see prospect_identified.",
        "A filing match against the owner's named warm-prospect list.",
    ),
    _ft(
        "prospect_one_sheet", "prospect_scout", "approval", "minutes",
        "tabc:<taxpayer_number>:<location_number>:onesheet",
        "measured median minutes to assemble a one-sheet by hand; NULL until "
        "measured.",
        "A generated walk-in one-sheet awaiting review before it is used.",
    ),

    # -- manual --------------------------------------------------------------
    _ft(
        "manual_entry", "manual", "manual", "both",
        "manual:<entered_by>:<observation_date>:<slug>",
        "whatever the human states, recorded verbatim in "
        "finding_detail.estimate_basis. observation_date is when the thing was "
        "OBSERVED, not when it was typed.",
        "A human logging a finding no agent produced.",
    ),
]

#: finding_type -> spec. The closed set every writer validates against.
FINDING_TYPES = {f["finding_type"]: f for f in _FINDING_TYPE_LIST}

# --- reserved names ---------------------------------------------------------
# Named here so nobody re-invents them under a different spelling later. Two of
# these are examples in the original brief; no shipped agent can produce them
# yet, and a finding type nothing writes is a category that reads as zero.
RESERVED_FINDING_TYPES = {
    "ops_comp_spike": (
        "No skill reads comps or voids. labor-leak pulls the Labor Summary; "
        "labor-budget pulls Sales Category net sales. Ship when something "
        "pulls Toast's discounts/voids report. Shape: "
        "toast_comps:<location>:<business_date>"
    ),
    "invoice_price_drift": (
        "No agent ingests invoices, vendor bills or COGS. Shape: "
        "invoice_line:<vendor>:<item_sku>:<invoice_date>"
    ),
    "brief_needs_attention": (
        "The morning brief writes no ledger rows: its items are personal "
        "calendar/inbox, carry no impact, and have no resolution path, so "
        "every row would be stranded open. Shape if ever wired: "
        "gmail_thread:<thread_id> / calendar_event:<event_id>"
    ),
    "sales_drop": "No agent evaluates sales trends today.",
    "ytd_data_integrity_gap": (
        "labor-budget's broken master-sheet weeks are a standing documented "
        "defect, not a per-run finding."
    ),
}


def finding_type_spec(finding_type: str) -> dict:
    """Return the spec for `finding_type`, or raise with a useful message."""
    try:
        return FINDING_TYPES[finding_type]
    except KeyError:
        if finding_type in RESERVED_FINDING_TYPES:
            raise ValueError(
                f"finding_type {finding_type!r} is RESERVED, not shipped: "
                f"{RESERVED_FINDING_TYPES[finding_type]}"
            ) from None
        raise ValueError(
            f"unknown finding_type {finding_type!r}. Add it to "
            f"outcome_ledger/constants.py or use one of: "
            f"{', '.join(sorted(FINDING_TYPES))}"
        ) from None
