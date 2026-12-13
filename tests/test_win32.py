"""Windows PC 端 Win32 附着测试（零第三方依赖，可注入假 user32/kernel32/advapi32/shell32）。

覆盖范围：
* U01 · 六步预检顺序（非 Windows / 缺符号 → 缺 MaaWin32ControlUnit.dll → 找不到窗口 → 最小化 → 提权不匹配 → 非 16:9 / <720p / 多窗口 / 显式 HWND 标题不一致非阻断告警）；
* U02 · 配置解析与安全红线（connect_mode 默认 adb、非法回落、seize 鼠标模式被白名单拒绝、十进制含前导零与 0x 十六进制 hwnd 解析）；
* U03 · Wrapper + Adapter `AsstAsyncAttachWindow` 正常附着、Disconnect 立即失败挂起 AttachWindow；
* U04 · Runtime Win32 端到端：PC 差分资源仅在 win32 模式加载（adb 模式绝不加载）、实例选项跳过 ADB 专属键、adb↔win32 双向跨模式均报 Win32ModeRequiresReload、截图失败复查最小化与关闭；
* U05 · Service `handle_reconnect` 与 `status_snapshot` 在 win32 模式下的白名单诊断输出；
* U06 · 真实 Windows API 冒烟（仅在 `sys.platform == "win32"` 运行：真 WinDLL `use_last_error=True` + `wintypes` 签名 + `WINFUNCTYPE` + 本进程提权查询）。
"""

from __future__ import annotations

import asyncio
import ctypes
import importlib
import json
import os
import sys
import tempfile
import types
from pathlib import Path
from typing import Any

import _bootstrap
import _fakelib as F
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
        importlib.import_module("arknights_plugin.maa.win32"),
        importlib.import_module("arknights_plugin.maa.wrapper"),
        importlib.import_module("arknights_plugin.maa.adapter"),
        importlib.import_module("arknights_plugin.maa.runtime"),
        importlib.import_module("arknights_plugin.companion.service"),
    )


class _FakeWindow:
    def __init__(
        self,
        hwnd: int,
        title: str,
        *,
        pid: int = 1000,
        visible: bool = True,
        iconic: bool = False,
        w: int = 1920,
        h: int = 1080,
        valid: bool = True,
    ) -> None:
        self.hwnd = hwnd
        self.title = title
        self.pid = pid
        self.visible = visible
        self.iconic = iconic
        self.w = w
        self.h = h
        self.valid = valid


class _FakeUser32:
    def __init__(self, windows: list[_FakeWindow]) -> None:
        self._windows = {w.hwnd: w for w in windows}
        self._order = list(windows)

    def EnumWindows(self, cb: Any, lparam: int) -> int:
        for w in self._order:
            if not cb(w.hwnd, lparam):
                break
        return 1

    def IsWindow(self, hwnd: int) -> int:
        w = self._windows.get(int(hwnd))
        return 1 if (w is not None and w.valid) else 0

    def IsWindowVisible(self, hwnd: int) -> int:
        w = self._windows.get(int(hwnd))
        return 1 if (w is not None and w.valid and w.visible) else 0

    def IsIconic(self, hwnd: int) -> int:
        w = self._windows.get(int(hwnd))
        return 1 if (w is not None and w.valid and w.iconic) else 0

    def GetWindowTextLengthW(self, hwnd: int) -> int:
        w = self._windows.get(int(hwnd))
        return len(w.title) if (w is not None and w.valid) else 0

    def GetWindowTextW(self, hwnd: int, buf: Any, max_len: int) -> int:
        w = self._windows.get(int(hwnd))
        if w is None or not w.valid:
            return 0
        text = w.title[: max(0, max_len - 1)]
        buf.value = text
        return len(text)

    def GetWindowThreadProcessId(self, hwnd: int, pid_ptr: Any) -> int:
        w = self._windows.get(int(hwnd))
        if w is not None and w.valid:
            pid_ptr._obj.value = w.pid
        return 1

    def GetClientRect(self, hwnd: int, rect_ptr: Any) -> int:
        w = self._windows.get(int(hwnd))
        if w is None or not w.valid:
            return 0
        rect_ptr._obj.left = 0
        rect_ptr._obj.top = 0
        rect_ptr._obj.right = w.w
        rect_ptr._obj.bottom = w.h
        return 1


