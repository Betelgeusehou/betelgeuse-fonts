"""Render the ledger as one self-contained HTML page.

Out of scope for v0 is a UI. This is not one: it is the five read queries laid
out so the answer to "what has this saved us" survives the trip to a phone
screen. It is a static snapshot — regenerate and republish it after a run.

The page deliberately shows its own tripwires. A savings total with unmeasured
applied findings behind it is a FLOOR, and saying so on the page is the
difference between a number Chris can defend to a client and one he cannot.
"""

from __future__ import annotations

import base64
import html
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FONTS = {"Mondeur": "Mondeur.woff2", "Palmdale": "Palmdale.woff2"}


def _font_faces() -> str:
    faces = []
    for family, filename in _FONTS.items():
        path = _REPO_ROOT / filename
        if not path.exists():
            continue
        b64 = base64.b64encode(path.read_bytes()).decode("ascii")
        faces.append(
            f"@font-face{{font-family:'{family}';font-display:swap;"
            f"src:url(data:font/woff2;base64,{b64}) format('woff2');}}"
        )
    return "\n".join(faces)


def _money(cents: int | None) -> str:
    if cents is None:
        return "&mdash;"
    return f"${cents / 100:,.2f}"


def _esc(value) -> str:
    return html.escape("" if value is None else str(value))


def _table(headers: list[str], rows: list[list[str]], empty: str) -> str:
    if not rows:
        return f'<p class="empty">{_esc(empty)}</p>'
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows
    )
    return (f'<div class="scroll"><table><thead><tr>{head}</tr></thead>'
            f"<tbody>{body}</tbody></table></div>")


