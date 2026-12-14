from __future__ import annotations

import json
import os
import sqlite3
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = Path(os.environ.get(
    "GRANTFENCE_E2E_EVIDENCE",
    str(ROOT / "artifacts/2026-12-12-operator-experience-sprint/source-browser"),
)).resolve()
STATE = EVIDENCE / "state"
RUNTIME = EVIDENCE / "runtime.json"
SHUTDOWN = EVIDENCE / "shutdown.flag"
BROKER_PORT = 18765
CONSOLE_PORT = 18766


def create_fixture() -> tuple[str, dict[str, object]]:
    sys.path.insert(0, str(ROOT / "src"))
    from grantfence.cli import _state
    from grantfence.store import REMOTE_TOOL_ID, TOOL_ID

    store, operator = _state(STATE, create=True)
    root_agent = store.enroll_agent(operator, "Research assistant",
                                    "Synthetic local agent for Control Center walkthroughs.")
    root = store.create_run(operator, root_agent, [TOOL_ID], time.time() + 86_000)
    child_agent = store.enroll_agent(operator, "Read-only delegate")
    child = store.delegate(root["agent_token"], child_agent, [TOOL_ID], time.time() + 42_000)
    independent_agent = store.enroll_agent(operator, "Independent reviewer")
    independent = store.create_run(operator, independent_agent, [TOOL_ID], time.time() + 86_000)
    store.perform(root["agent_token"], TOOL_ID,
                  {"document_id": "fixture-root", "content": "synthetic local fixture"}, "ui-root-1")
    store.perform(child["agent_token"], TOOL_ID,
                  {"document_id": "fixture-child", "content": "synthetic child fixture"}, "ui-child-1")
    store.perform(independent["agent_token"], TOOL_ID,
                  {"document_id": "fixture-independent", "content": "independent fixture"}, "ui-independent-1")
    revoked_agent = store.enroll_agent(operator, "Revoked worker")
    revoked = store.create_run(operator, revoked_agent, [TOOL_ID], time.time() + 86_000)
    store.perform(revoked["agent_token"], TOOL_ID,
                  {"document_id": "fixture-before-revoke", "content": "effect observed before cutoff"}, "ui-revoke-before")
    store.revoke(operator, revoked["grant_id"], "playwright_fixture")
    try:
        store.perform(revoked["agent_token"], TOOL_ID,
                      {"document_id": "fixture-denied", "content": "must not commit"}, "ui-revoke-after")
    except Exception:
        pass
    remote_agent = store.enroll_agent(operator, "External write worker")
    remote = store.create_run(operator, remote_agent, [REMOTE_TOOL_ID], time.time() + 86_000)
    queued = store.reserve_remote(remote["agent_token"],
        {"document_id": "fixture-remote", "content": "unresolved synthetic action"}, "ui-remote-1")
    lease = store.claim_remote_job(remote["agent_token"], queued["job_id"])
    store.reserve_remote_dispatch(remote["agent_token"], queued["job_id"],
        lease["lease_id"], lease["lease_generation"])
    store.revoke(operator, remote["grant_id"], "playwright_unknown_fixture")
    control_child_agent = store.enroll_agent(operator, "Dashboard revoke descendant")
    control_target = store.create_run(operator, remote_agent, [TOOL_ID, REMOTE_TOOL_ID], time.time() + 86_000)
    control_child = store.delegate(control_target["agent_token"], control_child_agent,
                                   [TOOL_ID, REMOTE_TOOL_ID], time.time() + 42_000)
    control_job = store.reserve_remote(control_target["agent_token"],
        {"document_id": "fixture-dashboard-unknown", "content": "deliberately unresolved"}, "ui-control-unknown")
    control_lease = store.claim_remote_job(control_target["agent_token"], control_job["job_id"])
    store.reserve_remote_dispatch(control_target["agent_token"], control_job["job_id"],
        control_lease["lease_id"], control_lease["lease_generation"])
    return operator, {"agents": 6, "grants": 7, "operations": 4,
        "control_target_grant_id": control_target["grant_id"],
        "control_target_token": control_target["agent_token"],
        "control_child_grant_id": control_child["grant_id"],
        "independent_token": independent["agent_token"], "operator_token": operator}