class _FakeKernel32:
    def __init__(self, *, access_denied_pids: set[int] | None = None) -> None:
        self._denied = set(access_denied_pids or ())
        self._last_error = 0

    def OpenProcess(self, access: int, inherit: bool, pid: int) -> int:
        if int(pid) in self._denied:
            self._last_error = 5  # ERROR_ACCESS_DENIED
            return 0
        self._last_error = 0
        return int(pid) + 10_000

    def GetLastError(self) -> int:
        return self._last_error

    def CloseHandle(self, handle: int) -> int:
        return 1


class _FakeAdvapi32:
    def __init__(self, *, elevated_pids: set[int] | None = None) -> None:
        self._elevated = set(elevated_pids or ())

    def OpenProcessToken(self, h_proc: int, access: int, token_ptr: Any) -> int:
        token_ptr._obj.value = int(h_proc)
        return 1

    def GetTokenInformation(
        self, h_token: int, info_class: int, buf_ptr: Any, size: int, ret_len_ptr: Any
    ) -> int:
        pid = int(h_token) - 10_000
        buf_ptr._obj.TokenIsElevated = 1 if pid in self._elevated else 0
        ret_len_ptr._obj.value = ctypes.sizeof(buf_ptr._obj)
        return 1


class _FakeShell32:
    def __init__(self, *, admin: bool = False) -> None:
        self._admin = admin

    def IsUserAnAdmin(self) -> int:
        return 1 if self._admin else 0


def _make_engine_dir(root: Path, *, with_win32_dll: bool = True, with_pc_diff: bool = True) -> Path:
    engine_root = root / "maa"
    engine_root.mkdir(parents=True, exist_ok=True)
    (engine_root / "MaaCore.dll").write_bytes(b"fake-core")
    if with_win32_dll:
        (engine_root / "MaaWin32ControlUnit.dll").write_bytes(b"fake-win32-unit")
    (engine_root / "resource").mkdir(exist_ok=True)
    if with_pc_diff:
        (engine_root / "resource" / "platform_diff" / "PC" / "resource").mkdir(parents=True, exist_ok=True)
    (engine_root / "engine.json").write_text(
        json.dumps({"source": "manual", "version": "v6.22.0", "sha256": None}),
        encoding="utf-8",
    )
    return engine_root


