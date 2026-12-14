"""Small platform selector for the existing disposable runtime command."""

from __future__ import annotations

import sys
from typing import Any, Protocol


class RuntimeBackend(Protocol):
    name: str
    profile: str
    uses_unix_socket: bool

    def backend_status(self) -> dict[str, Any]: ...

    def create_runtime(self, **kwargs: Any) -> Any: ...

    def run_isolated(self, command: list[str], **kwargs: Any) -> Any: ...


class SeatbeltBackend:
    name = "macos-seatbelt-sandbox-exec-experimental"
    profile = "macos-seatbelt-local-experimental-v1"
    uses_unix_socket = False

    @staticmethod
    def backend_status() -> dict[str, Any]:
        from grantfence.runtime_isolation import backend_status

        return backend_status()

    @staticmethod
    def create_runtime(**kwargs: Any) -> Any:
        from grantfence.runtime_isolation import create_runtime

        return create_runtime(**kwargs)

    @staticmethod
    def run_isolated(command: list[str], **kwargs: Any) -> Any:
        from grantfence.runtime_isolation import run_isolated

        if kwargs.pop("relay_socket_path", None) is not None:
            raise ValueError("The experimental Seatbelt backend does not accept a UDS mount.")
        return run_isolated(command, **kwargs)


def current_runtime_backend() -> RuntimeBackend:
    """Return the maintained Linux backend or the explicitly experimental macOS backend."""
    if sys.platform.startswith("linux"):
        from grantfence.runtime_linux import LinuxBubblewrapBackend

        return LinuxBubblewrapBackend()
    return SeatbeltBackend()
