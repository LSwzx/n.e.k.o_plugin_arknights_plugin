"""错误文案表、状态词表与异常渲染（纯函数，无 I/O、无 push）。

从 ``companion/service.py`` 拆出：只依赖 ``maa.errors`` 与 ``companion.sanitize``，
保持 ``companion/service.py`` 的对外导出不变。
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, TypedDict

from ..maa.errors import (
    RESOURCE_CODES,
    DownloadFailure,
    EngineError,
    EngineLayoutInvalid,
    EngineLoadFailed,
    ErrorCode,
    UnpackFailure,
)
from .sanitize import fold_paths, sanitize_maa_text

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_LOAD_TIMEOUT",
    "TextPart",
    "ImagePart",
    "MessagePart",
    "ErrorCopy",
    "STATE_TEXT",
    "STATE_LABEL",
    "PROGRESS_PHASES",
    "push_meta",
    "render_error",
]

DEFAULT_LOAD_TIMEOUT: Final[float] = 60.0


class TextPart(TypedDict):
    type: str        # "text"
    text: str


class ImagePart(TypedDict, total=False):
    type: str        # "image"
    data: bytes
    mime: str


MessagePart = TextPart | ImagePart


def _text(value: str) -> TextPart:
    return {"type": "text", "text": value}


@dataclass(frozen=True, slots=True)
class ErrorCopy:
    """一条文案模板。``variants`` 用于同一码按 ``kind`` 分档（下载/解压需要）。"""

    text: str
    hint: str = ""
    visibility: tuple[str, ...] = ("chat",)
    ai_behavior: str = "read"
    priority: int = 3
    variants: Mapping[str, "ErrorCopy"] = field(default_factory=dict)


def _variant(text: str, hint: str, *, priority: int = 3, ai: str = "read") -> ErrorCopy:
    """变体条目：不重复声明 visibility（恒 ``("chat",)``，变体只改语气/优先级/动作提示）。"""
    return ErrorCopy(text=text, hint=hint, ai_behavior=ai, priority=priority)


_COPY: Final[Mapping[ErrorCode, ErrorCopy]] = {
    # --- 引擎获取 ---
    ErrorCode.ENGINE_DOWNLOAD_FAILED: ErrorCopy(
        text="下载引擎包失败了喵…（这个包约 295 MB，断在中途就会重来）",
        hint="先看看网络或代理，再点一次 arknights_engine_repair 重试。",
        variants={
            DownloadFailure.NETWORK.value: _variant(
                "下载引擎包失败了喵…（这个包约 295 MB，断在中途就会重来）",
                "先看看网络或代理，再点一次 arknights_engine_repair 重试。",
            ),
            DownloadFailure.THROTTLED.value: _variant(
                "下载源把我们限速了喵",
                "等几分钟再试，我不会自己狂重试（越试越容易被限）。",
            ),
            DownloadFailure.ASSET_GONE.value: _variant(
                "官方那个版本的文件已经找不到了喵",
                "这条只能靠升级插件解决：我不接受任意下载地址，换源必须改常量表并发版。",
            ),
            DownloadFailure.SIZE_MISMATCH.value: _variant(
                "下下来的大小和清单对不上喵",
                "重试一次；还不行换个网络环境再试。",
            ),
            DownloadFailure.NO_SPACE.value: _variant(
                "磁盘放不下喵（要差不多 1.5 GB）",
                "清一点空间，再点 arknights_engine_repair。",
            ),
            DownloadFailure.REJECTED_SCHEME.value: _variant(
                "下载地址不是 https 或不在白名单里喵，我没敢下",
                "这是安全边界，改不了；如果一直这样请把这条报告给维护者。",
            ),
            DownloadFailure.WRITE_ERROR.value: _variant(
                "本地写入失败喵（文件被占用或没有权限），稍后重试",
                "关掉可能占用那个引擎文件的程序，或者换个时间再点一次。",
            ),
            DownloadFailure.CANCELLED.value: _variant(
                "已暂停喵，随时可以接着下",
                "想继续就点 arknights_engine_repair，我接着下。",
                priority=2,
            ),
        },
    ),
    ErrorCode.ENGINE_HASH_MISMATCH: ErrorCopy(
        text="下载下来的包不对劲（校验值对不上），我已经扔了喵",
        hint="我只能从官方 Release 重下喵——换镜像源这个功能我这边没有；还不行就是包被改过，报给维护者。",
        priority=4,
    ),
    ErrorCode.ENGINE_UNPACK_FAILED: ErrorCopy(
        text="包装不上喵（里面有东西被我拦下了）",
        hint="换官方 Release 包重新下一次。",
        variants={
            UnpackFailure.BAD_ARCHIVE.value: _variant(
                "包装不上喵（这个 zip 本身是坏的）",
                "换官方 Release 包重新下一次。",
            ),
            UnpackFailure.UNSAFE_MEMBER.value: _variant(
                "包装不上喵（里面有东西被我拦下了）",
                "这是安全事件：包里有越界路径/链接/加密条目，别用它。",
                priority=5,
            ),
            UnpackFailure.LIMIT_EXCEEDED.value: _variant(
                "包装不上喵（超出我允许的体积或条目上限）",
                "这个包不正常，换官方 Release 包重下。",
                priority=5,
            ),
            UnpackFailure.SIZE_DRIFT.value: _variant(
                "解开的大小和声明对不上喵",
                "换官方 Release 包重下。",
                priority=5,
            ),
            UnpackFailure.NO_SPACE.value: _variant(
                "磁盘空间不够喵",
                "清一点空间，再点一次 arknights_engine_repair 就行；目标位置是 {engine_root}。",
            ),
            UnpackFailure.WRITE_ERROR.value: _variant(
                "写不进去喵（目录可能没有写权限）",
                "看看 {engine_root} 的权限，或者换一个可写的位置。",
            ),
        },
    ),
    ErrorCode.ENGINE_LAYOUT_INVALID: ErrorCopy(
        text="解开了，但里面结构不对喵",
        hint="换官方 Release 包重下。",
        priority=4,
    ),
    # --- 引擎装载 ---
    ErrorCode.PLATFORM_UNSUPPORTED: ErrorCopy(
        text="自动安装这个引擎，目前只有 Windows x64 能一条龙搞定喵",
        hint="把 MAA Release 解压后整个放进 {engine_root}，再点 arknights_engine_repair。",
        priority=5,
    ),
    ErrorCode.ENGINE_LOAD_FAILED: ErrorCopy(
        text="引擎加载不起来，多半是缺了同目录的依赖库喵",
        hint="把 MAA Release 整包（含依赖）一起放进 {engine_root}，再重启宿主。",
        priority=5,
    ),
    # --- 资源 / 实例：统一走"重新下一次引擎"，细节各自补 ---
    ErrorCode.RESOURCE_MISSING: ErrorCopy(
        text="引擎资源不对喵，我建议重新下一次引擎",
        hint="点 arknights_engine_repair（会强制重下引擎）。东西该放在：{engine_root}",
        priority=4,
    ),
    ErrorCode.RESOURCE_LOAD_REJECTED: ErrorCopy(
        text="引擎资源不对喵，我建议重新下一次引擎",
        hint="点 arknights_engine_repair（会强制重下引擎）；资源与引擎必须同版本。",
        priority=4,
    ),
    ErrorCode.INSTANCE_CREATE_FAILED: ErrorCopy(
        text="引擎资源不对喵，我建议重新下一次引擎",
        hint="点 arknights_engine_repair（会强制重下引擎）；还不行就重启宿主再试。",
        priority=4,
    ),
    # --- 设备连接 ---
    ErrorCode.ADB_ADDRESS_MISSING: ErrorCopy(
        text="还没告诉我模拟器地址喵，所以我根本没去连",
        hint="在模拟器的 ADB/连接设置里找到 host:port 那一行，原样填进 adb_address。",
        ai_behavior="respond",
    ),
    ErrorCode.ADB_CONNECT_TIMEOUT: ErrorCopy(
        text="连了 {timeout_s} 秒没反应喵",
        hint="先自己跑一次 adb connect {address}，看看通不通。",
        ai_behavior="respond",
        priority=4,
    ),
    ErrorCode.ADB_DISCONNECTED: ErrorCopy(
        text="ADB 掉线了喵（{address}）",
        hint="确认模拟器还开着、端口没变，再点 arknights_reconnect。",
        visibility=("chat", "hud"),
        ai_behavior="respond",
        priority=5,
    ),
    # --- 画面捕获 ---
    ErrorCode.CAPTURE_TIMEOUT: ErrorCopy(
        text="截图卡住了喵，这次没拿到画面",
        hint="先重连一次；还不行把 arknights_status 的 state 发我。",
        priority=4,
    ),
    ErrorCode.CAPTURE_FAILED: ErrorCopy(
        text="这次没截到喵，可以再试一次",
        hint="直接重试就行，不用去查模拟器（链路是通的）。",
    ),
    ErrorCode.CAPTURE_EMPTY: ErrorCopy(
        text="这次没拿到画面喵（引擎说手里是空的）",
        hint="先重连；还不行把 arknights_status 的 state 发我。",
        priority=4,
    ),
    ErrorCode.CAPTURE_FORMAT_UNEXPECTED: ErrorCopy(
        text="拿到的图不是正常 PNG，可能是引擎版本不对喵",
        hint="原始字节我存好了：{saved_path}；把这个路径发给开发者。",
        priority=5,
    ),
    # --- 门禁（安全边界，不是故障） ---
    ErrorCode.TASK_NOT_ALLOWED: ErrorCopy(
        text="这个我不能做喵（基建、招募、商店这类我不代打；刷关只放行你确认过的白名单关卡）",
        hint="",
        ai_behavior="respond",
        priority=6,
    ),
    ErrorCode.ENGINE_NOT_READY: ErrorCopy(
        text="引擎现在是「{state}」阶段，这一步做不了喵",
        hint="等它自己走完；或者点 arknights_engine_repair 推它一把。",
    ),
    # --- Win32 PC 端附着 ---
    ErrorCode.WIN32_UNSUPPORTED: ErrorCopy(
        text="PC 端窗口附着目前只在 Windows + 新版 MAA 引擎上可用喵",
        hint="请确认运行在 Windows 上，并点 arknights_engine_repair 更新到含 Win32 接口的引擎；否则切回 adb 模式。",
        priority=5,
    ),
    ErrorCode.WIN32_CONTROL_UNIT_MISSING: ErrorCopy(
        text="引擎目录里少了 Win32 控制组件（{dll_name}），没法附着 PC 窗口喵",
        hint="请点 arknights_engine_repair 重新拉取完整官方包，或确认完整解压进引擎目录。",
        priority=5,
    ),
    ErrorCode.WIN32_WINDOW_NOT_FOUND: ErrorCopy(
        text="没找到标题为「{title}」的明日方舟 PC 窗口喵",
        hint="先打开明日方舟 PC 客户端（国服官服），确认窗口标题与 win32_window_title 一致，再点 arknights_reconnect。",
        ai_behavior="respond",
        priority=3,
    ),
    ErrorCode.WIN32_WINDOW_MINIMIZED: ErrorCopy(
        text="明日方舟 PC 窗口「{title}」现在被最小化了喵，最小化时截不到画面",
        hint="把游戏窗口从任务栏还原到桌面（不需要置顶，别最小化就行），再试一次。",
        ai_behavior="respond",
        priority=3,
    ),
    ErrorCode.WIN32_WINDOW_GONE: ErrorCopy(
        text="之前连着的 PC 窗口「{title}」不见了喵（可能关掉了或重启过）",
        hint="重新打开明日方舟 PC 客户端后，点一次 arknights_reconnect 重新附着。",
        visibility=("chat", "hud"),
        ai_behavior="respond",
        priority=5,
    ),
    ErrorCode.WIN32_ELEVATION_MISMATCH: ErrorCopy(
        text="明日方舟 PC 窗口「{title}」是管理员权限跑的，我这边权限不够摸不到它喵",
        hint="以普通权限启动游戏，或者用管理员权限启动 N.E.K.O，让两边权限一致后再点 arknights_reconnect。",
        ai_behavior="respond",
        priority=4,
    ),
    ErrorCode.WIN32_ATTACH_FAILED: ErrorCopy(
        text="附着到 PC 窗口「{title}」失败了喵",
        hint="先确认窗口没最小化、画面已进游戏，也可以在配置里换一个 win32_screencap_method（如 framepool / printwindow）再点 arknights_reconnect。",
        ai_behavior="respond",
        priority=4,
    ),
    ErrorCode.WIN32_ATTACH_TIMEOUT: ErrorCopy(
        text="附着 PC 窗口「{title}」等了 {timeout_s} 秒没反应喵",
        hint="确认游戏窗口没有卡死或被安全软件拦住，也可以换个 win32_screencap_method 再点 arknights_reconnect。",
        ai_behavior="respond",
        priority=4,
    ),
    ErrorCode.WIN32_MODE_REQUIRES_RELOAD: ErrorCopy(
        text="连接模式从 {current_mode} 切到了 {requested_mode}，需要重载插件重新加载对应资源喵",
        hint="在 N.E.K.O 插件中心重载一次明日方舟陪玩插件即可生效。",
        ai_behavior="respond",
        priority=4,
    ),
    # --- 操控任务（试金石任务与 Fight 刷关） ---
    ErrorCode.TASK_PARAMS_INVALID: ErrorCopy(
        text="这个任务的参数我不收喵（超出了允许范围）",
        hint="只认白名单里的任务和参数；账号我一律不接；关卡和理智药只认白名单和上限。",
        ai_behavior="respond",
        priority=6,
    ),
    ErrorCode.TASK_BUSY: ErrorCopy(
        text="上一件事还没收尾喵（{task_type}）",
        hint="等它结束再试；刷关任务可以用 arknights_fight_probe 的 cancel 停掉。",
        ai_behavior="read",
        priority=3,
    ),
    ErrorCode.TASK_REJECTED: ErrorCopy(
        text="引擎没收下这个任务喵（{task_type}）",
        hint="多半是引擎版本和任务参数对不上，把 arknights_status 的 state 发我。",
        ai_behavior="read",
        priority=4,
    ),
    ErrorCode.TASK_CHAIN_ERROR: ErrorCopy(
        text="「{task_type}」做到「{stage}」这一步出错了喵",
        hint="看看游戏是不是被公告或更新弹窗挡住，或者游戏没在运行；回到主界面后再试。",
        ai_behavior="respond",
        priority=4,
    ),
    ErrorCode.TASK_TIMEOUT: ErrorCopy(
        text="「{task_type}」等了 {timeout_s} 秒还没做完，我先让它停下了喵",
        hint="游戏可能卡在加载或弹窗；确认画面后再试。",
        ai_behavior="respond",
        priority=4,
    ),
    ErrorCode.TASK_LINK_LOST: ErrorCopy(
        text="做「{task_type}」的时候连接断了喵",
        hint="任务已经叫停；先点 arknights_reconnect 重连，再确认游戏状态。",
        visibility=("chat", "hud"),
        ai_behavior="respond",
        priority=5,
    ),
    ErrorCode.TASK_ENGINE_ERROR: ErrorCopy(
        text="引擎在做「{task_type}」时报了内部错误喵",
        hint="重试一次；还不行把 arknights_status 的 state 发我。",
        ai_behavior="respond",
        priority=4,
    ),
    ErrorCode.TASK_INTERRUPTED: ErrorCopy(
        text="「{task_type}」被中途打断了喵（不是我主动停的）",
        hint="看看是不是有别的操作动了引擎；确认后再试。",
        ai_behavior="read",
        priority=3,
    ),
    ErrorCode.TASK_STAGE_NOT_ALLOWED: ErrorCopy(
        text="这一关「{stage}」不在我能刷的名单里喵",
        hint="只放行这些关卡：{allowlist}；别的关我不接。",
        ai_behavior="respond",
        priority=6,
    ),
    ErrorCode.TASK_MEDICINE_OVER_CAP: ErrorCopy(
        text="理智药一次我最多只用 {cap} 个喵（要的是 {requested} 个）",
        hint="把 medicine 调到上限以内再来；源石我一律不碰。",
        ai_behavior="respond",
        priority=6,
    ),
    ErrorCode.TASK_QUEUE_FULL: ErrorCopy(
        text="排队的刷关任务已经满了喵（最多排 {max_pending} 个）",
        hint="等前面的打完，或者先用 arknights_fight_probe 的 cancel 取消再提交。",
        ai_behavior="read",
        priority=3,
    ),
    ErrorCode.TASK_SANITY_INSUFFICIENT: ErrorCopy(
        text="理智不够，「{task_type}」一把都没打成喵",
        hint="等理智回复，或者把 medicine 调高一点（不超过上限）再来；源石我不碰。",
        ai_behavior="respond",
        priority=3,
    ),
    ErrorCode.TASK_CONFIRM_PENDING: ErrorCopy(
        text="已经有一张刷关确认卡在等玩家点了喵（还剩 {expires_in_s} 秒）",
        hint="先让玩家确认或取消那一张；不要重复发起，也不要替玩家点确认。",
        ai_behavior="read",
        priority=3,
    ),
    ErrorCode.TASK_CONFIRM_EXPIRED: ErrorCopy(
        text="这张刷关确认卡已经失效了喵",
        hint="确认卡只在 {ttl_s} 秒内有效、只能点一次；想刷的话请让我重新发起一张。",
        ai_behavior="read",
        priority=3,
    ),
}

STATE_TEXT: Final[Mapping[str, str]] = {
    "absent": "本地还没有可用引擎",
    "downloading": "正在搬引擎",
    "verified": "引擎包下好了、校验通过",
    "unpacked": "引擎解开了、正在装载（或等着装载）",
    "loaded": "引擎装好了、还没连上设备",
    "ready": "一切就绪",
    "failed": "引擎卡在故障态",
}

STATE_LABEL: Final[Mapping[str, str]] = {
    "absent": "没有引擎",
    "downloading": "正在下载",
    "verified": "已校验、待解包",
    "unpacked": "已解包、正在装载",
    "loaded": "已装载、待连接",
    "ready": "就绪",
    "failed": "故障",
}

PROGRESS_PHASES: Final[frozenset[str]] = frozenset(
    {"download", "verify", "unpack", "commit", "finalize"}
)

_PROGRESS_PHASE_TEXT: Final[Mapping[str, str]] = {
    "download": "正在下载引擎",
    "verify": "引擎包下好了，正在校验",
    "unpack": "正在解压引擎",
    "commit": "正在落定引擎文件",
    "finalize": "引擎包就绪，正在装载",
}

_KIND_DOMAINS: Final[Mapping[ErrorCode, Any]] = {
    ErrorCode.ENGINE_DOWNLOAD_FAILED: DownloadFailure,
    ErrorCode.ENGINE_UNPACK_FAILED: UnpackFailure,
}

_CLIENT_SCOPE_NOTE: Final[str] = (
    "顺便说清楚喵：我只支持国服官服（鹰角官方客户端、中国大陆区服；PC 端目前只确认国服官服，其它渠道未验证），"
    "外服和渠道服的客户端资源跟官服不是同一套 —— 资源这一关过不去，换成官服客户端就行。"
)


def _validate_kind_domains(
    table: Mapping[ErrorCode, ErrorCopy],
    domains: Mapping[ErrorCode, Any] = _KIND_DOMAINS,
) -> None:
    """校验"带 kind 的码必须覆盖该 kind 枚举的全部取值"。"""
    for code, kind_enum in domains.items():
        variants = table[code].variants
        expected = {member.value for member in kind_enum}
        assert set(variants) == expected, (
            f"{code} 的 variants 必须覆盖 {kind_enum.__name__} 全部取值，"
            f"缺 {sorted(expected - set(variants))}，多 {sorted(set(variants) - expected)}"
        )


# 覆盖全集的不变量放在**生产代码**里，而不是只靠测试：导入期就炸更可靠。
assert set(_COPY) == set(ErrorCode), (
    f"文案表缺 {sorted(code.value for code in set(ErrorCode) - set(_COPY))}；"
    f"多出 {sorted(code.value for code in set(_COPY) - set(ErrorCode))}"
)
_validate_kind_domains(_COPY)


class _SafeDict(dict):
    """``str.format_map`` 的兜底：字段缺了就写 ``…``，绝不 KeyError。"""

    def __missing__(self, key: str) -> str:  # noqa: D105
        return "…"


def _copy_for(exc: EngineError) -> ErrorCopy:
    """按 ``code``（+ ``kind``）取文案。缺档时静默回落主条——不抛错。"""
    base = _COPY.get(exc.code) if exc.code is not None else None
    if base is None:
        return ErrorCopy(
            text="引擎那边出了点状况喵，我先记下来了",
            hint="再试一次；还不行把 arknights_status 的 state 发我。",
        )
    kind = getattr(exc, "kind", None)
    key = getattr(kind, "value", None)
    if isinstance(key, str) and key in base.variants:
        return base.variants[key]
    return base


def push_meta(exc: EngineError) -> tuple[tuple[str, ...], str, int]:
    """``(visibility, ai_behavior, priority)`` —— 与 :func:`render_error` 同源，不分叉。"""
    copy = _copy_for(exc)
    return copy.visibility, copy.ai_behavior, int(copy.priority)


def _resource_detail(exc: EngineError) -> str:
    """资源家族的补充细节。**只用结构化字段**，不拼自由文本。"""
    code = exc.code
    if code is ErrorCode.RESOURCE_MISSING:
        searched = tuple(getattr(exc, "searched", ()) or ())
        if not searched:
            return "资源目录不存在（那条路径不是目录）。"
        shown = "、".join(str(path) for path in searched[:3])
        more = f"，等 {len(searched)} 处" if len(searched) > 3 else ""
        return f"我找过这些位置：{shown}{more}。"
    if code is ErrorCode.RESOURCE_LOAD_REJECTED:
        load_ok = getattr(exc, "load_ok", None)
        user_dir_ok = getattr(exc, "user_dir_ok", None)
        return f"引擎读资源时返回 load_ok={load_ok} / user_dir_ok={user_dir_ok}。"
    if code is ErrorCode.INSTANCE_CREATE_FAILED:
        loaded = getattr(exc, "resource_loaded", None)
        return f"建实例时引擎说资源已加载={loaded}。"
    return ""


def render_error(
    exc: EngineError,
    *,
    engine_root: str = "",
    saved_path: str = "",
    load_timeout: float = DEFAULT_LOAD_TIMEOUT,
) -> list[MessagePart]:
    """把异常渲染成 ``parts``。**纯函数**：同样入参永远同样出参，无 I/O、无 push。"""
    if not isinstance(exc, EngineError):
        logger.warning("render_error got non-EngineError: %s", type(exc).__name__)
        return [_text("引擎那边出了点状况喵，我先记下来了；再试一次看看。")]

    timeout_value = (
        float(load_timeout)
        if isinstance(load_timeout, (int, float))
        and not isinstance(load_timeout, bool)
        and math.isfinite(float(load_timeout))
        and float(load_timeout) > 0
        else DEFAULT_LOAD_TIMEOUT
    )

    fields = _SafeDict(
        engine_root=engine_root or "（插件数据目录下的 maa 目录）",
        saved_path=saved_path or "（保存失败，拿不到路径）",
        address=str(getattr(exc, "address", "") or "（未配置）"),
        timeout_s=str(getattr(exc, "timeout_s", "") or "…"),
        load_timeout=f"{timeout_value:g}",
        state=STATE_LABEL.get(str(getattr(exc, "state", "") or ""), "未知"),
        dll_name=sanitize_maa_text(str(getattr(exc, "dll_name", "") or "MaaWin32ControlUnit.dll"), limit=64),
        title=sanitize_maa_text(str(getattr(exc, "title", "") or "明日方舟"), limit=64),
        current_mode=sanitize_maa_text(str(getattr(exc, "current_mode", "") or "adb"), limit=16),
        requested_mode=sanitize_maa_text(str(getattr(exc, "requested_mode", "") or "win32"), limit=16),
        task_type=sanitize_maa_text(str(getattr(exc, "task_type", "") or "任务"), limit=32),
        stage=sanitize_maa_text(str(getattr(exc, "stage", "") or "未知"), limit=64),
        reason=sanitize_maa_text(str(getattr(exc, "reason", "") or "未知"), limit=32),
        allowlist=" / ".join(
            sanitize_maa_text(str(x), limit=16) for x in getattr(exc, "allowlist", ())
        ) or "…",
        requested=(
            "?"
            if getattr(exc, "requested", None) is None or getattr(exc, "requested", None) == ""
            else str(getattr(exc, "requested"))
        ),
        cap=(
            "?"
            if getattr(exc, "cap", None) is None or getattr(exc, "cap", None) == ""
            else str(getattr(exc, "cap"))
        ),
        max_pending=(
            "?"
            if getattr(exc, "max_pending", None) is None or getattr(exc, "max_pending", None) == ""
            else str(getattr(exc, "max_pending"))
        ),
        expires_in_s=(
            "?"
            if getattr(exc, "expires_in_s", None) is None or getattr(exc, "expires_in_s", None) == ""
            else str(getattr(exc, "expires_in_s"))
        ),
        ttl_s=(
            "?"
            if getattr(exc, "ttl_s", None) is None or getattr(exc, "ttl_s", None) == ""
            else str(getattr(exc, "ttl_s"))
        ),
        used=(
            "?"
            if getattr(exc, "used", None) is None or getattr(exc, "used", None) == ""
            else str(getattr(exc, "used"))
        ),
    )

    parts: list[MessagePart] = []

    if isinstance(exc, EngineLayoutInvalid):
        if exc.shape == "ambiguous":
            parts.append(_text(
                "解开了，但里面有好几份同名的引擎库喵（我不知道该信哪一份，所以一份都没用）。"
            ))
            parts.append(_text(
                "把 {root_hint} 里多余的那一份删掉，只留一份，再点 arknights_engine_repair。"
                .format(root_hint=fields["engine_root"])
            ))
        else:
            missing = ", ".join(
                fold_paths(str(item)) or str(item) for item in getattr(exc, "missing", ())
            ) or "关键文件"
            parts.append(_text(f"解开了，但里面缺东西喵（缺：{missing}）。"))
            parts.append(_text(
                "换官方 Release 包重新下一次；要放的位置是 {root_hint}。".format(
                    root_hint=fields["engine_root"]
                )
            ))
        return parts

    if isinstance(exc, EngineLoadFailed):
        if "still running" in str(getattr(exc, "reason", "") or ""):
            parts.append(_text(
                "引擎还在装喵（{load_timeout} 秒没装完，杀软首扫或慢盘上很常见）。".format_map(fields)
            ))
            parts.append(_text("再等一会儿；等不下去就点 arknights_engine_repair 推它一把。"))
            return parts
        if getattr(exc, "symbol", None):
            parts.append(_text("引擎版本太老了喵，接口对不上。"))
            parts.append(_text(
                "换成受支持的 MaaCore 版本，然后**重启宿主**（同进程里已加载的库不会重新映射）。"
            ))
        else:
            parts.append(_text("引擎加载不起来喵，多半是缺了同目录的依赖库。"))
            parts.append(_text(
                "把 MAA Release 整包（连依赖一起）放进 {root_hint}，再重启宿主。".format(
                    root_hint=fields["engine_root"]
                )
            ))
        return parts

    if exc.code is ErrorCode.TASK_BUSY and (
        getattr(exc, "reason", "") in ("roguelike_running", "award_running")
        or getattr(exc, "task_type", "") in ("Award", "Roguelike")
    ):
        reason_val = str(getattr(exc, "reason", "") or "")
        task_val = str(getattr(exc, "task_type", "") or "")
        if reason_val == "roguelike_running":
            parts.append(_text("当前正在执行肉鸽投资任务，没法同时做「{task_type}」喵".format_map(fields)))
            parts.append(_text("等肉鸽投资结束，或到面板点「停止肉鸽」后再试。"))
        elif reason_val == "award_running":
            target_label = "肉鸽投资" if task_val == "Roguelike" else fields["task_type"]
            parts.append(_text(f"当前正在执行领奖任务，没法同时做「{target_label}」喵"))
            parts.append(_text("等领奖走完，或到领奖面板点「停止领奖」后再试。"))
        elif task_val == "Roguelike" and reason_val == "fight_queue_busy":
            parts.append(_text("刷关队列正在运行或排队中，暂时不能开始肉鸽投资喵"))
            parts.append(_text("等刷关结束，或先在刷关面板停止刷关后再试。"))
        elif task_val == "Award" and reason_val == "fight_queue_busy":
            parts.append(_text("刷关队列正在运行或排队中，暂时不能开始领奖喵"))
            parts.append(_text("等刷关结束，或先在刷关面板停止刷关后再试。"))
        elif task_val == "Roguelike":
            parts.append(_text("引擎正在忙，暂时不能开始肉鸽投资喵"))
            parts.append(_text("等当前任务或重连结束后再试。"))
        else:
            parts.append(_text("引擎正在忙，暂时不能开始领奖喵"))
            parts.append(_text("等当前任务或重连结束后再试。"))
        return parts

    if exc.code is ErrorCode.TASK_PARAMS_INVALID and getattr(exc, "task_type", "") == "Roguelike":
        reason_val = str(getattr(exc, "reason", "") or "")
        if reason_val == "mode_unsupported":
            parts.append(_text("肉鸽自动投资目前只支持 ADB 模式，Win32 PC 端暂不支持喵"))
            parts.append(_text("如需使用肉鸽自动投资，请切回 ADB 模式并重载插件。"))
        elif reason_val == "roguelike_option_not_allowed":
            parts.append(_text("肉鸽投资参数里有未放行的字段喵"))
            parts.append(_text("只放行主题（theme）、投资次数上限（investments_count）和两个开关，其余固定为默认。"))
        elif reason_val == "roguelike_theme_required":
            parts.append(_text("还没告诉我肉鸽主题（theme），我没法发起肉鸽投资喵"))
            parts.append(_text("请从 Phantom / Mizuki / Sami / Sarkaz / JieGarden 中明确选一个。"))
        elif reason_val == "roguelike_theme_not_allowed":
            parts.append(_text("肉鸽主题不在放行名单里喵（区分大小写）"))
            parts.append(_text("仅支持 Phantom / Mizuki / Sami / Sarkaz / JieGarden。"))
        elif reason_val == "roguelike_count_invalid":
            parts.append(_text("肉鸽投资次数上限必须是 1–100 之间的整数喵"))
            parts.append(_text("请把 investments_count 调整到 1–100 后再试。"))
        elif reason_val == "roguelike_option_not_bool":
            parts.append(_text("肉鸽投资的开关参数必须是布尔值（true / false）喵"))
            parts.append(_text("请检查 stop_when_investment_full / investment_with_more_score 后再试。"))
        elif reason_val == "decision_invalid":
            parts.append(_text("肉鸽确认卡片的操作参数不对喵"))
            parts.append(_text("请直接点击卡片或面板上的「确认」或「取消」按钮。"))
        else:
            parts.append(_text("肉鸽投资参数不对（{reason}），我没下发喵".format_map(fields)))
            parts.append(_text("确认肉鸽主题、投资上限和确认标志后再试。"))
        return parts

    if exc.code is ErrorCode.TASK_PARAMS_INVALID and getattr(exc, "task_type", "") == "Award":
        reason_val = str(getattr(exc, "reason", "") or "")
        if reason_val == "mode_unsupported":
            parts.append(_text("领奖功能目前只支持 ADB 模式，Win32 PC 端暂不支持喵"))
            parts.append(_text("如需使用自动领奖，请切回 ADB 模式并重载插件。"))
        elif reason_val == "award_option_not_allowed":
            parts.append(_text("领奖参数里有未放行的项目喵（不含限定池免费单抽 recruit）"))
            parts.append(_text("仅支持 award / mail / orundum / mining / specialaccess。"))
        elif reason_val == "award_nothing_selected":
            parts.append(_text("至少要勾选一项领奖内容才能开始喵"))
            parts.append(_text("请在 award / mail / orundum / mining / specialaccess 中至少选一项。"))
        elif reason_val == "award_option_not_bool":
            parts.append(_text("领奖选项的值必须是布尔值（true / false）喵"))
            parts.append(_text("请检查传入的勾选参数后再试。"))
        else:
            parts.append(_text("领奖参数不对（{reason}），我没下发喵".format_map(fields)))
            parts.append(_text("确认领奖选项和确认标志后再试。"))
        return parts

    if exc.code is ErrorCode.TASK_STAGE_NOT_ALLOWED and getattr(exc, "reason", "") == "runtime_mismatch":
        parts.append(_text(
            "运行中识别到关卡偏离目标（「{stage}」），已立即急停喵".format_map(fields)
        ))
        parts.append(_text("请检查游戏画面是否进错了关卡，确认无误后再重新发起。"))
        return parts

    if exc.code is ErrorCode.TASK_MEDICINE_OVER_CAP and getattr(exc, "phase", "") == "runtime":
        parts.append(_text(
            "运行中理智药消耗已达上限（已用 {used} / 上限 {cap}），已立即急停喵".format_map(fields)
        ))
        parts.append(_text("确认当前理智与药量状态后再决定是否继续；源石我一律不碰。"))
        return parts

    if exc.code is ErrorCode.TASK_CONFIRM_PENDING and getattr(exc, "task_type", "") in ("Award", "Roguelike"):
        card_kind = "肉鸽确认卡" if getattr(exc, "task_type", "") == "Roguelike" else "领奖确认卡"
        parts.append(_text(
            f"已经有一张{card_kind}在等玩家点了喵（还剩 {{expires_in_s}} 秒）".format_map(fields)
        ))
        parts.append(_text("先让玩家确认或取消那一张；不要重复发起，也不要替玩家点确认。"))
        return parts

    if exc.code is ErrorCode.TASK_CONFIRM_EXPIRED:
        expired_reason = str(getattr(exc, "reason", "") or "")
        task_val = str(getattr(exc, "task_type", "") or "Fight")
        confirm_names = {
            "Fight": ("刷关", "刷关面板", "刷关确认卡"),
            "Award": ("领奖", "领奖面板", "领奖确认卡"),
            "Roguelike": ("肉鸽投资", "肉鸽面板", "肉鸽确认卡"),
        }
        act_name, panel_name, card_name = confirm_names.get(task_val, ("刷关", "刷关面板", "刷关确认卡"))
        if expired_reason == "panel_session_changed":
            parts.append(_text(f"设备会话已切换，本次{act_name}面板提交被拦下了喵"))
            parts.append(_text(f"请先刷新{panel_name}确认当前设备，再重新提交。"))
            return parts
        if expired_reason == "session_changed":
            parts.append(_text(f"设备会话已切换，这张{card_name}已经失效了喵"))
            parts.append(_text("确认当前设备连接正常后，想做的话请让我重新发起一张。"))
            return parts
        if task_val in ("Award", "Roguelike"):
            parts.append(_text(f"这张{card_name}已经失效了喵"))
            parts.append(_text(
                f"确认卡只在 {{ttl_s}} 秒内有效、只能点一次；想{act_name}的话请让我重新发起一张。".format_map(fields)
            ))
            return parts

    if getattr(exc, "task_type", "") == "Roguelike":
        if exc.code is ErrorCode.TASK_TIMEOUT:
            kind_val = str(getattr(exc, "kind", "") or "")
            raw_to = getattr(exc, "timeout_s", None)
            mins = (
                f"{float(raw_to) / 60.0:.1f}"
                if isinstance(raw_to, (int, float)) and not isinstance(raw_to, bool) and float(raw_to) > 0
                else "多"
            )
            if kind_val == "stall":
                parts.append(_text(f"肉鸽投资卡住超过 {mins} 分钟没有进展，已让引擎停下喵"))
            else:
                parts.append(_text(f"肉鸽投资跑了 {mins} 分钟没走完，已让引擎停下喵"))
            parts.append(_text("游戏可能停在探索中途，请自己看一眼；也可能是所选主题未解锁。"))
            return parts
        if exc.code is ErrorCode.TASK_CHAIN_ERROR:
            parts.append(_text("肉鸽投资在「{stage}」这一步出错了喵".format_map(fields)))
            parts.append(_text("常见原因是该主题未解锁、游戏不在主界面，或已有未完成的探索；请检查画面。"))
            return parts
        if exc.code is ErrorCode.TASK_LINK_LOST:
            parts.append(_text("肉鸽投资长任务中途设备断连了喵"))
            parts.append(_text("游戏可能停在探索中途，请先确认画面并重连设备后再决定是否继续。"))
            return parts
        if exc.code is ErrorCode.TASK_INTERRUPTED:
            parts.append(_text("肉鸽投资长任务被中途打断了喵"))
            parts.append(_text("游戏可能停在探索中途，请先自己看一眼游戏画面。"))
            return parts
        if exc.code is ErrorCode.TASK_ENGINE_ERROR:
            parts.append(_text("肉鸽投资长任务遇到引擎内部错误喵"))
            parts.append(_text("游戏可能停在探索中途，请先确认画面，再把 arknights_status 的 state 发我。"))
            return parts

    copy = _copy_for(exc)
    main = copy.text.format_map(fields)

    if exc.code is ErrorCode.ENGINE_NOT_READY:
        progress = getattr(exc, "progress", None)
        if isinstance(progress, int) and not isinstance(progress, bool):
            main = f"{main}（引擎搬了 {progress}%）"
        elif str(getattr(exc, "state", "") or "") == "downloading":
            main = f"{main}（进度还没报上来喵，先别急着以为卡住了）"

    parts.append(_text(main))
    if copy.hint:
        parts.append(_text(copy.hint.format_map(fields)))

    if exc.code in RESOURCE_CODES:
        detail = _resource_detail(exc)
        if detail:
            parts.append(_text(detail))
        parts.append(_text(_CLIENT_SCOPE_NOTE))

    upstream = str(getattr(exc, "why", "") or "")
    if upstream:
        quoted = sanitize_maa_text(upstream)
        if quoted:
            parts.append(_text(f"「引擎原话（已消毒，仅作参考）」{quoted}"))

    return parts