def main() -> None:
    global STATE
    EVIDENCE.mkdir(parents=True, exist_ok=True, mode=0o700)
    SHUTDOWN.unlink(missing_ok=True)
    if RUNTIME.exists():
        try:
            import urllib.request
            with urllib.request.urlopen(f"http://127.0.0.1:{BROKER_PORT}/healthz", timeout=.2):
                raise SystemExit(f"Refusing to start while a Broker is listening at 127.0.0.1:{BROKER_PORT}.")
        except SystemExit:
            raise
        except Exception:
            stale = json.loads(RUNTIME.read_text())
            stale_state = Path(stale.get("state_dir", ""))
            if stale_state.is_relative_to(EVIDENCE):
                (stale_state / "operator.token").unlink(missing_ok=True)
            RUNTIME.unlink(missing_ok=True)
    STATE = EVIDENCE / f"state-{time.time_ns()}"
    STATE.mkdir(mode=0o700)
    operator, counts = create_fixture()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    py = sys.executable
    broker = subprocess.Popen([py, "-m", "grantfence.cli", "serve", "--state-dir", str(STATE), "--port", str(BROKER_PORT)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    console = None
    stopping = False

    def stop(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        for _ in range(200):
            if broker.poll() is not None:
                raise RuntimeError("Fixture Broker failed to start; check whether port 18765 is occupied.")
            try:
                import urllib.request
                with urllib.request.urlopen(f"http://127.0.0.1:{BROKER_PORT}/healthz", timeout=.2):
                    break
            except Exception:
                time.sleep(.05)
        console = subprocess.Popen([py, "-m", "grantfence.cli", "console", "--state-dir", str(STATE), "--endpoint", f"http://127.0.0.1:{BROKER_PORT}", "--port", str(CONSOLE_PORT), "--enable-revocation-controls"], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        url = console.stdout.readline().strip().split(": ", 1)[-1]
        code_line = console.stdout.readline().strip()
        code = code_line.split(": ", 1)[-1]
        control_line = console.stdout.readline().strip()
        control_code = control_line.split(": ", 1)[-1]
        RUNTIME.write_text(json.dumps({"url": url, "session_code": code, "control_code": control_code, "broker_pid": broker.pid, "state_dir": str(STATE), "counts": counts}, indent=2) + "\n")
        RUNTIME.chmod(0o600)
        print(f"E2E fixture ready at {url}", flush=True)
        while not stopping and not SHUTDOWN.exists():
            if broker.poll() is not None:
                time.sleep(7)
                if stopping or SHUTDOWN.exists():
                    break
                broker = subprocess.Popen([py, "-m", "grantfence.cli", "serve", "--state-dir", str(STATE), "--port", str(BROKER_PORT)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                payload = json.loads(RUNTIME.read_text())
                payload["broker_pid"] = broker.pid
                RUNTIME.write_text(json.dumps(payload, indent=2) + "\n")
                RUNTIME.chmod(0o600)
            time.sleep(.2)
    finally:
        if console is not None and console.poll() is None:
            console.terminate()
            console.wait(timeout=4)
        if broker.poll() is None:
            broker.terminate()
            broker.wait(timeout=4)
        token_file = STATE / "operator.token"
        token_file.unlink(missing_ok=True)
        if RUNTIME.exists():
            try:
                payload = json.loads(RUNTIME.read_text())
                payload.pop("session_code", None)
                payload.pop("control_code", None)
                payload.pop("operator_token", None)
                payload.pop("control_target_token", None)
                payload.pop("independent_token", None)
                payload.pop("broker_pid", None)
                for key in ("control_target_token", "independent_token", "operator_token"):
                    payload.get("counts", {}).pop(key, None)
                (EVIDENCE / "fixture-summary.json").write_text(json.dumps(payload, indent=2) + "\n")
                db = sqlite3.connect(f"file:{STATE / 'grantfence.sqlite3'}?mode=ro", uri=True)
                try:
                    effects = db.execute("SELECT document_id,count(*) AS count,MAX(committed_seq) AS last_seq "
                        "FROM effects WHERE document_id IN ('browser-control-before','browser-control-after',"
                        "'browser-control-independent') GROUP BY document_id ORDER BY document_id").fetchall()
                    grants = db.execute("SELECT grant_id,state FROM grants ORDER BY grant_id").fetchall()
                    receipts = []
                    for raw, in db.execute("SELECT body_json FROM receipts ORDER BY created_seq"):
                        body = json.loads(raw)
                        receipts.append({"grant_id": body.get("scope", {}).get("grant_id"),
                                         "outcome": body.get("outcome")})
                finally:
                    db.close()
                (EVIDENCE / "effect-oracle.json").write_text(json.dumps({
                    "observer": "independent read-only SQLite connection; local Broker Effect Sink",
                    "effect_sink_observations": [dict(zip(("document_id", "count", "last_seq"), row)) for row in effects],
                    "grant_states": dict(grants), "receipts": receipts}, indent=2) + "\n")
            finally:
                RUNTIME.unlink(missing_ok=True)
        SHUTDOWN.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
