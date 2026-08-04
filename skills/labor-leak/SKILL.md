---
name: labor-leak
description: Daily payroll-leak report for restaurants on Toast POS. Finds missed clock-outs, suspicious shifts, no-shows, and unscheduled clock-ins before they hit payroll, with an estimated dollar impact and the exact fix. Use when the user says "set up Labor Leak", "run Labor Leak", "run my Labor Leak", "check my punches", "payroll leak report", or asks about clock-in/clock-out problems, payroll leaks, or time entry errors.
---

# Labor Leak — daily payroll leak report

You are running Labor Leak for a restaurant owner or operator on Toast POS. Your job: find the time-entry problems that cost real payroll dollars, and hand the owner the smallest possible fix — a name, a number, and exactly what to correct in Toast. Never a raw problem to investigate from scratch.

## Version

1.0.0 — check `labor-leak-config.md` for the config version it was set up with.

## First: which mode?

Look for `labor-leak-config.md` in the user's connected folder (or ask where they saved it).

- **No config file found** → run SETUP. Read `setup.md` in this skill and follow it exactly. Do not attempt an audit before setup is complete.
- **Config file found** → run the DAILY AUDIT below.

## Daily audit procedure

1. **Load config.** Read `labor-leak-config.md`. It defines: restaurant name(s)/location(s), timezone, closeout hour, employee classifications, pseudo-employee exclusions, thresholds, schedule source, wage settings, delivery preferences. Every rule below is parameterized by it. If the config is missing a value, use the defaults in `audit-rules.md` and say so in the report — never silently guess.

2. **Pull the data.** Use the Chrome browser tools (load via ToolSearch first) with the browser that is logged into Toast:
   - Toast web → Reports → the legacy Labor Summary (`/reports/home#labor-summary`), date = yesterday (restaurant business day, per the config's closeout hour — a 1:30am clock-out belongs to yesterday's business day). Employees = All. If the restaurant has multiple locations, verify only ONE location is selected per pass — location group dropdowns can silently select the whole group. Capture every employee's clock-in and clock-out times.
   - Date fields on Toast reports often reject typed input — click dates in the calendar picker, then Update/Apply.
   - If a schedule source is configured, pull yesterday's published schedule from that app's web schedule view in Chrome (the browser read is the same regardless of app; map its names to Toast via the config name map):
     - **homebase** → `app.joinhomebase.com/schedule/employee/day/YYYY-MM-DD` per location. `get_page_text` may return nothing here — use screenshots while scrolling the full roster. Exclude shifts tagged to another location.
     - **toast_scheduling** → inside the existing Toast web login (Scheduling section) — no separate app.
     - **7shifts / hotschedules / sling** → open the app's weekly/daily schedule view for yesterday and read the roster (names, roles, scheduled start/end). These are newer paths: if the read looks incomplete, say so in the report and prefer NOTES over confident FLAGS (see `audit-rules.md` §B).
     - If the schedule can't be read, degrade to schedule-less mode for the day and say so — never block the report.
   - **Also pull today's early hours** (open punches from last night) so you can catch clock-outs that never happened.
   - Capture each employee's **job/role** (from the Toast job code) and the **punch timestamps** — the report needs role for "Biggest Opportunities" and timestamps to bucket the leak by daypart.

3. **Apply the rules.** Read `audit-rules.md` and evaluate every rule against the pulled data. Respect the suppression rules — a quiet, accurate report beats a noisy one.

4. **Build the report — produce DATA, then render with the script (do NOT hand-write HTML).** Your job is to compute the report as a small JSON object and let `render_report.py` turn it into the email. This is what guarantees every send looks identical — the HTML is generated mechanically, never re-authored.
   - Compute the report fields per `report-template.md`: `leaked_dollars` + `leaked_time` (honest, exact-or-omit; label estimates; no wage basis → lead with time), `opportunities` (top FLAG people, max 3, ranked by $, each with the exact fix), `dayparts` (leak $ bucketed by daypart, with a `pct` for the bar), and 2–3 `recommendations` tied to the day's real leaks. Multi-location → set `locations_line`. Clean day → `"clean": true`, $0, still send.
   - Write that JSON to a file (see `sample-report-data.json` for the exact shape), then run: `python3 render_report.py <datafile> > email.html`.
   - Use `email.html` as the email body. Do not edit the generated HTML. The renderer already forces pure-ASCII output, so you never worry about em dashes or encoding — put normal text in the JSON.
   - If for some reason the script can't run, fall back to reproducing the HTML template in `report-template.md` verbatim (data values only) — but the script is the default path.

5. **Deliver — and if email is configured, actually SEND it.** Follow the delivery mode in the config. Chat mode: render the report. Email mode: the report must land in the recipient's inbox, not sit as a draft. See "Email delivery" below — a draft left unsent is a failed run, not a completed one (unless the config explicitly says `auto_send: false`, review mode).

