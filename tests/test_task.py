"""操控最小闭环测试（TK01–TK27，零第三方依赖，不访问真实设备或外网）。

覆盖第一步（TK01–TK15）与第二步 Fight 最小闭环（TK16–TK27）全部契约：
* TK01 · wrapper: AsstMsg 枚举值、AsstRunning 签名绑定与缺失回落 None；
* TK02 · adapter 预检: READONLY_TASK_TYPES 不变、白名单/参数/确认/模式拒绝且 0 次 C 调用；
* TK03 · adapter 正常序列: queued → started → subtask ×2 → completed → all_done，参数精确且无 account_name；
* TK04 · adapter 链错误: 10000 抛 TaskChainFailed 并保留 stage；
* TK05 · adapter 引擎忙: AsstStart 返回 0 → TaskBusy(start_rejected) + AsstStop 回滚 + 释放 gate；
* TK06 · adapter 发号被拒: AsstAppendTask 返回 0 → TaskRejected 且 AsstStart 0 次；
* TK07 · adapter 任务中断线: Disconnect 立即终态 TaskLinkLost 并调用 AsstStop；
* TK08 · adapter 卡死超时与 stop_pending 锁窗及 10004 解锁；
* TK09 · adapter 外来 taskid 丢弃、空闲 msg=0 无副作用、任务中 msg=0 终态 TaskEngineError；
* TK10 · adapter 并发单飞: 第二个 run_task 抛 TaskBusy(run_active)，AsstAppendTask 仅 1 次；
* TK11 · runtime 编排: 未 READY 0 C 调用、任务中 connect/capture 互斥、Win32 最小化 0 C 调用、snapshot["task"] 与降级口径；
* TK12 · service + 入口: control_enabled 门禁、起止两次推送、非 llm_tool、8 码脱敏与边界文案；
* TK13 · 宿主取消: task.cancel() 触发 AsstStop、登记 stop_pending、清理 _run 并释放 gate；
* TK14 · 停止与硬上限: 外部 10004 → TaskInterrupted、主动 stop_task → stopped、持续事件下硬 deadline 超时；
* TK15 · 边界回调: msg 1/5 → TaskEngineError、Reconnecting/Reconnected 刷新心跳、非法 stage 被 _STAGE_RE 拦截、AllTasksCompleted 先于 Completed 到达。
"""

from __future__ import annotations

import ast
import asyncio
import ctypes
import importlib
import importlib.util
import json
import re
import sys
import tempfile
import types
from pathlib import Path
from typing import Any

import _bootstrap
import _fakelib as F
import _fakesdk as fake_sdk
import _runner as R
from _runner import case

PLUGIN_ROOT = _bootstrap.PLUGIN_ROOT


def _ensure_stub_pkg() -> None:
    if "arknights_plugin" not in sys.modules:
        stub = types.ModuleType("arknights_plugin")
        stub.__path__ = [str(PLUGIN_ROOT)]
        stub.__package__ = "arknights_plugin"
        sys.modules["arknights_plugin"] = stub


def _mods() -> tuple[Any, Any, Any, Any, Any, Any]:
    _ensure_stub_pkg()
    return (
        importlib.import_module("arknights_plugin.maa.errors"),
        importlib.import_module("arknights_plugin.maa.wrapper"),
        importlib.import_module("arknights_plugin.maa.adapter"),
        importlib.import_module("arknights_plugin.maa.runtime"),
        importlib.import_module("arknights_plugin.companion.service"),
        importlib.import_module("arknights_plugin.companion.copy"),
    )


def _make_adapter(
    fake_lib: F.FakeMaaCore,
    *,
    connect_timeout: float = 0.5,
    capture_timeout: float = 0.5,
    resolution_grace: float = 0.02,
) -> tuple[Any, Any]:
    _, wrap_mod, adp_mod, _, _, _ = _mods()
    wrapper = wrap_mod.MaaCoreWrapper(
        library_path=Path("MaaCore.dll"),
        dll_loader=lambda _: fake_lib,
    )
    wrapper.load()
    adapter = adp_mod.MaaAdapter(
        wrapper=wrapper,
        handle=1,
        connect_timeout=connect_timeout,
        capture_timeout=capture_timeout,
        resolution_grace=resolution_grace,
    )
    return wrapper, adapter


def _emit_real(adapter: Any, msg: int, payload: dict[str, Any]) -> None:
    adapter._on_thread_event(int(msg), json.dumps(payload, ensure_ascii=False), None)


def _fight_mod() -> Any:
    _ensure_stub_pkg()
    return importlib.import_module("arknights_plugin.maa.fight")


def _emit_extra(adapter: Any, task_id: int, what: str, details: Any) -> None:
    _emit_real(
        adapter,
        20003,
        {
            "taskchain": "Fight",
            "taskid": task_id,
            "what": what,
            "details": details,
        },
    )


def _make_engine_dir(root: Path, *, with_win32_dll: bool = True) -> Path:
    engine_root = root / "maa"
    engine_root.mkdir(parents=True, exist_ok=True)
    (engine_root / "MaaCore.dll").write_bytes(b"fake-core")
    if with_win32_dll:
        (engine_root / "MaaWin32ControlUnit.dll").write_bytes(b"fake-win32-unit")
    (engine_root / "resource").mkdir(exist_ok=True)
    (engine_root / "engine.json").write_text(
        json.dumps({"source": "manual", "version": "v6.22.0", "sha256": None}),
        encoding="utf-8",
    )
    return engine_root


@case("TK01", "task", "wrapper")
def test_tk01_wrapper_asst_msg_and_running_probe():
    """TK01 · AsstMsg 枚举逐项对齐；AsstRunning 签名绑定正确且缺失时 is_running 返回 None。"""
    _, wrap_mod, _, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    expected = {
        "INTERNAL_ERROR": 0,
        "INIT_FAILED": 1,
        "CONNECTION_INFO": 2,
        "ALL_TASKS_COMPLETED": 3,
        "ASYNC_CALL_INFO": 4,
        "DESTROYED": 5,
        "TASK_CHAIN_ERROR": 10000,
        "TASK_CHAIN_START": 10001,
        "TASK_CHAIN_COMPLETED": 10002,
        "TASK_CHAIN_EXTRA_INFO": 10003,
        "TASK_CHAIN_STOPPED": 10004,
        "SUB_TASK_ERROR": 20000,
        "SUB_TASK_START": 20001,
        "SUB_TASK_COMPLETED": 20002,
        "SUB_TASK_EXTRA_INFO": 20003,
        "SUB_TASK_STOPPED": 20004,
    }
    for name, val in expected.items():
        assert int(getattr(M, name)) == val, f"AsstMsg.{name} != {val}"

    fake = F.FakeMaaCore(running_returns=1)
    wrapper = wrap_mod.MaaCoreWrapper(
        library_path=Path("MaaCore.dll"),
        dll_loader=lambda _: fake,
    )
    wrapper.load()
    assert fake.AsstRunning.argtypes == (ctypes.c_void_p,)
    assert fake.AsstRunning.restype is ctypes.c_ubyte
    assert wrapper.is_running(1) is True
    assert wrapper.is_running(0) is None

    # 缺少可选符号 AsstRunning 时返回 None（不是 False）
    fake_missing = F.FakeMaaCore()
    delattr(fake_missing, "AsstRunning")
    w2 = wrap_mod.MaaCoreWrapper(
        library_path=Path("MaaCore.dll"),
        dll_loader=lambda _: fake_missing,
    )
    w2.load()
    assert w2.is_running(1) is None


@case("TK02", "task", "preflight")
async def test_tk02_readonly_unchanged_and_control_preflight_zero_c_calls():
    """TK02 · READONLY_TASK_TYPES 不变；非法任务/客户端/未确认/Win32 CloseDown 均在 0 次 C 调用前被拒。"""
    E, _, adp_mod, _, _, _ = _mods()
    assert adp_mod.READONLY_TASK_TYPES == frozenset({"Screencap", "OperBox", "Depot", "Debug"})

    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)

    try:
        await adapter.append_readonly_task("StartUp")
        raise AssertionError("append_readonly_task 不应放行 StartUp")
    except E.TaskNotAllowed:
        pass

    bad_cases = [
        ("Infrast", {"client_type": "Official"}, E.TaskNotAllowed),
        ("StartUp", {"client_type": "YoStarEN"}, E.TaskParamsInvalid),
        ("CloseDown", {"client_type": "Official", "confirm": False}, E.TaskParamsInvalid),
        ("CloseDown", {"client_type": "Official", "confirm": True, "mode": "win32"}, E.TaskParamsInvalid),
    ]
    for task_type, kw, exc_cls in bad_cases:
        fake.call_log.clear()
        try:
            await adapter.run_task(task_type, **kw)
            raise AssertionError(f"{task_type} {kw} 未抛 {exc_cls.__name__}")
        except exc_cls:
            pass
        assert fake.call_log == [], f"预检拒绝前不应产生任何 C 调用：{fake.call_log!r}"


@case("TK03", "task", "adapter")
async def test_tk03_normal_startup_sequence_and_fixed_params():
    """TK03 · 正常 StartUp 回调序列、phase 顺序、append 先于 start、参数精确且不含 account_name。"""
    _, wrap_mod, adp_mod, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)

    phases: list[str] = []

    async def _feed() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.TASK_CHAIN_START, {"taskchain": "StartUp", "taskid": 1, "uuid": "u"})
        _emit_real(
            adapter,
            M.SUB_TASK_START,
            {
                "subtask": "ProcessTask",
                "class": "asst::ProcessTask",
                "taskchain": "StartUp",
                "taskid": 1,
                "details": {"task": "StartUpBegin"},
                "uuid": "u",
            },
        )
        _emit_real(
            adapter,
            M.SUB_TASK_COMPLETED,
            {
                "subtask": "ProcessTask",
                "class": "asst::ProcessTask",
                "taskchain": "StartUp",
                "taskid": 1,
                "details": {"task": "StartUpBegin"},
                "uuid": "u",
            },
        )
        _emit_real(adapter, M.TASK_CHAIN_COMPLETED, {"taskchain": "StartUp", "taskid": 1, "uuid": "u"})
        _emit_real(
            adapter,
            M.ALL_TASKS_COMPLETED,
            {"taskchain": "StartUp", "taskid": 1, "finished_tasks": [1], "uuid": "u"},
        )

    feeder = asyncio.create_task(_feed())
    res = await adapter.run_task("StartUp", on_status=lambda e: phases.append(e.phase.value))
    await feeder

    assert phases == ["queued", "started", "subtask", "subtask", "completed", "all_done"], f"实际序列：{phases!r}"
    assert res.status == "succeeded" and res.all_completed_seen is True and res.stage == "StartUpBegin"
    assert fake.call_log.index("AsstAppendTask") < fake.call_log.index("AsstStart")
    params = json.loads(fake.appended_params[0])
    assert params == {"enable": True, "start_game_enabled": False, "client_type": "Official"}
    assert "account_name" not in params


@case("TK04", "task", "adapter")
async def test_tk04_chain_error_raises_with_stage():
    """TK04 · 收到 10000 抛 TaskChainFailed 且 stage 保留为最近 ProcessTask 名。"""
    E, wrap_mod, _, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)

    async def _feed() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.TASK_CHAIN_START, {"taskchain": "StartUp", "taskid": 1})
        _emit_real(
            adapter,
            M.SUB_TASK_START,
            {"subtask": "ProcessTask", "taskchain": "StartUp", "taskid": 1, "details": {"task": "StartUpBegin"}},
        )
        _emit_real(adapter, M.TASK_CHAIN_ERROR, {"taskchain": "StartUp", "taskid": 1})
        _emit_real(adapter, M.ALL_TASKS_COMPLETED, {"taskchain": "StartUp", "taskid": 1, "finished_tasks": [1]})

    t = asyncio.create_task(_feed())
    try:
        await adapter.run_task("StartUp")
        raise AssertionError("10000 未抛 TaskChainFailed")
    except E.TaskChainFailed as exc:
        assert exc.stage == "StartUpBegin"
    await t


@case("TK05", "task", "adapter")
async def test_tk05_start_returns_false_rolls_back_and_releases_gate():
    """TK05 · AsstStart 返回 0 → TaskBusy(start_rejected)、调 AsstStop 一次、释放 gate 可重跑。"""
    E, wrap_mod, _, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore(start_returns=0)
    _, adapter = _make_adapter(fake)

    try:
        await adapter.run_task("StartUp")
        raise AssertionError("start_returns=0 未抛 TaskBusy")
    except E.TaskBusy as exc:
        assert exc.reason == "start_rejected"
    assert fake.call_log.count("AsstStop") == 1
    assert adapter._run is None

    # gate 已释放：恢复 start_returns=1 后可直接再次 run_task
    fake.start_returns = 1

    async def _ok() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.TASK_CHAIN_COMPLETED, {"taskchain": "StartUp", "taskid": 1})
        _emit_real(adapter, M.ALL_TASKS_COMPLETED, {"taskchain": "StartUp", "taskid": 1, "finished_tasks": [1]})

    t = asyncio.create_task(_ok())
    res = await adapter.run_task("StartUp")
    await t
    assert res.status == "succeeded"


@case("TK06", "task", "adapter")
async def test_tk06_append_returns_zero_rejected_without_start():
    """TK06 · AsstAppendTask 返回 0 → TaskRejected，且 AsstStart 调用 0 次。"""
    E, _, _, _, _, _ = _mods()
    fake = F.FakeMaaCore(append_task_returns=0)
    _, adapter = _make_adapter(fake)

    try:
        await adapter.run_task("StartUp")
        raise AssertionError("append_task_returns=0 未抛 TaskRejected")
    except E.TaskRejected:
        pass
    assert fake.call_log.count("AsstStart") == 0


@case("TK07", "task", "adapter")
async def test_tk07_disconnect_mid_run_fails_immediately_and_stops():
    """TK07 · 任务中收到 Disconnect 立即抛 TaskLinkLost（不等 deadline）并调 AsstStop。"""
    E, wrap_mod, _, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)

    async def _drop() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.CONNECTION_INFO, {"what": "Disconnect", "details": {"why": "x"}})

    t = asyncio.create_task(_drop())
    try:
        await adapter.run_task("StartUp", deadline_s=10.0)
        raise AssertionError("Disconnect 未抛 TaskLinkLost")
    except E.TaskLinkLost as exc:
        assert exc.phase == "running"
    await t
    assert fake.call_log.count("AsstStop") >= 1


@case("TK08", "task", "timeout")
async def test_tk08_stall_timeout_stop_pending_and_unlock_on_10004():
    """TK08 · stall 超时抛 TaskTimeout(stop_confirmed=False)，进入 stop_pending；补 10004 后解锁。"""
    E, wrap_mod, adp_mod, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)

    orig_specs = adp_mod.CONTROL_TASK_SPECS
    orig_grace = adp_mod.TASK_STOP_GRACE_S
    orig_poll = adp_mod.TASK_STALL_POLL_S
    adp_mod.CONTROL_TASK_SPECS = {
        **orig_specs,
        "StartUp": adp_mod.ControlTaskSpec(
            "StartUp", "low", 0.3, 0.08, {"enable": True, "start_game_enabled": False}
        ),
    }
    adp_mod.TASK_STOP_GRACE_S = 0.05
    adp_mod.TASK_STALL_POLL_S = 0.02
    try:
        try:
            await adapter.run_task("StartUp")
            raise AssertionError("无事件未触发 stall 超时")
        except E.TaskTimeout as exc:
            assert exc.kind == "stall" and exc.stop_confirmed is False
        assert fake.call_log.count("AsstStop") == 1

        # 紧接着再跑 → TaskBusy(stop_pending)
        try:
            await adapter.run_task("StartUp")
            raise AssertionError("stop_pending 期间未拒绝新任务")
        except E.TaskBusy as exc:
            assert exc.reason == "stop_pending"

        # 补发 10004 (TaskChainStopped) 清掉 stop_pending → 可再次正常跑
        _emit_real(adapter, M.TASK_CHAIN_STOPPED, {"taskchain": "StartUp", "taskid": 1})
        await asyncio.sleep(0.02)

        async def _ok() -> None:
            await asyncio.sleep(0.02)
            _emit_real(adapter, M.TASK_CHAIN_COMPLETED, {"taskchain": "StartUp", "taskid": 1})
            _emit_real(adapter, M.ALL_TASKS_COMPLETED, {"taskchain": "StartUp", "taskid": 1, "finished_tasks": [1]})

        t = asyncio.create_task(_ok())
        res = await adapter.run_task("StartUp")
        await t
        assert res.status == "succeeded"
    finally:
        adp_mod.CONTROL_TASK_SPECS = orig_specs
        adp_mod.TASK_STOP_GRACE_S = orig_grace
        adp_mod.TASK_STALL_POLL_S = orig_poll


@case("TK09", "task", "adapter")
async def test_tk09_foreign_taskid_idle_msg0_and_active_engine_error():
    """TK09 · 外来 taskid 被忽略；空闲 msg=0 无副作用；任务中 msg=0 抛 TaskEngineError。"""
    E, wrap_mod, _, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)
    adapter.bind_loop()

    # 空闲时 msg=0 不改变任何状态
    _emit_real(adapter, M.INTERNAL_ERROR, {"why": "idle-noise"})
    await asyncio.sleep(0.02)
    assert adapter.task_active is False

    # 任务中：外来 taskid 被丢弃计入 _task_events_foreign，随后 msg=0 终态 TaskEngineError
    async def _feed() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.TASK_CHAIN_COMPLETED, {"taskchain": "StartUp", "taskid": 999})
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.INTERNAL_ERROR, {"why": "boom"})

    t = asyncio.create_task(_feed())
    try:
        await adapter.run_task("StartUp")
        raise AssertionError("任务中 msg=0 未抛 TaskEngineError")
    except E.TaskEngineError as exc:
        assert exc.msg == 0
    await t
    assert adapter._task_events_foreign >= 1


@case("TK10", "task", "concurrency")
async def test_tk10_concurrent_single_flight():
    """TK10 · 并发两次 run_task：第二个抛 TaskBusy(run_active)，AsstAppendTask 总共 1 次。"""
    E, wrap_mod, _, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)

    async def _first() -> Any:
        return await adapter.run_task("StartUp")

    t1 = asyncio.create_task(_first())
    await asyncio.sleep(0.02)

    try:
        await adapter.run_task("StartUp")
        raise AssertionError("并发第二个 run_task 未抛 TaskBusy")
    except E.TaskBusy as exc:
        assert exc.reason == "run_active"

    _emit_real(adapter, M.TASK_CHAIN_COMPLETED, {"taskchain": "StartUp", "taskid": 1})
    _emit_real(adapter, M.ALL_TASKS_COMPLETED, {"taskchain": "StartUp", "taskid": 1, "finished_tasks": [1]})
    res = await t1
    assert res.status == "succeeded"
    assert fake.call_log.count("AsstAppendTask") == 1


