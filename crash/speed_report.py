"""The results of several speed runs: python -m crash.speed_report FILE... Prints Markdown."""

import json
import sys
from collections.abc import Callable
from pathlib import Path
from statistics import median


def _ms(seconds: float) -> str:
    return f"{seconds * 1_000:,.0f} ms" if seconds < 1 else f"{seconds:,.1f} s"


def _rate(value: float) -> str:
    return f"{value:,.0f} a second"


def _share(value: float) -> str:
    return f"{value:.0%}"


ROWS: list[tuple[str, str, Callable[[float], str]]] = [
    ("20 accounts, as fast as 16 callers can send: accepted", "all_accepted_per_second", _rate),
    ("... the API's answer, half within", "all_answer_p50", _ms),
    ("... the API's answer, 99% within", "all_answer_p99", _ms),
    ("... arrived at the receiver", "all_sent_per_second", _rate),
    ("One account with one endpoint: arrived", "one_sent_per_second", _rate),
    ("50 events a second: half arrived within", "steady_p50", _ms),
    ("50 events a second: 95% arrived within", "steady_p95", _ms),
    ("Next to a bad neighbour: half arrived within", "limits_p50", _ms),
    ("Next to a bad neighbour: 95% arrived within", "limits_p95", _ms),
    ("Next to a bad neighbour: arrived within a minute", "limits_arrived", _share),
    ("The same without limits: arrived within a minute", "no_limits_arrived", _share),
    ("Finding work, 200,000 waiting for 50 endpoints", "look_few", _ms),
    ("Finding work, 200,000 waiting for 10,000 endpoints", "look_many", _ms),
]


def report(runs: list[dict[str, float]]) -> str:
    cores = ", ".join(sorted({f"{run['cores']:.0f}" for run in runs}))
    lines = [f"{len(runs)} runs, {cores} cores each", "", "| | Median | Lowest to highest |"]
    lines.append("|---|---|---|")
    for name, key, show in ROWS:
        values = [run[key] for run in runs]
        lines.append(f"| {name} | {show(median(values))} | {_range(values, show)} |")
    return "\n".join(lines)


def _range(values: list[float], show: Callable[[float], str]) -> str:
    return f"{show(min(values))} to {show(max(values))}"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    print(report([json.loads(Path(name).read_text(encoding="utf-8")) for name in sys.argv[1:]]))
