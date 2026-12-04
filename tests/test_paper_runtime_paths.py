from argparse import Namespace
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from filelock import Timeout

from core import main
from core.funding_store import database_path
from supervisor import swarm_manager


def runtime(tmp_path, monkeypatch):
    core = tmp_path / "core"
    core.mkdir()
    for name in ("paper_budget.sqlite", "paper_state_TESTUSDT.json", "paper_shadow_TESTUSDT.json"):
        (core / name).touch()
    (tmp_path / "config.json").write_text("{}")
    monkeypatch.chdir(tmp_path)
    return Namespace(paper=True, real=False, expect_live_snapshot=False, stop=False, wipe=False, close_only=False,
                     ticker="TESTUSDT", paper_runtime_root=str(tmp_path), config="config.json")


def test_isolated_worker_uses_existing_paths_and_owns_one_lock(tmp_path, monkeypatch):
    args = runtime(tmp_path, monkeypatch)
    root, config, state, wallet, lock = main.paper_runtime_paths(args)
    assert root == tmp_path
    assert config == tmp_path / "config.json"
    assert state == tmp_path / "core/paper_state_TESTUSDT.json"
    assert wallet == tmp_path / "core/paper_shadow_TESTUSDT.json"
    assert Path(database_path(config)) == tmp_path / "config.json.funding.sqlite"
    _, _, _, _, second = main.paper_runtime_paths(args)
    with lock, pytest.raises(Timeout):
        second.acquire()
    with second:
        assert second.is_locked


@pytest.mark.parametrize("overrides", [{"paper": False}, {"real": True}, {"stop": True}, {"close_only": True},
                                       {"expect_live_snapshot": True}, {"ticker": "../TESTUSDT"}])
def test_isolated_worker_refuses_real_ambiguous_or_terminal_cli(tmp_path, monkeypatch, overrides):
    args = runtime(tmp_path, monkeypatch)
    vars(args).update(overrides)
    with pytest.raises(ValueError, match="explicit PAPER"):
        main.paper_runtime_paths(args)
    assert not list((tmp_path / "core").glob("*.lock"))


def test_isolated_worker_refuses_missing_state_or_wrong_config(tmp_path, monkeypatch):
    args = runtime(tmp_path, monkeypatch)
    args.config = "other.json"
    with pytest.raises(ValueError, match="config.json"):
        main.paper_runtime_paths(args)
    args.config = "config.json"
    (tmp_path / "core/paper_shadow_TESTUSDT.json").unlink()
    with pytest.raises(ValueError, match="existing strategy and wallet"):
        main.paper_runtime_paths(args)


def test_paper_source_switch_does_not_change_real_source(tmp_path):
    source = tmp_path / "candidate"
    (source / "core").mkdir(parents=True)
    (source / "core/main.py").touch()
    config = {"paper_worker_source_roots": {"TESTUSDT": str(source)}}
    assert swarm_manager.worker_source_args(False, config, tmp_path, "TESTUSDT") == ("core/main.py", "")
    assert swarm_manager.worker_source_args(True, {}, tmp_path, "TESTUSDT") == ("core/main.py", "")
    entry, options = swarm_manager.worker_source_args(True, config, tmp_path, "TESTUSDT")
    assert entry == f'"{(source / "core/main.py").as_posix()}"'
    assert options == f' --paper-runtime-root "{tmp_path.as_posix()}"'


@pytest.mark.asyncio
async def test_supervisor_does_not_launch_duplicate_isolated_paper_worker(tmp_path, monkeypatch):
    runtime(tmp_path, monkeypatch)
    source = tmp_path / "candidate"
    (source / "core").mkdir(parents=True)
    (source / "core/main.py").touch()
    config = {"paper_worker_source_roots": {"TESTUSDT": str(source)}}
    monkeypatch.setattr(swarm_manager, "BASE_PATH", tmp_path)
    monkeypatch.setattr(swarm_manager, "CORE_PATH", tmp_path / "core")
    monkeypatch.setattr(swarm_manager, "_last_start_time", {})
    with patch("core.paper_budget.ticker_history", return_value={"loss_at": 0}), \
         patch.object(swarm_manager, "safe_load_json", AsyncMock(return_value={"started_at": 1})), \
         patch.object(swarm_manager, "get_running_bots_info", AsyncMock(return_value={"p_TESTUSDT": {}})), \
         patch.object(swarm_manager.asyncio, "create_subprocess_shell", AsyncMock()) as launch:
        await swarm_manager.start_bot("TESTUSDT", config=config)
    launch.assert_not_awaited()


def test_isolated_close_signal_reconciles_the_runtime_root(tmp_path, monkeypatch):
    runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(main, "_PAPER_RUNTIME_ROOT", tmp_path)
    with patch("core.paper_budget.confirm_close") as confirm:
        main.emit_signal("exit", "TESTUSDT", True)
    confirm.assert_called_once_with(tmp_path, "TESTUSDT")
    assert (tmp_path / "signals/exit_paper_TESTUSDT.flag").is_file()

@pytest.mark.asyncio
@pytest.mark.parametrize("session", ["1", "2"])
async def test_supervisor_relaunches_only_matching_isolated_session(tmp_path, monkeypatch, session):
    runtime(tmp_path, monkeypatch)
    source = tmp_path / "candidate"
    (source / "core").mkdir(parents=True)
    (source / "core/main.py").touch()
    config = {"paper_worker_source_roots": {"TESTUSDT": str(source)}}
    monkeypatch.setattr(swarm_manager, "BASE_PATH", tmp_path)
    monkeypatch.setattr(swarm_manager, "CORE_PATH", tmp_path / "core")
    monkeypatch.setattr(swarm_manager, "_last_start_time", {})
    strategy = {"started_at": 1, "base_ticker": "TESTUSDT", "cash_invariant_violation": {"cash": -1}}
    wallet = {"base_ticker": "TESTUSDT", "positions": {}}
    process = AsyncMock(returncode=0)
    process.communicate.return_value = (b"", b"")
    with (
        patch("core.paper_budget.ticker_history", return_value={"loss_at": 0, "active_session": session}),
        patch.object(swarm_manager, "safe_load_json", AsyncMock(side_effect=[strategy, wallet])),
        patch.object(swarm_manager, "get_running_bots_info", AsyncMock(return_value={})),
        patch.object(swarm_manager, "reset_bot_state_files", AsyncMock()) as reset,
        patch("core.paper_budget.reserve") as reserve,
        patch.object(swarm_manager.asyncio, "create_subprocess_shell", AsyncMock(return_value=process)) as launch,
    ):
        if session == "2":
            with pytest.raises(ValueError, match="active reconciled session"):
                await swarm_manager.start_bot("TESTUSDT", config=config)
            launch.assert_not_awaited()
        else:
            await swarm_manager.start_bot("TESTUSDT", config=config)
            command = launch.await_args.args[0]
            assert f'"{(source / "core/main.py").as_posix()}"' in command
            assert f'--paper --paper-runtime-root "{tmp_path.as_posix()}"' in command
        reset.assert_not_awaited()
        reserve.assert_not_called()