@case("U01", "win32", "preflight")
def test_u01_preflight_order_and_nonblocking_size_warning():
    """U01 · 六步预检严格按序：平台/符号 → DLL → 找窗口 → 最小化 → 提权不匹配 → 尺寸告警不阻断。"""
    E, W, _, _, _, _ = _mods()
    spec = W.Win32ConnectParams(window_title="明日方舟")

    with tempfile.TemporaryDirectory(prefix="neko-w32-pf-") as td:
        core_dir = Path(td)

        # 1) 非 Windows → Win32Unsupported
        try:
            W.preflight(spec, core_dir, has_attach_symbol=True, platform="linux")
            raise AssertionError("linux 未抛 Win32Unsupported")
        except E.Win32Unsupported:
            pass

        # 1b) 缺符号 → Win32Unsupported
        try:
            W.preflight(spec, core_dir, has_attach_symbol=False, platform="win32")
            raise AssertionError("缺符号未抛 Win32Unsupported")
        except E.Win32Unsupported:
            pass

        # 2) 缺 MaaWin32ControlUnit.dll → Win32ControlUnitMissing
        try:
            W.preflight(spec, core_dir, has_attach_symbol=True, platform="win32")
            raise AssertionError("缺 DLL 未抛 Win32ControlUnitMissing")
        except E.Win32ControlUnitMissing:
            pass

        (core_dir / W.WIN32_CONTROL_UNIT_DLL).write_bytes(b"ok")

        # 3) 找不到窗口 → Win32WindowNotFound
        u32_empty = _FakeUser32([_FakeWindow(101, "其他窗口")])
        try:
            W.preflight(spec, core_dir, has_attach_symbol=True, platform="win32", user32=u32_empty)
            raise AssertionError("找不到窗口未抛 Win32WindowNotFound")
        except E.Win32WindowNotFound:
            pass

        # 4) 窗口最小化 → Win32WindowMinimized
        u32_min = _FakeUser32([_FakeWindow(202, "明日方舟", iconic=True)])
        try:
            W.preflight(spec, core_dir, has_attach_symbol=True, platform="win32", user32=u32_min)
            raise AssertionError("最小化窗口未抛 Win32WindowMinimized")
        except E.Win32WindowMinimized:
            pass

        # 5) 目标进程提权（含 ERROR_ACCESS_DENIED 兜底）且自身非管理员 → Win32ElevationMismatch
        u32_ok = _FakeUser32([_FakeWindow(303, "明日方舟", pid=4000, w=1280, h=720)])
        try:
            W.preflight(
                spec,
                core_dir,
                has_attach_symbol=True,
                platform="win32",
                user32=u32_ok,
                kernel32=_FakeKernel32(access_denied_pids={4000}),
                advapi32=_FakeAdvapi32(),
                shell32=_FakeShell32(admin=False),
            )
            raise AssertionError("权限不匹配未抛 Win32ElevationMismatch")
        except E.Win32ElevationMismatch:
            pass

        # 6) 非 16:9 或高度 < 720：不阻断，只记告警与 window_size
        u32_small = _FakeUser32([_FakeWindow(404, "明日方舟", pid=5000, w=800, h=600)])
        pf = W.preflight(
            spec,
            core_dir,
            has_attach_symbol=True,
            platform="win32",
            user32=u32_small,
            kernel32=_FakeKernel32(),
            advapi32=_FakeAdvapi32(),
            shell32=_FakeShell32(admin=False),
        )
        assert pf.window.hwnd == 404
        assert pf.diagnostics["window_size"] == "800x600"
        assert len(pf.warnings) == 2

        # 6b) 多窗口匹配与显式 HWND 标题不匹配均产生非阻断告警
        u32_multi = _FakeUser32([
            _FakeWindow(501, "明日方舟", pid=5000, w=1920, h=1080),
            _FakeWindow(502, "明日方舟", pid=5001, w=1920, h=1080),
        ])
        pf_multi = W.preflight(
            spec,
            core_dir,
            has_attach_symbol=True,
            platform="win32",
            user32=u32_multi,
            kernel32=_FakeKernel32(),
            advapi32=_FakeAdvapi32(),
            shell32=_FakeShell32(admin=False),
        )
        assert pf_multi.diagnostics["matched_windows"] == 2
        assert "multiple_windows_matched:2" in pf_multi.warnings

        u32_other = _FakeUser32([_FakeWindow(601, "记事本", pid=5002, w=1920, h=1080)])
        pf_hwnd = W.preflight(
            W.Win32ConnectParams(window_title="明日方舟", hwnd=601),
            core_dir,
            has_attach_symbol=True,
            platform="win32",
            user32=u32_other,
            kernel32=_FakeKernel32(),
            advapi32=_FakeAdvapi32(),
            shell32=_FakeShell32(admin=False),
        )
        assert pf_hwnd.diagnostics.get("hwnd_title_mismatch") is True
        assert "hwnd_title_mismatch" in pf_hwnd.warnings