@case("TK11", "task", "runtime")
async def test_tk11_runtime_orchestration_mutex_and_degrade():
    """TK11 · runtime: 未 READY 0 C 调用、任务中 connect/capture 互斥、Win32 最小化 0 C 调用、snapshot["task"] 与降级。"""
    E, wrap_mod, _, rt_mod, _, _ = _mods()
    M = wrap_mod.AsstMsg

    with tempfile.TemporaryDirectory(prefix="neko-tk11-") as td:
        root = Path(td)
        engine_root = _make_engine_dir(root)
        fake = F.FakeMaaCore()
        rt = rt_mod.MaaRuntime(
            engine_root=engine_root,
            user_dir=engine_root,
            data_dir=root / "data",
            cache_dir=root / "cache",
            release=None,
            wrapper_factory=lambda **kw: wrap_mod.MaaCoreWrapper(dll_loader=lambda _: fake, **kw),
            connect_timeout=0.5,
            capture_timeout=0.5,
            resolution_grace=0.02,
        )
        await rt.bootstrap()
        assert rt.state is rt_mod.EngineState.LOADED

        # 未 READY 时 run_task 0 次 append
        fake.call_log.clear()
        try:
            await rt.run_task("StartUp")
            raise AssertionError("未 READY 未抛 EngineNotReady")
        except E.EngineNotReady:
            pass
        assert fake.call_log == []

        # 连接进入 READY
        async def _conn() -> None:
            await asyncio.sleep(0.02)
            assert rt._adapter is not None
            _emit_real(rt._adapter, M.CONNECTION_INFO, {"what": "Connected", "details": {}})
            _emit_real(
                rt._adapter,
                M.ASYNC_CALL_INFO,
                {"what": "Connect", "async_call_id": 1, "details": {"ret": True}},
            )

        tc = asyncio.create_task(_conn())
        await rt.connect(address="127.0.0.1:5555")
        await tc
        assert rt.state is rt_mod.EngineState.READY

        # 任务运行中：connect 与 capture 均抛 TaskBusy
        t_run = asyncio.create_task(rt.run_task("StartUp"))
        await asyncio.sleep(0.02)

        try:
            await rt.connect(address="127.0.0.1:5555", force=True)
            raise AssertionError("任务中 connect 未抛 TaskBusy")
        except E.TaskBusy as exc:
            assert exc.reason == "connect_during_run"

        try:
            await rt.capture()
            raise AssertionError("任务中 capture 未抛 TaskBusy")
        except E.TaskBusy as exc:
            assert exc.reason == "capture_during_run"

        snap = rt.status_snapshot()
        assert "task" in snap and snap["task"]["active"] is True
        for key in ("active", "run_id", "task_type", "task_id", "stage", "elapsed_s", "events", "stop_pending", "last", "error"):
            assert key in snap["task"], f"status_snapshot()['task'] 缺少 {key}"

        # TaskChainFailed 不降级 state（仍为 READY）
        assert rt._adapter is not None
        _emit_real(rt._adapter, M.TASK_CHAIN_ERROR, {"taskchain": "StartUp", "taskid": 1})
        _emit_real(rt._adapter, M.ALL_TASKS_COMPLETED, {"taskchain": "StartUp", "taskid": 1, "finished_tasks": [1]})
        try:
            await t_run
            raise AssertionError("TaskChainError 未抛 TaskChainFailed")
        except E.TaskChainFailed:
            pass
        assert rt.state is rt_mod.EngineState.READY

        # TaskLinkLost 降级 state 到 LOADED
        t_run2 = asyncio.create_task(rt.run_task("StartUp"))
        await asyncio.sleep(0.02)
        _emit_real(rt._adapter, M.CONNECTION_INFO, {"what": "Disconnect", "details": {"why": "lost"}})
        try:
            await t_run2
            raise AssertionError("Disconnect 未抛 TaskLinkLost")
        except E.TaskLinkLost:
            pass
        assert rt.state is rt_mod.EngineState.LOADED

        # Win32 窗口最小化时 0 次 AsstAppendTask
        rt._connect_mode = "win32"
        rt._attached_hwnd = 0x1234
        rt._attached_title = "明日方舟"
        rt._win32_probes = {"user32": types.SimpleNamespace(IsIconic=lambda h: 1, IsWindow=lambda h: 1)}
        rt._state = rt_mod.EngineState.READY
        rt._adapter._link = rt._adapter._link.__class__.CONNECTED
        fake.call_log.clear()
        try:
            await rt.run_task("StartUp")
            raise AssertionError("Win32 最小化未抛 Win32WindowMinimized")
        except E.Win32WindowMinimized:
            pass
        assert fake.call_log.count("AsstAppendTask") == 0

        await rt.destroy()


@case("TK12", "task", "service")
async def test_tk12_service_gate_push_entry_and_copy_boundaries():
    """TK12 · service 门禁、起止两次推送、arknights_task_probe 非 llm_tool、8 码脱敏与边界文案。"""
    E, _, adp_mod, _, svc_mod, copy_mod = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    pushed: list[dict[str, Any]] = []
    run_calls: list[tuple[str, bool]] = []

    class _FakeTaskRuntime:
        state = types.SimpleNamespace(value="ready")
        download_progress = None

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready"}

        async def run_task(
            self,
            task_type: str,
            *,
            client_type: str = "Official",
            confirm: bool = False,
            on_status: Any = None,
        ) -> Any:
            run_calls.append((task_type, confirm))
            if callable(on_status):
                on_status(
                    adp_mod.TaskEvent(
                        run_id="r1",
                        task_type=task_type,
                        task_id=1,
                        phase=adp_mod.TaskPhase.QUEUED,
                        stage="",
                        elapsed_s=0.0,
                        msg=-1,
                        detail={},
                    )
                )
                on_status(
                    adp_mod.TaskEvent(
                        run_id="r1",
                        task_type=task_type,
                        task_id=1,
                        phase=adp_mod.TaskPhase.STARTED,
                        stage="",
                        elapsed_s=0.1,
                        msg=10001,
                        detail={},
                    )
                )
            return adp_mod.TaskResult(
                run_id="r1",
                task_type=task_type,
                task_id=1,
                status="succeeded",
                stage="StartUpBegin",
                elapsed_s=1.2,
                events=3,
                all_completed_seen=True,
                stop_confirmed=None,
            )

    cfg = {"control_enabled": False}
    with tempfile.TemporaryDirectory(prefix="neko-tk12-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_FakeTaskRuntime(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: (pushed.append(dict(kw)) or {"submitted": True}),
            cache_dir=root / "cache",
            data_dir=root / "data",
            engine_root=root / "data" / "maa",
            config_get=lambda: dict(cfg),
        )

        # control_enabled=False → 0 次 runtime 调用
        denied = await svc.handle_task_probe(task="StartUp")
        assert denied.ok is False and denied.diagnostics["reason"] == "control_disabled"
        assert run_calls == []

        # control_enabled=True → 恰好推送 1 次开始 + 1 次终态
        cfg["control_enabled"] = True
        ok = await svc.handle_task_probe(task="StartUp")
        assert ok.ok is True and len(run_calls) == 1
        assert len(pushed) == 2, f"期望推送 1 次开始 + 1 次终态，实际 {len(pushed)}"

    # arknights_task_probe 必须是 @plugin_entry 且绝不带 @llm_tool
    fake_sdk.install()
    spec = importlib.util.spec_from_file_location(
        "arknights_plugin._entry_tk12",
        PLUGIN_ROOT / "__init__.py",
        submodule_search_locations=[str(PLUGIN_ROOT)],
    )
    assert spec is not None and spec.loader is not None
    plugin_mod = importlib.util.module_from_spec(spec)
    plugin_mod.__package__ = "arknights_plugin"
    spec.loader.exec_module(plugin_mod)
    fn = getattr(plugin_mod.ArknightsNekoCompanion, "arknights_task_probe")
    marks = getattr(fn, "__neko_decorators__", {})
    assert "plugin_entry" in marks and "llm_tool" not in marks

    # 8 个 task.* 新码文案不含绝对路径，且 TASK_PARAMS_INVALID 不含「失败/错误/异常」
    samples = [
        E.TaskParamsInvalid(task_type="StartUp", reason="bad_client_type"),
        E.TaskBusy(task_type="StartUp", reason="run_active"),
        E.TaskRejected(task_type="StartUp"),
        E.TaskChainFailed(task_type="StartUp", run_id="r1", task_id=1, stage="StartUpBegin"),
        E.TaskTimeout(task_type="StartUp", run_id="r1", task_id=1, timeout_s=90.0, kind="deadline"),
        E.TaskLinkLost(task_type="StartUp", run_id="r1", why="C:\\Users\\secret\\path"),
        E.TaskEngineError(task_type="StartUp", run_id="r1", msg=0, why="C:\\Users\\secret\\path"),
        E.TaskInterrupted(task_type="StartUp", run_id="r1", task_id=1),
    ]
    for exc in samples:
        rendered = "\n".join(p["text"] for p in copy_mod.render_error(exc))
        assert "C:\\Users" not in rendered and "/secret/" not in rendered
        if isinstance(exc, E.TaskParamsInvalid):
            for bad in ("失败", "错误", "异常"):
                assert bad not in rendered, f"TASK_PARAMS_INVALID 不得含 {bad!r}：{rendered!r}"


@case("TK13", "task", "cancel")
async def test_tk13_cancel_while_waiting_stops_and_releases_gate():
    """TK13 · 等待中被 task.cancel() → 调 AsstStop 1 次，清理 _run 并释放 gate。"""
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)

    t = asyncio.create_task(adapter.run_task("StartUp", deadline_s=10.0))
    await asyncio.sleep(0.02)
    t.cancel()
    try:
        await t
        raise AssertionError("cancel 后未抛 CancelledError")
    except asyncio.CancelledError:
        pass

    assert fake.call_log.count("AsstStop") == 1
    assert adapter._run is None
    assert adapter._run_gate.locked() is False
    # 取消后登记了 stop_pending，直到 10004 才解锁
    assert adapter.task_snapshot()["stop_pending"] is True
    _emit_real(adapter, 10004, {"taskchain": "StartUp", "taskid": 1})
    await asyncio.sleep(0.02)
    assert adapter.task_snapshot()["stop_pending"] is False


@case("TK14", "task", "stop_and_deadline")
async def test_tk14_unexpected_stop_active_stop_and_hard_deadline():
    """TK14 · 非主动 10004 抛 TaskInterrupted；主动 stop_task 返回 stopped；硬 deadline 触发 TaskTimeout(deadline)。"""
    E, wrap_mod, adp_mod, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)

    # 1) 非主动 10004 → TaskInterrupted
    async def _ext_stop() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.TASK_CHAIN_STOPPED, {"taskchain": "StartUp", "taskid": 1})

    t1 = asyncio.create_task(_ext_stop())
    try:
        await adapter.run_task("StartUp")
        raise AssertionError("非主动 10004 未抛 TaskInterrupted")
    except E.TaskInterrupted:
        pass
    await t1

    # 2) 主动 stop_task → TaskResult(status="stopped", stop_confirmed=True)
    async def _user_stop() -> None:
        await asyncio.sleep(0.02)
        stop_coro = asyncio.create_task(adapter.stop_task("user"))
        await asyncio.sleep(0.01)
        _emit_real(adapter, M.TASK_CHAIN_STOPPED, {"taskchain": "StartUp", "taskid": 1})
        assert await stop_coro is True

    t2 = asyncio.create_task(_user_stop())
    res = await adapter.run_task("StartUp")
    await t2
    assert res.status == "stopped" and res.stop_confirmed is True

    # 3) 持续发事件避免 stall，触发硬 deadline 超时（kind="deadline"）
    orig_grace = adp_mod.TASK_STOP_GRACE_S
    orig_poll = adp_mod.TASK_STALL_POLL_S
    adp_mod.TASK_STOP_GRACE_S = 0.05
    adp_mod.TASK_STALL_POLL_S = 0.02
    try:
        async def _heartbeat() -> None:
            for _ in range(10):
                await asyncio.sleep(0.02)
                if adapter.task_active:
                    _emit_real(adapter, M.SUB_TASK_EXTRA_INFO, {"taskchain": "StartUp", "taskid": 1})

        hb = asyncio.create_task(_heartbeat())
        try:
            await adapter.run_task("StartUp", deadline_s=0.08)
            raise AssertionError("硬 deadline 未抛 TaskTimeout")
        except E.TaskTimeout as exc:
            assert exc.kind == "deadline"
        await hb
    finally:
        adp_mod.TASK_STOP_GRACE_S = orig_grace
        adp_mod.TASK_STALL_POLL_S = orig_poll


@case("TK15", "task", "edge_callbacks")
async def test_tk15_msg1_msg5_reconnect_bad_stage_and_all_done_first():
    """TK15 · msg 1/5 抛 TaskEngineError；Reconnecting/Reconnected 刷新心跳；非法 stage 被拒；AllTasksCompleted 先到仍成功。"""
    E, wrap_mod, _, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)

    # 1) msg=1 (INIT_FAILED) 与 msg=5 (DESTROYED)
    for bad_msg in (int(M.INIT_FAILED), int(M.DESTROYED)):
        async def _boom(m: int = bad_msg) -> None:
            await asyncio.sleep(0.02)
            _emit_real(adapter, m, {"why": "engine-fatal"})

        tb = asyncio.create_task(_boom())
        try:
            await adapter.run_task("StartUp")
            raise AssertionError(f"msg={bad_msg} 未抛 TaskEngineError")
        except E.TaskEngineError as exc:
            assert exc.msg == bad_msg
        await tb

    # 2) Reconnecting / Reconnected + 非法 stage 被 _STAGE_RE 拒 + AllTasksCompleted 先于 Completed 到达
    phases: list[str] = []

    async def _feed_edge() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.TASK_CHAIN_START, {"taskchain": "StartUp", "taskid": 1})
        _emit_real(adapter, M.CONNECTION_INFO, {"what": "Reconnecting", "details": {}})
        _emit_real(adapter, M.CONNECTION_INFO, {"what": "Reconnected", "details": {}})
        _emit_real(
            adapter,
            M.SUB_TASK_START,
            {"subtask": "ProcessTask", "taskchain": "StartUp", "taskid": 1, "details": {"task": "../bad stage!"}},
        )
        # AllTasksCompleted 先到（无 TaskChainCompleted）也能干净收口
        _emit_real(
            adapter,
            M.ALL_TASKS_COMPLETED,
            {"taskchain": "StartUp", "taskid": 1, "finished_tasks": [1]},
        )

    te = asyncio.create_task(_feed_edge())
    res = await adapter.run_task("StartUp", on_status=lambda e: phases.append(e.phase.value))
    await te
    assert res.status == "succeeded" and res.all_completed_seen is True
    assert res.stage == "", f"非法 stage 应被 _STAGE_RE 拒绝，实际 {res.stage!r}"
    assert "reconnecting" in phases and "all_done" in phases


@case("TK16", "fight", "guardrails")
async def test_tk16_fight_request_three_guardrails_and_param_builder():
    """TK16 · FightRequest 三道护栏、build_fight_params 固定键与 adapter 参数预检 0 C 调用。"""
    E, _, _, _, _, _ = _mods()
    FM = _fight_mod()

    # 1) 关卡白名单与格式护栏
    for bad_stage, want_reason in (
        ("", "empty"),
        ("   ", "empty"),
        (123, "bad_format"),
        ("1-7;rm", "bad_format"),
        ("H7-4", "not_in_allowlist"),
    ):
        try:
            FM.FightRequest.parse(bad_stage, 1, 0)
            raise AssertionError(f"stage={bad_stage!r} 未被拒绝")
        except E.TaskStageNotAllowed as exc:
            assert exc.reason == want_reason, f"{bad_stage!r} reason={exc.reason!r}"

    # 2) 次数与理智药护栏（绝不静默截断）
    for bad_times in (True, False, 0, -1, 11, 1.5, "abc"):
        try:
            FM.FightRequest.parse("1-7", bad_times, 0)
            raise AssertionError(f"times={bad_times!r} 未被拒绝")
        except E.TaskParamsInvalid:
            pass

    for bad_med in (True, False, -1, 1.5, "xyz"):
        try:
            FM.FightRequest.parse("1-7", 1, bad_med)
            raise AssertionError(f"medicine={bad_med!r} 未被拒绝")
        except E.TaskParamsInvalid:
            pass

    try:
        FM.FightRequest.parse("1-7", 1, 4)
        raise AssertionError("medicine=4 应抛 TaskMedicineOverCap 而不是静默截断")
    except E.TaskMedicineOverCap as exc:
        assert exc.requested == 4 and exc.cap == FM.FIGHT_MEDICINE_CAP and exc.phase == "preflight"

    # 3) 合法请求与参数构造
    req = FM.FightRequest.parse(" 1-7 ", "2", 3)
    assert req.stage == "1-7" and req.times == 2 and req.medicine == 3
    assert req.deadline_s() == FM.FIGHT_DEADLINE_BASE_S + FM.FIGHT_DEADLINE_PER_TIME_S * 2
    assert FM.FightRequest.parse("1-7", 10, 0).deadline_s() == min(
        FM.FIGHT_DEADLINE_CAP_S,
        FM.FIGHT_DEADLINE_BASE_S + FM.FIGHT_DEADLINE_PER_TIME_S * 10,
    )
    params = FM.build_fight_params(req)
    assert params == {
        "enable": True,
        "stage": "1-7",
        "times": 2,
        "medicine": 3,
        "expiring_medicine": 0,
        "stone": 0,
        "series": 1,
        "report_to_penguin": False,
        "report_to_yituliu": False,
        "server": "CN",
        "DrGrandet": False,
    }
    for forbidden in ("drops", "client_type", "medicine_expire_days"):
        assert forbidden not in params

    # 4) adapter 预检：缺 fight / 多余 fight / win32 模式 均 0 C 调用
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)
    for task_type, kw in (
        ("Fight", {"confirm": True}),
        ("Fight", {"confirm": False, "fight": req}),
        ("Fight", {"confirm": True, "mode": "win32", "fight": req}),
        ("StartUp", {"fight": req}),
    ):
        fake.call_log.clear()
        try:
            await adapter.run_task(task_type, **kw)
            raise AssertionError(f"{task_type} {kw} 未抛 TaskParamsInvalid")
        except E.TaskParamsInvalid:
            pass
        assert fake.call_log == []


