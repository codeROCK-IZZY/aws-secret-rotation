"""`rotation-eval [--trials N] [--gate] [--out DIR]`: the fleet simulation, written to a report."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .simulate import run


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="rotation-eval")
    p.add_argument("--trials", type=int, default=1000)
    p.add_argument("--gate", action="store_true")
    p.add_argument("--out", type=Path, default=Path("eval/reports"))
    a = p.parse_args(argv)
    r = run(a.trials)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "results.json").write_text(json.dumps(r, indent=2) + "\n", encoding="utf-8", newline="\n")
    lines = [
        "# Evaluation",
        "",
        f"{r['trials']} rotations per setup. Fleet: `{json.dumps(r['fleet'])}`",
        "",
        "| Setup | Rotations with failed logins | Failed logins per rotation (mean / p99) | In rotations that died halfway (mean) |",
        "|---|---|---|---|",
    ]
    for x in r["results"]:  # type: ignore[attr-defined]
        lines.append(
            f"| {x['config']} | {x['rotations_with_failures']:.1%} | {x['failed_logins_per_rotation_mean']:,.0f} / {x['failed_logins_per_rotation_p99']:,.0f} | "
            f"{x['failed_logins_in_crashed_rotations_mean']:,.0f} ({x['crashed_rotations']} rotations) |"
        )
    text = "\n".join(lines) + "\n"
    (a.out / "summary.md").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    if a.gate:
        alt = [x for x in r["results"] if str(x["config"]).startswith("alternating")]  # type: ignore[attr-defined]
        single = [x for x in r["results"] if str(x["config"]).startswith("single")]  # type: ignore[attr-defined]
        if any(x["failed_logins_per_rotation_mean"] > 0 for x in alt) or not all(x["failed_logins_per_rotation_mean"] > 0 for x in single):
            print("GATE FAILED", file=sys.stderr)
            return 1
        print("gate: passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