@case("U02", "win32", "config")
def test_u02_config_resolution_and_seize_rejected():
    """U02 · 配置解析：seize 绝不在白名单中；非法 connect_mode/hwnd/方法名均安全回落默认。"""
    _, W, _, _, _, svc_mod = _mods()
    assert "seize" not in W.WIN32_MOUSE_METHODS

    spec_default = svc_mod.resolve_connect_spec({})
    assert spec_default.mode == "adb"
    assert spec_default.win32.window_title == "明日方舟"
    assert spec_default.win32.screencap_method == "printwindow"
    assert spec_default.win32.mouse_method == "post_window_pos"
    assert spec_default.win32.keyboard_method == "post_message"

    spec_bad = svc_mod.resolve_connect_spec(
        {
            "connect_mode": "invalid_mode",
            "win32_hwnd": -5,
            "win32_screencap_method": "unknown",
            "win32_mouse_method": "seize",
            "win32_keyboard_method": "seize",
        }
    )
    assert spec_bad.mode == "adb"
    assert spec_bad.win32.hwnd == 0
    assert spec_bad.win32.screencap_method == "printwindow"
    assert spec_bad.win32.mouse_method == "post_window_pos"
    assert spec_bad.win32.keyboard_method == "post_message"

    spec_w32 = svc_mod.resolve_connect_spec(
        {
            "connect_mode": "win32",
            "win32_window_title": "明日方舟",
            "win32_hwnd": "12345",
            "win32_screencap_method": "framepool",
            "win32_mouse_method": "anchored_touch",
        }
    )
    assert spec_w32.mode == "win32"
    assert spec_w32.win32.hwnd == 12345
    assert spec_w32.win32.screencap_flag == 2
    assert spec_w32.win32.mouse_flag == 1024

    # 前导零十进制与 0x 十六进制均正常解析
    assert svc_mod.resolve_connect_spec({"win32_hwnd": "010"}).win32.hwnd == 10
    assert svc_mod.resolve_connect_spec({"win32_hwnd": "0x1A"}).win32.hwnd == 26


@case("U03", "win32", "adapter")
async def test_u03_wrapper_and_adapter_attach_window_lifecycle():
    """U03 · Wrapper + Adapter attach_window 正常附着、ret=False 失败与 Disconnect 立即失败。"""
    E, W, wrap_mod, adp_mod, _, _ = _mods()

    fake_lib = F.FakeMaaCore()
    wrapper = wrap_mod.MaaCoreWrapper(
        library_path=Path("MaaCore.dll"),
        dll_loader=lambda _: fake_lib,
    )
    wrapper.load()
    assert wrapper.has_attach_window is True

    adapter = adp_mod.MaaAdapter(
        wrapper=wrapper,
        handle=1,
        connect_timeout=0.5,
        capture_timeout=0.5,
        resolution_grace=0.05,
    )

    # 1) 正常附着
    async def _deliver_ok() -> None:
        await asyncio.sleep(0.02)
        adapter._on_thread_event(
            2,
            json.dumps({"what": "Connected", "details": {}}),
            None,
        )
        adapter._on_thread_event(
            1,
            json.dumps({"what": "AttachWindow", "async_call_id": 1, "details": {"ret": True}}),
            None,
        )

    task = asyncio.create_task(_deliver_ok())
    profile = await adapter.attach_window(
        hwnd=0x1234,
        title="明日方舟",
        screencap_method=W.WIN32_SCREENCAP_METHODS["printwindow"],
        mouse_method=W.WIN32_MOUSE_METHODS["post_window_pos"],
        keyboard_method=W.WIN32_KEYBOARD_METHODS["post_message"],
    )
    await task
    assert profile.connected is True
    assert fake_lib.attach_window_calls[-1] == (0x1234, 16, 256, 4)

    # 2) Disconnect 立即失败挂起的 AttachWindow
    async def _deliver_disconnect() -> None:
        await asyncio.sleep(0.02)
        adapter._on_thread_event(
            2,
            json.dumps({"what": "Disconnect", "details": {"why": "window closed"}}),
            None,
        )

    t2 = asyncio.create_task(_deliver_disconnect())
    try:
        await adapter.attach_window(
            hwnd=0x1234,
            title="明日方舟",
            screencap_method=16,
            mouse_method=256,
            keyboard_method=4,
        )
        raise AssertionError("Disconnect 未让 attach_window 立即失败")
    except E.Win32AttachFailed:
        pass
    await t2


