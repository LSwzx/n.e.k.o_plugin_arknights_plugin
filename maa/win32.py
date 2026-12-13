"""Windows PC 端窗口探测、权限预检与 Win32 附着参数定义（纯标准库 + ctypes）。

设计约束
--------
1. **绝不在 import 期访问 ``ctypes.windll``**：非 Windows CI（Linux / macOS）必须可干净导入。
2. **全部 Win32 API 句柄可注入**：``user32`` / ``kernel32`` / ``advapi32`` / ``shell32`` 均可由单测
   替换为假实现，无需真实 Windows 窗口即可完整覆盖预检顺序与降级路径。
3. **只读陪玩红线**：``WIN32_MOUSE_METHODS`` 白名单**故意不含 ``seize``**（前台抢鼠标），只允许后台消息模式。
4. **不缓存 HWND**：每次连接/重连都按配置现找（除非用户显式填写 ``win32_hwnd``），防止窗口重启后句柄复用错指。
"""

from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from .errors import (
    Win32ControlUnitMissing,
    Win32ElevationMismatch,
    Win32Unsupported,
    Win32WindowMinimized,
    Win32WindowNotFound,
)

logger = logging.getLogger(__name__)

__all__ = [
    "WIN32_CONTROL_UNIT_DLL",
    "DEFAULT_WIN32_WINDOW_TITLE",
    "DEFAULT_WIN32_SCREENCAP_METHOD",
    "DEFAULT_WIN32_MOUSE_METHOD",
    "DEFAULT_WIN32_KEYBOARD_METHOD",
    "WIN32_SCREENCAP_METHODS",
    "WIN32_MOUSE_METHODS",
    "WIN32_KEYBOARD_METHODS",
    "Win32ConnectParams",
    "WindowInfo",
    "PreflightResult",
    "find_windows",
    "inspect_window",
    "is_window_valid",
    "is_window_minimized",
    "is_self_elevated",
    "is_process_elevated",
    "preflight",
]

WIN32_CONTROL_UNIT_DLL: Final[str] = "MaaWin32ControlUnit.dll"
DEFAULT_WIN32_WINDOW_TITLE: Final[str] = "明日方舟"
DEFAULT_WIN32_SCREENCAP_METHOD: Final[str] = "printwindow"
DEFAULT_WIN32_MOUSE_METHOD: Final[str] = "post_window_pos"
DEFAULT_WIN32_KEYBOARD_METHOD: Final[str] = "post_message"

# MaaFramework / MaaWin32ControlUnit 方法位掩码（与上游 MaaWin32ScreencapMethod / InputMethod 对齐）
WIN32_SCREENCAP_METHODS: Final[Mapping[str, int]] = {
    "gdi": 1,
    "framepool": 2,
    "dxgi_window": 8,
    "printwindow": 16,
}

# 安全红线：绝不放行 seize（前台抢鼠标），只保留后台无侵入消息模式
WIN32_MOUSE_METHODS: Final[Mapping[str, int]] = {
    "post_window_pos": 256,
    "anchored_touch": 1024,
}

WIN32_KEYBOARD_METHODS: Final[Mapping[str, int]] = {
    "post_message": 4,
}

_PROCESS_QUERY_LIMITED_INFORMATION: Final[int] = 0x1000
_TOKEN_QUERY: Final[int] = 0x0008
_TOKEN_ELEVATION_CLASS: Final[int] = 20
_ERROR_ACCESS_DENIED: Final[int] = 5


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", ctypes.c_uint32)]


@dataclass(frozen=True, slots=True)
class Win32ConnectParams:
    """Win32 附着连接参数（经白名单归一化后的安全值）。"""

    window_title: str = DEFAULT_WIN32_WINDOW_TITLE
    hwnd: int = 0
    screencap_method: str = DEFAULT_WIN32_SCREENCAP_METHOD
    mouse_method: str = DEFAULT_WIN32_MOUSE_METHOD
    keyboard_method: str = DEFAULT_WIN32_KEYBOARD_METHOD

    @property
    def screencap_flag(self) -> int:
        return WIN32_SCREENCAP_METHODS.get(
            self.screencap_method, WIN32_SCREENCAP_METHODS[DEFAULT_WIN32_SCREENCAP_METHOD]
        )

    @property
    def mouse_flag(self) -> int:
        return WIN32_MOUSE_METHODS.get(
            self.mouse_method, WIN32_MOUSE_METHODS[DEFAULT_WIN32_MOUSE_METHOD]
        )

    @property
    def keyboard_flag(self) -> int:
        return WIN32_KEYBOARD_METHODS.get(
            self.keyboard_method, WIN32_KEYBOARD_METHODS[DEFAULT_WIN32_KEYBOARD_METHOD]
        )


