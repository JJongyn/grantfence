from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = Path(os.environ.get("GRANTFENCE_MULTISINK_EVIDENCE",
    str(ROOT / "artifacts/2026-12-14-final-gate/multisink-browser"))).resolve()
RUNTIME = EVIDENCE / "runtime.json"
SHUTDOWN = EVIDENCE / "shutdown.flag"


def port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def start_sink(py: str, state: dict, broker_id: str) -> subprocess.Popen:
    process = subprocess.Popen([py, "-m", "grantfence.remote_fence", "serve",
        "--database", state["database"], "--sink-id", state["sink_id"],
        "--key-file", state["key_file"], "--port", str(state["port"]),
        "--broker-id", broker_id], cwd=ROOT, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)
    import urllib.request
    for _ in range(150):
        if process.poll() is not None:
            raise RuntimeError(f"sink process {state['sink_id']} exited")
        try:
            with urllib.request.urlopen(state["endpoint"] + "/healthz", timeout=.2) as response:
                if response.status == 200:
                    return process
        except Exception:
            time.sleep(.02)
    process.terminate()
    process.wait(timeout=3)
    raise RuntimeError(f"sink {state['sink_id']} did not become ready")


def main() -> None:
    from grantfence.cli import _state
    from grantfence.remote_fence import create_key_file
    from grantfence.store import new_operator_token

    EVIDENCE.mkdir(parents=True, exist_ok=True, mode=0o700)
    SHUTDOWN.unlink(missing_ok=True)
    state_dir = EVIDENCE / f"state-{time.time_ns()}"
    state_dir.mkdir(mode=0o700)
    operator = new_operator_token()
    store, operator = _state(state_dir, create=True)
    sinks = []
    for index in range(2):
        sink_id = f"browser-sink-{index}"
        sink_port = port()
        key_path = state_dir / f"{sink_id}.key"
        create_key_file(key_path)
        sink = {"sink_id": sink_id, "port": sink_port,
            "endpoint": f"http://127.0.0.1:{sink_port}",
            "key_file": str(key_path), "database": str(state_dir / f"{sink_id}.sqlite3")}
        process = start_sink(sys.executable, sink, store.broker_id)
        sink["pid"] = process.pid
        sinks.append((sink, process))

    agent_id = store.enroll_agent(operator, "Browser protected agent")
    routes = []
    for index, (sink, _process) in enumerate(sinks):
        descriptor = {"name": f"write_{index}", "inputSchema": {"type": "object",
            "properties": {"note": {"type": "string"}}, "required": ["note"],
            "additionalProperties": False}}
        route = store.register_mcp_tool(operator, f"fixture.browser.write{index}",
            f"browser-upstream-{index}", "write", descriptor)
        store.register_trusted_sink(operator, sink["sink_id"], sink["endpoint"],
            Path(sink["key_file"]), f"browser-credential-{index}")
        store.bind_cooperative_route(operator, route["tool_id"], sink["sink_id"])
        route["arguments"] = {"note": f"effect on sink {index} before revoke"}
        routes.append(route)
    target = store.create_run(operator, agent_id, [item["tool_id"] for item in routes],
                              time.time() + 3600)
    independent_agent = store.enroll_agent(operator, "Independent browser agent")
    independent = store.create_run(operator, independent_agent,
        [routes[0]["tool_id"]], time.time() + 3600)
    generic = store.register_mcp_tool(operator, "fixture.browser.generic", "generic-upstream",
        "write", {"name": "generic_write", "inputSchema": {"type": "object",
        "properties": {}, "additionalProperties": False}})
    mixed_agent = store.enroll_agent(operator, "Mixed closure agent")
    mixed = store.create_run(operator, mixed_agent,
        [routes[0]["tool_id"], generic["tool_id"]], time.time() + 3600)

    broker_port = port()
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve",
        "--state-dir", str(state_dir), "--port", str(broker_port)], cwd=ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    broker_endpoint = f"http://127.0.0.1:{broker_port}"
    import urllib.request
    for _ in range(150):
        if broker.poll() is not None:
            raise RuntimeError("fixture Broker exited")
        try:
            with urllib.request.urlopen(broker_endpoint + "/healthz", timeout=.2):
                break
        except Exception:
            time.sleep(.02)
    else:
        raise RuntimeError("fixture Broker did not become ready")
    console_port = 18767
    console = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "console",
        "--state-dir", str(state_dir), "--endpoint", broker_endpoint,
        "--port", str(console_port), "--enable-revocation-controls"], cwd=ROOT,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        url = console.stdout.readline().strip().split(": ", 1)[-1]
        session_code = console.stdout.readline().strip().split(": ", 1)[-1]
        control_code = console.stdout.readline().strip().split(": ", 1)[-1]
        record = {"url": url, "broker_endpoint": broker_endpoint, "broker_pid": broker.pid,
            "console_pid": console.pid, "session_code": session_code, "control_code": control_code,
            "operator_token": operator, "state_dir": str(state_dir), "broker_id": store.broker_id,
            "python": sys.executable,
            "target_grant_id": target["grant_id"], "target_token": target["agent_token"],
            "independent_token": independent["agent_token"],
            "mixed_grant_id": mixed["grant_id"], "mixed_token": mixed["agent_token"],
            "routes": [{key: route[key] for key in
                ("tool_id", "descriptor_hash", "route_revision", "arguments")} for route in routes],
            "rollback_snapshot": str(state_dir / "sink-1-before-fence.sqlite3"),
            "sinks": [{**sink, "pid": process.pid} for sink, process in sinks]}
        RUNTIME.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        RUNTIME.chmod(0o600)
        print(f"Multi-sink fixture ready at {url}", flush=True)
        while not SHUTDOWN.exists():
            if broker.poll() is not None:
                raise RuntimeError("fixture Broker stopped unexpectedly")
            time.sleep(.1)
    finally:
        if console.poll() is None:
            console.terminate()
            console.wait(timeout=4)
        if broker.poll() is None:
            broker.terminate()
            broker.wait(timeout=4)
        for _sink, process in sinks:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=4)
        (state_dir / "operator.token").unlink(missing_ok=True)
        RUNTIME.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
