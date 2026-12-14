from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path


def test_race_summary_derives_counts_hash_and_schedule_scope(tmp_path):
    raw = {
        "seed": 71,
        "iterations": 4,
        "strategies": {"barrier_race": 2, "reservation_first": 1, "revocation_first": 1},
        "accepted_pre_cutoff": 3,
        "denied_post_cutoff": 1,
        "observations": [
            {"strategy": "reservation_first", "reservation": "ACCEPTED_BEFORE_CUTOFF"},
            {"strategy": "revocation_first", "reservation": "DENIED_AFTER_CUTOFF"},
            {"strategy": "barrier_race", "reservation": "ACCEPTED_BEFORE_CUTOFF"},
            {"strategy": "barrier_race", "reservation": "ACCEPTED_BEFORE_CUTOFF"},
        ],
    }
    source = tmp_path / "raw.json"
    source.write_text(json.dumps(raw), encoding="utf-8")
    raw_bytes = source.read_bytes()
    runner = Path(__file__).parents[1] / "controlbench" / "summarize_race_evidence.py"
    completed = subprocess.run([sys.executable, str(runner), str(source)],
                               check=True, capture_output=True, text=True)
    result = json.loads(completed.stdout)
    assert result["source_sha256"] == hashlib.sha256(raw_bytes).hexdigest()
    assert result["accepted_before_cutoff"] == 3
    assert result["denied_after_cutoff"] == 1
    assert result["by_strategy"]["barrier_race"] == {
        "accepted_before_cutoff": 2, "denied_after_cutoff": 0, "denominator": 2}
    assert "does not make thread scheduling deterministic" in result["scheduling_note"]


def test_race_summary_rejects_mismatched_reported_denominator(tmp_path):
    raw = {"seed": 3, "iterations": 1, "strategies": {"barrier_race": 9},
           "observations": [{"strategy": "barrier_race",
                             "reservation": "ACCEPTED_BEFORE_CUTOFF"}]}
    source = tmp_path / "invalid.json"
    source.write_text(json.dumps(raw), encoding="utf-8")
    runner = Path(__file__).parents[1] / "controlbench" / "summarize_race_evidence.py"
    completed = subprocess.run([sys.executable, str(runner), str(source)],
                               check=False, capture_output=True, text=True)
    assert completed.returncode != 0
    assert "denominators do not match" in completed.stderr
