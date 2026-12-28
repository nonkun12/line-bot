import stat
from types import SimpleNamespace

import pytest

from scripts.run_guarded_runtime import _prepare_private_model_broker_socket


def test_private_broker_socket_preserves_invoking_host_owner_without_chown(tmp_path):
    socket_path = tmp_path / "broker.sock"
    owner = SimpleNamespace(
        st_mode=stat.S_IFSOCK | 0o600,
        st_uid=__import__("os").geteuid(),
        st_gid=__import__("os").getegid(),
    )
    snapshots = iter((owner, owner))
    calls = []

    def fake_lstat(path):
        assert path == socket_path
        return next(snapshots)

    def fake_runner(command, **kwargs):
        calls.append((command, kwargs))

    _prepare_private_model_broker_socket(
        socket_path, runner=fake_runner, lstat=fake_lstat,
    )

    assert calls == []


def test_private_broker_socket_rejects_non_private_mode_before_chown(tmp_path):
    socket_path = tmp_path / "broker.sock"
    unsafe = SimpleNamespace(
        st_mode=stat.S_IFSOCK | 0o666,
        st_uid=__import__("os").geteuid(),
        st_gid=__import__("os").getegid(),
    )
    calls = []

    with pytest.raises(RuntimeError, match="broker_socket_initial_permissions_invalid"):
        _prepare_private_model_broker_socket(
            socket_path,
            runner=lambda *args, **kwargs: calls.append(args),
            lstat=lambda path: unsafe,
        )

    assert calls == []