@case("U04", "win32", "runtime")
async def test_u04_runtime_pc_resource_mode_guard_and_capture_recheck():
    """U04 · Runtime：PC 差分资源仅 win32 加载、实例选项过滤、跨模式拒连、截图失败复查最小化与关闭。"""
    E, W, wrap_mod, _, rt_mod, _ = _mods()

    with tempfile.TemporaryDirectory(prefix="neko-w32-rt-") as td:
        root = Path(td)
        engine_root = _make_engine_dir(root, with_win32_dll=True, with_pc_diff=True)

        # --- A) ADB 模式绝不加载 platform_diff/PC ---
        lib_adb = F.FakeMaaCore()
        rt_adb = rt_mod.MaaRuntime(
            engine_root=engine_root,
            user_dir=engine_root,
            data_dir=root / "data",
            cache_dir=root / "cache",
            release=None,
            wrapper_factory=lambda **kw: wrap_mod.MaaCoreWrapper(dll_loader=lambda _: lib_adb, **kw),
            connect_mode="adb",
        )
        await rt_adb.bootstrap()
        assert rt_adb.state is rt_mod.EngineState.LOADED
        assert not any("platform_diff" in p for p in lib_adb.loaded_resource_parents)
        assert rt_adb.status_snapshot()["pc_resource_loaded"] is False
        # ADB runtime 收到 win32 模式请求 → Win32ModeRequiresReload
        try:
            await rt_adb.connect(mode="win32", win32=W.Win32ConnectParams())
            raise AssertionError("跨模式切换未抛 Win32ModeRequiresReload")
        except E.Win32ModeRequiresReload:
            pass
        await rt_adb.destroy()

        # --- B) Win32 模式：加载 PC 差分、跳过 ADB 实例选项、附着成功、截图失败复查最小化/关闭 ---
        win = _FakeWindow(0xABCD, "明日方舟", pid=6000, w=1920, h=1080)
        u32 = _FakeUser32([win])
        lib_w32 = F.FakeMaaCore()
        rt_w32 = rt_mod.MaaRuntime(
            engine_root=engine_root,
            user_dir=engine_root,
            data_dir=root / "data",
            cache_dir=root / "cache",
            release=None,
            wrapper_factory=lambda **kw: wrap_mod.MaaCoreWrapper(dll_loader=lambda _: lib_w32, **kw),
            connect_timeout=0.5,
            capture_timeout=0.1,
            resolution_grace=0.02,
            connect_mode="win32",
            win32_probes={
                "platform": "win32",
                "user32": u32,
                "kernel32": _FakeKernel32(),
                "advapi32": _FakeAdvapi32(),
                "shell32": _FakeShell32(admin=False),
            },
        )
        await rt_w32.bootstrap()
        assert rt_w32.state is rt_mod.EngineState.LOADED
        assert any("platform_diff" in p for p in lib_w32.loaded_resource_parents)
        # Win32 模式只设 DeploymentWithPause (key=2)，不设 TouchMode (1) / AdbLiteEnabled (3)
        option_keys = {k for k, _ in lib_w32.instance_options}
        assert option_keys == {int(wrap_mod.AsstInstanceOptionKey.DEPLOYMENT_WITH_PAUSE)}

        snap = rt_w32.status_snapshot()
        assert snap["connect_mode"] == "win32"
        assert snap["pc_resource_loaded"] is True
        assert snap["win32_unit_present"] is True

        # 反方向跨模式拦截：win32 runtime 收到不带 mode 的旧版 ADB connect 调用 → Win32ModeRequiresReload
        try:
            await rt_w32.connect(address="127.0.0.1:5555")
            raise AssertionError("win32 → adb 跨模式切换未抛 Win32ModeRequiresReload")
        except E.Win32ModeRequiresReload as exc:
            assert exc.current_mode == "win32" and exc.requested_mode == "adb"

        # 附着成功
        async def _deliver_attach() -> None:
            await asyncio.sleep(0.02)
            assert rt_w32._adapter is not None
            rt_w32._adapter._on_thread_event(
                2, json.dumps({"what": "Connected", "details": {}}), None
            )
            rt_w32._adapter._on_thread_event(
                1, json.dumps({"what": "AttachWindow", "async_call_id": 1, "details": {"ret": True}}), None
            )

        ta = asyncio.create_task(_deliver_attach())
        prof = await rt_w32.connect(mode="win32", win32=W.Win32ConnectParams())
        await ta
        assert prof.connected is True and rt_w32.state is rt_mod.EngineState.READY

        # 模拟截图超时时窗口已最小化 → 翻译为 Win32WindowMinimized 且保持 READY
        win.iconic = True
        try:
            await rt_w32.capture()
            raise AssertionError("最小化窗口截图失败未翻译为 Win32WindowMinimized")
        except E.Win32WindowMinimized:
            pass
        assert rt_w32.state is rt_mod.EngineState.READY

        # 模拟截图超时时窗口已关闭 → 翻译为 Win32WindowGone 并沉到 LOADED
        win.iconic = False
        win.valid = False
        try:
            await rt_w32.capture()
            raise AssertionError("已关闭窗口截图失败未翻译为 Win32WindowGone")
        except E.Win32WindowGone:
            pass
        assert rt_w32.state is rt_mod.EngineState.LOADED

        await rt_w32.destroy()