@case("TK17", "fight", "adapter")
async def test_tk17_fight_happy_path_extra_info_and_summary():
    """TK17 · Fight 正常全链路：固定参数下发、PROGRESS 回调、FightSummary 与 task_snapshot。"""
    _, wrap_mod, _, _, _, _ = _mods()
    FM = _fight_mod()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)
    req = FM.FightRequest.parse("1-7", 2, 1)
    progress_whats: list[str] = []

    async def _feed() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.TASK_CHAIN_START, {"taskchain": "Fight", "taskid": 1})
        _emit_extra(adapter, 1, "SanityBeforeStage", {"current_sanity": 135, "max_sanity": 135})
        _emit_extra(adapter, 1, "UseMedicine", {"count": 1, "is_expiring": False})
        _emit_extra(
            adapter,
            1,
            "StageDrops",
            {
                "stage": {"stageCode": "1-7"},
                "stars": 3,
                "cur_times": 1,
                "drops": [{"itemId": "30012", "itemName": "固源岩", "quantity": 2}],
            },
        )
        _emit_extra(
            adapter,
            1,
            "StageDrops",
            {
                "stage": {"stageCode": "1-7"},
                "stars": 3,
                "cur_times": 2,
                "stats": [{"itemId": "30012", "itemName": "固源岩", "quantity": 5}],
            },
        )
        _emit_extra(
            adapter,
            1,
            "FightTimes",
            {"times_finished": 2, "series": 1, "sanity_cost": 12, "finished": True},
        )
        _emit_real(adapter, M.TASK_CHAIN_COMPLETED, {"taskchain": "Fight", "taskid": 1})
        _emit_real(adapter, M.ALL_TASKS_COMPLETED, {"finished_tasks": [1]})

    feeder = asyncio.create_task(_feed())
    res = await adapter.run_task(
        "Fight",
        confirm=True,
        fight=req,
        on_status=lambda ev: (
            progress_whats.append(str(ev.detail.get("what")))
            if ev.phase.value == "progress"
            else None
        ),
    )
    await feeder

    assert res.status == "succeeded" and res.fight is not None
    assert res.fight.stage == "1-7"
    assert res.fight.battles_done == 2
    assert res.fight.medicine_used == 1 and res.fight.expiring_used == 0
    assert res.fight.sanity_before == 135 and res.fight.sanity_cost == 12
    assert dict(res.fight.drops) == {"30012": 5}
    assert res.fight.stop_reason == "times_reached"
    assert progress_whats == ["SanityBeforeStage", "UseMedicine", "StageDrops", "StageDrops", "FightTimes"]

    assert fake.appended_tasks == ["Fight"]
    t_params = json.loads(fake.appended_params[0])
    assert t_params["stone"] == 0 and "client_type" not in t_params

    snap = adapter.task_snapshot()
    assert snap["last"]["fight"] == {
        "battles_done": 2,
        "medicine_used": 1,
        "stop_reason": "times_reached",
    }


@case("TK18", "fight", "guard")
async def test_tk18_fight_runtime_guard_stage_mismatch_trips_and_stops():
    """TK18 · 运行期熔断：StageDrops 回传关卡漂移 → 调 AsstStop 并抛 TaskStageNotAllowed(runtime_mismatch)。"""
    E, wrap_mod, adp_mod, _, _, _ = _mods()
    FM = _fight_mod()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)
    req = FM.FightRequest.parse("1-7", 2, 0)

    orig_grace = adp_mod.TASK_STOP_GRACE_S
    adp_mod.TASK_STOP_GRACE_S = 0.05
    try:
        async def _feed() -> None:
            await asyncio.sleep(0.02)
            _emit_real(adapter, M.TASK_CHAIN_START, {"taskchain": "Fight", "taskid": 1})
            _emit_extra(adapter, 1, "StageDrops", {"stage": {"stageCode": "CE-5"}, "stars": 3})
            await asyncio.sleep(0.01)
            _emit_real(adapter, M.TASK_CHAIN_STOPPED, {"taskchain": "Fight", "taskid": 1})

        feeder = asyncio.create_task(_feed())
        try:
            await adapter.run_task("Fight", confirm=True, fight=req)
            raise AssertionError("stage_mismatch 未触发熔断")
        except E.TaskStageNotAllowed as exc:
            assert exc.reason == "runtime_mismatch" and exc.stage == "CE-5"
        await feeder
        assert fake.call_log.count("AsstStop") >= 1
    finally:
        adp_mod.TASK_STOP_GRACE_S = orig_grace


@case("TK19", "fight", "guard")
async def test_tk19_fight_runtime_guard_medicine_overrun_and_expiring_trips():
    """TK19 · 运行期熔断：耗药超上限或使用过期理智药 → 调 AsstStop 并抛 TaskMedicineOverCap(runtime)。"""
    E, wrap_mod, adp_mod, _, _, _ = _mods()
    FM = _fight_mod()
    M = wrap_mod.AsstMsg

    orig_grace = adp_mod.TASK_STOP_GRACE_S
    adp_mod.TASK_STOP_GRACE_S = 0.05
    try:
        for req_med, payload in (
            (1, {"count": 2, "is_expiring": False}),
            (2, {"count": 1, "is_expiring": True}),
        ):
            fake = F.FakeMaaCore()
            _, adapter = _make_adapter(fake)
            req = FM.FightRequest.parse("1-7", 2, req_med)

            async def _feed(adp: Any = adapter, pl: dict[str, Any] = payload) -> None:
                await asyncio.sleep(0.02)
                _emit_real(adp, M.TASK_CHAIN_START, {"taskchain": "Fight", "taskid": 1})
                _emit_extra(adp, 1, "UseMedicine", pl)
                await asyncio.sleep(0.01)
                _emit_real(adp, M.TASK_CHAIN_STOPPED, {"taskchain": "Fight", "taskid": 1})

            feeder = asyncio.create_task(_feed())
            try:
                await adapter.run_task("Fight", confirm=True, fight=req)
                raise AssertionError(f"payload={payload!r} 未触发熔断")
            except E.TaskMedicineOverCap as exc:
                assert exc.phase == "runtime"
            await feeder
            assert fake.call_log.count("AsstStop") >= 1
    finally:
        adp_mod.TASK_STOP_GRACE_S = orig_grace


@case("TK20", "fight", "sanity")
async def test_tk20_fight_sanity_insufficient_zero_battles_raises():
    """TK20 · 0 把完成且出现理智弹窗 → 抛 TaskSanityInsufficient。"""
    E, wrap_mod, _, _, _, _ = _mods()
    FM = _fight_mod()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)
    req = FM.FightRequest.parse("1-7", 2, 0)

    async def _feed() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.TASK_CHAIN_START, {"taskchain": "Fight", "taskid": 1})
        _emit_extra(adapter, 1, "SanityBeforeStage", {"current_sanity": 4, "max_sanity": 135})
        _emit_real(
            adapter,
            M.SUB_TASK_START,
            {"subtask": "ProcessTask", "taskchain": "Fight", "taskid": 1, "details": {"task": "MedicineConfirm"}},
        )
        _emit_real(adapter, M.TASK_CHAIN_COMPLETED, {"taskchain": "Fight", "taskid": 1})
        _emit_real(adapter, M.ALL_TASKS_COMPLETED, {"finished_tasks": [1]})

    feeder = asyncio.create_task(_feed())
    try:
        await adapter.run_task("Fight", confirm=True, fight=req)
        raise AssertionError("0 把理智不足未抛 TaskSanityInsufficient")
    except E.TaskSanityInsufficient as exc:
        assert exc.stage == "1-7" and exc.sanity_before == 4
    await feeder


@case("TK21", "fight", "sanity")
async def test_tk21_fight_partial_sanity_exhausted_returns_summary():
    """TK21 · 已打 1 把后理智耗尽 → 正常返回 TaskResult 且 stop_reason='sanity_exhausted'。"""
    _, wrap_mod, _, _, _, _ = _mods()
    FM = _fight_mod()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)
    req = FM.FightRequest.parse("1-7", 3, 0)

    async def _feed() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.TASK_CHAIN_START, {"taskchain": "Fight", "taskid": 1})
        _emit_extra(adapter, 1, "StageDrops", {"stage": {"stageCode": "1-7"}, "stars": 3})
        _emit_real(
            adapter,
            M.SUB_TASK_START,
            {"subtask": "ProcessTask", "taskchain": "Fight", "taskid": 1, "details": {"task": "StoneConfirm"}},
        )
        _emit_real(adapter, M.TASK_CHAIN_COMPLETED, {"taskchain": "Fight", "taskid": 1})
        _emit_real(adapter, M.ALL_TASKS_COMPLETED, {"finished_tasks": [1]})

    feeder = asyncio.create_task(_feed())
    res = await adapter.run_task("Fight", confirm=True, fight=req)
    await feeder
    assert res.status == "succeeded" and res.fight is not None
    assert res.fight.battles_done == 1 and res.fight.stop_reason == "sanity_exhausted"


@case("TK22", "fight", "sanitize")
async def test_tk22_fight_malformed_extra_info_never_crashes_or_leaks_item_name():
    """TK22 · 畸形 SubTaskExtraInfo 不崩溃，RecognizeDrops 计错，itemName 绝不泄漏。"""
    _, wrap_mod, _, _, _, _ = _mods()
    FM = _fight_mod()
    M = wrap_mod.AsstMsg
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)
    req = FM.FightRequest.parse("1-7", 1, 0)
    captured_events: list[Any] = []

    big_drops = [
        {"itemId": f"item_{i}", "itemName": f"SECRET_ITEM_C:\\Users\\{i}", "quantity": 1}
        for i in range(25)
    ]

    async def _feed() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.TASK_CHAIN_START, {"taskchain": "Fight", "taskid": 1})
        _emit_extra(adapter, 1, "UnknownWhat", {"foo": "bar"})
        _emit_extra(adapter, 1, "SanityBeforeStage", "not-a-dict")
        _emit_extra(adapter, 1, "UseMedicine", {"count": True, "is_expiring": "yes"})
        _emit_extra(adapter, 1, "StageInfoError", {})
        _emit_real(
            adapter,
            M.SUB_TASK_ERROR,
            {"subtask": "RecognizeDrops", "taskchain": "Fight", "taskid": 1, "details": {}},
        )
        _emit_extra(adapter, 1, "StageDrops", {"stage": {"stageCode": "1-7"}, "drops": big_drops})
        _emit_real(adapter, M.TASK_CHAIN_COMPLETED, {"taskchain": "Fight", "taskid": 1})
        _emit_real(adapter, M.ALL_TASKS_COMPLETED, {"finished_tasks": [1]})

    feeder = asyncio.create_task(_feed())
    res = await adapter.run_task(
        "Fight",
        confirm=True,
        fight=req,
        on_status=captured_events.append,
    )
    await feeder

    assert res.fight is not None
    assert res.fight.drop_errors == 1
    assert len(res.fight.drops) == 16
    blob = json.dumps([e.detail for e in captured_events], ensure_ascii=False) + json.dumps(
        res.fight.to_dict(), ensure_ascii=False
    )
    assert "SECRET_ITEM" not in blob and "C:\\Users" not in blob


@case("TK23", "fight", "queue")
async def test_tk23_fight_queue_serial_fifo_capacity_and_fail_stop():
    """TK23 · 串行 FIFO 队列：立即入队返回、满容拒收 task.queue_full、前序失败 fail-stop 取消后续。"""
    E, _, adp_mod, _, svc_mod, _ = _mods()
    FM = _fight_mod()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    gate1 = asyncio.Event()
    order: list[str] = []
    fail_second = True

    class _FakeFightRuntime:
        state = type("_S", (), {"value": "ready"})()
        download_progress = None

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "download_progress": None}

        async def run_task(self, task_type: str, **kw: Any) -> Any:
            req = kw["fight"]
            order.append(req.stage)
            if req.stage == "1-7":
                await gate1.wait()
            if req.stage == "CE-5" and fail_second:
                raise E.TaskChainFailed(task_type="Fight", run_id="r2", task_id=2, stage="Fight")
            return adp_mod.TaskResult(
                run_id="r1",
                task_type="Fight",
                task_id=1,
                status="succeeded",
                stage="Fight",
                elapsed_s=0.1,
                events=2,
                all_completed_seen=True,
                stop_confirmed=None,
                fight=FM.FightSummary(
                    stage=req.stage,
                    times_requested=req.times,
                    medicine_requested=req.medicine,
                    battles_done=req.times,
                    medicine_used=0,
                    expiring_used=0,
                    sanity_before=100,
                    sanity_cost=6,
                    drops=(),
                    drop_errors=0,
                    saw_sanity_prompt=False,
                    stop_reason="times_reached",
                    observed_stage="",
                ),
            )

    cfg = {"control_enabled": True, "fight_enabled": True}
    pushed: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="neko-tk23-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_FakeFightRuntime(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: (pushed.append(dict(kw)) or {"submitted": True}),
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: dict(cfg),
        )

        # 入队第 1 个（立即返回），让 worker 拉起它占住 running
        r1 = await svc.handle_fight(action="submit", stage="1-7", times=1, confirm=True)
        assert r1.ok is True
        await asyncio.sleep(0.02)

        # 再入队 3 个填满 pending（max_pending=3）
        for st in ("CE-5", "LS-5", "CA-5"):
            r = await svc.handle_fight(action="submit", stage=st, times=1, confirm=True)
            assert r.ok is True

        # 第 4 个 pending 必拒 task.queue_full
        full = await svc.handle_fight(action="submit", stage="SK-5", times=1, confirm=True)
        assert full.ok is False and full.diagnostics["error_code"] == "task.queue_full"

        # 放行第 1 个 → 第 2 个失败 → fail-stop 取消第 3/4 个
        gate1.set()
        if svc._fight_worker is not None:
            await svc._fight_worker

        assert order == ["1-7", "CE-5"]
        q = svc._fight_queue.snapshot()
        assert q["running"] is None and q["pending"] == []
        recent_states = [(j["stage"], j["state"], j["cancel_reason"]) for j in q["recent"]]
        assert ("1-7", "succeeded", "") in recent_states
        assert ("CE-5", "failed", "") in recent_states
        assert ("LS-5", "cancelled", "prior_failure") in recent_states
        assert ("CA-5", "cancelled", "prior_failure") in recent_states


@case("TK24", "fight", "cancel")
async def test_tk24_fight_cancel_pending_and_running_job():
    """TK24 · cancel 指定 pending job 不动 running；cancel 全部同时叫停 running。"""
    _, _, adp_mod, _, svc_mod, _ = _mods()
    FM = _fight_mod()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    stop_evt = asyncio.Event()
    stop_calls: list[str] = []

    class _CancelRuntime:
        state = type("_S", (), {"value": "ready"})()
        download_progress = None

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "download_progress": None}

        async def run_task(self, task_type: str, **kw: Any) -> Any:
            req = kw["fight"]
            await stop_evt.wait()
            return adp_mod.TaskResult(
                run_id="rc",
                task_type="Fight",
                task_id=1,
                status="stopped",
                stage="Fight",
                elapsed_s=0.1,
                events=1,
                all_completed_seen=False,
                stop_confirmed=True,
                fight=FM.FightSummary(
                    stage=req.stage,
                    times_requested=req.times,
                    medicine_requested=req.medicine,
                    battles_done=0,
                    medicine_used=0,
                    expiring_used=0,
                    sanity_before=None,
                    sanity_cost=None,
                    drops=(),
                    drop_errors=0,
                    saw_sanity_prompt=False,
                    stop_reason="stopped",
                    observed_stage="",
                ),
            )

        async def stop_task(self, reason: str = "user") -> bool:
            stop_calls.append(reason)
            stop_evt.set()
            return True

    cfg = {"control_enabled": True, "fight_enabled": True}
    with tempfile.TemporaryDirectory(prefix="neko-tk24-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_CancelRuntime(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: dict(cfg),
        )

        await svc.handle_fight(action="submit", stage="1-7", times=2, confirm=True)
        await asyncio.sleep(0.02)
        p1 = await svc.handle_fight(action="submit", stage="CE-5", times=1, confirm=True)
        await svc.handle_fight(action="submit", stage="LS-5", times=1, confirm=True)

        # status 可读
        st = await svc.handle_fight(action="status")
        assert st.ok is True and st.diagnostics["queue"]["running"]["stage"] == "1-7"
        assert len(st.diagnostics["queue"]["pending"]) == 2

        # 单独取消 CE-5，不影响运行中的 1-7
        c1 = await svc.handle_fight(action="cancel", job_id=p1.diagnostics["job_id"])
        assert c1.ok is True and c1.diagnostics["stop_sent"] is False
        assert c1.diagnostics["cancelled"] == [p1.diagnostics["job_id"]]
        assert stop_calls == []

        # 全部取消：清掉 LS-5 并叫停 1-7
        c2 = await svc.handle_fight(action="cancel")
        assert c2.ok is True and c2.diagnostics["stop_sent"] is True
        assert len(c2.diagnostics["cancelled"]) == 1
        assert stop_calls == ["user"]
        if svc._fight_worker is not None:
            await svc._fight_worker
        q = svc._fight_queue.snapshot()
        assert q["running"] is None and q["pending"] == []


@case("TK25", "fight", "gates")
async def test_tk25_fight_entry_gates_confirm_win32_and_not_llm_tool():
    """TK25 · 双开关门禁、confirm/win32 拒绝、非 llm_tool、4 个新码脱敏与无故障词文案。"""
    E, _, _, _, svc_mod, copy_mod = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    class _DummyRuntime:
        state = type("_S", (), {"value": "ready"})()
        download_progress = None

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "download_progress": None}

        async def run_task(self, *a: Any, **kw: Any) -> Any:
            raise AssertionError("门禁未放行时不应调用 run_task")

    cfg: dict[str, Any] = {"control_enabled": False, "fight_enabled": False, "connect_mode": "adb"}
    with tempfile.TemporaryDirectory(prefix="neko-tk25-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_DummyRuntime(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: dict(cfg),
        )

        # 1) control_enabled=False
        d1 = await svc.handle_fight(action="submit", stage="1-7", confirm=True)
        assert d1.ok is False and d1.diagnostics["reason"] == "control_disabled"

        # 2) control_enabled=True, fight_enabled=False
        cfg["control_enabled"] = True
        d2 = await svc.handle_fight(action="submit", stage="1-7", confirm=True)
        assert d2.ok is False and d2.diagnostics["reason"] == "fight_disabled"

        # 3) 双开关全开，但 confirm=False
        cfg["fight_enabled"] = True
        d3 = await svc.handle_fight(action="submit", stage="1-7", confirm=False)
        assert d3.ok is False and d3.diagnostics["error_code"] == "task.params_invalid"

        # 4) win32 模式拒绝
        cfg["connect_mode"] = "win32"
        d4 = await svc.handle_fight(action="submit", stage="1-7", confirm=True)
        assert d4.ok is False and d4.diagnostics["error_code"] == "task.params_invalid"

    # 5) arknights_fight_probe 是 @plugin_entry 且绝不带 @llm_tool
    fake_sdk.install()
    spec = importlib.util.spec_from_file_location(
        "arknights_plugin._entry_tk25",
        PLUGIN_ROOT / "__init__.py",
        submodule_search_locations=[str(PLUGIN_ROOT)],
    )
    assert spec is not None and spec.loader is not None
    plugin_mod = importlib.util.module_from_spec(spec)
    plugin_mod.__package__ = "arknights_plugin"
    spec.loader.exec_module(plugin_mod)
    fn = getattr(plugin_mod.ArknightsNekoCompanion, "arknights_fight_probe")
    marks = getattr(fn, "__neko_decorators__", {})
    assert "plugin_entry" in marks and "llm_tool" not in marks

    # 6) 4 个新码脱敏，且前两个安全边界码不含「失败/错误/异常」
    samples = [
        E.TaskStageNotAllowed(task_type="Fight", stage="C:\\Users\\x", reason="bad_format", allowlist=("1-7",)),
        E.TaskMedicineOverCap(task_type="Fight", requested=5, cap=3),
        E.TaskQueueFull(task_type="Fight", pending=3, max_pending=3),
        E.TaskSanityInsufficient(task_type="Fight", run_id="r1", stage="1-7", sanity_before=0),
    ]
    for exc in samples:
        rendered = "\n".join(p["text"] for p in copy_mod.render_error(exc))
        assert "C:\\Users" not in rendered
        if isinstance(exc, (E.TaskStageNotAllowed, E.TaskMedicineOverCap)):
            for bad in ("失败", "错误", "异常"):
                assert bad not in rendered, f"{exc.code} 不得含 {bad!r}：{rendered!r}"


