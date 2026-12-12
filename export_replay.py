"""Publish a no-install HTML replay from a saved synthetic journal trace."""

import argparse
from html import escape
import json
from pathlib import Path


STYLE = """
:root { color-scheme:light; --ink:#192b35; --muted:#415a67; --line:#d2e0e5;
  color:var(--ink); background:#eef3f5; font:16px/1.52 system-ui,sans-serif; }
* { box-sizing:border-box; }
body { margin:0; }
main { width:min(100% - 2rem,58rem); margin:2rem auto; }
header { padding:clamp(1.2rem,5vw,2.8rem); border-radius:1.15rem; background:#182f3b; color:#f1f8f8; }
h1 { font-size:clamp(2.05rem,6vw,4.2rem); line-height:1.08; margin:.25rem 0 .65rem; }
header p { max-width:40rem; margin:.55rem 0; }
.kicker { color:#a1eadd; font-size:.76rem; font-weight:750; letter-spacing:.11em; }
.panel { background:white; padding:clamp(1rem,4vw,2rem); border:1px solid var(--line); border-radius:1rem; margin-top:1rem; }
.metrics { display:grid; grid-template-columns:repeat(auto-fit,minmax(8rem,1fr)); gap:.6rem; margin:0; }
.metrics div { background:#e8f3f3; border-radius:.55rem; padding:.7rem; }
dt { color:var(--muted); font-size:.86rem; }
dd { margin:.15rem 0 0; font-size:1.35rem; font-weight:750; }
h2 { margin:1.15rem 0 .35rem; }
h3 { margin:.85rem 0 .3rem; }
.muted { color:var(--muted); }
details { border:1px solid var(--line); border-radius:.62rem; padding:.55rem .72rem; margin:.55rem 0; }
summary { cursor:pointer; font-weight:700; }
summary:focus-visible { outline:3px solid #ad551a; outline-offset:.22rem; }
.state { font-weight:700; color:#155d51; }
.timeline { padding-left:1.45rem; }
.timeline li { border-bottom:1px solid var(--line); margin:.3rem 0; padding:.4rem 0; }
.data { color:var(--muted); display:block; font-size:.85rem; overflow-wrap:anywhere; }
.pill { display:inline-block; background:#d7efe9; color:#12614f; padding:.1rem .45rem; margin-left:.3rem;
  border-radius:.4rem; font-size:.75rem; font-weight:750; }
.warn { background:#ffeadf; color:#823514; }
@media(max-width:480px) { main { width:calc(100% - 1rem); margin:.5rem auto; } }
"""


def render(trace):
    summary = trace["summary"]
    stats = [
        ("Scenarios passed", f'{summary["passed"]}/{summary["scenarios"]}'),
        ("Checks passed", f'{summary["checks_passed"]}/{summary["checks"]}'),
        ("Expected refusals", summary["refusals"]),
        ("Simulated effects", summary["simulated_effects"]),
    ]
    cards = "".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in stats)
    panels = []
    for i, scenario in enumerate(trace["scenarios"]):
        timeline = []
        for row in scenario["journal"]:
            event = row["event"]
            label = event.replace("_", " ").capitalize()
            operation = f' · {row["operation_id"]}' if row["operation_id"] else ""
            info = " · ".join(f'{key.replace("_"," ")}: {value}' for key, value in row["detail"].items())
            pill = (' <span class="pill warn">No effect</span>' if event in ("refused", "transient_failure")
                    else ' <span class="pill">Commit</span>' if event == "effect_committed" else "")
            timeline.append(f'<li><strong>{escape(label + operation)}</strong>{pill}<span class="data">{escape(info)}</span></li>')
        checks = "".join(f'<li>{escape(name)} <span class="pill">{ "Met" if status else "Failed" }</span></li>'
                         for name, status in scenario["checks"].items())
        panels.append(f"""
<details name="scenario"{" open" if i == 0 else ""}>
<summary>{escape(scenario["title"])}</summary>
<p class="state">Committed effects: {scenario["effect_count"]} · Final ticket: {escape(scenario["final_ticket"]["status"])}</p>
<h3>Journal entries</h3><ol class="timeline">{"".join(timeline)}</ol>
<h3>Scenario checks</h3><ul>{checks}</ul></details>
""")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Reliable Tool Agent · Offline Replay</title><style>{STYLE}</style></head>
<body><main><header><p class="kicker">AI ENGINEERING / TOOL EXECUTION</p>
<h1>Reliable Tool Agent</h1>
<p>Inspect how a simulated support-ticket action is prepared, approved, and applied without duplicating the effect.</p>
<p><strong>Offline replay:</strong> This page displays a real SQLite trace from seeded scenarios. It runs no agent
and makes no requests. The planner and approvals in this replay are fixtures, not live model or human actions.</p>
</header><section class="panel" aria-label="Scenario results"><dl class="metrics">{cards}</dl>
<h2>Open a scenario to inspect its journal</h2>
<p class="muted">The first replay includes a failed attempt, a restart, a successful retry, and an acknowledgment replay.</p>
{"".join(panels)}</section></main></body></html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, default=Path("example-trace.json"))
    parser.add_argument("--output", type=Path, default=Path("index.html"))
    args = parser.parse_args()
    trace = json.loads(args.trace.read_text(encoding="utf-8"))
    args.output.write_text(render(trace), encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()
