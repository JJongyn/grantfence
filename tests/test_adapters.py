from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import time
import urllib.request

from grantfence.adapters import PythonSDKAdapter
from grantfence.sdk import GrantFenceClient
from grantfence.store import AuthorityStore, TOOL_ID, new_operator_token


def _port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_framework_neutral_sdk_real_broker_route_replay_revoke_and_scope(tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir(mode=0o700)
    operator = new_operator_token()
    operator_file = state_dir / "operator.token"
    operator_file.write_text(operator + "\n")
    operator_file.chmod(0o600)
    store = AuthorityStore(state_dir / "grantfence.sqlite3", operator)
    principal = store.enroll_agent(operator, "python-sdk-test")
    root = store.create_run(operator, principal, [TOOL_ID], time.time() + 600)
    sibling_principal = store.enroll_agent(operator, "python-sdk-sibling")
    sibling = store.create_run(operator, sibling_principal, [TOOL_ID], time.time() + 600)
    port = _port()
    endpoint = f"http://127.0.0.1:{port}"
    broker = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "grantfence.cli",
            "serve",
            "--state-dir",
            str(state_dir),
            "--port",
            str(port),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(endpoint + "/healthz", timeout=0.2):
                    break
            except OSError:
                if broker.poll() is not None:
                    raise AssertionError("Broker exited before readiness")
                time.sleep(0.02)
        else:
            raise AssertionError("Broker failed to start")

        async def exercise():
            nonlocal broker
            adapter = PythonSDKAdapter()
            client = GrantFenceClient(endpoint, root["agent_token"])
            scoped = adapter.bind(client, [{"tool_id": TOOL_ID}])
            args = {"document_id": "sdk-conformance", "content": "one effect"}
            first = await scoped.call(TOOL_ID, args, logical_operation_id="trusted-run/step-1")
            replay = await scoped.call(TOOL_ID, args, logical_operation_id="trusted-run/step-1")
            assert first.status == replay.status == "succeeded", (first, replay)
            assert store.status(operator)["effects"] == 1
            distinct_step = await scoped.call(
                TOOL_ID, args, logical_operation_id="trusted-run/step-2")
            assert distinct_step.status == "succeeded"
            replay_with_new_correlation = await scoped.call(
                TOOL_ID, args, logical_operation_id="trusted-run/step-1")
            assert replay_with_new_correlation.status == "succeeded"
            assert store.status(operator)["effects"] == 2
            altered = await scoped.call(
                TOOL_ID,
                {"document_id": "sdk-conformance-changed", "content": "changed"},
                logical_operation_id="trusted-run/step-1",
            )
            assert altered.status == "denied" and altered.code == "IDEMPOTENCY_CONFLICT"
            assert store.status(operator)["effects"] == 2
            sibling_scoped = adapter.bind(GrantFenceClient(endpoint, sibling["agent_token"]),
                                          [{"tool_id": TOOL_ID}])
            sibling_result = await sibling_scoped.call(
                TOOL_ID, args, logical_operation_id="trusted-run/step-1")
            assert sibling_result.status == "succeeded"
            assert store.status(operator)["effects"] == 3
            unregistered = await scoped.call(
                "unregistered.route", args, logical_operation_id="trusted-run/unknown"
            )
            assert unregistered.status == "denied"
            store.revoke(operator, root["grant_id"], "sdk_conformance")
            broker.terminate()
            broker.wait(timeout=4)
            outage = await scoped.call(TOOL_ID,
                {"document_id": "sdk-outage", "content": "no fallback"},
                logical_operation_id="trusted-run/outage")
            assert outage.status == "unknown"
            assert store.status(operator)["effects"] == 3
            broker = subprocess.Popen(
                [sys.executable, "-m", "grantfence.cli", "serve", "--state-dir", str(state_dir),
                 "--port", str(port)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
            for _ in range(100):
                try:
                    with urllib.request.urlopen(endpoint + "/healthz", timeout=0.2):
                        break
                except OSError:
                    if broker.poll() is not None:
                        raise AssertionError("Broker restart failed")
                    await asyncio.sleep(0.02)
            else:
                raise AssertionError("Broker restart did not become ready")
            denied = await scoped.call(
                TOOL_ID,
                {"document_id": "sdk-after-revoke", "content": "blocked"},
                logical_operation_id="trusted-run/step-2",
            )
            assert denied.status == "denied" and denied.code == "AUTHORITY_REVOKED"
            assert store.status(operator)["effects"] == 3
            sibling_after_restart = await sibling_scoped.call(
                TOOL_ID, {"document_id": "sdk-sibling-after-restart", "content": "still active"},
                logical_operation_id="trusted-run/after-restart")
            assert sibling_after_restart.status == "succeeded"
            assert store.status(operator)["effects"] == 4

        asyncio.run(exercise())
    finally:
        broker.terminate()
        broker.wait(timeout=4)


def test_adapter_manifest_distinguishes_claims_from_observations():
    manifest = PythonSDKAdapter().manifest()
    exported = manifest.to_dict()
    assert exported["declared_capabilities"]
    assert exported["observed_capabilities"] == []
    assert exported["broker_required"] is True
    json.dumps(exported)
