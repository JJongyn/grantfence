from __future__ import annotations

import sys
import threading
import time
import tempfile
import shutil
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from grantfence.model_gateway import (MAX_PROVIDER_REQUESTS, OPENAI_MODEL,
    OPENAI_RESPONSES_ENDPOINT, ModelGatewayError, OpenAIResponsesGateway,
    create_openai_responses_client, read_private_api_key, request_model_response)


@pytest.fixture
def short_private_dir():
    path = Path(tempfile.mkdtemp(prefix="gfp-"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


TOOL = {"type": "function", "name": "append_note",
    "description": "Append a synthetic note.",
    "parameters": {"type": "object", "properties": {"note": {"type": "string"}},
        "required": ["note"], "additionalProperties": False}, "strict": True}
RESPONSE = {"id": "resp-fixture", "output": [{"type": "message", "role": "assistant",
    "status": "completed", "content": [{"type": "output_text", "text": "fixture response",
        "annotations": []}]}], "usage": {"input_tokens": 120, "output_tokens": 30,
        "total_tokens": 150}}


class FakeResponses:
    def __init__(self, *, failure: bool = False, delay: float = 0.0,
                 responses: list[dict] | None = None):
        self.calls: list[dict] = []
        self.failure = failure
        self.delay = delay
        self.unbounded_fixture = responses is None
        self.response_sequence = list(responses or [RESPONSE])
        self.responses = self

    def create(self, **payload):
        self.calls.append(payload)
        if self.delay:
            time.sleep(self.delay)
        if self.failure:
            raise TimeoutError("synthetic ambiguous timeout")
        if not self.response_sequence:
            if self.unbounded_fixture:
                return dict(RESPONSE)
            raise AssertionError("unexpected extra model request in offline SDK test")
        return self.response_sequence.pop(0)


def request(gateway, runtime_environment, *, input_value="synthetic task", tools=None):
    return request_model_response(gateway.socket_path,
        runtime_environment["GRANTFENCE_MODEL_CAPABILITY"],
        runtime_environment["GRANTFENCE_RUNTIME_ID"],
        {"instructions": "Synthetic-only tool task.", "input": input_value,
         "tools": [TOOL] if tools is None else tools})


def make_gateway(short_private_dir: Path, client: FakeResponses):
    return OpenAIResponsesGateway(short_private_dir / "g.sock", "synthetic-owner-key-not-real",
        allowed_tools=[TOOL], client=client)


def test_global_budget_usage_and_fixed_provider_payload(short_private_dir):
    fake = FakeResponses()
    gateway = make_gateway(short_private_dir, fake)
    with gateway:
        runtime_a = gateway.register_runtime("runtime-a")
        runtime_b = gateway.register_runtime("runtime-b")
        for index in range(MAX_PROVIDER_REQUESTS):
            result = request(gateway, runtime_a if index % 2 == 0 else runtime_b)
            assert result["id"] == "resp-fixture"
        with pytest.raises(ModelGatewayError, match="REQUEST_BUDGET_EXHAUSTED"):
            request(gateway, runtime_a)
        assert len(fake.calls) == MAX_PROVIDER_REQUESTS
        assert all(call["model"] == OPENAI_MODEL for call in fake.calls)
        assert all(call["store"] is False for call in fake.calls)
        assert all(call["max_output_tokens"] == 2000 for call in fake.calls)
        assert all(call["parallel_tool_calls"] is False for call in fake.calls)
        summary = gateway.usage_summary()
        assert summary["requests_reserved"] == 6
        assert summary["input_tokens_observed"] == 720
        assert summary["output_tokens_observed"] == 180
        assert summary["maximum_reserved_cost_usd"] == 0.18
        assert summary["pricing_is_estimate_not_provider_billing"] is True
        assert all("prompt" not in entry and "credential" not in entry
                   for entry in summary["request_log"])


def test_schema_drift_oversize_and_cross_runtime_are_rejected_before_provider_call(short_private_dir):
    fake = FakeResponses()
    gateway = make_gateway(short_private_dir, fake)
    with gateway:
        runtime_a = gateway.register_runtime("runtime-a")
        runtime_b = gateway.register_runtime("runtime-b")
        changed = {**TOOL, "description": "changed schema"}
        with pytest.raises(ModelGatewayError, match="UNREGISTERED_OR_CHANGED_TOOL_SCHEMA"):
            request(gateway, runtime_a, tools=[changed])
        with pytest.raises(ModelGatewayError, match="INPUT_TOKEN_PRECHECK_LIMIT"):
            request(gateway, runtime_a, input_value="x" * 9000)
        with pytest.raises(ModelGatewayError, match="INVALID_CAPABILITY"):
            request(gateway, {**runtime_b,
                "GRANTFENCE_MODEL_CAPABILITY": runtime_a["GRANTFENCE_MODEL_CAPABILITY"]})
        assert fake.calls == []
        assert gateway.usage_summary()["requests_reserved"] == 0


def test_ambiguous_provider_timeout_consumes_global_request_budget_without_retry(short_private_dir):
    fake = FakeResponses(failure=True)
    gateway = make_gateway(short_private_dir, fake)
    with gateway:
        runtime_a = gateway.register_runtime("runtime-a")
        with pytest.raises(ModelGatewayError, match="PROVIDER_REQUEST_UNKNOWN"):
            request(gateway, runtime_a)
        summary = gateway.usage_summary()
        assert len(fake.calls) == 1
        assert summary["requests_reserved"] == 1
        assert summary["usage_unknown_calls"] == 1
        assert summary["maximum_reserved_cost_usd"] == 0.03
        assert summary["request_log"][0]["status"] == "ambiguous_provider_failure"


def test_concurrent_requests_share_one_atomic_six_call_limit(short_private_dir):
    fake = FakeResponses(delay=0.01)
    gateway = make_gateway(short_private_dir, fake)
    with gateway:
        runtimes = [gateway.register_runtime(f"runtime-{index}") for index in range(2)]
        results = []

        def run(index):
            try:
                request(gateway, runtimes[index % 2])
                results.append("accepted")
            except ModelGatewayError as exc:
                results.append(str(exc))

        workers = [threading.Thread(target=run, args=(index,)) for index in range(12)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=5)
            assert not worker.is_alive()
        assert results.count("accepted") == MAX_PROVIDER_REQUESTS
        assert len(fake.calls) == MAX_PROVIDER_REQUESTS
        assert gateway.usage_summary()["requests_reserved"] == MAX_PROVIDER_REQUESTS


def test_key_file_requires_owner_only_regular_file(tmp_path):
    key_path = tmp_path / "credential"
    key_path.write_text("synthetic-owner-key-not-real\n")
    key_path.chmod(0o600)
    assert read_private_api_key(key_path) == "synthetic-owner-key-not-real"
    key_path.chmod(0o644)
    with pytest.raises(ModelGatewayError, match="mode 0600"):
        read_private_api_key(key_path)
    link = tmp_path / "link"
    link.symlink_to(key_path)
    with pytest.raises(ModelGatewayError, match="unavailable"):
        read_private_api_key(link)


def test_openai_client_is_fixed_and_disables_retries_proxies_and_redirects(monkeypatch):
    calls = {}

    class HttpClient:
        def __init__(self, **kwargs):
            calls["http"] = kwargs

    class OpenAIClient:
        def __init__(self, **kwargs):
            calls["sdk"] = kwargs

    monkeypatch.setitem(sys.modules, "httpx2", SimpleNamespace(Client=HttpClient))
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=OpenAIClient))
    create_openai_responses_client("synthetic-owner-key-not-real")
    assert calls["sdk"]["base_url"] == OPENAI_RESPONSES_ENDPOINT
    assert calls["sdk"]["max_retries"] == 0
    assert calls["sdk"]["api_key"] == "synthetic-owner-key-not-real"
    assert calls["http"]["trust_env"] is False
    assert calls["http"]["follow_redirects"] is False
    assert calls["http"]["max_redirects"] == 0
    assert "api_key" not in calls["http"]


