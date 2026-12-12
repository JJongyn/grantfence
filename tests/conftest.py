from __future__ import annotations

import time

import pytest

from grantfence.store import AuthorityStore, TOOL_ID, new_operator_token


@pytest.fixture
def env(tmp_path):
    operator = new_operator_token()
    store = AuthorityStore(tmp_path / "state.sqlite3", operator)
    principal = store.enroll_agent(operator, "test-agent")
    root = store.create_run(operator, principal, [TOOL_ID], time.time() + 3600)
    return {"operator": operator, "store": store, "principal": principal, "root": root}

