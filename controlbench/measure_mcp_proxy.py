"""Same-fixture direct-vs-GrantFence MCP timings and bounded concurrency observations."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def post(endpoint: str, route: str, token: str, body: dict) -> dict:
    req = urllib.request.Request(endpoint + route, data=json.dumps(body).encode(), headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as response:
        return json.loads(response.read())


def process_tree_rss(root_pid: int) -> int:
    rows = subprocess.check_output(["ps", "-axo", "pid=,ppid=,rss="], text=True).splitlines()
    parents: dict[int, int] = {}
    rss: dict[int, int] = {}
    for row in rows:
        parts = row.split()
        if len(parts) == 3:
            pid, ppid, kib = map(int, parts)
            parents[pid] = ppid
            rss[pid] = kib * 1024
    owned = {root_pid}
    changed = True
    while changed:
        changed = False
        for pid, ppid in parents.items():
            if ppid in owned and pid not in owned:
                owned.add(pid)
                changed = True
    return sum(rss.get(pid, 0) for pid in owned)


def percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, int((len(ordered) - 1) * pct)))]


async def measure() -> dict[str, Any]:
    temp = Path(tempfile.mkdtemp(prefix="grantfence-mcp-bench-"))
    state = temp / "state"
    subprocess.run([sys.executable, "-m", "grantfence.cli", "init", "--state-dir", str(state)],
                   cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
    operator = (state / "operator.token").read_text().strip()
    port = free_port()
    endpoint = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    stage_profile = temp / "proxy-stage-profile.jsonl"
    env["GRANTFENCE_PROFILE_PATH"] = str(stage_profile)
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
                               str(state), "--port", str(port)], cwd=ROOT, env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
    rss_samples: list[int] = []
    stop_sampling = threading.Event()
    sampler = threading.Thread(target=lambda: _sample_tree(os.getpid(), rss_samples,
                                                            stop_sampling), daemon=True)
    sampler.start()
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(endpoint + "/healthz", timeout=0.2):
                    break
            except OSError:
                if broker.poll() is not None:
                    raise RuntimeError("Broker exited before benchmark readiness")
                await asyncio.sleep(0.03)
        else:
            raise RuntimeError("Broker failed to start")

        principal = post(endpoint, "/v1/operator/agents", operator, {"label": "mcp-benchmark"})[
            "principal_id"]
        route_id = "bench.write"
        effects = temp / "effects.jsonl"
        upstream_env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "src"),
                        "GRANTFENCE_EFFECT_PATH": str(effects)}
        config = temp / "proxy.toml"
        env_table = ", ".join(f"{json.dumps(key)} = {json.dumps(value)}"
                               for key, value in upstream_env.items())
        config.write_text("\n".join([
            "schema_version = 1", "", "[broker]", f"endpoint = {json.dumps(endpoint)}", "",
            "[upstream]", 'id = "benchmark-fixture"', 'transport = "stdio"',
            f"command = {json.dumps(sys.executable)}", 'args = ["-m", "grantfence.mcp_test_server"]',
            f"cwd = {json.dumps(str(ROOT))}", f"env = {{ {env_table} }}", "",
            "[[tools]]", f"id = {json.dumps(route_id)}", 'name = "write_document"',
            'effect = "write"', 'coverage = "dispatch_only"', ""]))
        subprocess.run([sys.executable, "-m", "grantfence.cli", "mcp", "approve", "--state-dir",
                        str(state), "--config", str(config), "--route", route_id], cwd=ROOT,
                       env=env, check=True, stdout=subprocess.DEVNULL)
        grants = [post(endpoint, "/v1/operator/runs", operator, {
            "agent_id": principal, "scopes": [route_id], "ttl_seconds": 600}) for _ in range(3)]
        token_files = []
        for index, grant in enumerate(grants):
            token_file = temp / f"agent-{index}.token"
            token_file.write_text(grant["agent_token"] + "\n")
            token_file.chmod(0o600)
            token_files.append(token_file)
        direct = StdioServerParameters(command=sys.executable,
            args=["-m", "grantfence.mcp_test_server"], env=upstream_env, cwd=str(ROOT))
        proxies = [StdioServerParameters(command=sys.executable,
            args=["-m", "grantfence.cli", "mcp-proxy", "--config", str(config),
                  "--agent-token-file", str(token_file)], env=env) for token_file in token_files]
        concurrent: dict[str, dict[str, Any]] = {}

        async with Client(direct) as direct_client:
            async def timed_call(client: Client, prefix: str, index: int) -> tuple[bool, float, str | None]:
                start = time.perf_counter()
                response = await client.call_tool("write_document", {
                    "document_id": f"{prefix}-{index}", "content": "same small benchmark payload"})
                return (not response.is_error, (time.perf_counter() - start) * 1000,
                        response.content[0].text if response.is_error and response.content else None)

            for index in range(10):
                await timed_call(direct_client, "direct-warm", index)
            direct_ms: list[float] = []
            for index in range(100):
                ok, elapsed, error = await timed_call(direct_client, "direct", index)
                if not ok:
                    raise RuntimeError("Direct MCP fixture call failed")
                direct_ms.append(elapsed)
            for count in (1, 4, 8):
                start = time.perf_counter()
                results = await asyncio.gather(*(timed_call(direct_client, f"direct-{count}", index)
                                                 for index in range(count)))
                concurrent[f"direct_{count}"] = {
                    "calls": count, "successes": sum(int(ok) for ok, _, _ in results),
                    "wall_ms": (time.perf_counter() - start) * 1000,
                    "max_call_ms": max(elapsed for _, elapsed, _ in results)}
        proxy_ms: list[float] = []
        async with Client(proxies[0]) as proxy_one, Client(proxies[1]) as proxy_two, \
                Client(proxies[2]) as proxy_three:
            for index in range(10):
                await timed_call(proxy_one, "proxy-warm-one", index)
                await timed_call(proxy_two, "proxy-warm-two", index)
                await timed_call(proxy_three, "proxy-warm-three", index)
            for index in range(50):
                ok, elapsed, error = await timed_call(proxy_one, "proxy-one", index)
                if not ok:
                    raise RuntimeError(f"GrantFence MCP fixture call failed: {error}")
                proxy_ms.append(elapsed)
            for index in range(50):
                ok, elapsed, error = await timed_call(proxy_two, "proxy-two", index)
                if not ok:
                    raise RuntimeError(f"GrantFence MCP fixture call failed: {error}")
                proxy_ms.append(elapsed)
            for count in (1, 4, 8):
                start = time.perf_counter()
                results = await asyncio.gather(*(timed_call(proxy_three, f"proxy-{count}", index)
                                                 for index in range(count)))
                concurrent[f"proxy_{count}"] = {
                    "calls": count, "successes": sum(int(ok) for ok, _, _ in results),
                    "wall_ms": (time.perf_counter() - start) * 1000,
                    "max_call_ms": max(elapsed for _, elapsed, _ in results)}
            revoke_start = time.perf_counter()
            post(endpoint, "/v1/operator/revocations", operator,
                 {"grant_id": grants[0]["grant_id"], "reason": "benchmark"})
            revoke_ms = (time.perf_counter() - revoke_start) * 1000
            denied_ok, denied_ms, _ = await timed_call(proxy_one, "post-revoke", 0)

        sink_events = [json.loads(line) for line in effects.read_text().splitlines()]
        sink_operation_ids = [event["arguments"]["document_id"] for event in sink_events]
        if len(sink_operation_ids) != len(set(sink_operation_ids)):
            raise RuntimeError("Independent sink observed duplicate or cross-wired operation IDs")
        if any(event["arguments"]["content"] != "same small benchmark payload"
               for event in sink_events):
            raise RuntimeError("Independent sink observed a cross-wired payload")
        stage_samples: dict[str, list[float]] = {}
        if stage_profile.exists():
            for line in stage_profile.read_text(encoding="utf-8").splitlines():
                sample = json.loads(line)
                stage_samples.setdefault(sample["stage"], []).append(float(sample["elapsed_ms"]))
        stage_timings = {name: {"count": len(values), "p50_ms": percentile(values, 0.50),
                                "p95_ms": percentile(values, 0.95),
                                "mean_ms": sum(values) / len(values)}
                         for name, values in sorted(stage_samples.items()) if values}
        return {"python": sys.version.split()[0], "mcp_sdk": "2.2.0",
                "warmup_calls_per_path_and_session": 10,
                "sequential_successful_calls_per_path": 100,
                "same_local_fixture_and_payload": True,
                "direct_tool_latency_ms": {"p50": percentile(direct_ms, 0.50),
                                            "p95": percentile(direct_ms, 0.95)},
                "grantfence_proxy_latency_ms": {"p50": percentile(proxy_ms, 0.50),
                                           "p95": percentile(proxy_ms, 0.95)},
                "overhead_ms": {"p50": percentile(proxy_ms, 0.50) - percentile(direct_ms, 0.50),
                                "p95": percentile(proxy_ms, 0.95) - percentile(direct_ms, 0.95)},
                "concurrency": concurrent, "revocation_api_latency_ms": revoke_ms,
                "proxy_stage_timings": stage_timings,
                "stage_timing_limits": [
                    "SQLite timing covers complete AuthorityStore transactions, including event/effect/receipt writes within those transactions.",
                    "Receipt and event writes are not timed separately from the transaction.",
                    "Schema argument validation is not separately instrumented.",
                    "Broker HTTP samples include request serialization, transport, handler, and response parsing.",
                ],
                "post_revoke_call_denied": not denied_ok, "post_revoke_call_ms": denied_ms,
                "full_process_tree_rss_bytes": {"samples": len(rss_samples),
                    "max_sum_rss": max(rss_samples) if rss_samples else None,
                    "sampling_interval_ms": 50,
                    "caveat": "RSS pages may be shared; sum is not physical unique memory."},
                "independent_effects": len(sink_events),
                "unique_operation_ids": len(set(sink_operation_ids)),
                "payload_cross_talk": False,
                "state_dir": str(temp)}
    finally:
        stop_sampling.set()
        sampler.join(timeout=1)
        if broker.poll() is None:
            broker.terminate()
            broker.wait(timeout=3)


def _sample_tree(root_pid: int, samples: list[int], stop: threading.Event) -> None:
    while not stop.wait(0.05):
        try:
            samples.append(process_tree_rss(root_pid))
        except (OSError, subprocess.CalledProcessError, ValueError):
            continue


if __name__ == "__main__":
    print(json.dumps(asyncio.run(measure()), sort_keys=True, indent=2))