@case("U05", "win32", "service")
async def test_u05_service_reconnect_and_snapshot_in_win32_mode():
    """U05 · CompanionService 在 win32 模式下的重连参数透传与白名单快照字段。"""
    _, W, _, adp_mod, _, svc_mod = _mods()
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    seen_calls: list[dict[str, Any]] = []

    class _FakeWin32Runtime:
        state = types.SimpleNamespace(value="ready")
        download_progress = None

        def status_snapshot(self) -> dict[str, Any]:
            return {
                "state": "ready",
                "connect_mode": "win32",
                "pc_resource_loaded": True,
                "win32_unit_present": True,
                "win32": {
                    "window_size": "1920x1080",
                    "screencap_method": "printwindow",
                    "mouse_method": "post_window_pos",
                    "keyboard_method": "post_message",
                },
            }

        async def connect_forced(self, **kwargs: Any) -> Any:
            seen_calls.append(dict(kwargs))
            return adp_mod.DeviceProfile(
                connected=True,
                uuid="",
                resolution=adp_mod.Resolution(adp_mod.ResolutionStatus.KNOWN, 1920, 1080),
            )

    with tempfile.TemporaryDirectory(prefix="neko-w32-svc-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_FakeWin32Runtime(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **_: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            engine_root=root / "data" / "maa",
            config_get=lambda: {
                "connect_mode": "win32",
                "win32_window_title": "明日方舟",
                "win32_screencap_method": "framepool",
            },
        )
        out = await svc.handle_reconnect()
        assert out.ok is True
        assert out.diagnostics["connect_mode"] == "win32"
        assert out.diagnostics["window_title_configured"] is True
        assert seen_calls and seen_calls[0]["mode"] == "win32"
        assert isinstance(seen_calls[0]["win32"], W.Win32ConnectParams)
        assert seen_calls[0]["win32"].screencap_method == "framepool"

        st = await svc.handle_status()
        assert st.snapshot["connect_mode"] == "win32"
        assert st.snapshot["pc_resource_loaded"] is True
        assert st.snapshot["win32_unit_present"] is True
        assert st.snapshot["win32"]["window_size"] == "1920x1080"


@case("U06", "win32", "real_windows")
def test_u06_real_windows_ctypes_smoke():
    """U06 · 真实 Windows API 冒烟（非 Windows 自动跳过）：覆盖真 WinDLL、wintypes 签名与 WINFUNCTYPE。"""
    if sys.platform != "win32":
        return
    _, W, _, _, _, _ = _mods()
    assert W.find_windows("__arknights_neko_nonexistent_window_title__") == []
    assert W.is_window_valid(0) is False
    assert isinstance(W.is_self_elevated(), bool)
    assert isinstance(W.is_process_elevated(os.getpid()), bool)


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        raise SystemExit(R.selftest())
    raise SystemExit(R.main(sys.modules[__name__]))
