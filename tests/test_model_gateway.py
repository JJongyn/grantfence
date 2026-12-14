import pytest
import shutil
import tempfile
from pathlib import Path

from grantfence.model_gateway import (FIXTURE_MODEL, ModelGatewayError,
    OfflineFixtureGateway, request_offline_fixture)


@pytest.fixture
def private_short_dir():
    path = Path(tempfile.mkdtemp(prefix="gf-"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def test_offline_fixture_gateway_scopes_capability_model_and_call_budget(private_short_dir):
    first = OfflineFixtureGateway(private_short_dir / "a.sock", "runtime-a", max_calls=1)
    second = OfflineFixtureGateway(private_short_dir / "b.sock", "runtime-b", max_calls=1)
    with first, second:
        response = request_offline_fixture(first.socket_path, first.capability,
                                           "synthetic input")
        assert response["model"] == FIXTURE_MODEL
        assert "Deterministic offline" in response["output"]
        assert first.request_log == [{"runtime_id": "runtime-a", "call": 1, "accepted": True}]
        with pytest.raises(ModelGatewayError, match="rejected"):
            request_offline_fixture(second.socket_path, first.capability, "cross-runtime")
        with pytest.raises(ModelGatewayError, match="BUDGET"):
            request_offline_fixture(first.socket_path, first.capability, "over budget")


def test_offline_gateway_rejects_unregistered_model_urls_oversize_timeout_and_unavailable(private_short_dir):
    gateway = OfflineFixtureGateway(private_short_dir / "slow.sock", "runtime-timeout",
                                    response_delay=0.1)
    with gateway:
        with pytest.raises(ModelGatewayError, match="model selection"):
            request_offline_fixture(gateway.socket_path, gateway.capability, "prompt",
                                    model="caller-selected-provider-model")
        with pytest.raises(ModelGatewayError, match="limit"):
            request_offline_fixture(gateway.socket_path, gateway.capability, "x" * 40_000)
        with pytest.raises(ModelGatewayError, match="unavailable"):
            request_offline_fixture(gateway.socket_path, gateway.capability, "prompt", timeout=0.01)
    with pytest.raises(ModelGatewayError, match="unavailable"):
        request_offline_fixture(private_short_dir / "missing.sock", "x" * 32, "prompt")


def test_child_environment_has_only_fixed_private_fixture_endpoint(private_short_dir):
    gateway = OfflineFixtureGateway(private_short_dir / "private.sock", "runtime-env")
    with gateway:
        environment = gateway.child_environment
        assert environment["GRANTFENCE_MODEL_TRANSPORT"] == "unix"
        assert environment["GRANTFENCE_MODEL_SOCKET"] == "/run/grantfence/model.sock"
        assert environment["GRANTFENCE_MODEL_ID"] == FIXTURE_MODEL
        assert environment["GRANTFENCE_MODEL_CAPABILITY"] == gateway.capability
        assert all("URL" not in key and "API_KEY" not in key for key in environment)


def test_provider_credential_is_rejected_from_isolated_runtime_environment():
    from grantfence.runtime_isolation import RuntimeIsolationError
    from grantfence.runtime_linux import _environment

    with pytest.raises(RuntimeIsolationError, match="capabilities"):
        _environment({"OPENAI_API_KEY": "synthetic-key-never-real"}, None, None)