@case("TK26", "fight", "redirect_and_snapshot")
async def test_tk26_fight_task_probe_redirects_to_fight_entry_and_snapshot_safe():
    """TK26 · arknights_task_probe(task='Fight') 导流到 arknights_fight_probe；_snapshot 白名单安全。"""
    _, _, _, _, svc_mod, _ = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    class _SnapRuntime:
        state = type("_S", (), {"value": "ready"})()
        download_progress = None

        def status_snapshot(self) -> dict[str, Any]:
            return {
                "state": "ready",
                "download_progress": None,
                "task": {
                    "active": True,
                    "run_id": "r1",
                    "task_type": "Fight",
                    "stage": "1-7",
                    "fight": {
                        "stage": "1-7",
                        "times_requested": 2,
                        "battles_done": 1,
                        "medicine_used": 0,
                        "expiring_used": 0,
                        "sanity_before": 100,
                        "drop_errors": 0,
                        "observed_stage": "",
                        "secret_raw": "C:\\Users\\leak",
                    },
                    "last": {
                        "run_id": "r0",
                        "task_type": "Fight",
                        "status": "succeeded",
                        "stage": "1-7",
                        "fight": {
                            "battles_done": 2,
                            "medicine_used": 1,
                            "stop_reason": "times_reached",
                            "raw_item_name": "SECRET_PATH",
                        },
                    },
                },
            }

        async def run_task(self, *a: Any, **kw: Any) -> Any:
            raise AssertionError("Fight 经 task_probe 不应调用 run_task")

    with tempfile.TemporaryDirectory(prefix="neko-tk26-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_SnapRuntime(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: {"control_enabled": True},
        )

        out = await svc.handle_task_probe(task="Fight", confirm=True)
        assert out.ok is False and out.diagnostics["reason"] == "use_fight_entry"
        assert "arknights_fight_probe" in out.user_text

        snap = out.snapshot
        assert "fight_queue" in snap
        assert snap["task"]["fight"]["battles_done"] == 1
        assert snap["task"]["last"]["fight"] == {
            "battles_done": 2,
            "medicine_used": 1,
            "stop_reason": "times_reached",
        }
        snap_text = json.dumps(snap, ensure_ascii=False)
        assert "secret_raw" not in snap_text and "SECRET_PATH" not in snap_text


@case("TK27", "fight", "shutdown_and_readonly")
async def test_tk27_fight_shutdown_cancels_worker_and_readonly_unchanged():
    """TK27 · cancel_fight_worker_nowait 清空队列并取消 worker；READONLY 拒绝 Fight；runtime.stop_task 转发。"""
    E, _, adp_mod, rt_mod, svc_mod, _ = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    # 1) READONLY_TASK_TYPES 不变，append_readonly_task("Fight") 仍 0 C 调用抛 TaskNotAllowed
    assert adp_mod.READONLY_TASK_TYPES == frozenset({"Screencap", "OperBox", "Depot", "Debug"})
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)
    try:
        await adapter.append_readonly_task("Fight")
        raise AssertionError("append_readonly_task 不应放行 Fight")
    except E.TaskNotAllowed:
        pass
    assert fake.call_log == []

    # 2) runtime.stop_task 在无 adapter 时返回 False
    prov_mod = importlib.import_module("arknights_plugin.maa.provision")
    with tempfile.TemporaryDirectory(prefix="neko-tk27-") as td:
        root = Path(td)
        rt = rt_mod.MaaRuntime(
            engine_root=root / "maa",
            user_dir=root / "user",
            data_dir=root / "data",
            cache_dir=root / "cache",
            release=prov_mod.KNOWN_RELEASES["windows-x64"],
        )
        assert await rt.stop_task("user") is False

        # 3) cancel_fight_worker_nowait 取消运行中 worker 并清空排队
        blocker = asyncio.Event()

        class _BlockRuntime:
            state = type("_S", (), {"value": "ready"})()
            download_progress = None

            def status_snapshot(self) -> dict[str, Any]:
                return {"state": "ready", "download_progress": None}

            async def run_task(self, *a: Any, **kw: Any) -> Any:
                await blocker.wait()

        svc = svc_mod.CompanionService(
            runtime=_BlockRuntime(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: {"control_enabled": True, "fight_enabled": True},
        )
        await svc.handle_fight(action="submit", stage="1-7", times=1, confirm=True)
        await asyncio.sleep(0.02)
        await svc.handle_fight(action="submit", stage="CE-5", times=1, confirm=True)
        worker = svc._fight_worker
        assert worker is not None and not worker.done()
        svc.cancel_fight_worker_nowait()
        try:
            await worker
        except asyncio.CancelledError:
            pass
        q = svc._fight_queue.snapshot()
        assert q["running"] is None and q["pending"] == []


@case("TK28", "fight", "major_regressions")
async def test_tk28_major_fixes_aclose_idle_mutex_stop_pending_and_session_binding():
    """TK28 · 回归验证 5 项 Major 修复：aclose 吊销句柄、原生 idle 收尾、双向互斥、stop_pending 拦截与会话绑定。"""
    E, wrap_mod, adp_mod, rt_mod, svc_mod, _ = _mods()
    FM = _fight_mod()
    M = wrap_mod.AsstMsg
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")
    prov_mod = importlib.import_module("arknights_plugin.maa.provision")

    # 1) Major 1: aclose() 先吊销句柄再取消等待者，取消路径不得并发调 AsstStop
    fake1 = F.FakeMaaCore()
    _, adp1 = _make_adapter(fake1)
    t = asyncio.create_task(adp1.run_task("StartUp", deadline_s=5.0))
    await asyncio.sleep(0.02)
    await adp1.aclose()
    try:
        await t
        raise AssertionError("aclose 后等待者应抛 CancelledError")
    except asyncio.CancelledError:
        pass
    assert fake1.call_log.count("AsstStop") == 0, f"aclose 后不应调用 AsstStop：{fake1.call_log!r}"

    # 2) Major 2: AllTasksCompleted 后 AsstRunning 延迟归零 → _settle 等待归零，下一次 Fight 不撞 engine_running
    fake2 = F.FakeMaaCore(running_returns=0)
    _, adp2 = _make_adapter(fake2)
    req = FM.FightRequest.parse("1-7", 1, 0)

    async def _feed_delayed_idle() -> None:
        await asyncio.sleep(0.02)
        tid = adp2._run.task_id if adp2._run is not None else 1
        fake2.running_returns = 1
        _emit_real(adp2, M.TASK_CHAIN_START, {"taskchain": "Fight", "taskid": tid})
        _emit_extra(adp2, tid, "StageDrops", {"stage": {"stageCode": "1-7"}, "stars": 3})
        _emit_real(adp2, M.TASK_CHAIN_COMPLETED, {"taskchain": "Fight", "taskid": tid})
        _emit_real(adp2, M.ALL_TASKS_COMPLETED, {"finished_tasks": [tid]})
        await asyncio.sleep(0.08)
        fake2.running_returns = 0

    f1 = asyncio.create_task(_feed_delayed_idle())
    res1 = await adp2.run_task("Fight", confirm=True, fight=req, deadline_s=2.0)
    await f1
    assert res1.status == "succeeded" and fake2.running_returns == 0

    # 紧接着第二轮 Fight 不应撞上 TaskBusy(engine_running)
    f2 = asyncio.create_task(_feed_delayed_idle())
    res2 = await adp2.run_task("Fight", confirm=True, fight=req, deadline_s=2.0)
    await f2
    assert res2.status == "succeeded"

    # 3) Major 3 & Major 4: capture/connect 与 run_task 双向互斥 + stop_pending 锁窗拦住 capture/connect
    with tempfile.TemporaryDirectory(prefix="neko-tk28-") as td:
        root = Path(td)
        rt = rt_mod.MaaRuntime(
            engine_root=root / "maa",
            user_dir=root / "user",
            data_dir=root / "data",
            cache_dir=root / "cache",
            release=prov_mod.KNOWN_RELEASES["windows-x64"],
        )
        fake3 = F.FakeMaaCore()
        _, adp3 = _make_adapter(fake3)
        rt._adapter = adp3
        rt._state = rt_mod.EngineState.READY

        # capture 进行中 → run_task 抛 TaskBusy(capture_active)
        rt._capture_inflight = 1
        try:
            await rt.run_task("StartUp")
            raise AssertionError("capture 进行中 run_task 未抛 TaskBusy")
        except E.TaskBusy as exc:
            assert exc.reason == "capture_active"
        finally:
            rt._capture_inflight = 0

        # connect 进行中 → run_task 抛 TaskBusy(link_reconnecting)
        rt._connect_inflight = True
        try:
            await rt.run_task("StartUp")
            raise AssertionError("connect 进行中 run_task 未抛 TaskBusy")
        except E.TaskBusy as exc:
            assert exc.reason == "link_reconnecting"
        finally:
            rt._connect_inflight = False

        # stop_pending 锁窗内（即使 _run 已清空），capture 与 connect 均抛 TaskBusy
        adp3._stop_pending_run_id = "r_old"
        adp3._stop_pending_until = 1e18
        assert adp3.task_active is False and adp3.task_busy is True
        try:
            await rt.capture()
            raise AssertionError("stop_pending 期间 capture 未抛 TaskBusy")
        except E.TaskBusy as exc:
            assert exc.reason == "capture_during_run"
        try:
            await rt.connect_forced(address="127.0.0.1:5555")
            raise AssertionError("stop_pending 期间 connect 未抛 TaskBusy")
        except E.TaskBusy as exc:
            assert exc.reason == "connect_during_run"

        # stop_pending TTL 到期但 AsstRunning 仍为 1 → snapshot 与 _preflight_run 统一保持 stop_pending，且不破坏后续 capture 拦截
        adp3._stop_pending_until = 0.0
        fake3.running_returns = 1
        assert adp3.task_snapshot()["stop_pending"] is True
        try:
            await adp3.run_task("StartUp")
            raise AssertionError("TTL 到期且 AsstRunning=1 时 run_task 应仍报 stop_pending")
        except E.TaskBusy as exc:
            assert exc.reason == "stop_pending"
        assert adp3.task_busy is True and adp3.task_snapshot()["stop_pending"] is True
        try:
            await rt.capture()
            raise AssertionError("AsstRunning=1 期间 capture 应仍被 stop_pending 拦住")
        except E.TaskBusy as exc:
            assert exc.reason == "capture_during_run"
        fake3.running_returns = 0
        assert adp3.task_stop_pending is False and adp3.task_snapshot()["stop_pending"] is False

        # 真实重连中途被取消 → 旧 READY 会话失效（退回 LOADED），防止旧会话确认被沿用到新设备
        connect_task = asyncio.create_task(rt.connect_forced(address="127.0.0.1:5556"))
        await asyncio.sleep(0.02)
        connect_task.cancel()
        try:
            await connect_task
            raise AssertionError("取消重连应抛 CancelledError")
        except asyncio.CancelledError:
            pass
        assert rt.state is rt_mod.EngineState.LOADED and rt._connected_params is None

        # 4) Major 5: Fight 确认绑定 session_id，未 READY / 重连中拒收；排队期间会话变更自动取消
        gate = asyncio.Event()

        class _SessionRuntime:
            def __init__(self) -> None:
                self.state = type("_S", (), {"value": "loaded"})()
                self.download_progress = None
                self.session_id = 1
                self._connect_inflight = False
                self.ran: list[str] = []

            def status_snapshot(self) -> dict[str, Any]:
                return {"state": self.state.value, "download_progress": None}

            async def run_task(self, task_type: str, **kw: Any) -> Any:
                req_in = kw["fight"]
                self.ran.append(req_in.stage)
                await gate.wait()
                # 第一单跑完时模拟重连换会话
                self.session_id = 2
                return adp_mod.TaskResult(
                    run_id="rs1",
                    task_type="Fight",
                    task_id=1,
                    status="succeeded",
                    stage="Fight",
                    elapsed_s=0.1,
                    events=1,
                    all_completed_seen=True,
                    stop_confirmed=None,
                    fight=FM.FightSummary(
                        stage=req_in.stage,
                        times_requested=req_in.times,
                        medicine_requested=req_in.medicine,
                        battles_done=1,
                        medicine_used=0,
                        expiring_used=0,
                        sanity_before=100,
                        sanity_cost=6,
                        drops=(),
                        drop_errors=0,
                        saw_sanity_prompt=False,
                        stop_reason="times_reached",
                        observed_stage="",
                    ),
                )

        srt = _SessionRuntime()
        svc = svc_mod.CompanionService(
            runtime=srt,
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: {"control_enabled": True, "fight_enabled": True},
        )

        # 未 READY 时提交被拒
        not_ready = await svc.handle_fight(action="submit", stage="1-7", times=1, confirm=True)
        assert not_ready.ok is False and not_ready.diagnostics["error_code"] == "guard.engine_not_ready"

        # READY 但重连中提交被拒
        srt.state.value = "ready"
        srt._connect_inflight = True
        reconn = await svc.handle_fight(action="submit", stage="1-7", times=1, confirm=True)
        assert reconn.ok is False and reconn.diagnostics["error_code"] == "task.busy"
        srt._connect_inflight = False

        # 在 session_id=1 上提交两单；第一单结束后 session_id 变为 2 → 第二单因 session_changed 被取消不执行
        ok1 = await svc.handle_fight(action="submit", stage="1-7", times=1, confirm=True)
        await asyncio.sleep(0.02)
        ok2 = await svc.handle_fight(action="submit", stage="CE-5", times=1, confirm=True)
        assert ok1.ok is True and ok2.ok is True
        gate.set()
        if svc._fight_worker is not None:
            await svc._fight_worker
        assert srt.ran == ["1-7"]
        recent = [(j["stage"], j["state"], j["cancel_reason"]) for j in svc._fight_queue.snapshot()["recent"]]
        assert ("CE-5", "cancelled", "session_changed") in recent


def _intent_mod() -> Any:
    _ensure_stub_pkg()
    return importlib.import_module("arknights_plugin.companion.fight_intent")


def _cards_mod() -> Any:
    _ensure_stub_pkg()
    return importlib.import_module("arknights_plugin.companion.cards")


def _load_plugin_module(tag: str) -> Any:
    fake_sdk.install()
    spec = importlib.util.spec_from_file_location(
        f"arknights_plugin._entry_{tag}",
        PLUGIN_ROOT / "__init__.py",
        submodule_search_locations=[str(PLUGIN_ROOT)],
    )
    assert spec is not None and spec.loader is not None
    plugin_mod = importlib.util.module_from_spec(spec)
    plugin_mod.__package__ = "arknights_plugin"
    spec.loader.exec_module(plugin_mod)
    return plugin_mod


@case("TK29", "fight", "intent")
def test_tk29_fight_intent_store_single_slot_ttl_and_atomic_take():
    """TK29 · FightIntentStore 单槽、假时钟 TTL、原子 take、cancel_all 与 recent_view 隔离。"""
    E, _, _, _, _, _ = _mods()
    FM = _fight_mod()
    IM = _intent_mod()

    now = [100.0]
    store = IM.FightIntentStore(ttl_s=120.0, clock=lambda: now[0])
    req = FM.FightRequest.parse("1-7", 2, 1)

    i1 = store.create(req, session_id=1)
    assert len(i1.intent_id) >= 22
    pv = store.pending_view()
    assert pv is not None and pv["intent_id"] == i1.intent_id and pv["stage"] == "1-7"

    try:
        store.create(req, session_id=1)
        raise AssertionError("单槽非空时 create 应抛 TaskConfirmPending")
    except E.TaskConfirmPending as exc:
        assert exc.expires_in_s == 120

    now[0] += 121.0
    i2 = store.create(req, session_id=1)
    assert i2.intent_id != i1.intent_id and len(i2.intent_id) >= 22

    taken = store.take(i2.intent_id)
    assert taken is i2
    store.archive(taken, IM.IntentState.APPROVED)
    try:
        store.take(i2.intent_id)
        raise AssertionError("重复 take 应抛 resolved")
    except E.TaskConfirmExpired as exc:
        assert exc.reason == "resolved"

    try:
        store.take("not-a-real-id")
        raise AssertionError("乱 id 应抛 unknown")
    except E.TaskConfirmExpired as exc:
        assert exc.reason == "unknown"

    i3 = store.create(req, session_id=1)
    now[0] += 125.0
    try:
        store.take(i3.intent_id)
        raise AssertionError("过期 take 应抛 expired")
    except E.TaskConfirmExpired as exc:
        assert exc.reason == "expired"

    i4 = store.create(req, session_id=1)
    cancelled = store.cancel_all("shutdown")
    assert cancelled == [i4] and store.pending_view() is None
    rv = store.recent_view()
    assert rv and all("intent_id" not in item for item in rv)
    assert i4.intent_id not in json.dumps(rv, ensure_ascii=False)


@case("TK30", "fight", "cards")
def test_tk30_cards_html_escape_actions_and_no_script():
    """TK30 · cards.py HTML 转义、无脚本无 onclick、confirm_card_actions 精确双键与纯文本 summary。"""
    FM = _fight_mod()
    IM = _intent_mod()
    CM = _cards_mod()

    bad_req = FM.FightRequest(stage="<script>alert(1)</script>", times=2, medicine=1)
    intent = IM.FightIntent(
        intent_id="tok_1234567890123456789012",
        request=bad_req,
        session_id=1,
        created_at=0.0,
        expires_at=120.0,
    )
    body_html, css, summary = CM.render_confirm_card(intent, ttl_s=120.0)
    assert "<script>" not in body_html and "&lt;script&gt;" in body_html
    assert "onclick" not in body_html.lower()
    assert 'data-neko-action="approve"' in body_html and 'data-neko-action="reject"' in body_html
    assert "源石 0" in body_html and "仅 ADB" in body_html and css
    assert "需玩家点确认" in summary

    actions = CM.confirm_card_actions(intent.intent_id)
    assert set(actions) == {"approve", "reject"}
    assert actions["approve"] == {
        "entry": "arknights_fight_confirm",
        "args": {"intent_id": intent.intent_id, "decision": "approve"},
    }
    assert actions["reject"] == {
        "entry": "arknights_fight_confirm",
        "args": {"intent_id": intent.intent_id, "decision": "reject"},
    }

    res_html, res_summary = CM.render_resolved_card(intent, "已确认<img src=x>")
    assert "<script>" not in res_html and "<img" not in res_html and "data-neko-action" not in res_html
    assert "已确认" in res_summary


@case("TK31", "fight", "entry_contract")
async def test_tk31_entry_contracts_llm_tool_and_ui_action_ids():
    """TK31 · 入口契约：arknights_request_fight schema 与 3 参过滤；ui.action id == entry id 且无 llm_tool。"""
    FM = _fight_mod()
    plugin_mod = _load_plugin_module("tk31")
    cls = plugin_mod.ArknightsNekoCompanion

    req_fn = getattr(cls, "arknights_request_fight")
    req_marks = getattr(req_fn, "__neko_decorators__", {})
    assert "plugin_entry" in req_marks and "llm_tool" in req_marks
    assert req_marks["llm_tool"]["name"] == "arknights_request_fight"
    assert req_marks["plugin_entry"]["timeout"] == 30 <= 300
    params = req_marks["llm_tool"]["parameters"]
    assert set(params["properties"]) == {"stage", "times", "medicine"}
    assert params["required"] == ["stage"]
    assert params["properties"]["stage"]["enum"] == sorted(FM.FIGHT_STAGE_ALLOWLIST)
    for forbidden in ("confirm", "stone", "drops", "expiring_medicine", "client_type"):
        assert forbidden not in params["properties"]

    for name in ("arknights_fight_confirm", "arknights_fight_ui_submit", "arknights_fight_ui_stop"):
        fn = getattr(cls, name)
        marks = getattr(fn, "__neko_decorators__", {})
        ui_meta = getattr(fn, "__neko_ui_action__", None)
        assert ui_meta is not None and ui_meta["id"] == marks["plugin_entry"]["id"] == name
        assert "llm_tool" not in marks

    for name in ("arknights_fight_probe", "arknights_task_probe"):
        marks = getattr(getattr(cls, name), "__neko_decorators__", {})
        assert "llm_tool" not in marks
    assert getattr(getattr(cls, "dashboard_context"), "__neko_ui_action__", None) is None

    seen: list[dict[str, Any]] = []

    class _SpyService:
        async def handle_fight_request(self, **kw: Any) -> Any:
            seen.append(dict(kw))
            return _mods()[4].FightIntentOutcome(ok=True, user_text="ok", stage="1-7", times=1, medicine=0)

    inst = object.__new__(cls)
    inst._config = {}
    inst._service = _SpyService()
    inst._booted = True
    inst._ready_service = lambda: asyncio.sleep(0, result=inst._service)
    await inst.arknights_request_fight(stage="1-7", times=1, medicine=0, confirm=True, stone=5)
    assert seen == [{"stage": "1-7", "times": 1, "medicine": 0}]


@case("TK32", "fight", "request_gates")
async def test_tk32_fight_request_gates_zero_side_effects():
    """TK32 · handle_fight_request 九类门禁/预检拒绝：0 run_task、0 create_card、0 推送、空 intent 槽。"""
    _, _, _, _, svc_mod, _ = _mods()
    FM = _fight_mod()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    run_calls = 0
    card_calls = 0
    pushed: list[dict[str, Any]] = []

    class _RT:
        def __init__(self) -> None:
            self.state = type("_S", (), {"value": "ready"})()
            self.download_progress = None
            self.session_id = 1
            self._connect_inflight = False

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": self.state.value, "download_progress": None}

        async def run_task(self, *a: Any, **kw: Any) -> Any:
            nonlocal run_calls
            run_calls += 1

    async def _create_card(**kw: Any) -> Any:
        nonlocal card_calls
        card_calls += 1
        return fake_sdk.FakeCard(kw)

    rt = _RT()
    cfg: dict[str, Any] = {"control_enabled": False, "fight_enabled": False, "connect_mode": "adb"}
    with tempfile.TemporaryDirectory(prefix="neko-tk32-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=rt,
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: (pushed.append(dict(kw)) or {"submitted": True}),
            cache_dir=root / "cache",
            data_dir=root / "data",
            create_card=_create_card,
            config_get=lambda: dict(cfg),
        )

        o = await svc.handle_fight_request(stage="1-7")
        assert o.ok is False and o.reason == "control_disabled"

        cfg["control_enabled"] = True
        o = await svc.handle_fight_request(stage="1-7")
        assert o.ok is False and o.reason == "fight_disabled"

        cfg["fight_enabled"] = True
        cfg["connect_mode"] = "win32"
        o = await svc.handle_fight_request(stage="1-7")
        assert o.ok is False and o.reason == "task.params_invalid"
        cfg["connect_mode"] = "adb"

        rt.state.value = "loaded"
        o = await svc.handle_fight_request(stage="1-7")
        assert o.ok is False and o.reason == "guard.engine_not_ready"
        rt.state.value = "ready"

        rt._connect_inflight = True
        o = await svc.handle_fight_request(stage="1-7")
        assert o.ok is False and o.reason == "task.busy"
        rt._connect_inflight = False

        assert (await svc.handle_fight_request(stage="H7-4")).reason == "task.stage_not_allowed"
        assert (await svc.handle_fight_request(stage="1-7", medicine=4)).reason == "task.medicine_over_cap"
        assert (await svc.handle_fight_request(stage="1-7", times=11)).reason == "task.params_invalid"

        for st in ("1-7", "CE-5", "LS-5"):
            svc._fight_queue.submit(FM.FightRequest.parse(st, 1, 0), session_id=1)
        assert (await svc.handle_fight_request(stage="CA-5")).reason == "task.queue_full"

        assert run_calls == 0 and card_calls == 0 and pushed == [] and svc._fight_intents.pending_view() is None


@case("TK33", "fight", "request_success")
async def test_tk33_fight_request_success_card_single_slot_and_fallback():
    """TK33 · handle_fight_request 成功发卡、单槽拒重发、to_entry_dict 隔离 intent_id、卡片失败文字降级。"""
    _, _, _, _, svc_mod, _ = _mods()
    CM = _cards_mod()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    cards: list[Any] = []
    pushed: list[dict[str, Any]] = []
    card_mode = ["ok"]

    class _RT:
        state = type("_S", (), {"value": "ready"})()
        download_progress = None
        session_id = 1
        _connect_inflight = False

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "download_progress": None}

        async def run_task(self, *a: Any, **kw: Any) -> Any:
            raise AssertionError("request 不应调 run_task")

    async def _create_card(**kw: Any) -> Any:
        if card_mode[0] == "raise":
            raise RuntimeError("card down")
        if card_mode[0] == "none":
            return None
        c = fake_sdk.FakeCard(kw)
        cards.append(c)
        return c

    with tempfile.TemporaryDirectory(prefix="neko-tk33-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_RT(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: (pushed.append(dict(kw)) or {"submitted": True}),
            cache_dir=root / "cache",
            data_dir=root / "data",
            create_card=_create_card,
            config_get=lambda: {"control_enabled": True, "fight_enabled": True},
        )

        o1 = await svc.handle_fight_request(stage="1-7", times=2, medicine=1)
        assert o1.ok is True and o1.card_shown is True
        assert len(cards) == 1 and svc._fight_queue.pending_count == 0
        pv = svc._fight_intents.pending_view()
        assert pv is not None
        assert cards[0].payload["actions"] == CM.confirm_card_actions(pv["intent_id"])

        entry_dict = o1.to_entry_dict()
        assert entry_dict["status"] == "awaiting_player_confirmation"
        assert pv["intent_id"] not in json.dumps(entry_dict, ensure_ascii=False)

        o2 = await svc.handle_fight_request(stage="CE-5", times=1, medicine=0)
        assert o2.ok is False and o2.reason == "task.confirm_pending" and len(cards) == 1

        for mode in ("raise", "none"):
            svc._fight_intents.cancel_all("test")
            pushed.clear()
            card_mode[0] = mode
            of = await svc.handle_fight_request(stage="1-7", times=1, medicine=0)
            assert of.ok is True and of.card_shown is False
            pv2 = svc._fight_intents.pending_view()
            assert pv2 is not None and len(pushed) == 1
            assert pv2["intent_id"] not in json.dumps(pushed[0], ensure_ascii=False)


