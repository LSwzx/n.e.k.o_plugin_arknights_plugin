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

import asyncio
import ctypes
import importlib
import importlib.util
import json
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


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        raise SystemExit(R.selftest())
    raise SystemExit(R.main(sys.modules[__name__]))