def render(data: dict, org_display: str | None = None) -> str:
    org = org_display or data["org_id"]
    window = data.get("window") or {}
    since, until = window.get("since"), window.get("until")
    window_label = "all time" if not (since or until) else (
        f"{(since or 'start')[:10]} to {(until or 'now')[:10]}"
    )

    total = data["savings_total_cents"]
    unmeasured = data["savings_unmeasured"]

    # 1. savings
    savings_rows = [
        [_esc(r["display_name"]),
         f'<span class="num">{_money(r["realized_cents"])}</span>',
         _esc(r["applied_findings"]),
         _esc(r["unmeasured_findings"]) if r["unmeasured_findings"] else "&mdash;"]
        for r in data["savings_to_date"]
    ]

    # 2. accuracy
    accuracy_rows = []
    for r in data["estimate_accuracy"]:
        if r["comparable_findings"]:
            est, real = r["estimated_cents"], r["realized_cents"]
            delta = (real or 0) - (est or 0)
            # Negative variance = the agent overestimated, i.e. it promised more
            # than the fix delivered. That is the direction worth flagging.
            accuracy_rows.append([
                f'<code>{_esc(r["finding_type"])}</code>',
                _esc(r["comparable_findings"]),
                f'<span class="num">{_money(est)}</span>',
                f'<span class="num">{_money(real)}</span>',
                f'<span class="num {"good" if delta >= 0 else "bad"}">'
                f'{"+" if delta >= 0 else "-"}{_money(abs(delta))}</span>',
            ])
        else:
            accuracy_rows.append([
                f'<code>{_esc(r["finding_type"])}</code>',
                "0",
                f'<span class="dim">{_esc(r["uncomparable_findings"])} applied '
                f'without an estimate</span>', "", "",
            ])

    # 3. top fix types
    top_total = next(
        (r["window_total_cents"] for r in data["top_fix_types"] if r["window_total_cents"]),
        0,
    ) or 0
    fix_rows = []
    for r in data["top_fix_types"]:
        pct = (r["realized_cents"] / top_total * 100) if top_total > 0 else 0
        fix_rows.append([
            f'<code>{_esc(r["finding_type"])}</code>',
            f'<span class="dim">{_esc(r["agent"])}</span>',
            f'<span class="num">{_money(r["realized_cents"])}</span>',
            _esc(r["occurrences"]),
            f'<div class="bar"><span style="width:{max(0, min(100, pct)):.1f}%"></span></div>',
        ])

    # 4. load removed
    load_rows = [
        [_esc(r["load_tier"]), _esc(r["resolutions"]),
         f'<span class="num">{r["realized_minutes"]:,} min</span>',
         _esc(r["unmeasured_resolutions"]) if r["unmeasured_resolutions"] else "&mdash;"]
        for r in data["load_removed"]
    ]

    # 5. dismissals
    dismiss_rows = [
        [f'<code>{_esc(r["finding_type"])}</code>',
         f'<code>{_esc(r["dismissal_code"])}</code>',
         _esc(r["dismissals"]),
         f'<span class="dim">{_esc(r["example_reason"])}</span>']
        for r in data["dismissal_reasons"]
    ]

    # The open queue. Nothing here has saved a cent yet — but it is the only
    # part of the page anyone can act on, and acting on it is what turns an
    # estimate into a realized number.
    open_rows = [
        [_esc(r["display_name"]),
         f'<code>{_esc(r["finding_type"])}</code>',
         _esc(r["finding_summary"]),
         f'<span class="num">{_money(r["estimated_impact_cents"])}</span>',
         f'<span class="dim">{_esc(r["surfaced_at"][:10])}</span>']
        for r in data["open_findings"]
    ]
    open_estimated = sum(
        r["estimated_impact_cents"] or 0 for r in data["open_findings"]
    )

    floor_note = (
        f'<p class="tripwire">{unmeasured} applied finding'
        f'{"s" if unmeasured != 1 else ""} carry no confirmed number, so this '
        f'total is a <strong>floor</strong>, not the whole story.</p>'
        if unmeasured else ""
    )

    open_count = len(data["open_findings"])

    return f"""<title>Outcome Ledger &middot; {_esc(org)}</title>
<style>
{_font_faces()}
:root {{
  --bg:#FCFCFB; --panel:#FFFFFF; --ink:#1E1D1A; --soft:#6B6A63; --dim:#9A9891;
  --line:#E4E3DC; --accent:#C6613F; --good:#1a7f37; --bad:#c0261f;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg:#141412; --panel:#1C1C19; --ink:#F2F1EC; --soft:#A9A79E; --dim:#78766F;
    --line:#2E2E29; --accent:#E08258; --good:#4ac26b; --bad:#f0655c;
  }}
}}
:root[data-theme="dark"] {{
  --bg:#141412; --panel:#1C1C19; --ink:#F2F1EC; --soft:#A9A79E; --dim:#78766F;
  --line:#2E2E29; --accent:#E08258; --good:#4ac26b; --bad:#f0655c;
}}
:root[data-theme="light"] {{
  --bg:#FCFCFB; --panel:#FFFFFF; --ink:#1E1D1A; --soft:#6B6A63; --dim:#9A9891;
  --line:#E4E3DC; --accent:#C6613F; --good:#1a7f37; --bad:#c0261f;
}}
* {{ box-sizing:border-box; }}
body {{
  margin:0; padding:28px 20px 64px; background:var(--bg); color:var(--ink);
  font:15px/1.55 -apple-system,"Segoe UI",Roboto,sans-serif;
}}
.wrap {{ max-width:900px; margin:0 auto; }}
.eyebrow {{
  font-size:12px; letter-spacing:.14em; text-transform:uppercase;
  color:var(--dim); margin:0 0 6px;
}}
h1 {{ font-family:'Mondeur',Georgia,serif; font-weight:400; font-size:34px;
     margin:0 0 4px; letter-spacing:.01em; }}
.window {{ color:var(--soft); margin:0 0 28px; font-size:14px; }}
.headline {{
  background:var(--panel); border:1px solid var(--line); border-radius:14px;
  padding:26px 24px; margin-bottom:14px;
}}
.headline .label {{ font-size:13px; color:var(--soft); margin:0 0 8px; }}
.big {{
  font-family:'Palmdale','Mondeur',Georgia,serif;
  font-size:clamp(40px,11vw,64px); line-height:1; margin:0;
  font-variant-numeric:tabular-nums;
}}
.sub {{ color:var(--soft); font-size:14px; margin:10px 0 0; }}
.tripwire {{
  margin:14px 0 0; padding:10px 12px; border-radius:9px; font-size:13px;
  color:var(--ink); background:color-mix(in srgb,var(--accent) 12%,transparent);
  border:1px solid color-mix(in srgb,var(--accent) 34%,transparent);
}}
section {{
  background:var(--panel); border:1px solid var(--line); border-radius:14px;
  padding:20px 22px; margin-bottom:14px;
}}
h2 {{ font-size:14px; letter-spacing:.03em; margin:0 0 4px; }}
h2 .n {{ color:var(--accent); margin-right:8px; }}
.why {{ color:var(--soft); font-size:13px; margin:0 0 16px; }}
.scroll {{ overflow-x:auto; -webkit-overflow-scrolling:touch; }}
table {{ width:100%; border-collapse:collapse; font-size:14px; }}
th {{
  text-align:left; font-size:11px; letter-spacing:.08em; text-transform:uppercase;
  color:var(--dim); font-weight:600; padding:0 12px 8px 0; white-space:nowrap;
}}
td {{ padding:9px 12px 9px 0; border-top:1px solid var(--line);
      vertical-align:middle; }}
td:first-child, th:first-child {{ padding-left:0; }}
.num {{ font-variant-numeric:tabular-nums; white-space:nowrap; }}
.good {{ color:var(--good); }} .bad {{ color:var(--bad); }}
.dim {{ color:var(--soft); }}
code {{
  font:12.5px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;
  background:color-mix(in srgb,var(--ink) 7%,transparent);
  padding:2px 6px; border-radius:5px; white-space:nowrap;
}}
.empty {{ color:var(--dim); font-size:14px; margin:0; font-style:italic; }}
.bar {{ min-width:90px; height:7px; background:color-mix(in srgb,var(--ink) 9%,transparent);
        border-radius:4px; overflow:hidden; }}
.bar span {{ display:block; height:100%; background:var(--accent); }}
footer {{ color:var(--dim); font-size:12.5px; margin-top:26px; line-height:1.6; }}
@media (max-width:560px) {{ body {{ padding:20px 14px 48px; }}
  section, .headline {{ padding:18px 16px; }} }}
</style>

<div class="wrap">
  <p class="eyebrow">PrimeCost &middot; Outcome Ledger</p>
  <h1>{_esc(org)}</h1>
  <p class="window">{_esc(window_label)} &middot; measured on when each outcome
     was confirmed</p>

  <div class="headline">
    <p class="label">Realized savings &mdash; confirmed outcomes only, never estimates</p>
    <p class="big">{_money(total)}</p>
    <p class="sub">{open_count} finding{"s" if open_count != 1 else ""} still
       open or awaiting approval, carrying {_money(open_estimated)} of estimated
       impact. Nothing below counts until an outcome is confirmed.</p>
    {floor_note}
  </div>

  <section>
    <h2><span class="n">&bull;</span>Open &mdash; awaiting a decision</h2>
    <p class="why">Estimates, not savings. Each one becomes a real number the
       moment someone confirms what happened to it &mdash; or an honest zero if
       it was never a problem.</p>
    {_table(["Restaurant", "Type", "Finding", "Estimated", "Surfaced"],
            open_rows, "Nothing open. Every finding has been resolved.")}
  </section>

  <section>
    <h2><span class="n">1</span>Savings to date, per restaurant</h2>
    <p class="why">The renewal sentence, and what the guarantee is measured on.</p>
    {_table(["Restaurant", "Realized", "Applied findings", "Unmeasured"],
            savings_rows, "No applied money findings yet.")}
  </section>

  <section>
    <h2><span class="n">2</span>Estimate accuracy</h2>
    <p class="why">Realized against estimated, on applied rows carrying both.
       This is what catches confident garbage &mdash; findings that looked good
       and weren't.</p>
    {_table(["Finding type", "n", "Estimated", "Realized", "Variance"],
            accuracy_rows, "Nothing comparable yet.")}
  </section>

  <section>
    <h2><span class="n">3</span>Top fix types by realized dollars</h2>
    <p class="why">The 80/20, ranked empirically instead of guessed at.</p>
    {_table(["Finding type", "Agent", "Realized", "Occurrences", ""],
            fix_rows, "Nothing realized yet.")}
  </section>

  <section>
    <h2><span class="n">4</span>Load removed</h2>
    <p class="why">Resolutions at the auto and approval tiers, on the tier frozen
       at the moment each was resolved.</p>
    {_table(["Tier", "Resolutions", "Operator minutes", "Unmeasured"],
            load_rows, "Nothing resolved at the auto or approval tier yet.")}
  </section>

  <section>
    <h2><span class="n">5</span>Dismissal reasons</h2>
    <p class="why">Why findings were rejected &mdash; the tuning backlog for the
       recommendation engine.</p>
    {_table(["Finding type", "Code", "Count", "Example reason"],
            dismiss_rows, "Nothing dismissed yet.")}
  </section>

  <footer>
    Realized figures are only ever confirmed outcomes; estimates are never
    copied into them. Every row traces back to its raw record via
    <code>source_ref</code>. Outcomes are logged when they become known, never
    backfilled &mdash; a backfilled ledger is fiction.
  </footer>
</div>
"""
