"""Small reproducible local operation latency and idle broker RSS measurement."""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import resource
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

from grantfence.store import AuthorityStore, TOOL_ID, new_operator_token


def free_port() -> int:
    with socket.socket() as server_socket:
        server_socket.bind(("127.0.0.1", 0))
        return int(server_socket.getsockname()[1])


def measure(output: Path) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    state = Path(tempfile.mkdtemp(prefix="grantfence-measure-"))
    token = new_operator_token()
    token_file = state / "operator.token"
    token_file.write_text(token + "\n", encoding="utf-8")
    token_file.chmod(0o600)
    store = AuthorityStore(state / "state.sqlite3", token)
    principal = store.enroll_agent(token, "measurement-only")
    grant = store.create_run(token, principal, [TOOL_ID], time.time() + 600)
    latency_rows = []
    for index in range(110):
        started = time.perf_counter_ns()
        store.perform(grant["agent_token"], TOOL_ID,
            {"document_id": f"sample-{index}", "content": "synthetic"}, f"sample-{index}")
        elapsed = (time.perf_counter_ns() - started) / 1_000_000
        if index >= 10:
            latency_rows.append({"sample": index - 10, "latency_ms": elapsed})
    with (output / "latencies.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["sample", "latency_ms"])
        writer.writeheader()
        writer.writerows(latency_rows)

    port = free_port()
    child_env = os.environ.copy()
    source_root = str(Path(__file__).resolve().parents[1] / "src")
    child_env["PYTHONPATH"] = source_root + os.pathsep + child_env.get("PYTHONPATH", "")
    process = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
        str(state), "--port", str(port)], cwd=Path(__file__).resolve().parents[1], env=child_env,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rss_rows = []
    try:
        endpoint = f"http://127.0.0.1:{port}/healthz"
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("Owned measurement broker exited before readiness.")
            try:
                with urllib.request.urlopen(endpoint, timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError("Owned measurement broker did not become ready.")
        for sample in range(40):
            rss_kib = int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(process.pid)],
                                                   text=True).strip())
            rss_rows.append({"sample": sample, "kind": "idle_broker", "rss_bytes": rss_kib * 1024})
            time.sleep(0.05)
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=3)
    with (output / "resource.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["sample", "kind", "rss_bytes"])
        writer.writeheader()
        writer.writerows(rss_rows)
    latencies = [row["latency_ms"] for row in latency_rows]
    ordered = sorted(latencies)
    result = {
        "python": sys.version.split()[0], "platform": platform.platform(),
        "machine": platform.machine(), "logical_cpus": os.cpu_count(),
        "local_operation_samples": 100, "warmup": 10,
        "local_transactional_operation_ms": {
            "mean": statistics.mean(ordered), "p50": statistics.median(ordered),
            "p95": ordered[94], "min": ordered[0], "max": ordered[-1]},
        "harness_max_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "idle_broker_rss_bytes": {"samples": len(rss_rows), "min": min(r["rss_bytes"] for r in rss_rows),
            "median": statistics.median(r["rss_bytes"] for r in rss_rows),
            "max": max(r["rss_bytes"] for r in rss_rows)},
        "peak_aggregate_owned_process_rss_bytes": max(r["rss_bytes"] for r in rss_rows),
        "aggregate_scope": "one idle broker daemon; no worker subprocesses; shared pages are not additive physical memory",
    }
    (output / "resource.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(measure(args.output), sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
