"""Run a disposable Broker/Console using only an installed GrantFence wheel."""
from __future__ import annotations

import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.request
from importlib.metadata import version
from pathlib import Path

from grantfence.store import AuthorityStore, REMOTE_TOOL_ID, TOOL_ID, new_operator_token

RUN_DIR = Path(os.environ["GF_INSTALLED_E2E_RUN_DIR"]).resolve()
STATE = RUN_DIR / f"state-{time.time_ns()}"
RUNTIME = RUN_DIR / "runtime.json"
BROKER_PORT, CONSOLE_PORT = 18775, 18776
stopping = False


def stop(_signum: int, _frame: object) -> None:
    global stopping
    stopping = True


def wait_health(url: str, process: subprocess.Popen) -> None:
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("installed Broker exited during startup")
        try:
            urllib.request.urlopen(url, timeout=.2).close()
            return
        except Exception:
            time.sleep(.05)
    raise RuntimeError("installed Broker did not become healthy")


def main() -> None:
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    RUN_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE.mkdir(mode=0o700)
    operator = new_operator_token()
    token_path = STATE / "operator.token"
    token_path.write_text(operator + "\n")
    token_path.chmod(0o600)
    store = AuthorityStore(STATE / "grantfence.sqlite3", operator)
    root_agent = store.enroll_agent(operator, "Installed wheel protected agent")
    child_agent = store.enroll_agent(operator, "Installed wheel delegated agent")
    independent_agent = store.enroll_agent(operator, "Installed wheel independent agent")
    root = store.create_run(operator, root_agent, [TOOL_ID, REMOTE_TOOL_ID], time.time() + 600)
    child = store.delegate(root["agent_token"], child_agent, [TOOL_ID, REMOTE_TOOL_ID], time.time() + 300)
    independent = store.create_run(operator, independent_agent, [TOOL_ID], time.time() + 600)
    job = store.reserve_remote(root["agent_token"], {"document_id": "wheel-pending", "content": "unresolved fixture"}, "wheel-pending-1")
    lease = store.claim_remote_job(root["agent_token"], job["job_id"])
    store.reserve_remote_dispatch(root["agent_token"], job["job_id"], lease["lease_id"], lease["lease_generation"])

    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir", str(STATE), "--port", str(BROKER_PORT)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    broker_started = time.monotonic()
    console = None
    try:
        wait_health(f"http://127.0.0.1:{BROKER_PORT}/healthz", broker)
        broker_ready = time.monotonic()
        console = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "console", "--state-dir", str(STATE), "--endpoint", f"http://127.0.0.1:{BROKER_PORT}", "--port", str(CONSOLE_PORT), "--enable-revocation-controls"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, close_fds=True)
        console.stdout.readline()
        read_code = console.stdout.readline().strip().split(": ", 1)[1]
        control_code = console.stdout.readline().strip().split(": ", 1)[1]
        from grantfence import __file__ as module_path
        wheel_sha = hashlib.sha256(Path(os.environ["GF_INSTALLED_WHEEL"]).read_bytes()).hexdigest()
        runtime = {"url": f"http://127.0.0.1:{CONSOLE_PORT}", "session_code": read_code,
                   "control_code": control_code, "operator_token": operator,
                   "target_token": root["agent_token"], "independent_token": independent["agent_token"],
                   "target_grant_id": root["grant_id"], "child_grant_id": child["grant_id"],
                   "independent_grant_id": independent["grant_id"], "broker_pid": broker.pid,
                   "console_pid": console.pid,
                   "state_dir": str(STATE)}
        RUNTIME.write_text(json.dumps(runtime, indent=2) + "\n")
        RUNTIME.chmod(0o600)
        (RUN_DIR / "installed-environment.json").write_text(json.dumps({
            "interpreter": sys.executable, "grantfence_module": str(Path(module_path).resolve()),
            "distribution_version": version("grantfence"), "wheel_sha256": wheel_sha,
            "node_runtime_required": False, "browser_url": runtime["url"],
            "broker_startup_seconds": broker_ready - broker_started,
            "broker_and_console_startup_seconds": time.monotonic() - broker_started,
            "static_asset_directory": str(Path(module_path).resolve().parent / "static"),
        }, indent=2) + "\n")
        print(f"Installed wheel console ready at {runtime['url']}", flush=True)
        while not stopping and console.poll() is None and broker.poll() is None:
            time.sleep(.1)
    finally:
        for process in (console, broker):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
        token_path.unlink(missing_ok=True)
        RUNTIME.unlink(missing_ok=True)
        db = sqlite3.connect(f"file:{STATE / 'grantfence.sqlite3'}?mode=ro", uri=True)
        try:
            grants = db.execute("SELECT grant_id,state FROM grants ORDER BY grant_id").fetchall()
            sink_effects = db.execute("SELECT document_id,count(*) AS count,MAX(committed_seq) AS last_seq "
                "FROM effects WHERE document_id IN ('wheel-before','wheel-after','wheel-independent') "
                "GROUP BY document_id ORDER BY document_id").fetchall()
            receipts = []
            for raw, in db.execute("SELECT body_json FROM receipts ORDER BY created_seq"):
                body = json.loads(raw)
                receipts.append({"grant_id": body.get("scope", {}).get("grant_id"),
                                 "outcome": body.get("outcome")})
            effects_total = db.execute("SELECT count(*) FROM effects").fetchone()[0]
        finally:
            db.close()
        (RUN_DIR / "installed-effect-oracle.json").write_text(json.dumps({
            "observer": "independent read-only SQLite connection; local Broker Effect Sink",
            "grant_states": dict(grants),
            "effect_sink_observations": [dict(zip(("document_id", "count", "last_seq"), row)) for row in sink_effects],
            "effects_total": effects_total,
            "receipts": receipts}, indent=2) + "\n")


if __name__ == "__main__":
    main()