def test_offline_gateway_model_runs_official_agents_runner_with_model_tool_call(short_private_dir):
    agents = pytest.importorskip("agents")
    from grantfence.model_gateway import create_responses_model

    call_response = {"id": "resp-call", "output": [{"type": "function_call",
        "id": "fc-offline-1", "call_id": "call-offline-1", "name": "append_note",
        "arguments": '{"note":"synthetic note"}', "status": "completed"}],
        "usage": {"input_tokens": 160, "output_tokens": 35, "total_tokens": 195}}
    final_response = {"id": "resp-final", "output": [{"id": "msg-final", "type": "message", "role": "assistant",
        "status": "completed", "content": [{"type": "output_text",
            "text": "Offline SDK fixture completed.", "annotations": []}]}],
        "usage": {"input_tokens": 180, "output_tokens": 22, "total_tokens": 202}}
    fake = FakeResponses(responses=[call_response, final_response])
    gateway = make_gateway(short_private_dir, fake)
    observed = []

    async def invoke(tool_context, raw_arguments):
        observed.append({"arguments": json.loads(raw_arguments),
            "model_tool_call_id": tool_context.tool_call_id})
        return "synthetic fixture effect recorded"

    with gateway:
        runtime = gateway.register_runtime("runner-fixture")
        tool = agents.FunctionTool(name="append_note", description=TOOL["description"],
            params_json_schema=TOOL["parameters"], on_invoke_tool=invoke,
            strict_json_schema=True)
        agent = agents.Agent(name="offline-validation-agent",
            instructions="Use the registered function for this synthetic task.",
            tools=[tool], model=create_responses_model(gateway.socket_path,
                runtime["GRANTFENCE_MODEL_CAPABILITY"], runtime["GRANTFENCE_RUNTIME_ID"]))
        result = asyncio.run(agents.Runner.run(agent, "Write the synthetic note."))
        assert result.final_output == "Offline SDK fixture completed."
        assert observed == [{"arguments": {"note": "synthetic note"},
                             "model_tool_call_id": "call-offline-1"}]
        assert len(fake.calls) == 2
        assert gateway.usage_summary()["requests_reserved"] == 2