@case("TK34", "fight", "confirm_main")
async def test_tk34_fight_confirm_approve_reject_double_click_expired_and_bad_decision():
    """TK34 · handle_fight_confirm 主路径：approve/reject/重复点/过期/乱 id/非法 decision。"""
    _, _, adp_mod, _, svc_mod, _ = _mods()
    FM = _fight_mod()
    IM = _intent_mod()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    now = [10.0]
    run_calls: list[tuple[str, dict[str, Any]]] = []

    class _RT:
        state = type("_S", (), {"value": "ready"})()
        download_progress = None
        session_id = 7
        _connect_inflight = False

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "download_progress": None}

        async def run_task(self, task_type: str, **kw: Any) -> Any:
            run_calls.append((task_type, dict(kw)))
            req = kw["fight"]
            return adp_mod.TaskResult(
                run_id="rc1",
                task_type="Fight",
                task_id=1,
                status="succeeded",
                stage="Fight",
                elapsed_s=0.1,
                events=1,
                all_completed_seen=True,
                stop_confirmed=None,
                fight=FM.FightSummary(
                    stage=req.stage,
                    times_requested=req.times,
                    medicine_requested=req.medicine,
                    battles_done=req.times,
                    medicine_used=0,
                    expiring_used=0,
                    sanity_before=100,
                    sanity_cost=6,
                    drops=(),
                    drop_errors=0,
                    saw_sanity_prompt=False,
                    stop_reason="times_reached",
                    observed_stage="",
                ),
            )

    cards: list[Any] = []

    async def _cc(**kw: Any) -> Any:
        c = fake_sdk.FakeCard(kw)
        cards.append(c)
        return c

    with tempfile.TemporaryDirectory(prefix="neko-tk34-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_RT(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            create_card=_cc,
            config_get=lambda: {"control_enabled": True, "fight_enabled": True},
        )
        svc._fight_intents = IM.FightIntentStore(ttl_s=120.0, clock=lambda: now[0])

        await svc.handle_fight_request(stage="1-7", times=2, medicine=1)
        iid1 = svc._fight_intents.pending_view()["intent_id"]
        c_ok = await svc.handle_fight_confirm(intent_id=iid1, decision="approve")
        assert c_ok.ok is True and c_ok.diagnostics["origin"] == "llm"
        assert cards[-1].updates and cards[-1].updates[-1]["actions"] == {}
        if svc._fight_worker is not None:
            await svc._fight_worker
        assert len(run_calls) == 1
        assert run_calls[0][0] == "Fight" and run_calls[0][1]["confirm"] is True
        assert run_calls[0][1]["fight"] == FM.FightRequest(stage="1-7", times=2, medicine=1)
        assert svc._fight_queue.snapshot()["recent"][-1]["origin"] == "llm"

        c_dup = await svc.handle_fight_confirm(intent_id=iid1, decision="approve")
        assert c_dup.ok is False and c_dup.diagnostics["expired_reason"] == "resolved"
        assert len(run_calls) == 1

        await svc.handle_fight_request(stage="CE-5", times=1, medicine=0)
        iid2 = svc._fight_intents.pending_view()["intent_id"]
        c_rej = await svc.handle_fight_confirm(intent_id=iid2, decision="reject")
        assert c_rej.ok is True and len(run_calls) == 1
        assert cards[-1].updates and cards[-1].updates[-1]["actions"] == {}

        await svc.handle_fight_request(stage="LS-5", times=1, medicine=0)
        iid3 = svc._fight_intents.pending_view()["intent_id"]
        now[0] += 130.0
        c_exp = await svc.handle_fight_confirm(intent_id=iid3, decision="approve")
        assert c_exp.ok is False and c_exp.diagnostics["expired_reason"] == "expired"

        c_unk = await svc.handle_fight_confirm(intent_id="bad_id", decision="approve")
        assert c_unk.ok is False and c_unk.diagnostics["expired_reason"] == "unknown"
        c_dec = await svc.handle_fight_confirm(intent_id="bad_id", decision="yes")
        assert c_dec.ok is False and c_dec.diagnostics["error_code"] == "task.params_invalid"


@case("TK35", "fight", "confirm_recheck")
async def test_tk35_fight_confirm_rechecks_and_no_revival():
    """TK35 · confirm 复查（关开关/换会话/重连中/队列满）全部拒绝且旧意图绝不复活。"""
    _, _, _, _, svc_mod, _ = _mods()
    FM = _fight_mod()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    run_calls = 0

    class _RT:
        def __init__(self) -> None:
            self.state = type("_S", (), {"value": "ready"})()
            self.download_progress = None
            self.session_id = 1
            self._connect_inflight = False

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "download_progress": None}

        async def run_task(self, *a: Any, **kw: Any) -> Any:
            nonlocal run_calls
            run_calls += 1

    rt = _RT()
    cfg = {"control_enabled": True, "fight_enabled": True}
    with tempfile.TemporaryDirectory(prefix="neko-tk35-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=rt,
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: dict(cfg),
        )

        await svc.handle_fight_request(stage="1-7", times=1, medicine=0)
        iid = svc._fight_intents.pending_view()["intent_id"]
        cfg["fight_enabled"] = False
        r = await svc.handle_fight_confirm(intent_id=iid, decision="approve")
        assert r.ok is False and r.diagnostics["reason"] == "fight_disabled"
        cfg["fight_enabled"] = True
        assert (await svc.handle_fight_confirm(intent_id=iid, decision="approve")).diagnostics["expired_reason"] == "resolved"

        await svc.handle_fight_request(stage="1-7", times=1, medicine=0)
        iid = svc._fight_intents.pending_view()["intent_id"]
        rt.session_id = 2
        r = await svc.handle_fight_confirm(intent_id=iid, decision="approve")
        assert r.ok is False and r.diagnostics["error_code"] == "task.confirm_expired"
        assert (await svc.handle_fight_confirm(intent_id=iid, decision="approve")).diagnostics["expired_reason"] == "resolved"

        await svc.handle_fight_request(stage="1-7", times=1, medicine=0)
        iid = svc._fight_intents.pending_view()["intent_id"]
        rt._connect_inflight = True
        r = await svc.handle_fight_confirm(intent_id=iid, decision="approve")
        assert r.ok is False and r.diagnostics["error_code"] == "task.busy"
        rt._connect_inflight = False
        assert (await svc.handle_fight_confirm(intent_id=iid, decision="approve")).diagnostics["expired_reason"] == "resolved"

        await svc.handle_fight_request(stage="1-7", times=1, medicine=0)
        iid = svc._fight_intents.pending_view()["intent_id"]
        for st in ("CE-5", "LS-5", "CA-5"):
            svc._fight_queue.submit(FM.FightRequest.parse(st, 1, 0), session_id=2)
        r = await svc.handle_fight_confirm(intent_id=iid, decision="approve")
        assert r.ok is False and r.diagnostics["error_code"] == "task.queue_full"
        svc._fight_queue.abort_pending("clear")
        assert (await svc.handle_fight_confirm(intent_id=iid, decision="approve")).diagnostics["expired_reason"] == "resolved"

        assert run_calls == 0


@case("TK36", "fight", "session_binding")
async def test_tk36_fight_confirm_session_binding_end_to_end():
    """TK36 · 确认时会话一致，入队后开跑前会话变更 → _run_fight_job 取消且 0 次 run_task。"""
    _, _, _, _, svc_mod, _ = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    run_calls = 0

    class _RT:
        def __init__(self) -> None:
            self.state = type("_S", (), {"value": "ready"})()
            self.download_progress = None
            self.session_id = 10
            self._connect_inflight = False

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "download_progress": None}

        async def run_task(self, *a: Any, **kw: Any) -> Any:
            nonlocal run_calls
            run_calls += 1

    rt = _RT()
    with tempfile.TemporaryDirectory(prefix="neko-tk36-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=rt,
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: {"control_enabled": True, "fight_enabled": True},
        )
        await svc.handle_fight_request(stage="1-7", times=1, medicine=0)
        iid = svc._fight_intents.pending_view()["intent_id"]
        c_ok = await svc.handle_fight_confirm(intent_id=iid, decision="approve")
        assert c_ok.ok is True
        rt.session_id = 11
        if svc._fight_worker is not None:
            await svc._fight_worker
        assert run_calls == 0
        recent = svc._fight_queue.snapshot()["recent"]
        assert recent and recent[-1]["cancel_reason"] == "session_changed"


@case("TK37", "fight", "panel_entry")
async def test_tk37_fight_panel_ui_submit_and_stop_scopes():
    """TK37 · 面板 submit/stop 入口：origin=='panel'、门禁关闭 0 run_task、stop all/current/bad 与关开关仍可停。"""
    _, _, adp_mod, _, svc_mod, _ = _mods()
    FM = _fight_mod()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")
    plugin_mod = _load_plugin_module("tk37")

    stop_evt = asyncio.Event()
    stop_calls: list[str] = []
    ran: list[str] = []

    class _RT:
        state = type("_S", (), {"value": "ready"})()
        download_progress = None
        session_id = 1
        _connect_inflight = False

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "download_progress": None}

        async def run_task(self, task_type: str, **kw: Any) -> Any:
            req = kw["fight"]
            ran.append(req.stage)
            if req.stage == "1-7":
                await stop_evt.wait()
                return adp_mod.TaskResult(
                    run_id="rp",
                    task_type="Fight",
                    task_id=1,
                    status="stopped",
                    stage="Fight",
                    elapsed_s=0.1,
                    events=1,
                    all_completed_seen=False,
                    stop_confirmed=True,
                    fight=FM.FightSummary(
                        stage=req.stage,
                        times_requested=req.times,
                        medicine_requested=req.medicine,
                        battles_done=0,
                        medicine_used=0,
                        expiring_used=0,
                        sanity_before=None,
                        sanity_cost=None,
                        drops=(),
                        drop_errors=0,
                        saw_sanity_prompt=False,
                        stop_reason="stopped",
                        observed_stage="",
                    ),
                )
            return adp_mod.TaskResult(
                run_id="rp2",
                task_type="Fight",
                task_id=2,
                status="succeeded",
                stage="Fight",
                elapsed_s=0.1,
                events=1,
                all_completed_seen=True,
                stop_confirmed=None,
            )

        async def stop_task(self, reason: str = "user") -> bool:
            stop_calls.append(reason)
            stop_evt.set()
            return True

    cfg = {"control_enabled": False, "fight_enabled": False}
    with tempfile.TemporaryDirectory(prefix="neko-tk37-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_RT(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: dict(cfg),
        )
        inst = object.__new__(plugin_mod.ArknightsNekoCompanion)
        inst._config = {}
        inst._service = svc
        inst._booted = True
        inst._ready_service = lambda: asyncio.sleep(0, result=svc)

        denied = await inst.arknights_fight_ui_submit(stage="1-7", times=1, medicine=0)
        assert not denied.is_ok() and ran == []

        # 打开门禁后：缺少 session_id 或旧 session_id 均被拒绝（0 run_task）
        cfg["control_enabled"] = True
        cfg["fight_enabled"] = True
        stale_missing = await inst.arknights_fight_ui_submit(stage="1-7", times=1, medicine=0)
        assert not stale_missing.is_ok() and ran == []
        stale_old = await inst.arknights_fight_ui_submit(stage="1-7", times=1, medicine=0, session_id=999)
        assert not stale_old.is_ok() and ran == []

        ok1 = await inst.arknights_fight_ui_submit(stage="1-7", times=2, medicine=0, session_id=1)
        assert ok1.is_ok()
        await asyncio.sleep(0.02)
        ok2 = await inst.arknights_fight_ui_submit(stage="CE-5", times=1, medicine=0, session_id=1)
        assert ok2.is_ok()
        assert svc._fight_queue.running is not None and svc._fight_queue.running.origin == "panel"

        bad_sc = await svc.handle_fight_stop(scope="x")
        assert bad_sc.ok is False and bad_sc.diagnostics["error_code"] == "task.params_invalid"

        cfg["fight_enabled"] = False
        st_cur = await inst.arknights_fight_ui_stop(scope="current")
        assert st_cur.is_ok() and stop_calls == ["user"]
        if svc._fight_worker is not None:
            await svc._fight_worker

        cfg["fight_enabled"] = True
        stop_evt.clear()
        stop_calls.clear()
        await inst.arknights_fight_ui_submit(stage="1-7", times=1, medicine=0, session_id=1)
        await asyncio.sleep(0.02)
        await inst.arknights_fight_ui_submit(stage="LS-5", times=1, medicine=0, session_id=1)
        st_all = await inst.arknights_fight_ui_stop(scope="all")
        assert st_all.is_ok() and stop_calls == ["user"]
        if svc._fight_worker is not None:
            await svc._fight_worker
        assert svc._fight_queue.pending_count == 0


