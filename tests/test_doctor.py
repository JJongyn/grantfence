from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from grantfence.doctor import diagnose, render_human
from grantfence.store import AuthorityStore, new_operator_token


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _config(path: Path, endpoint: str, marker: Path):
    path.write_text("\n".join(["schema_version = 1", "", "[broker]",
        f"endpoint = {json.dumps(endpoint)}", "", "[upstream]", 'id = "doctor-fixture"',
        'transport = "stdio"', f"command = {json.dumps(sys.executable)}",
        f"args = {json.dumps(['-c', f'open({str(marker)!r}, "w").write("ran")'])}",
        f"cwd = {json.dumps(str(path.parent))}", "env = {}", "", "[[tools]]",
        'id = "doctor.route"', 'name = "write_document"', 'effect = "write"',
        'coverage = "dispatch_only"', ""]))
    path.chmod(0o600)


def test_doctor_read_only_live_diagnostics_secret_redaction_and_no_launch(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    (state / "operator.token").write_text(operator + "\n")
    (state / "operator.token").chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    route = store.register_mcp_tool(operator, "doctor.route", "upstream", "write", {
        "name": "write_document", "inputSchema": {"type": "object", "properties": {},
        "additionalProperties": False}})
    principal = store.enroll_agent(operator, "doctor-run")
    grant = store.create_run(operator, principal, [route["tool_id"]], time.time() + 600)
    agent_file = tmp_path / "agent.token"
    agent_file.write_text(grant["agent_token"] + "\n")
    agent_file.chmod(0o600)
    endpoint = f"http://127.0.0.1:{_port()}"
    marker = tmp_path / "upstream-was-launched"
    config = tmp_path / "proxy.toml"
    _config(config, endpoint, marker)
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
        str(state), "--port", endpoint.rsplit(":", 1)[1]], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(endpoint + "/healthz", timeout=.2):
                    break
            except Exception:
                time.sleep(.02)
        report = diagnose(config_path=config, state_dir=state, agent_token_file=agent_file)
        statuses = {d["id"]: d["status"] for d in report["diagnostics"]}
        assert statuses["D001_CONFIG"] == "PASS"
        assert statuses["D002_BROKER"] == "PASS"
        assert statuses["D003_OPERATOR_AUTH"] == "PASS"
        assert statuses["D004_ROUTE_REGISTRY"] == "PASS"
        assert statuses["D005_AGENT_GRANT"] == "PASS"
        assert statuses["D011_DATABASE_SCHEMA"] == "PASS"
        assert statuses["D012_AGENT_ROUTE_SCOPE"] == "PASS"
        assert statuses["D013_PROXY_PROFILE"] == "PASS"
        assert statuses["D008_EXTERNAL_CLOSURE"] == "UNKNOWN"
        assert statuses["D009_HOST_ISOLATION"] == "UNSUPPORTED"
        assert statuses["D010_DIRECT_PATHS"] == "NOT_TESTED"
        rendered = json.dumps(report) + render_human(report)
        assert operator not in rendered and grant["agent_token"] not in rendered
        assert not marker.exists()
        assert store.status(operator)["effects"] == 0
    finally:
        broker.terminate()
        broker.wait(timeout=4)


def test_doctor_unreachable_broker_is_unknown_and_absent_grant_not_tested(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    (state / "operator.token").write_text(operator + "\n")
    (state / "operator.token").chmod(0o600)
    report = diagnose(config_path=None, state_dir=state, agent_token_file=None,
                      endpoint_override="http://127.0.0.1:1")
    statuses = {d["id"]: d["status"] for d in report["diagnostics"]}
    assert statuses["D002_BROKER"] == "UNKNOWN"
    assert statuses["D003_OPERATOR_AUTH"] == "UNKNOWN"
    assert statuses["D005_AGENT_GRANT"] == "NOT_TESTED"


def test_doctor_invalid_agent_token_reports_failure_without_echo(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    operator = new_operator_token()
    (state / "operator.token").write_text(operator + "\n")
    (state / "operator.token").chmod(0o600)
    store = AuthorityStore(state / "grantfence.sqlite3", operator)
    port = _port()
    endpoint = f"http://127.0.0.1:{port}"
    broker = subprocess.Popen([sys.executable, "-m", "grantfence.cli", "serve", "--state-dir",
        str(state), "--port", str(port)], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    secret = "not-a-valid-agent-secret-value"
    token_file = tmp_path / "bad.token"
    token_file.write_text(secret)
    token_file.chmod(0o600)
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(endpoint + "/healthz", timeout=.2):
                    break
            except Exception:
                time.sleep(.02)
        report = diagnose(config_path=None, state_dir=state, agent_token_file=token_file)
        d005 = next(d for d in report["diagnostics"] if d["id"] == "D005_AGENT_GRANT")
        assert d005["status"] == "FAIL"
        assert secret not in json.dumps(report)
        assert store.status(operator)["effects"] == 0
    finally:
        broker.terminate()
        broker.wait(timeout=4)


def test_doctor_explicit_builtin_fixture_isolated_and_reports_unknown_remote_closure(tmp_path):
    before = set(tmp_path.iterdir())
    report = diagnose(config_path=None, state_dir=None, agent_token_file=None,
                      endpoint_override="http://127.0.0.1:1", run_fixture=True)
    row = next(item for item in report["diagnostics"] if item["id"] == "D014_BUILTIN_FIXTURE")
    assert row["status"] == "PASS"
    assert row["details"]["root_denied"] is True
    assert row["details"]["independent_survived"] is True
    assert row["details"]["remote_receipt"] == "UNKNOWN"
    assert set(tmp_path.iterdir()) == before
    assert report["read_only"] is True


def test_doctor_cli_explicit_test_mode_reports_fixture_without_config_or_credentials(capsys):
    from grantfence.cli import main
    assert main(["doctor", "--test", "--json"]) == 0
    output = capsys.readouterr().out
    report = json.loads(output)
    fixture = next(d for d in report["diagnostics"] if d["id"] == "D014_BUILTIN_FIXTURE")
    assert fixture["status"] == "PASS"
    assert fixture["details"]["remote_receipt"] == "UNKNOWN"