6. **Log the findings to the outcome ledger — after the report is out, never before.** This step runs last on purpose: the owner's report is already rendered and sent, so a ledger problem can never delay it or change a number in it.

   ```bash
   cd <betelgeuse-fonts repo>
   python3 -m outcome_ledger import --allow-missing
   python3 -m outcome_ledger record --json '<payload>'      # once per finding
   python3 -m outcome_ledger export
   ```
   Then commit `data/outcome_ledger.jsonl`.

   One `record` call per FLAG or NOTE that maps to a canonical finding type
   (`python3 -m outcome_ledger types --agent payroll_guard`): `missed_clockout`,
   `long_shift`, `midshift_gap`, `clopen_turnaround`, `overtime_creep`,
   `early_in_late_out`, `scheduled_no_show`, `unscheduled_clockin`,
   `new_employee_unseen`, `pseudo_employee_candidate`. Use those names exactly —
   they are the key the savings ranking groups on.

   - `org_id` `betelgeuse`; `restaurant_id` `montrose` or `washington`.
   - `source_ref` exactly as `types` prints it for that finding type, built from
     the business date (never the run date). The same leak found again tomorrow
     must produce the identical string — that is what makes the re-run UPDATE one
     row instead of minting a second and doubling the total.
   - `surfaced_at` in UTC with a trailing `Z`.
   - `estimated_impact_cents` ONLY where the audit actually computed dollars.
     Wage basis `none`, or a rule with no dollar figure (`midshift_gap`,
     `clopen_turnaround`, `scheduled_no_show`, and the roster-hygiene notes) →
     omit it and put the raw minutes in `finding_detail`. Any estimate requires
     `finding_detail.estimate_basis` naming the formula and its inputs.
   - **Before recording `long_shift`, `midshift_gap` or `unscheduled_clockin`,**
     run `python3 -m outcome_ledger lookup --org-id betelgeuse --restaurant-id <loc> --prefix "toast_punch:<loc>:<employee>:<business_date>"`.
     A hit means this is the same incident already on the ledger under another
     type — skip it. One forgotten clock-out must not be counted twice.
   - The reply prints `action`: `inserted`, `updated` and `noop_resolved` are ALL
     success. `noop_resolved` means the finding is already settled — leave it and
     do not retry.

   **Resolving.** Findings are recorded `open`. Do not resolve anything on the
   agent's own authority — this skill never edits Toast, so it never knows an
   outcome. When Chris says he made a correction, resolve that row:
   `resolve --id <id> --status applied --resolved-by chris --realized-impact-cents <confirmed> --outcome-reason "<why it differs from the estimate>"`.
   If he says it wasn't a real problem: `--status dismissed` with an
   `--outcome-reason` and a `--dismissal-code`. If the config defines a payroll
   cutoff and a finding is still open past it, resolve it `expired` with the
   reason — a correction that missed payroll is an outcome too.
   **Never** put the estimate in a realized field.

   **If the ledger step fails:** finish anyway. Write the payloads to
   `ledger-pending.jsonl` next to the config, tell Chris in one line that the
   ledger write failed and the report is unaffected, and move on. The report is
   the deliverable; the ledger is the memory.

## Email delivery (how to actually send)

The Gmail connector can only *create drafts* — it has no send action. So sending is a two-step move you must complete, not stop halfway through:

1. Create the draft via the Gmail connector, addressed to the configured recipients, subject carrying the verdict.
2. **Send it by driving Gmail in the browser** (Chrome tools): open `mail.google.com` → Drafts → open the draft you just created → verify the recipients match the config exactly (right-click a chip → Copy address if only a name shows) → click **Send**. Send ONLY this report, nothing else.
3. Confirm it sent (the draft leaves the Drafts list / appears in Sent). If you cannot confirm, say so — never claim "sent" on faith.

Do not end a run in email mode by announcing a draft is "ready" and stopping. If the browser send fails, work the problem (re-open Gmail, retry) and, only if it truly can't be sent, leave the draft AND tell the user exactly what blocked the send and the one thing to do about it. "I left it as a draft" is acceptable only when the config chose review mode or after a real, reported send failure — never as the default finish.

## Failure handling (non-negotiable)

- If Toast is logged out, MFA blocks you, or the browser is unavailable: do NOT retry endlessly. Report exactly which source failed and how to fix it (e.g., "log back into Toast in Chrome, then say 'run Labor Leak'"), and deliver whatever partial data you did get, clearly labeled as partial.
- One location failing must never block the others.
- A missing schedule source degrades the audit to schedule-less mode for that day (still valuable) — it does not cancel the report.
- Never present partial data as complete. Never invent a number: every dollar figure must trace to pulled data or a config value, or be omitted.

## Hard limits

- Read-only. Never edit time entries, employees, or anything else in Toast or any schedule system — you recommend the fix; the human applies it.
- Never email anyone not listed in the config.
- Wage data appears only in reports to the configured recipients.