@case("TK38", "fight", "single_queue")
async def test_tk38_fight_single_queue_all_three_origins_serial():
    """TK38 · panel / manual / llm 三入口共用同一串行队列：最大并发恒 1、按入队顺序执行。"""
    _, _, adp_mod, _, svc_mod, _ = _mods()
    FM = _fight_mod()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    active = 0
    max_active = 0
    order: list[str] = []

    class _RT:
        state = type("_S", (), {"value": "ready"})()
        download_progress = None
        session_id = 1
        _connect_inflight = False

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "download_progress": None}

        async def run_task(self, task_type: str, **kw: Any) -> Any:
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            req = kw["fight"]
            order.append(req.stage)
            await asyncio.sleep(0.02)
            active -= 1
            return adp_mod.TaskResult(
                run_id="r38",
                task_type="Fight",
                task_id=1,
                status="succeeded",
                stage="Fight",
                elapsed_s=0.02,
                events=1,
                all_completed_seen=True,
                stop_confirmed=None,
                fight=FM.FightSummary(
                    stage=req.stage,
                    times_requested=req.times,
                    medicine_requested=req.medicine,
                    battles_done=1,
                    medicine_used=0,
                    expiring_used=0,
                    sanity_before=100,
                    sanity_cost=6,
                    drops=(),
                    drop_errors=0,
                    saw_sanity_prompt=False,
                    stop_reason="times_reached",
                    observed_stage="",
                ),
            )

    with tempfile.TemporaryDirectory(prefix="neko-tk38-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_RT(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: {"control_enabled": True, "fight_enabled": True},
        )

        assert (await svc.handle_fight(action="submit", stage="1-7", times=1, confirm=True, origin="panel", expected_session_id=1)).ok
        assert (await svc.handle_fight(action="submit", stage="CE-5", times=1, confirm=True, origin="manual")).ok
        assert (await svc.handle_fight_request(stage="LS-5", times=1, medicine=0)).ok
        iid = svc._fight_intents.pending_view()["intent_id"]
        assert (await svc.handle_fight_confirm(intent_id=iid, decision="approve")).ok

        if svc._fight_worker is not None:
            await svc._fight_worker

        assert max_active == 1
        assert order == ["1-7", "CE-5", "LS-5"]
        origins = [j["origin"] for j in svc._fight_queue.snapshot()["recent"]]
        assert origins == ["panel", "manual", "llm"]


@case("TK39", "fight", "dashboard_context")
async def test_tk39_dashboard_context_control_fight_events_and_intent_isolation():
    """TK39 · dashboard_context 键集、block_reason 组合、事件环防冲刷、intent_id 绝不外泄。"""
    _, _, adp_mod, _, svc_mod, _ = _mods()
    FM = _fight_mod()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    class _RT:
        def __init__(self) -> None:
            self.state = type("_S", (), {"value": "ready"})()
            self.download_progress = None
            self.session_id = 1
            self._connect_inflight = False

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": self.state.value, "download_progress": None}

        async def run_task(self, *a: Any, **kw: Any) -> Any:
            return None

    rt = _RT()
    cfg: dict[str, Any] = {"control_enabled": False, "fight_enabled": False, "connect_mode": "adb"}
    with tempfile.TemporaryDirectory(prefix="neko-tk39-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=rt,
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: dict(cfg),
        )

        assert (await svc.build_dashboard_context())["control"]["block_reason"] == "control_disabled"
        cfg["control_enabled"] = True
        assert (await svc.build_dashboard_context())["control"]["block_reason"] == "fight_disabled"
        cfg["fight_enabled"] = True
        cfg["connect_mode"] = "win32"
        assert (await svc.build_dashboard_context())["control"]["block_reason"] == "win32_unsupported"
        cfg["connect_mode"] = "adb"
        rt.state.value = "loaded"
        assert (await svc.build_dashboard_context())["control"]["block_reason"] == "not_ready"
        rt.state.value = "ready"

        await svc.handle_fight_request(stage="1-7", times=1, medicine=0)
        dash = await svc.build_dashboard_context()
        assert dash["control"]["session_id"] == 1
        iid = dash["fight"]["pending_intent"]["intent_id"]
        assert iid and str(root) not in json.dumps(dash, ensure_ascii=False)
        assert iid not in json.dumps(svc._snapshot(), ensure_ascii=False)
        st = await svc.handle_status()
        assert iid not in json.dumps(st.to_entry_dict(), ensure_ascii=False)

        cfg["fight_enabled"] = False
        assert (await svc.build_dashboard_context())["fight"]["pending_intent"] is None

        job = FM.FightJob(job_id="j1", request=FM.FightRequest.parse("1-7", 1, 0))
        svc._on_fight_event(
            job,
            adp_mod.TaskEvent(
                run_id="r",
                task_type="Fight",
                task_id=1,
                phase=adp_mod.TaskPhase.PROGRESS,
                stage="1-7",
                elapsed_s=1.0,
                msg=20003,
                detail={"what": "StageDrops", "battles_done": 1},
            ),
        )
        for _ in range(100):
            svc._on_fight_event(
                job,
                adp_mod.TaskEvent(
                    run_id="r",
                    task_type="Fight",
                    task_id=1,
                    phase=adp_mod.TaskPhase.SUBTASK,
                    stage="1-7",
                    elapsed_s=1.0,
                    msg=20001,
                    detail={"subtask": "ProcessTask"},
                ),
            )
        events = (await svc.build_dashboard_context())["fight"]["events"]
        assert len(events) == 1 and events[0]["phase"] == "progress"


@case("TK40", "fight", "frontend_contract")
def test_tk40_frontend_static_contracts_and_action_ids():
    """TK40 · 前端静态契约：三权限、仅 @neko/plugin-ui、无 dangerouslySetInnerHTML、i18n 全覆盖、setInterval 守卫。"""
    import tomllib

    manifest = tomllib.loads((PLUGIN_ROOT / "plugin.toml").read_text(encoding="utf-8"))
    panel = manifest["plugin"]["ui"]["panel"][0]
    assert panel["permissions"] == ["state:read", "config:read", "action:call"]

    tsx = (PLUGIN_ROOT / "ui" / "panel.tsx").read_text(encoding="utf-8")
    imports = re.findall(r'from\s+["\']([^"\']+)["\']', tsx)
    assert imports and all(src == "@neko/plugin-ui" for src in imports)
    assert "dangerouslySetInnerHTML" not in tsx
    assert "typeof setInterval" in tsx

    zh = json.loads((PLUGIN_ROOT / "i18n" / "zh-CN.json").read_text(encoding="utf-8"))
    en = json.loads((PLUGIN_ROOT / "i18n" / "en.json").read_text(encoding="utf-8"))
    used_keys = set(re.findall(r'\bt\(\s*"([^"]+)"', tsx))
    assert not (used_keys - set(zh)) and not (used_keys - set(en))

    action_ids = set(re.findall(r'a\.id\s*===\s*"([^"]+)"', tsx))
    assert action_ids <= {
        "arknights_fight_ui_submit",
        "arknights_fight_confirm",
        "arknights_fight_ui_stop",
        "arknights_award_ui_submit",
        "arknights_award_confirm",
        "arknights_award_ui_stop",
    }

    plugin_mod = _load_plugin_module("tk40")
    cls = plugin_mod.ArknightsNekoCompanion
    for aid in action_ids:
        fn = getattr(cls, aid)
        assert fn.__neko_ui_action__["id"] == fn.__neko_decorators__["plugin_entry"]["id"] == aid


