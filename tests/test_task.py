"""操控第一步最小闭环测试（TK01–TK13，零第三方依赖，不访问真实设备或外网）。

覆盖 spec 第 1–4 步全部契约：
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
        ("Fight", {"client_type": "Official"}, E.TaskNotAllowed),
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


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        raise SystemExit(R.selftest())
    raise SystemExit(R.main(sys.modules[__name__]))
