from __future__ import annotations

import json
from pathlib import Path

import pytest

from grantfence import cli


@pytest.mark.parametrize("raises", [False, True])
def test_default_demo_removes_generated_operator_state_on_success_and_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], raises: bool,
):
    state_dir = tmp_path / "temporary-demo-state"
    monkeypatch.setattr(cli.tempfile, "mkdtemp", lambda **_kwargs: str(state_dir))

    def fake_demo(_state_dir, _store, _operator):
        if raises:
            raise RuntimeError("fixture failure")
        observations = {
            "root_denied_after_revoke": True,
            "child_denied_after_revoke": True,
            "independent_grant_allowed_after_revoke": True,
            "root_denied_after_process_restart": True,
            "child_denied_after_process_restart": True,
            "remote_dispatch_denied_after_revoke": True,
            "remote_dispatch_denied_after_process_restart": True,
            "remote_initial_receipt_unknown": True,
            "late_remote_effect_observed": True,
            "remote_receipt_remains_unknown_after_evidence": True,
            "forbidden_local_post_revoke_effects": [],
        }
        return {"observations": observations, "receipt": {"outcome": "CLOSED"},
                "remote_receipt": {"outcome": "UNKNOWN"}, "state_database": str(_store.path)}

    monkeypatch.setattr(cli, "_demo", fake_demo)
    result = cli.main(["demo", "--json"])
    assert not state_dir.exists()
    if raises:
        assert result == 2
        assert json.loads(capsys.readouterr().err)["error"]["message"] == "fixture failure"
    else:
        assert result == 0
        report = json.loads(capsys.readouterr().out)
        assert report["state_database"] == "temporary state removed after demo"
        assert report["cleanup"] == "temporary database and operator token removed"