@case("TK41", "fight", "no_bypass")
async def test_tk41_source_scan_no_bypass_and_pure_imports():
    """TK41 · AST 源码扫描：无旁路调用 run_task/_fight_queue.submit；fight_intent/cards 纯同步；execute_automation 不变。"""
    svc_src = (PLUGIN_ROOT / "companion" / "service.py").read_text(encoding="utf-8")
    tree = ast.parse(svc_src)

    run_task_callers: set[str] = set()
    submit_callers: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    if isinstance(sub.func, ast.Name) and sub.func.id == "run_task":
                        run_task_callers.add(node.name)
                    elif isinstance(sub.func, ast.Attribute) and sub.func.attr == "run_task":
                        run_task_callers.add(node.name)
                    elif (
                        isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "submit"
                        and isinstance(sub.func.value, ast.Attribute)
                        and sub.func.value.attr == "_fight_queue"
                    ):
                        submit_callers.add(node.name)

    assert run_task_callers == {
        "handle_task_probe",
        "_run_fight_job",
        "_run_award_job",
    }, f"意外 run_task 调用点：{run_task_callers}"
    assert submit_callers == {"_enqueue_fight"}, f"意外 _fight_queue.submit 调用点：{submit_callers}"

    for rel in ("companion/fight_intent.py", "companion/cards.py", "maa/award.py"):
        mod_tree = ast.parse((PLUGIN_ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(mod_tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(bad in alias.name for bad in ("asyncio", "plugin.sdk", "runtime", "adapter"))
            elif isinstance(node, ast.ImportFrom):
                mod_name = node.module or ""
                assert not any(bad in mod_name for bad in ("asyncio", "plugin.sdk", "runtime", "adapter"))

    logic_mod = importlib.import_module("arknights_plugin.companion.logic")
    res_ro = await logic_mod.execute_automation(logic_mod.AutomationRequest(kind="screencap"))
    assert res_ro.ok is False and res_ro.reason == "not_implemented"
    res_fight = await logic_mod.execute_automation(logic_mod.AutomationRequest(kind="Fight"))
    assert res_fight.ok is False and res_fight.reason == "task_not_allowed"


@case("TK42", "fight", "confirm_errors")
def test_tk42_confirm_error_codes_copy_and_closed_reasons():
    """TK42 · 2 个新错误码入 TASK_CODES、文案不含路径、渲染 expires_in_s/ttl_s、reason 闭集。"""
    E, _, _, _, _, copy_mod = _mods()
    assert E.ErrorCode.TASK_CONFIRM_PENDING in E.TASK_CODES
    assert E.ErrorCode.TASK_CONFIRM_EXPIRED in E.TASK_CODES

    e1 = E.TaskConfirmPending(task_type="Fight", expires_in_s=77)
    e2 = E.TaskConfirmExpired(task_type="Fight", reason="expired", ttl_s=120)
    e_bad = E.TaskConfirmExpired(task_type="Fight", reason="C:\\Users\\leak", ttl_s=120)
    assert e_bad.reason == "unknown"
    assert e_bad.reason in E.TaskConfirmExpired.VALID_REASONS

    t1 = "\n".join(p["text"] for p in copy_mod.render_error(e1))
    t2 = "\n".join(p["text"] for p in copy_mod.render_error(e2))
    assert "77" in t1 and "120" in t2
    assert "C:\\Users" not in t1 and "C:\\Users" not in t2


@case("TK43", "fight", "intent_cleanup")
async def test_tk43_intent_cancel_expire_card_and_dedupe_isolation():
    """TK43 · create_card 被 CancelledError 取消时清理槽位；过期卡自动刷新；dedupe_key 不含 intent_id 前缀。"""
    _, _, _, _, svc_mod, _ = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    class _FakeCard:
        def __init__(self) -> None:
            self.updates: list[dict[str, Any]] = []

        async def update(self, **kwargs: Any) -> None:
            self.updates.append(kwargs)

    class _RT:
        session_id = 1
        _connect_inflight = False

        class _St:
            value = "ready"

        state = _St()

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "device": {"connected": True}}

        async def run_task(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("should not run")

    with tempfile.TemporaryDirectory(prefix="neko-tk43-") as td:
        root = Path(td)
        cfg = {"control_enabled": True, "fight_enabled": True, "connect_mode": "adb"}

        # 1) create_card 被 CancelledError 打断时，必须归档并释放槽位
        async def _cancel_create_card(**kwargs: Any) -> Any:
            raise asyncio.CancelledError

        svc1 = svc_mod.CompanionService(
            runtime=_RT(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "c1",
            data_dir=root / "d1",
            create_card=_cancel_create_card,
            config_get=lambda: dict(cfg),
        )
        try:
            await svc1.handle_fight_request(stage="1-7", times=1, medicine=0)
            raise AssertionError("expected CancelledError")
        except asyncio.CancelledError:
            pass
        assert svc1._fight_intents.pending_view() is None

        # 2) 过期意图在下次请求/确认/刷新面板时自动更新旧卡为「已过期」
        now = [1000.0]
        card = _FakeCard()
        pushed_keys: list[str] = []

        def _capture_push(**kw: Any) -> dict[str, Any]:
            if kw.get("dedupe_key"):
                pushed_keys.append(str(kw["dedupe_key"]))
            return {"submitted": True}

        async def _ok_create_card(**kwargs: Any) -> Any:
            return card

        svc2 = svc_mod.CompanionService(
            runtime=_RT(),
            logic=logic_mod.CompanionLogic(),
            push=_capture_push,
            cache_dir=root / "c2",
            data_dir=root / "d2",
            create_card=_ok_create_card,
            config_get=lambda: dict(cfg),
        )
        svc2._fight_intents._clock = lambda: now[0]
        res = await svc2.handle_fight_request(stage="1-7", times=1, medicine=0)
        assert res.ok is True and res.card_shown is True
        pv1 = svc2._fight_intents.pending_view()
        assert pv1 is not None
        old_id = str(pv1["intent_id"])

        now[0] += 130.0
        await svc2.build_dashboard_context()
        assert len(card.updates) == 1
        assert "已过期" in str(card.updates[0].get("summary", ""))
        assert card.updates[0].get("actions") == {}

        # 3) reject 推送的 dedupe_key 不包含原始 intent_id 前缀
        res2 = await svc2.handle_fight_request(stage="CE-5", times=1, medicine=0)
        assert res2.ok is True
        pv2 = svc2._fight_intents.pending_view()
        assert pv2 is not None
        rej_id = str(pv2["intent_id"])
        await svc2.handle_fight_confirm(intent_id=rej_id, decision="reject")
        last_key = str(getattr(svc2, "_last_push_key", "") or "")
        assert last_key.startswith("fight:intent:") and last_key.endswith(":rejected")
        assert rej_id[:8] not in last_key and old_id[:8] not in last_key


@case("TK44", "fight", "probe_queue_guard")
async def test_tk44_task_probe_rejects_when_fight_queue_active():
    """TK44 · 刷关队列有运行或排队任务时，handle_task_probe 直接拒绝；Fight 重定向提示面板与 request_fight。"""
    _, _, _, _, svc_mod, _ = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    class _RT:
        session_id = 1
        _connect_inflight = False

        class _St:
            value = "ready"

        state = _St()

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "device": {"connected": True}}

        async def run_task(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("should not run")

    with tempfile.TemporaryDirectory(prefix="neko-tk44-") as td:
        root = Path(td)
        cfg = {"control_enabled": True, "fight_enabled": True, "connect_mode": "adb"}
        svc = svc_mod.CompanionService(
            runtime=_RT(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "c",
            data_dir=root / "d",
            config_get=lambda: dict(cfg),
        )

        # Fight 重定向文案覆盖 request_fight 与面板
        redir = await svc.handle_task_probe(task="Fight")
        assert redir.ok is False and redir.diagnostics["reason"] == "use_fight_entry"
        assert "arknights_request_fight" in redir.user_text and "面板" in redir.user_text

        # 队列存在排队任务时，handle_task_probe 应被拒绝，避免插队破坏刷关队列
        req = svc._fight_preflight("1-7", 1, 0)[0]
        svc._fight_queue.submit(req, session_id=1, origin="manual")
        blocked = await svc.handle_task_probe(task="StartUp")
        assert blocked.ok is False
        assert blocked.diagnostics["reason"] == "fight_queue_busy"
        assert blocked.diagnostics["error_code"] == "task.busy"


@case("TK45", "fight", "copy_and_pushed")
async def test_tk45_runtime_copy_panel_session_stop_false_and_pushed_flag():
    """TK45 · 运行期报错文案不自相矛盾；面板会话切换文案不提确认卡；stop_task=False 提示明确；pushed 反映真实推送结果。"""
    E, _, _, _, svc_mod, copy_mod = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    # 1) 运行期 stage_mismatch / medicine 超限使用运行期文案
    e_stage = E.TaskStageNotAllowed(
        task_type="Fight", stage="CE-5", reason="runtime_mismatch", allowlist=("CE-5", "1-7")
    )
    t_stage = "\n".join(p["text"] for p in copy_mod.render_error(e_stage))
    assert "偏离" in t_stage and "不在我能刷的名单" not in t_stage

    e_med = E.TaskMedicineOverCap(task_type="Fight", requested=1, cap=3, used=3, phase="runtime")
    t_med = "\n".join(p["text"] for p in copy_mod.render_error(e_med))
    assert "已达上限" in t_med and "已用 3 / 上限 3" in t_med

    # 2) 面板会话切换不误报「确认卡」
    e_panel = E.TaskConfirmExpired(task_type="Fight", reason="panel_session_changed", ttl_s=120)
    t_panel = "\n".join(p["text"] for p in copy_mod.render_error(e_panel))
    assert "面板" in t_panel and "确认卡" not in t_panel

    # 3) StatusOutcome.to_entry_dict()["pushed"] 在推送失败时为 False
    out = svc_mod.StatusOutcome(
        ok=True,
        snapshot={"state": "ready"},
        parts=({"type": "text", "text": "ok"},),
        user_text="ok",
        diagnostics={"pushed": False, "reason": "backpressure"},
    )
    assert out.to_entry_dict()["pushed"] is False

    # 4) 有 RUNNING 任务但 stop_task 返回 False 时，不提示「当前没有可取消」
    class _RT:
        session_id = 1
        _connect_inflight = False

        class _St:
            value = "ready"

        state = _St()

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "device": {"connected": True}}

        async def stop_task(self, reason: str = "user") -> bool:
            return False

    with tempfile.TemporaryDirectory(prefix="neko-tk45-") as td:
        root = Path(td)
        cfg = {"control_enabled": True, "fight_enabled": True, "connect_mode": "adb"}
        svc = svc_mod.CompanionService(
            runtime=_RT(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "c",
            data_dir=root / "d",
            config_get=lambda: dict(cfg),
        )
        req = svc._fight_preflight("1-7", 1, 0)[0]
        svc._fight_queue.submit(req, session_id=1, origin="manual")
        svc._fight_queue.start_next()
        res = await svc.handle_fight(action="cancel")
        assert res.ok is True and "正在启动或停止未确认" in res.user_text
        assert "没有可取消" not in res.user_text


# ---------------------------------------------------------------------------
# 操控第四步：Award 领奖测试（TK46–TK58）
# ---------------------------------------------------------------------------
def _make_award_rt(*, ready: bool = True, run_fn: Any = None, stop_result: bool = True) -> Any:
    class _RT:
        session_id = 1
        _connect_inflight = False

        class _St:
            value = "ready" if ready else "loaded"

        state = _St()

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": self.state.value, "device": {"connected": self.state.value == "ready"}}

        async def run_task(self, *args: Any, **kwargs: Any) -> Any:
            if run_fn is not None:
                return await run_fn(*args, **kwargs)
            raise AssertionError("unexpected run_task call")

        async def stop_task(self, reason: str = "user") -> bool:
            return stop_result

    return _RT()


@case("TK46", "award", "request_and_params")
def test_tk46_award_request_parse_and_build_params():
    """TK46 · AwardRequest 默认值、严格 bool、一项没选、未知键/recruit 被拒；build_award_params 精确 6 键无 client_type。"""
    E, _, _, _, _, _ = _mods()
    AM = importlib.import_module("arknights_plugin.maa.award")

    # 默认值
    r0 = AM.AwardRequest.parse(None)
    assert r0.options == ("award",)
    assert AM.AwardRequest.parse({}).options == ("award",)

    # 精确 6 键 + enable=True + recruit=False + 无 client_type
    p0 = AM.build_award_params(r0)
    assert p0 == {
        "enable": True,
        "award": True,
        "mail": False,
        "recruit": False,
        "orundum": False,
        "mining": False,
        "specialaccess": False,
    }
    assert "client_type" not in p0

    # 多选按固定顺序归一化，未选显式写 False
    r1 = AM.AwardRequest.parse({"mail": True, "award": False, "mining": True})
    assert r1.options == ("mail", "mining")
    p1 = AM.build_award_params(r1)
    assert p1["award"] is False and p1["mail"] is True and p1["mining"] is True and p1["recruit"] is False

    # recruit / 未知键被拒
    for bad_opts, expected_reason in (
        ({"recruit": True}, "award_option_not_allowed"),
        ({"recruit": False}, "award_option_not_allowed"),
        ({"credit": True}, "award_option_not_allowed"),
        ({"award": 1}, "award_option_not_bool"),
        ({"award": "true"}, "award_option_not_bool"),
        ({"award": False, "mail": False}, "award_nothing_selected"),
    ):
        try:
            AM.AwardRequest.parse(bad_opts)
            raise AssertionError(f"should reject {bad_opts}")
        except E.TaskParamsInvalid as exc:
            assert exc.reason == expected_reason, f"{bad_opts} -> {exc.reason}"


@case("TK47", "award", "adapter_preflight")
async def test_tk47_award_adapter_preflight_zero_c_calls():
    """TK47 · adapter 预检：缺 award、缺 confirm、win32、跨任务错传参数均在 0 次 C 调用前被拒；READONLY_TASK_TYPES 不变。"""
    E, _, A, _, _, _ = _mods()
    AM = importlib.import_module("arknights_plugin.maa.award")
    FM = importlib.import_module("arknights_plugin.maa.fight")

    assert "Award" not in A.READONLY_TASK_TYPES
    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)
    fake.call_log.clear()
    req_a = AM.AwardRequest.parse({"award": True})
    req_f = FM.FightRequest.parse("1-7", 1, 0)

    cases = [
        ("Award", dict(confirm=True), "award_params_required"),
        ("Award", dict(confirm=False, award=req_a), "confirm_required"),
        ("Award", dict(confirm=True, mode="win32", award=req_a), "mode_unsupported"),
        ("StartUp", dict(confirm=True, award=req_a), "unexpected_award_params"),
        ("Award", dict(confirm=True, fight=req_f, award=req_a), "unexpected_fight_params"),
    ]
    for task_type, kw, expected in cases:
        try:
            await adapter.run_task(task_type, **kw)
            raise AssertionError(f"expected reject for {task_type} {kw}")
        except E.TaskParamsInvalid as exc:
            assert exc.reason == expected, f"{task_type}: got {exc.reason}"
    assert fake.call_log == []


@case("TK48", "award", "adapter_success")
async def test_tk48_award_adapter_normal_sequence():
    """TK48 · adapter 正常执行 Award：appended_tasks==['Award']、参数精确、res.fight is None、阶段顺序正确。"""
    _, wrap_mod, _, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    AM = importlib.import_module("arknights_plugin.maa.award")

    fake = F.FakeMaaCore()
    _, adapter = _make_adapter(fake)
    req = AM.AwardRequest.parse({"award": True, "mail": True})
    phases: list[str] = []

    def _on_status(ev: Any) -> None:
        phases.append(ev.phase.value)

    async def _drive() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter, M.TASK_CHAIN_START, {"taskid": 1, "taskchain": "Award", "uuid": "u"})
        _emit_real(
            adapter,
            M.SUB_TASK_START,
            {
                "taskid": 1,
                "taskchain": "Award",
                "subtask": "ProcessTask",
                "details": {"task": "SyntheticAwardStep"},
                "uuid": "u",
            },
        )
        _emit_real(
            adapter,
            M.SUB_TASK_COMPLETED,
            {
                "taskid": 1,
                "taskchain": "Award",
                "subtask": "ProcessTask",
                "details": {"task": "SyntheticAwardStep"},
                "uuid": "u",
            },
        )
        _emit_real(adapter, M.TASK_CHAIN_COMPLETED, {"taskid": 1, "taskchain": "Award", "uuid": "u"})
        _emit_real(
            adapter,
            M.ALL_TASKS_COMPLETED,
            {"taskid": 1, "taskchain": "Award", "finished_tasks": [1], "uuid": "u"},
        )

    drv = asyncio.create_task(_drive())
    res = await adapter.run_task("Award", confirm=True, award=req, on_status=_on_status, deadline_s=2.0)
    await drv

    assert fake.appended_tasks == ["Award"]
    sent_params = json.loads(fake.appended_params[0])
    assert sent_params == AM.build_award_params(req)
    assert res.status == "succeeded" and res.fight is None
    assert phases == ["queued", "started", "subtask", "subtask", "completed", "all_done"]


@case("TK49", "award", "adapter_failures")
async def test_tk49_award_adapter_failure_stop_and_stall():
    """TK49 · Award 失败路径：10000 抛 TaskChainFailed；主动 stop 返回 stopped；stall 超时。"""
    E, wrap_mod, _, _, _, _ = _mods()
    M = wrap_mod.AsstMsg
    AM = importlib.import_module("arknights_plugin.maa.award")
    req = AM.AwardRequest.parse({"award": True})

    # 1) 10000 TaskChainError -> TaskChainFailed
    fake1 = F.FakeMaaCore()
    _, adapter1 = _make_adapter(fake1)

    async def _fail_drv() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter1, M.TASK_CHAIN_ERROR, {"taskid": 1, "taskchain": "Award", "uuid": "u"})
        _emit_real(adapter1, M.ALL_TASKS_COMPLETED, {"taskid": 1, "taskchain": "Award", "uuid": "u"})

    t1 = asyncio.create_task(_fail_drv())
    try:
        await adapter1.run_task("Award", confirm=True, award=req, deadline_s=2.0)
        raise AssertionError("expected TaskChainFailed")
    except E.TaskChainFailed:
        pass
    await t1

    # 2) 主动 stop -> stopped
    fake2 = F.FakeMaaCore()
    _, adapter2 = _make_adapter(fake2)

    async def _stop_drv() -> None:
        await asyncio.sleep(0.02)
        _emit_real(adapter2, M.TASK_CHAIN_START, {"taskid": 1, "taskchain": "Award", "uuid": "u"})
        await asyncio.sleep(0.01)
        stop_t = asyncio.create_task(adapter2.stop_task("user"))
        await asyncio.sleep(0.01)
        _emit_real(adapter2, M.TASK_CHAIN_STOPPED, {"taskid": 1, "taskchain": "Award", "uuid": "u"})
        _emit_real(adapter2, M.ALL_TASKS_COMPLETED, {"taskid": 1, "taskchain": "Award", "uuid": "u"})
        await stop_t

    t2 = asyncio.create_task(_stop_drv())
    res2 = await adapter2.run_task("Award", confirm=True, award=req, deadline_s=2.0)
    await t2
    assert res2.status == "stopped"

    # 3) deadline/stall 超时
    fake3 = F.FakeMaaCore()
    _, adapter3 = _make_adapter(fake3)
    try:
        await adapter3.run_task("Award", confirm=True, award=req, deadline_s=0.05)
        raise AssertionError("expected TaskTimeout")
    except E.TaskTimeout:
        pass


@case("TK50", "award", "request_rejections")
async def test_tk50_handle_award_request_rejection_paths():
    """TK50 · handle_award_request 全部拒绝路径均为 0 run_task / 0 create_card / 0 推送 / 意图槽为空。"""
    _, _, _, _, svc_mod, _ = _mods()
    AM = importlib.import_module("arknights_plugin.maa.award")
    FM = importlib.import_module("arknights_plugin.maa.fight")
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    pushed: list[dict[str, Any]] = []
    card_calls = 0

    async def _create_card(**kw: Any) -> Any:
        nonlocal card_calls
        card_calls += 1
        return None

    rt = _make_award_rt(ready=True)
    cfg: dict[str, Any] = {"control_enabled": False, "award_enabled": False, "connect_mode": "adb"}
    with tempfile.TemporaryDirectory(prefix="neko-tk50-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=rt,
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: (pushed.append(dict(kw)) or {"submitted": True}),
            cache_dir=root / "c",
            data_dir=root / "d",
            create_card=_create_card,
            config_get=lambda: dict(cfg),
        )
        assert (await svc.handle_award_request()).reason == "control_disabled"
        cfg["control_enabled"] = True
        assert (await svc.handle_award_request()).reason == "award_disabled"
        cfg["award_enabled"] = True
        cfg["connect_mode"] = "win32"
        assert (await svc.handle_award_request()).reason == "task.params_invalid"
        cfg["connect_mode"] = "adb"

        rt.state.value = "loaded"
        assert (await svc.handle_award_request()).reason == "guard.engine_not_ready"
        rt.state.value = "ready"

        rt._connect_inflight = True
        assert (await svc.handle_award_request()).reason == "task.busy"
        rt._connect_inflight = False

        # 非法选项
        assert (await svc.handle_award_request(options={"recruit": True})).reason == "task.params_invalid"

        # Fight 忙
        svc._fight_queue.submit(FM.FightRequest.parse("1-7", 1, 0), session_id=1)
        assert (await svc.handle_award_request()).reason == "task.busy"
        svc._fight_queue.cancel(None, reason="test")

        # Award 已在跑
        j = AM.AwardJob(job_id="a1", request=AM.AwardRequest.parse(None))
        svc._award_tracker.start(j)
        assert (await svc.handle_award_request()).reason == "task.busy"
        svc._award_tracker.finish(j, AM.AwardJobState.SUCCEEDED)

        assert card_calls == 0 and pushed == [] and svc._award_intents.pending_view() is None


@case("TK51", "award", "request_card_and_fallback")
async def test_tk51_award_request_single_slot_fallback_and_fight_independent():
    """TK51 · 发卡成功：单槽重复抛 confirm_pending；无 create_card 时文字降级不含 intent_id；fight_enabled=False 仍可用。"""
    _, _, _, _, svc_mod, _ = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")
    pushed: list[dict[str, Any]] = []

    rt = _make_award_rt(ready=True)
    cfg = {"control_enabled": True, "fight_enabled": False, "award_enabled": True, "connect_mode": "adb"}
    with tempfile.TemporaryDirectory(prefix="neko-tk51-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=rt,
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: (pushed.append(dict(kw)) or {"submitted": True}),
            cache_dir=root / "c",
            data_dir=root / "d",
            create_card=None,
            config_get=lambda: dict(cfg),
        )
        o1 = await svc.handle_award_request(options={"award": True, "mail": True})
        assert o1.ok is True and o1.card_shown is False
        d1 = o1.to_entry_dict()
        assert "intent_id" not in d1 and d1["source"] == "arknights_request_award"

        pv = svc._award_intents.pending_view()
        assert pv is not None
        iid = str(pv["intent_id"])
        assert pushed and iid not in json.dumps(pushed, ensure_ascii=False)

        # 单槽重复申请被拦
        o2 = await svc.handle_award_request(options={"award": True})
        assert o2.ok is False and o2.reason == "task.confirm_pending"
        assert "领奖确认卡" in o2.user_text


@case("TK52", "award", "confirm_flow")
async def test_tk52_award_confirm_approve_reject_double_click_and_guards():
    """TK52 · 确认流程：reject / 非法 decision / 过期 / 会话变更 / 门禁复查 / approve 仅调用一次 run_task(award=...)。"""
    _, _, _, _, svc_mod, _ = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    run_calls: list[dict[str, Any]] = []

    async def _run_fn(task_type: str, **kw: Any) -> Any:
        run_calls.append({"task_type": task_type, **kw})

        class _Res:
            status = "succeeded"
            elapsed_s = 1.2
            run_id = "runawd1"

        return _Res()

    rt = _make_award_rt(ready=True, run_fn=_run_fn)
    cfg = {"control_enabled": True, "award_enabled": True, "connect_mode": "adb"}
    with tempfile.TemporaryDirectory(prefix="neko-tk52-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=rt,
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "c",
            data_dir=root / "d",
            config_get=lambda: dict(cfg),
        )

        # 非法 decision
        bad_dec = await svc.handle_award_confirm(intent_id="x", decision="maybe")
        assert bad_dec.ok is False and bad_dec.diagnostics["error_code"] == "task.params_invalid"

        # reject + 双击失效
        await svc.handle_award_request(options={"award": True})
        iid1 = str(svc._award_intents.pending_view()["intent_id"])  # type: ignore[index]
        r_rej = await svc.handle_award_confirm(intent_id=iid1, decision="reject")
        assert r_rej.ok is True
        r_dbl = await svc.handle_award_confirm(intent_id=iid1, decision="approve")
        assert r_dbl.ok is False and r_dbl.diagnostics["error_code"] == "task.confirm_expired"

        # 会话变更拦截
        await svc.handle_award_request(options={"award": True})
        iid2 = str(svc._award_intents.pending_view()["intent_id"])  # type: ignore[index]
        rt.session_id = 2
        r_sid = await svc.handle_award_confirm(intent_id=iid2, decision="approve")
        assert r_sid.ok is False and r_sid.diagnostics["error_code"] == "task.confirm_expired"

        # 门禁关闭复查拦截
        await svc.handle_award_request(options={"award": True})
        iid3 = str(svc._award_intents.pending_view()["intent_id"])  # type: ignore[index]
        cfg["award_enabled"] = False
        r_gate = await svc.handle_award_confirm(intent_id=iid3, decision="approve")
        assert r_gate.ok is False and r_gate.diagnostics["reason"] == "award_disabled"
        cfg["award_enabled"] = True

        # 正常 approve -> 仅调一次 run_task("Award", award=...)
        await svc.handle_award_request(options={"award": True, "mail": True})
        iid4 = str(svc._award_intents.pending_view()["intent_id"])  # type: ignore[index]
        r_ok = await svc.handle_award_confirm(intent_id=iid4, decision="approve")
        assert r_ok.ok is True
        if svc._award_task is not None:
            await svc._award_task
        assert len(run_calls) == 1
        assert run_calls[0]["task_type"] == "Award"
        assert run_calls[0]["award"].options == ("award", "mail")


@case("TK53", "award", "panel_submit_and_stop")
async def test_tk53_award_panel_session_required_and_idle_stop():
    """TK53 · 面板提交缺 session_id 或不匹配被拒；空闲时 ui_stop 返回当前没有。"""
    _, _, _, _, svc_mod, _ = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    rt = _make_award_rt(ready=True)
    cfg = {"control_enabled": True, "award_enabled": True, "connect_mode": "adb"}
    with tempfile.TemporaryDirectory(prefix="neko-tk53-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=rt,
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "c",
            data_dir=root / "d",
            config_get=lambda: dict(cfg),
        )
        r_none = await svc.handle_award_submit(options={"award": True}, expected_session_id=None)
        assert r_none.ok is False and r_none.diagnostics["error_code"] == "task.confirm_expired"
        assert "面板" in r_none.user_text and "确认卡" not in r_none.user_text

        r_wrong = await svc.handle_award_submit(options={"award": True}, expected_session_id=99)
        assert r_wrong.ok is False and r_wrong.diagnostics["error_code"] == "task.confirm_expired"

        r_stop = await svc.handle_award_stop()
        assert r_stop.ok is True and r_stop.diagnostics["stop_sent"] is False
        assert "没有" in r_stop.user_text

        # B10：运行中分支（stop_task -> True 与 False）
        AM = importlib.import_module("arknights_plugin.maa.award")
        j_run = AM.AwardJob(job_id="awstop1", request=AM.AwardRequest.parse(None))
        svc._award_tracker.start(j_run)
        r_stop_ok = await svc.handle_award_stop()
        assert r_stop_ok.ok is True and r_stop_ok.diagnostics["stop_sent"] is True
        assert "已叫停" in r_stop_ok.user_text

        rt_false = _make_award_rt(ready=True, stop_result=False)
        svc._runtime = rt_false
        r_stop_false = await svc.handle_award_stop()
        assert r_stop_false.ok is True and r_stop_false.diagnostics["stop_sent"] is False
        assert "正在启动或停止未确认" in r_stop_false.user_text
        svc._award_tracker.finish(j_run, AM.AwardJobState.STOPPED)

        # B1：Award TASK_BUSY / TASK_PARAMS_INVALID 专属文案，不误指刷关
        E, _, _, _, _, copy_mod = _mods()
        busy_txt = "\n".join(p["text"] for p in copy_mod.render_error(E.TaskBusy(task_type="Fight", reason="award_running")))
        assert "停止领奖" in busy_txt and "arknights_fight_probe" not in busy_txt
        bad_opt_txt = "\n".join(p["text"] for p in copy_mod.render_error(E.TaskParamsInvalid(task_type="Award", reason="award_option_not_allowed")))
        assert "recruit" in bad_opt_txt and "理智药" not in bad_opt_txt


@case("TK54", "award", "mutual_exclusion")
async def test_tk54_award_fight_and_task_probe_mutual_exclusion():
    """TK54 · 双向互斥：Fight 在跑时 Award 被拒；Award 在跑时 _fight_preflight 与 handle_task_probe 被拒。"""
    E, _, _, _, svc_mod, _ = _mods()
    AM = importlib.import_module("arknights_plugin.maa.award")
    FM = importlib.import_module("arknights_plugin.maa.fight")
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    rt = _make_award_rt(ready=True)
    cfg = {"control_enabled": True, "fight_enabled": True, "award_enabled": True, "connect_mode": "adb"}
    with tempfile.TemporaryDirectory(prefix="neko-tk54-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=rt,
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "c",
            data_dir=root / "d",
            config_get=lambda: dict(cfg),
        )

        # Fight 在跑 -> Award 被拒
        svc._fight_queue.submit(FM.FightRequest.parse("1-7", 1, 0), session_id=1)
        svc._fight_queue.start_next()
        try:
            svc._award_preflight({"award": True})
            raise AssertionError("expected TaskBusy")
        except E.TaskBusy as exc:
            assert exc.reason == "fight_queue_busy"
        svc._fight_queue.cancel(None, reason="test")
        if svc._fight_queue.running is not None:
            svc._fight_queue.finish(svc._fight_queue.running, state=FM.FightJobState.STOPPED)

        # Award 在跑 -> _fight_preflight 与 handle_task_probe 均被拒
        aj = AM.AwardJob(job_id="aw1", request=AM.AwardRequest.parse(None))
        svc._award_tracker.start(aj)
        try:
            svc._fight_preflight("1-7", 1, 0)
            raise AssertionError("expected TaskBusy")
        except E.TaskBusy as exc:
            assert exc.reason == "award_running"

        probe_blocked = await svc.handle_task_probe(task="StartUp")
        assert probe_blocked.ok is False and probe_blocked.diagnostics["reason"] == "award_running"

        probe_redir = await svc.handle_task_probe(task="Award")
        assert probe_redir.ok is False and probe_redir.diagnostics["reason"] == "use_award_entry"
        svc._award_tracker.finish(aj, AM.AwardJobState.SUCCEEDED)


@case("TK55", "award", "dashboard_context")
async def test_tk55_dashboard_award_block_reasons_and_intent_isolation():
    """TK55 · 看板 award_* block reason 组合、门禁关闭隐藏 pending_intent、intent_id 不进快照/返回值。"""
    _, _, _, _, svc_mod, _ = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    rt = _make_award_rt(ready=True)
    cfg = {"control_enabled": True, "fight_enabled": False, "award_enabled": True, "connect_mode": "adb"}
    with tempfile.TemporaryDirectory(prefix="neko-tk55-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=rt,
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "c",
            data_dir=root / "d",
            config_get=lambda: dict(cfg),
        )
        await svc.handle_award_request(options={"award": True})
        ctx = await svc.build_dashboard_context()
        assert ctx["control"]["award_can_submit"] is True
        assert ctx["control"]["award_block_reason"] == ""
        assert ctx["control"]["block_reason"] == "fight_disabled"  # fight 断言不变
        assert ctx["award"]["pending_intent"] is not None
        iid = str(ctx["award"]["pending_intent"]["intent_id"])

        # 快照与 status 绝不含 intent_id
        assert iid not in json.dumps(svc._snapshot(), ensure_ascii=False)

        # 关闭 award_enabled 后 pending_intent 隐藏
        cfg["award_enabled"] = False
        ctx2 = await svc.build_dashboard_context()
        assert ctx2["control"]["award_block_reason"] == "award_disabled"
        assert ctx2["award"]["pending_intent"] is None


@case("TK56", "award", "entry_contracts")
async def test_tk56_award_entry_decorators_schema_and_extra_kwargs_dropped():
    """TK56 · request_award schema 仅 5 布尔无 recruit/confirm；3 个 ui.action 无 llm_tool；额外 kwargs 被丢弃。"""
    plugin_mod = _load_plugin_module("tk56")
    cls = plugin_mod.ArknightsNekoCompanion

    req_fn = cls.arknights_request_award
    schema = req_fn.__neko_decorators__["llm_tool"]["parameters"]
    assert set(schema["properties"].keys()) == {"award", "mail", "orundum", "mining", "specialaccess"}
    assert "recruit" not in schema["properties"] and "confirm" not in schema["properties"]
    assert "required" not in schema

    for aid in ("arknights_award_confirm", "arknights_award_ui_submit", "arknights_award_ui_stop"):
        fn = getattr(cls, aid)
        assert fn.__neko_ui_action__["id"] == fn.__neko_decorators__["plugin_entry"]["id"] == aid
        assert "llm_tool" not in fn.__neko_decorators__

    # recruit=True, confirm=True 经 **_ 被丢弃，不会穿透到 options
    captured: list[Any] = []

    class _FakeSvc:
        async def handle_award_request(self, *, options: Any = None) -> Any:
            captured.append(options)
            return type("O", (), {"ok": False, "user_text": "stop"})()

    inst = object.__new__(cls)
    inst._config = {}
    inst._service = _FakeSvc()
    inst._ready_service = lambda: asyncio.sleep(0, result=inst._service)
    inst._reply = lambda o, **kw: o
    await inst.arknights_request_award(award=True, recruit=True, confirm=True)
    assert captured == [{"award": True}]


@case("TK57", "award", "config_and_source_invariants")
def test_tk57_award_config_consistency_and_tracker_single_writer():
    """TK57 · 四处配置键 18 个一致且 award_enabled=false；仅 _enqueue_award 调 _award_tracker.start；panel 导入与 i18n 对齐。"""
    import tomllib

    plugin_mod = _load_plugin_module("tk57")
    code_keys = set(plugin_mod._CONFIG_KEYS)
    schema = json.loads((PLUGIN_ROOT / "config.schema.json").read_text(encoding="utf-8"))
    schema_props = schema["properties"]["arknights"]["properties"]
    manifest = tomllib.loads((PLUGIN_ROOT / "plugin.toml").read_text(encoding="utf-8"))["arknights"]
    example = tomllib.loads((PLUGIN_ROOT / "config.example.toml").read_text(encoding="utf-8"))["arknights"]

    assert len(code_keys) == 18
    assert code_keys == set(schema_props) == set(manifest) == set(example)
    assert schema_props["award_enabled"]["default"] is False
    assert manifest["award_enabled"] is False
    assert example["award_enabled"] is False

    svc_src = (PLUGIN_ROOT / "companion" / "service.py").read_text(encoding="utf-8")
    tree = ast.parse(svc_src)
    start_callers: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "start"
                    and isinstance(sub.func.value, ast.Attribute)
                    and sub.func.value.attr == "_award_tracker"
                ):
                    start_callers.add(node.name)
    assert start_callers == {"_enqueue_award"}, f"意外 _award_tracker.start 调用点：{start_callers}"

    zh = json.loads((PLUGIN_ROOT / "i18n" / "zh-CN.json").read_text(encoding="utf-8"))
    en = json.loads((PLUGIN_ROOT / "i18n" / "en.json").read_text(encoding="utf-8"))
    assert set(zh.keys()) == set(en.keys())


@case("TK58", "award", "cancel_and_shutdown")
async def test_tk58_award_cancel_create_card_running_job_and_shutdown():
    """TK58 · create_card CancelledError 归档；_run_award_job 被取消释放槽位；cancel_award_nowait 清空意图。"""
    _, _, _, _, svc_mod, _ = _mods()
    AM = importlib.import_module("arknights_plugin.maa.award")
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    async def _cancel_card(**kw: Any) -> Any:
        raise asyncio.CancelledError

    started = asyncio.Event()
    gate = asyncio.Event()

    async def _blocking_run(*args: Any, **kw: Any) -> Any:
        started.set()
        await gate.wait()

    cfg = {"control_enabled": True, "award_enabled": True, "connect_mode": "adb"}
    with tempfile.TemporaryDirectory(prefix="neko-tk58-") as td:
        root = Path(td)
        # 1) create_card CancelledError -> 归档并释放槽位
        svc1 = svc_mod.CompanionService(
            runtime=_make_award_rt(ready=True),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "c1",
            data_dir=root / "d1",
            create_card=_cancel_card,
            config_get=lambda: dict(cfg),
        )
        try:
            await svc1.handle_award_request(options={"award": True})
            raise AssertionError("expected CancelledError")
        except asyncio.CancelledError:
            pass
        assert svc1._award_intents.pending_view() is None

        # 2) _run_award_job 被 cancel 后槽位释放 + cancel_award_nowait 清空意图
        svc2 = svc_mod.CompanionService(
            runtime=_make_award_rt(ready=True, run_fn=_blocking_run),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "c2",
            data_dir=root / "d2",
            config_get=lambda: dict(cfg),
        )
        await svc2.handle_award_request(options={"award": True})
        assert svc2._award_intents.pending_view() is not None
        svc2.cancel_award_nowait()
        assert svc2._award_intents.pending_view() is None

        req = AM.AwardRequest.parse({"award": True})
        svc2._enqueue_award(req, 1, origin="panel")
        await started.wait()
        assert svc2._award_tracker.running is not None
        svc2.cancel_award_nowait()
        if svc2._award_task is not None:
            try:
                await svc2._award_task
            except asyncio.CancelledError:
                pass
        assert svc2._award_tracker.running is None


@case("TK59", "fight", "worker_resilience")
async def test_tk59_fight_worker_unexpected_baseexception_releases_queue():
    """TK59 · 刷关 worker 意外死亡（非取消 BaseException）：清 running + abort pending，之后仍可继续提交（M7a）。

    真实故障：``_run_fight_job`` 只兜 ``Exception``；自定义 ``BaseException`` 逃出
    ``_fight_worker_main`` 后 ``queue.running`` 永久卡在 RUNNING、pending 留在队列，
    之后所有 submit/cancel 全部失效。同时锁死普通 ``Exception`` 路径行为不变。
    """
    _, _, adp_mod, _, svc_mod, _ = _mods()
    FM = _fight_mod()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    class _Boom(BaseException):
        pass

    started = asyncio.Event()
    crash_gate = asyncio.Event()
    calls: list[str] = []

    class _RT:
        state = type("_S", (), {"value": "ready"})()
        download_progress = None
        session_id = 1
        _connect_inflight = False

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "download_progress": None}

        async def run_task(self, task_type: str, **kw: Any) -> Any:
            req = kw["fight"]
            calls.append(req.stage)
            if req.stage == "1-7":
                started.set()
                await crash_gate.wait()
                raise _Boom("runtime crashed with BaseException")
            if req.stage == "CE-5":
                raise RuntimeError("ordinary runtime failure")
            return adp_mod.TaskResult(
                run_id="rtk59",
                task_type="Fight",
                task_id=1,
                status="succeeded",
                stage="Fight",
                elapsed_s=0.1,
                events=1,
                all_completed_seen=True,
                stop_confirmed=None,
                fight=FM.FightSummary(
                    stage=req.stage,
                    times_requested=req.times,
                    medicine_requested=req.medicine,
                    battles_done=req.times,
                    medicine_used=0,
                    expiring_used=0,
                    sanity_before=100,
                    sanity_cost=6,
                    drops=(),
                    drop_errors=0,
                    saw_sanity_prompt=False,
                    stop_reason="times_reached",
                    observed_stage="",
                ),
            )

    cfg = {"control_enabled": True, "fight_enabled": True}
    with tempfile.TemporaryDirectory(prefix="neko-tk59-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_RT(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: dict(cfg),
        )

        # ① 意外 BaseException：running 标 FAILED(task.interrupted)，pending abort，worker 重抛。
        await svc.handle_fight(action="submit", stage="1-7", times=1, confirm=True)
        await asyncio.wait_for(started.wait(), 2.0)
        await svc.handle_fight(action="submit", stage="CE-5", times=1, confirm=True)
        assert svc._fight_queue.pending_count == 1, "前置：应有 1 个排队任务"
        crash_gate.set()
        worker = svc._fight_worker
        assert worker is not None
        try:
            await asyncio.wait_for(worker, 2.0)
        except _Boom:
            pass
        else:
            raise AssertionError("worker 应把非取消 BaseException 原样重抛，不能静默吞掉")
        assert worker.done(), "意外死亡后 worker 应已结束"

        q = svc._fight_queue.snapshot()
        assert q["running"] is None, f"意外死亡后 queue.running 仍卡着：{q['running']!r}"
        assert q["pending"] == [], f"意外死亡后 pending 未被 abort：{q['pending']!r}"
        recent = [(j["stage"], j["state"], j["error_code"], j["cancel_reason"]) for j in q["recent"]]
        assert ("1-7", "failed", "task.interrupted", "") in recent, (
            f"运行中的任务应标 FAILED/task.interrupted：{recent!r}"
        )
        assert ("CE-5", "cancelled", "", "task.interrupted") in recent, (
            f"排队任务应被 abort：{recent!r}"
        )

        # ② 之后 submit 仍能正常执行（旧 worker done → 新 worker 可接管）。
        ok_out = await svc.handle_fight(action="submit", stage="LS-5", times=1, confirm=True)
        assert ok_out.ok is True, f"崩溃后 submit 应成功：{ok_out!r}"
        worker2 = svc._fight_worker
        assert worker2 is not None and worker2 is not worker
        await asyncio.wait_for(worker2, 2.0)
        assert calls == ["1-7", "LS-5"], f"队列恢复后执行序列不对：{calls!r}"
        q2 = svc._fight_queue.snapshot()
        assert q2["running"] is None and q2["pending"] == []
        assert any(
            j["stage"] == "LS-5" and j["state"] == "succeeded" for j in q2["recent"]
        ), f"恢复后的任务应成功：{q2['recent']!r}"

        # ③ 普通 Exception 路径不变：_run_fight_job 兜住 → FAILED/task.engine_error，worker 正常退出。
        err_out = await svc.handle_fight(action="submit", stage="CE-5", times=1, confirm=True)
        assert err_out.ok is True
        worker3 = svc._fight_worker
        assert worker3 is not None
        await asyncio.wait_for(worker3, 2.0)  # 不抛异常
        q3 = svc._fight_queue.snapshot()
        assert q3["running"] is None and q3["pending"] == []
        assert any(
            j["stage"] == "CE-5" and j["state"] == "failed" and j["error_code"] == "task.engine_error"
            for j in q3["recent"]
        ), f"普通 Exception 应仍走 task.engine_error：{q3['recent']!r}"

        # ④ `_ensure_fight_worker` 发现旧 worker done() 时也要 finish 残留 running。
        stale_job, _pos = svc._fight_queue.submit(
            FM.FightRequest.parse("1-7", 1, 0), session_id=1
        )
        running_job = svc._fight_queue.start_next()
        assert running_job is stale_job and svc._fight_queue.running is stale_job
        done_worker = asyncio.create_task(asyncio.sleep(0))
        await done_worker
        assert done_worker.done()
        svc._fight_worker = done_worker
        svc._ensure_fight_worker()
        assert stale_job.state is FM.FightJobState.FAILED
        assert stale_job.error_code == "task.interrupted"
        assert svc._fight_queue.running is None, "旧 worker done 后残留 running 未被清理"
        replacement = svc._fight_worker
        assert replacement is not None and replacement is not done_worker
        await asyncio.wait_for(replacement, 2.0)


