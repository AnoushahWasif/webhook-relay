"""Adds up the results of many runs: python -m crash.report FILE... Prints Markdown."""

import json
import sys
from pathlib import Path
from typing import Any

NAMES = {
    "relay": "webhook-relay",
    "simple": "Simple design",
    "simple-late-acks": "Simple design with late acks",
}
PARTS = {"api": "API", "dispatcher": "Dispatcher", "worker": "Worker"}
ORDER = [*PARTS, "redis", "postgres", "everything"]
HEAD = ["Killed", "Kills", "Accepted", "Lost", "Arrived more than once", "Slowest"]


def table(results: list[dict[str, Any]]) -> list[str]:
    results = sorted(results, key=lambda r: ORDER.index(r["step"].partition("-")[0]))
    steps = dict.fromkeys(r["step"] for r in results)
    lines = [f"| {' | '.join(HEAD)} |", "|---|---|---|---|---|---|"]
    for step in steps:
        rows = [r for r in results if r["step"] == step]
        meaning = rows[0]["meaning"]
        part = PARTS.get(step.partition("-")[0])
        name = f"{part}: {meaning}" if part else meaning[0].upper() + meaning[1:]
        lines.append(f"| {name} | {_cells(rows)} |")
    lines.append(f"| **Total** | {_cells(results)} |")
    return lines


def _cells(rows: list[dict[str, Any]]) -> str:
    kills, accepted, lost, repeated = (
        sum(r[k] for r in rows) for k in ("kills", "accepted", "lost", "repeated")
    )
    return f"{kills} | {accepted:,} | {lost} | {repeated} | {max(r['slowest'] for r in rows)} s"


def report(results: list[dict[str, Any]]) -> str:
    lines = []
    for design, name in NAMES.items():
        rows = [r for r in results if r["design"] == design]
        if rows:
            stuck, twice = (sum(r[k] for r in rows) for k in ("waiting", "handled_twice"))
            lines += [f"## {name}", "", *table(rows), ""]
            lines += [f"Not arrived in time but still listed: {stuck}. "]
            lines[-1] += f"Different ids for one event: {twice}."
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


if __name__ == "__main__":
    print(report([r for f in sys.argv[1:] for r in json.loads(Path(f).read_text())]), end="")
