"""Derive race-campaign totals and artifact identity from preserved raw JSON."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


def summarize(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    document = json.loads(raw)
    observations = document.get("observations")
    if not isinstance(observations, list):
        raise ValueError("observations must be a JSON array")
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    for index, item in enumerate(observations):
        if not isinstance(item, dict):
            raise ValueError(f"observation {index} is not an object")
        strategy, result = item.get("strategy"), item.get("reservation")
        if not isinstance(strategy, str) or result not in {
                "ACCEPTED_BEFORE_CUTOFF", "DENIED_AFTER_CUTOFF"}:
            raise ValueError(f"observation {index} has unsupported strategy or result")
        counts[strategy][result] += 1
    declared = document.get("strategies")
    actual_denominators = {key: sum(value.values()) for key, value in sorted(counts.items())}
    if declared != actual_denominators:
        raise ValueError("declared strategy denominators do not match raw observations")
    if document.get("iterations") != len(observations):
        raise ValueError("declared iteration count does not match raw observations")
    if document.get("seed") is None:
        raise ValueError("raw campaign is missing its seed")
    accepted = sum(value["ACCEPTED_BEFORE_CUTOFF"] for value in counts.values())
    denied = sum(value["DENIED_AFTER_CUTOFF"] for value in counts.values())
    return {
        "schema_version": 1,
        "source_file": path.name,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "seed": document["seed"],
        "iterations": len(observations),
        "strategy_denominators": actual_denominators,
        "by_strategy": {
            key: {"accepted_before_cutoff": value["ACCEPTED_BEFORE_CUTOFF"],
                  "denied_after_cutoff": value["DENIED_AFTER_CUTOFF"],
                  "denominator": actual_denominators[key]}
            for key, value in sorted(counts.items())
        },
        "accepted_before_cutoff": accepted,
        "denied_after_cutoff": denied,
        "totals_match_raw_observations": accepted + denied == len(observations),
        "scheduling_note": "The fixed seed controls scenario ordering only; it does not make thread scheduling deterministic.",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("raw_json", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = summarize(args.raw_json)
    payload = json.dumps(result, sort_keys=True, indent=2) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    print(payload, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