@dataclass(frozen=True, slots=True)
class WindowInfo:
    """探测到的目标窗口信息。"""

    hwnd: int
    pid: int
    iconic: bool
    client_w: int
    client_h: int
    title: str = ""


@dataclass(frozen=True, slots=True)
class PreflightResult:
    """预检通过结果：包含最终确定的窗口信息与非阻断告警（如非 16:9 / 高度 < 720）。"""

    window: WindowInfo
    warnings: tuple[str, ...] = ()
    diagnostics: Mapping[str, Any] = ()  # type: ignore[assignment]


def _get_win32_dll(name: str) -> Any:
    if sys.platform != "win32":
        return None
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    return getattr(windll, name, None)


def _read_window_text(user32: Any, hwnd: int) -> str:
    length = int(user32.GetWindowTextLengthW(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return str(buf.value)


def _read_window_pid(user32: Any, hwnd: int) -> int:
    pid = ctypes.c_uint32(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _read_client_size(user32: Any, hwnd: int) -> tuple[int, int]:
    rect = _RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return (0, 0)
    return (max(0, int(rect.right - rect.left)), max(0, int(rect.bottom - rect.top)))


def is_window_valid(hwnd: int, *, user32: Any = None) -> bool:
    """判断窗口句柄是否仍然有效（``IsWindow``）。"""
    if not hwnd or int(hwnd) <= 0:
        return False
    u32 = user32 if user32 is not None else _get_win32_dll("user32")
    if u32 is None:
        return False
    return bool(u32.IsWindow(int(hwnd)))


def is_window_minimized(hwnd: int, *, user32: Any = None) -> bool:
    """判断窗口是否最小化（``IsIconic``）。"""
    if not hwnd or int(hwnd) <= 0:
        return False
    u32 = user32 if user32 is not None else _get_win32_dll("user32")
    if u32 is None:
        return False
    return bool(u32.IsIconic(int(hwnd)))


def inspect_window(hwnd: int, *, user32: Any = None) -> WindowInfo | None:
    """按句柄直接探查单个窗口；句柄无效返回 ``None``。"""
    if not hwnd or int(hwnd) <= 0:
        return None
    u32 = user32 if user32 is not None else _get_win32_dll("user32")
    if u32 is None:
        return None
    target = int(hwnd)
    if not bool(u32.IsWindow(target)):
        return None
    title = _read_window_text(u32, target)
    pid = _read_window_pid(u32, target)
    iconic = bool(u32.IsIconic(target))
    w, h = _read_client_size(u32, target)
    return WindowInfo(hwnd=target, pid=pid, iconic=iconic, client_w=w, client_h=h, title=title)


def find_windows(title: str, *, user32: Any = None) -> list[WindowInfo]:
    """枚举可见顶层窗口，精确匹配标题（``GetWindowTextW``）。"""
    target_title = str(title or "").strip()
    if not target_title:
        return []
    u32 = user32 if user32 is not None else _get_win32_dll("user32")
    if u32 is None:
        return []

    matches: list[WindowInfo] = []

    def _visit(hwnd_raw: int, _lparam: int) -> bool:
        hwnd = int(hwnd_raw)
        if not bool(u32.IsWindowVisible(hwnd)):
            return True
        text = _read_window_text(u32, hwnd)
        if text != target_title:
            return True
        pid = _read_window_pid(u32, hwnd)
        iconic = bool(u32.IsIconic(hwnd))
        w, h = _read_client_size(u32, hwnd)
        matches.append(WindowInfo(hwnd=hwnd, pid=pid, iconic=iconic, client_w=w, client_h=h, title=text))
        return True

    # 注入的假 user32 可能直接调用 Python callable；真实 Win32 需要 WINFUNCTYPE。
    if user32 is not None:
        u32.EnumWindows(_visit, 0)
    else:
        enum_proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        u32.EnumWindows(enum_proc_type(_visit), 0)
    return matches


def is_self_elevated(*, shell32: Any = None) -> bool:
    """检测当前进程是否具有管理员权限（``shell32.IsUserAnAdmin``）。"""
    s32 = shell32 if shell32 is not None else _get_win32_dll("shell32")
    if s32 is None:
        return False
    try:
        return bool(s32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def is_process_elevated(
    pid: int,
    *,
    kernel32: Any = None,
    advapi32: Any = None,
) -> bool:
    """检测目标进程是否以管理员权限运行。

    若 ``OpenProcess`` 返回 ``ERROR_ACCESS_DENIED (5)``，视为高权限（UIPI 隔离场景下
    普通进程无法打开提权进程的句柄，按提权处理以给出准确的权限不匹配提示）。
    """
    if not pid or int(pid) <= 0:
        return False
    k32 = kernel32 if kernel32 is not None else _get_win32_dll("kernel32")
    a32 = advapi32 if advapi32 is not None else _get_win32_dll("advapi32")
    if k32 is None or a32 is None:
        return False

    h_proc = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h_proc:
        last_err = int(k32.GetLastError()) if hasattr(k32, "GetLastError") else 0
        return last_err == _ERROR_ACCESS_DENIED

    h_token = ctypes.c_void_p(0)
    try:
        if not a32.OpenProcessToken(h_proc, _TOKEN_QUERY, ctypes.byref(h_token)):
            last_err = int(k32.GetLastError()) if hasattr(k32, "GetLastError") else 0
            return last_err == _ERROR_ACCESS_DENIED
        elev = _TOKEN_ELEVATION()
        ret_len = ctypes.c_uint32(0)
        ok = a32.GetTokenInformation(
            h_token.value,
            _TOKEN_ELEVATION_CLASS,
            ctypes.byref(elev),
            ctypes.sizeof(elev),
            ctypes.byref(ret_len),
        )
        if not ok:
            return False
        return bool(elev.TokenIsElevated)
    finally:
        if h_token.value:
            k32.CloseHandle(h_token.value)
        k32.CloseHandle(h_proc)


def preflight(
    spec: Win32ConnectParams,
    core_dir: Path | None,
    *,
    has_attach_symbol: bool,
    platform: str | None = None,
    user32: Any = None,
    kernel32: Any = None,
    advapi32: Any = None,
    shell32: Any = None,
) -> PreflightResult:
    """Win32 附着六步预检（严格按序执行）。

    1. 平台必须为 ``win32`` 且 MaaCore 导出 ``AsstAsyncAttachWindow`` → 否则 ``Win32Unsupported``；
    2. ``core_dir / MaaWin32ControlUnit.dll`` 必须存在 → 否则 ``Win32ControlUnitMissing``；
    3. 查找窗口（优先显式 ``spec.hwnd``，否则按 ``spec.window_title`` 精确匹配）→ 未找到抛 ``Win32WindowNotFound``；
    4. 窗口最小化（``iconic``）→ 抛 ``Win32WindowMinimized``；
    5. 目标进程提权且自身未提权 → 抛 ``Win32ElevationMismatch``；
    6. 非 16:9 或客户区高度 < 720 → **不阻断**，记录告警与 ``window_size`` 供诊断。
    """
    plat = sys.platform if platform is None else str(platform)
    if plat != "win32":
        raise Win32Unsupported(platform=plat, reason="not_windows")
    if not has_attach_symbol:
        raise Win32Unsupported(platform=plat, reason="symbol_missing")

    if core_dir is None or not (Path(core_dir) / WIN32_CONTROL_UNIT_DLL).is_file():
        raise Win32ControlUnitMissing(
            core_dir=Path(core_dir) if core_dir is not None else "",
            dll_name=WIN32_CONTROL_UNIT_DLL,
        )

    title_label = spec.window_title or DEFAULT_WIN32_WINDOW_TITLE
    if spec.hwnd and int(spec.hwnd) > 0:
        win = inspect_window(int(spec.hwnd), user32=user32)
        if win is None:
            raise Win32WindowNotFound(title=title_label, hwnd=int(spec.hwnd))
    else:
        found = find_windows(title_label, user32=user32)
        if not found:
            raise Win32WindowNotFound(title=title_label, hwnd=0)
        win = found[0]

    effective_title = win.title or title_label
    if win.iconic:
        raise Win32WindowMinimized(title=effective_title, hwnd=win.hwnd)

    if win.pid > 0 and is_process_elevated(win.pid, kernel32=kernel32, advapi32=advapi32):
        if not is_self_elevated(shell32=shell32):
            raise Win32ElevationMismatch(title=effective_title, hwnd=win.hwnd, target_pid=win.pid)

    warnings: list[str] = []
    if win.client_h > 0:
        if win.client_h < 720:
            warnings.append(f"window_height_below_720:{win.client_w}x{win.client_h}")
        ratio = win.client_w / win.client_h
        if abs(ratio - (16.0 / 9.0)) > 0.05:
            warnings.append(f"non_16_9_aspect:{win.client_w}x{win.client_h}")

    diag: dict[str, Any] = {
        "window_size": f"{win.client_w}x{win.client_h}" if win.client_w > 0 and win.client_h > 0 else "unknown",
        "screencap_method": spec.screencap_method,
        "mouse_method": spec.mouse_method,
        "keyboard_method": spec.keyboard_method,
    }
    if warnings:
        diag["warnings"] = list(warnings)
        logger.warning("win32 preflight non-blocking warnings for %r: %s", effective_title, warnings)

    return PreflightResult(window=win, warnings=tuple(warnings), diagnostics=diag)