@case("TK60", "fight", "intent")
async def test_tk60_non_ascii_intent_id_expires_without_typeerror():
    """TK60 · 非 ASCII intent_id 不得让 compare_digest 抛 TypeError：一律走 TaskConfirmExpired（M7b）。"""
    E, _, _, _, svc_mod, _ = _mods()
    FM = _fight_mod()
    IM = _intent_mod()
    AM = importlib.import_module("arknights_plugin.maa.award")
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    now = [10.0]
    store = IM.FightIntentStore(ttl_s=120.0, clock=lambda: now[0])
    req = FM.FightRequest.parse("1-7", 1, 0)
    bad_ids = ("确认卡", "確認卡😀", "a\ud800b")

    # ① 有 pending 时：非 ASCII id 只抛 TaskConfirmExpired，且不消耗槽位。
    slot = store.create(req, session_id=1)
    for bad in bad_ids:
        try:
            store.take(bad)
            raise AssertionError(f"take({bad!r}) 应抛 TaskConfirmExpired")
        except E.TaskConfirmExpired as exc:
            assert exc.reason == "unknown", f"take({bad!r}) reason 应为 unknown，实际 {exc.reason!r}"
        except TypeError as exc:
            raise AssertionError(f"take({bad!r}) 抛了 TypeError：{exc}") from None
    pv = store.pending_view()
    assert pv is not None and pv["intent_id"] == slot.intent_id, "错误 id 不应消耗 pending 槽位"

    # ② 空 slot + 非空 recent：同样只抛 TaskConfirmExpired。
    taken = store.take(slot.intent_id)
    store.archive(taken, IM.IntentState.APPROVED)
    for bad in bad_ids:
        try:
            store.take(bad)
            raise AssertionError(f"recent 路径 take({bad!r}) 应抛 TaskConfirmExpired")
        except E.TaskConfirmExpired as exc:
            assert exc.reason in ("unknown", "resolved", "expired")
        except TypeError as exc:
            raise AssertionError(f"recent 路径 take({bad!r}) 抛了 TypeError：{exc}") from None

    # ③ service 层 Fight/Award 同构路径：返回 ok=False 而不是 TypeError。
    class _RT:
        state = type("_S", (), {"value": "ready"})()
        download_progress = None
        session_id = 1
        _connect_inflight = False

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready", "download_progress": None}

        async def run_task(self, *a: Any, **kw: Any) -> Any:
            raise AssertionError("非匹配 intent_id 不应启动任何任务")

    cfg = {"control_enabled": True, "fight_enabled": True, "award_enabled": True}
    with tempfile.TemporaryDirectory(prefix="neko-tk60-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_RT(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **kw: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            config_get=lambda: dict(cfg),
        )
        await svc.handle_fight_request(stage="1-7", times=1, medicine=0)
        assert svc._fight_intents.pending_view() is not None
        out_f = await svc.handle_fight_confirm(intent_id="确认卡", decision="approve")
        assert out_f.ok is False, f"非 ASCII intent_id 应返回 ok=False：{out_f!r}"
        assert out_f.diagnostics.get("error_code") == "task.confirm_expired"
        assert svc._fight_intents.pending_view() is not None, "错误 id 不应消耗 Fight 待确认槽位"

        svc._award_intents.create(AM.AwardRequest.parse(None), session_id=1)
        out_a = await svc.handle_award_confirm(intent_id="确认卡", decision="approve")
        assert out_a.ok is False, f"Award 非 ASCII intent_id 应返回 ok=False：{out_a!r}"
        assert out_a.diagnostics.get("error_code") == "task.confirm_expired"
        assert svc._award_intents.pending_view() is not None, "错误 id 不应消耗 Award 待确认槽位"


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        raise SystemExit(R.selftest())
    raise SystemExit(R.main(sys.modules[__name__]))
