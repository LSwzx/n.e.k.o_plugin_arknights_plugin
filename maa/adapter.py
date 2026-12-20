"""把 MaaCore 的 C 线程回调桥接成 asyncio 可 ``await`` 的对象。

职责边界
--------
* 只做「线程 → 事件循环」与「call_id → Future」两件事；
* 所有超时、取消、迟到事件的处置都在本类，外部看不到线程；
* **不推进 EngineState，不出文案，不碰 ctypes**（C 调用全部经由 ``wrapper``）；
* 只读白名单的第一层守卫在本类（runtime 再防一层）；第二档「操控任务」
  （``CONTROL_TASK_SPECS``，含 ``StartUp`` / ``CloseDown`` / ``Fight`` / ``Award`` / ``Roguelike``）独立成表，与只读白名单完全隔离。

三条结构性事实（决定了本文件的形状）
------------------------------------
1. `[FACT]` 回调运行在 MaaCore 的 C++ 线程（``Assistant::msg_proc``）上，不是我们的线程，
   也不属于任何事件循环。跨线程唯一被文档化的入口是 ``loop.call_soon_threadsafe()``。
   因此 :meth:`MaaAdapter._on_thread_event` 只做「解析 → 入队 → 敲门」，
   **绝不** ``await`` / 建 Task / 碰 ``asyncio.Queue`` / ``Future.set_result``。
2. `[FACT]` ``AsyncCallInfo`` 自带 ``async_call_id``，所以按 id 精确派发；查不到的 id
   一律计 ``events_dropped_late`` 并丢弃。这条把"迟到回调覆盖上一次失败原因"
   从"靠版本号猜谁权威"变成了"结构上写不进去"。
3. `[FACT]` 连接终态的权威判据是 ``AsyncCallInfo{what:"Connect"}.details.ret``，
   不是 ``ConnectionInfo{what:"Connected"}``：``Controller::connect()`` 只有在
   ``create_controller`` 成功**并成功截过一张图**之后才返回 true，而 ``Connected``
   只是过程中的一条通知，顺序不保证。``ResolutionGot`` / ``ResolutionError`` /
   ``UuidGot`` 只记录，不参与终态判定。

分辨率三态
----------
``KNOWN``（事件给了可信 w/h）/ ``FAILED``（``ResolutionError``）/ ``UNKNOWN``（还没到）。
**绝不用 0×0 或 1280×720 填默认值**：那会让"没读到"和"真是这个尺寸"不可区分，
后续所有坐标都会错。``Resolution`` 在构造期就禁止这种填充。
"""

from __future__ import annotations

import asyncio
import enum
import json
import logging
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from .award import (
    AWARD_DEADLINE_S,
    AWARD_STALL_S,
    AwardRequest,
    build_award_params,
)
from .errors import (
    AdbAddressMissing,
    AdbConnectTimeout,
    AdbDisconnected,
    CaptureEmpty,
    CaptureFailed,
    CaptureFormatUnexpected,
    CaptureTimeout,
    EngineError,
    EngineNotReady,
    TaskBusy,
    TaskChainFailed,
    TaskEngineError,
    TaskInterrupted,
    TaskLinkLost,
    TaskMedicineOverCap,
    TaskNotAllowed,
    TaskParamsInvalid,
    TaskRejected,
    TaskSanityInsufficient,
    TaskStageNotAllowed,
    TaskTimeout,
    Win32AttachFailed,
    Win32AttachTimeout,
    Win32WindowNotFound,
)
from .fight import (
    FIGHT_DEADLINE_CAP_S,
    FIGHT_MEDICINE_CAP,
    FIGHT_RUNTIME_GUARDS,
    FIGHT_STAGE_ALLOWLIST,
    FIGHT_STALL_S,
    FightAccumulator,
    FightRequest,
    FightSummary,
    build_fight_params,
)
from .roguelike import (
    ROGUELIKE_DEADLINE_S,
    ROGUELIKE_STALL_S,
    RoguelikeRequest,
    build_roguelike_params,
)
from .wrapper import (
    PNG_SIGNATURE,
    AsstHandle,
    AsstMsg,
    AsyncCallId,
    MaaCallError,
    MaaCallStatus,
    MaaCoreWrapper,
)

logger = logging.getLogger(__name__)

__all__ = [
    "READONLY_TASK_TYPES",
    "ALLOWED_DEBUG_MODES",
    "ALLOWED_CLIENT_TYPES",
    "ControlTaskSpec",
    "CONTROL_TASK_SPECS",
    "TASK_SETTLE_GRACE_S",
    "TASK_STOP_GRACE_S",
    "TASK_STOP_PENDING_TTL_S",
    "TASK_STALL_POLL_S",
    "TaskPhase",
    "TaskEvent",
    "TaskResult",
    "FightRequest",
    "FightSummary",
    "AwardRequest",
    "RoguelikeRequest",
    "ResolutionStatus",
    "LinkState",
    "Resolution",
    "DeviceProfile",
    "MaaEvent",
    "EventHandler",
    "UNSUBSCRIBE",
    "AdapterStats",
    "MaaAdapter",
]

READONLY_TASK_TYPES: Final[frozenset[str]] = frozenset({
    "Screencap", "OperBox", "Depot", "Debug",
})
"""只读白名单：**唯一**定义处。runtime 从这里 import（adapter 不 import runtime，故无环）。

放 adapter 而不是 runtime 的理由：adapter 是唯一真正发号的地方（``AsstAppendTask``
的调用点），白名单贴着调用点最不容易漂移；runtime 再 import 一次做第二层防御。

**``Recruit`` 不在这里**：``Recruit`` 任务的参数可触发游戏内确认动作，属于"能改行为"
的一类，按"初版绝不执行写操作"的硬要求，**拒绝是唯一安全默认**（W26 也把它列在写任务表里）。
待主理人/安全侧定稿后再决定是否放回。
"""

ALLOWED_DEBUG_MODES: Final[frozenset[str]] = frozenset({"ocr"})
"""``Debug`` 任务只允许 OCR 模式。其它 mode 可能触发游戏内交互，必须拒。"""

# --- 第二档：操控试金石（独立成表，与 READONLY_TASK_TYPES 完全隔离） ---
ALLOWED_CLIENT_TYPES: Final[frozenset[str]] = frozenset({"Official"})
"""与 ``runtime.SUPPORTED_CLIENT_SCOPE="cn-official"`` 对齐。"""


@dataclass(frozen=True, slots=True)
class ControlTaskSpec:
    """操控任务规格：参数与超时硬编码，调用方不得覆盖。"""

    task_type: str
    risk: str                              # "low" | "disruptive" | "consumes_sanity" | "claims_rewards" | "long_running"
    deadline_s: float                      # 整轮硬上限
    stall_s: float                         # 连续无任务事件多久算卡死
    fixed_params: Mapping[str, Any]        # 写死的参数，调用方不能覆盖
    adb_only: bool = False
    needs_confirm: bool = False
    params_kind: str = ""                  # "" | "fight" | "award" | "roguelike"
    forward_client_type: bool = True


CONTROL_TASK_SPECS: Final[Mapping[str, ControlTaskSpec]] = {
    "StartUp": ControlTaskSpec(
        "StartUp",
        "low",
        90.0,
        45.0,
        {"enable": True, "start_game_enabled": False},
    ),
    "CloseDown": ControlTaskSpec(
        "CloseDown",
        "disruptive",
        30.0,
        20.0,
        {"enable": True},
        adb_only=True,
        needs_confirm=True,
    ),
    "Fight": ControlTaskSpec(
        "Fight",
        "consumes_sanity",
        FIGHT_DEADLINE_CAP_S,
        FIGHT_STALL_S,
        {},
        adb_only=True,
        needs_confirm=True,
        params_kind="fight",
        forward_client_type=False,
    ),
    "Award": ControlTaskSpec(
        "Award",
        "claims_rewards",
        AWARD_DEADLINE_S,
        AWARD_STALL_S,
        {},
        adb_only=True,
        needs_confirm=True,
        params_kind="award",
        forward_client_type=False,
    ),
    "Roguelike": ControlTaskSpec(
        "Roguelike",
        "long_running",
        ROGUELIKE_DEADLINE_S,
        ROGUELIKE_STALL_S,
        {},
        adb_only=True,
        needs_confirm=True,
        params_kind="roguelike",
        forward_client_type=False,
    ),
}
TASK_SETTLE_GRACE_S: Final[float] = 2.0      # 终态后等 AllTasksCompleted 的最长时间
TASK_IDLE_GRACE_S: Final[float] = 1.5        # AllTasksCompleted 后等 AsstRunning 归零的最长时间
TASK_IDLE_POLL_S: Final[float] = 0.05        # 轮询 AsstRunning 归零的间隔
TASK_STOP_GRACE_S: Final[float] = 3.0        # AsstStop 后等 TaskChainStopped 的最长时间
TASK_STOP_PENDING_TTL_S: Final[float] = 30.0
TASK_STALL_POLL_S: Final[float] = 1.0
_STAGE_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_@.\-]{1,64}")
_CONN_WHATS: Final[frozenset[str]] = frozenset({
    "Connected",
    "Reconnected",
    "Reconnecting",
    "Disconnect",
    "UuidGot",
    "ResolutionGot",
    "ResolutionError",
    "ScreencapFailed",
    "TouchModeNotAvailable",
    "ConnectFailed",
})


class TaskPhase(enum.Enum):
    """插件侧任务生命周期阶段。"""

    QUEUED = "queued"
    STARTED = "started"
    SUBTASK = "subtask"
    PROGRESS = "progress"
    RECONNECTING = "reconnecting"
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPING = "stopping"
    STOPPED = "stopped"
    LINK_LOST = "link_lost"
    ALL_DONE = "all_done"


@dataclass(frozen=True, slots=True)
class TaskEvent:
    """回传给 ``on_status`` 的结构化任务状态事件（不含 MAA 自由原文）。"""

    run_id: str
    task_type: str
    task_id: int
    phase: TaskPhase
    stage: str
    elapsed_s: float
    msg: int
    detail: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class TaskResult:
    """一次操控任务的成功/主动停止结果（失败统一抛 ``task.*`` 异常）。"""

    run_id: str
    task_type: str
    task_id: int
    status: str                            # "succeeded" | "stopped"
    stage: str
    elapsed_s: float
    events: int
    all_completed_seen: bool
    stop_confirmed: bool | None
    fight: FightSummary | None = None


@dataclass(slots=True)
class _TaskRun:
    """仅 adapter 内部使用的在飞任务上下文。"""

    run_id: str
    task_type: str
    spec: ControlTaskSpec
    on_status: Callable[[TaskEvent], None] | None
    started_at: float
    last_event_at: float
    future: asyncio.Future[tuple[str, Mapping[str, Any]]]
    stopped_evt: asyncio.Event
    all_done_evt: asyncio.Event
    task_id: int = 0
    stage: str = ""
    events: int = 0
    stop_requested: bool = False
    all_completed_seen: bool = False
    gate_held: bool = False
    fight: FightAccumulator | None = None
    guard_reason: str = ""

STATE_ABSENT: Final[str] = "absent"
"""``EngineState`` 七态之一（adapter 不能 import runtime：runtime 会 import adapter，成环）。

`EngineNotReady.state` 只允许七态字面量：``absent / downloading / verified / unpacked /
loaded / ready / failed``。这里的值与 ``EngineState.ABSENT.value`` 必须相等，
由 X 组的元用例守（两处都是全小写，任何大小写漂移都会被断言抓住）。"""

EventHandler = Callable[["MaaEvent"], None]
"""在事件循环线程上被调用；实现方禁止阻塞。"""

UNSUBSCRIBE = Callable[[], None]

_MAX_INBOX = 4096
"""回调缓冲上界。满了丢最旧的（不入业务判断，只保证内存有界）。"""


class _ResolutionInvariantError(AssertionError, ValueError):
    """``Resolution`` 构造期不变量的违反。

    同时继承 ``AssertionError`` 与 ``ValueError``：架构 §3.3 写的是"违反即 ValueError"，
    测试计划 A05 要求"必须 AssertionError"。两个都是"构造期不变量"的合法表达，
    这里用双继承让**两种断言写法都能接住**，而不是让文档与用例二选一。
    """


class LinkState(enum.Enum):
    """链路四态。来自 ``ConnectionInfo`` 事件，**只描述链路，不判定连接成败**。

    为什么要单独一个状态：连接成功的终态判据只有 ``AsyncCallInfo{Connect}.ret``
    一条路，但**断线不是"一次调用失败"，而是"链路没了"**。
    没有这个状态，一次 ``Disconnect`` 之后唯一的反应是继续干等 ``connect_timeout``
    （默认 10s）或 ``capture_timeout``（8s），用户看到的是"卡住"。

    四态对应 MAA 的 ``what``：

    | LinkState | 事件 | 含义 |
    |---|---|---|
    | ``CONNECTED`` | ``Connected`` / ``Reconnected`` / ``UuidGot`` | 链路在 |
    | ``RECONNECTING`` | ``Reconnecting`` | MAA 正在自己重连，**此时不要重发 Connect** |
    | ``DISCONNECTED`` | ``Disconnect`` | 链路已断，挂起的调用必须**立刻**失败 |
    | ``UNKNOWN`` | 会话重置 / 事件未到 | 不是失败，只是没有事实 |
    """

    UNKNOWN = "unknown"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    DISCONNECTED = "disconnected"


class ResolutionStatus(enum.Enum):
    """分辨率**只有三种**状态，没有第四种。

    旧实现用默认 1280×720 兜底，导致"没读到分辨率"和"分辨率真是 1280×720"不可区分，
    状态页显示"已获取"而后续坐标全错。三态让"不知道"变成一个**能说出来**的值。
    """

    KNOWN = "known"      # 收到 ResolutionGot，w/h 可信
    FAILED = "failed"    # 收到 ResolutionError（MAA 此时给 width=height=0）
    UNKNOWN = "unknown"  # 事件还没到（不是失败，只是没到）


@dataclass(frozen=True, slots=True)
class Resolution:
    """分辨率快照。构造期校验，非法组合**写不出来**。

    不变量：
      * ``status is KNOWN`` ⇒ ``width``/``height`` 均为正整数；
      * ``status is not KNOWN`` ⇒ ``width is height is None``（**禁止**用 0 或默认值占位）。
    """

    status: ResolutionStatus
    width: int | None = None
    height: int | None = None
    reason: str = ""

    def __post_init__(self) -> None:
        if self.status is ResolutionStatus.KNOWN:
            if not (_is_positive_int(self.width) and _is_positive_int(self.height)):
                raise _ResolutionInvariantError(
                    f"KNOWN resolution requires positive width/height, got {self.width!r}x{self.height!r}"
                )
        elif self.width is not None or self.height is not None:
            raise _ResolutionInvariantError(
                f"{self.status.value} resolution must not carry width/height, got {self.width!r}x{self.height!r}"
            )


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


@dataclass(frozen=True, slots=True)
class DeviceProfile:
    """一次连接的结果。

    ``resolution`` 是三态（绝不用默认值填）；``reason`` 只在失败时有意义；
    ``call_id`` 用来在日志里对上"哪一次 Connect"。
    """

    connected: bool
    uuid: str
    resolution: Resolution
    reason: str = ""
    call_id: int = 0


@dataclass(frozen=True, slots=True)
class MaaEvent:
    """一条已解析的回调事件。``details`` 是内层 ``details`` 对象（可能为空）。"""

    msg: int
    what: str | None
    async_call_id: int | None
    details: Mapping[str, Any]
    uuid: str | None
    raw: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class AdapterStats:
    events_received: int
    events_dropped_late: int      # 迟到的、call_id 已不在挂起表的
    events_dropped_broken: int    # JSON 解析失败/非 dict/无载荷
    pending_calls: int
    loop_binds: int
    resolution_events: int        # ResolutionGot + ResolutionError 合计


@dataclass(slots=True)
class _CallSlot:
    call_id: AsyncCallId
    what: str
    future: asyncio.Future[Mapping[str, Any]]
    deadline: float
    abandoned: bool = False


class MaaAdapter:
    """把 MaaCore 的 C 线程回调桥接成 asyncio 可 await 的对象。

    Args:
        wrapper: 纯 ctypes 绑定层（本类不直接碰 ``ctypes``）。
        handle: ``create_instance()`` 得到的实例句柄；0 表示还没起来。
        connect_timeout: 等 ``AsyncCallInfo(Connect)`` 的上限（秒）。
        capture_timeout: 等 ``AsyncCallInfo(Screencap)`` 的上限（秒）。
        resolution_grace: 连接成功后，额外等分辨率事件的宽限（秒）；等不到就用 ``UNKNOWN``。
        max_pending_calls: 同时挂起的 async call 上限，超过即拒绝（不排队）。
    """

    def __init__(
        self,
        *,
        wrapper: MaaCoreWrapper,
        handle: AsstHandle,
        connect_timeout: float,
        capture_timeout: float,
        resolution_grace: float,
        max_pending_calls: int = 32,
    ) -> None:
        self._wrapper = wrapper
        self._handle = int(handle or 0)
        self._closed = False
        self._connect_timeout = float(connect_timeout)
        self._capture_timeout = float(capture_timeout)
        self._resolution_grace = float(resolution_grace)
        self._max_pending_calls = int(max_pending_calls)

        self._lock = threading.Lock()
        self._inbox: deque[MaaEvent] = deque(maxlen=_MAX_INBOX)
        self._pending: dict[AsyncCallId, _CallSlot] = {}
        self._handlers: list[EventHandler] = []

        self._loop: asyncio.AbstractEventLoop | None = None
        self._resolution_event: asyncio.Event | None = None

        self._resolution = Resolution(ResolutionStatus.UNKNOWN)
        self._uuid = ""
        self._connect_failed_why = ""
        self._address = ""
        self._adb_path = ""
        # 链路状态：由 ConnectionInfo 事件推进，**只作事实记录**。
        # 它不参与"连接成功与否"的终态判定（那只有 AsyncCallInfo.ret 一条路），
        # 但它是"断线了要不要继续干等超时"的唯一依据。
        self._link = LinkState.UNKNOWN
        self._link_reason = ""

        self._dispatch_errors = 0
        self._events_received = 0
        self._dropped_late = 0
        self._dropped_broken = 0
        self._loop_binds = 0
        self._resolution_events = 0

        # 最近一次由**本次调用**记录下来的失败。只读快照；迟到事件永远到不了这里
        # （它们在 _dispatch 里按 call_id 就被丢弃了）。
        self._last_error: EngineError | None = None
        self._error_seq = 0

        # --- 操控任务单飞状态（threading.Lock 免疫宿主多代一次性事件循环） ---
        self._run: _TaskRun | None = None
        self._run_gate = threading.Lock()
        self._stop_pending_run_id = ""
        self._stop_pending_task_id = 0
        self._stop_pending_until = 0.0
        self._last_task: TaskResult | None = None
        self._task_events_foreign = 0

    # --- 生命周期 ---
    def bind_loop(self) -> asyncio.AbstractEventLoop:
        """绑定/重绑当前事件循环。每个公开 async 方法的**第一条语句**都调用它。

        重绑规则：若 ``asyncio.get_running_loop()`` 与缓存 loop 不同，则换绑并递增
        ``stats.loop_binds``；**已挂起的 Future 不迁移**（跨 loop 的 Future 不可用），
        其 ``_CallSlot.abandoned`` 置 True，并尽力把 ``AdbDisconnected`` 送到旧等待者。
        """
        loop = asyncio.get_running_loop()
        if self._loop is loop:
            self._drain_pending_inbox(loop)
            return loop

        previous, self._loop = self._loop, loop
        self._loop_binds += 1
        self._resolution_event = asyncio.Event()
        if self._resolution.status is not ResolutionStatus.UNKNOWN:
            self._resolution_event.set()
        if previous is not None:
            self._abandon_pending(previous)
        self._drain_pending_inbox(loop)
        return loop

    def _drain_pending_inbox(self, loop: asyncio.AbstractEventLoop) -> None:
        """若 C 线程在 loop 未绑定期间攒了事件，补一次敲门（不丢数据）。"""
        with self._lock:
            has_events = bool(self._inbox)
        if has_events:
            loop.call_soon(self._dispatch)

    def _abandon_pending(self, previous: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            slots = list(self._pending.values())
            self._pending.clear()
        for slot in slots:
            slot.abandoned = True
            if slot.future.done():
                continue
            try:
                slot.future.set_exception(
                    AdbDisconnected(
                        address=self._address, why="event loop rebound", adb_path=self._adb_path
                    )
                )
            except RuntimeError:
                # 旧 loop 已关闭：连 call_soon 都进不去，只能取消，等超时兜底。
                slot.future.cancel()
        run = self._run
        if run is not None:
            self._stop_quiet()
            self._mark_stop_pending(run)
            if not run.future.done():
                try:
                    run.future.cancel()
                except RuntimeError:
                    pass
            self._release_run(run)

    def on_event(self, handler: EventHandler) -> UNSUBSCRIBE:
        """订阅全部事件（供 runtime 观察 InternalError / InitFailed / Destroyed）。"""
        with self._lock:
            self._handlers.append(handler)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._handlers.remove(handler)
                except ValueError:
                    pass

        return unsubscribe

    async def aclose(self) -> None:
        """先吊销本地句柄并标 closed，再取消全部挂起 Future、清空队列。

        **不**调 ``AsstDestroy``（那是 runtime 的事），但必须在唤醒等待者之前撤销
        ``self._handle``，防止被取消的 ``run_task`` 协程在 ``runtime.destroy()``
        销毁原生句柄的同时并发调用 ``AsstStop``。
        """
        with self._lock:
            self._closed = True
            self._handle = 0
            self._stop_pending_run_id = ""
            self._stop_pending_task_id = 0
            self._stop_pending_until = 0.0
            slots = list(self._pending.values())
            self._pending.clear()
            self._inbox.clear()
            self._handlers.clear()
        for slot in slots:
            slot.abandoned = True
            if not slot.future.done():
                slot.future.cancel()
        run = self._run
        if run is not None and not run.future.done():
            try:
                run.future.cancel()
            except RuntimeError:
                pass

    # --- 连接 ---
    async def connect(
        self,
        *,
        address: str,
        adb_path: str,
        config: str = "General",
    ) -> DeviceProfile:
        """发起异步连接并等待**终态**。

        判据顺序（刻意如此）：

          1. ``address.strip() == ""`` → 立刻抛 ``AdbAddressMissing``（**不发任何 C 调用**）；
          2. 句柄为 0 → ``EngineNotReady``（没实例就没得连，不是"连不上"）；
          3. ``wrapper.async_connect(...)`` 返回 0 → ``AdbDisconnected``；
          4. 等 ``AsyncCallInfo{what:"Connect", async_call_id==id}``：
             ``details.ret is True`` → 连接成功（**终态判据**）；
             ``details.ret is False`` → ``AdbDisconnected(why=<error>)``；
          5. 超 ``connect_timeout`` 未见 AsyncCallInfo → **复查一次**：
             ``ConnectionInfo{Connected}`` 到过（``link_state is CONNECTED``）**且**
             ``AsstConnected`` 为真 → 视为已连上（``reason`` 留痕、分辨率可能
             ``UNKNOWN``）；否则 ``AdbConnectTimeout``。为什么要有这一步：超时把 slot
             摘掉之后，迟到的回执按 ``dropped_late`` 丢弃，没有第二次机会纠正判断；
          6. 成功后再在 ``resolution_grace`` 内等分辨率事件，结果填进 ``DeviceProfile``：
             ``ResolutionGot`` → ``KNOWN``；``ResolutionError`` → ``FAILED``；
             两个都没来 → ``UNKNOWN``。**三种都不是连接失败**，绝不因此 raise。

        ``[FACT]`` ``AsyncCallInfo(Connect).ret == True`` 只证明"连上且首次截图成功"，
        **不证明分辨率已回填** —— 没有任何 C API 能读 ``get_scale_size()``，
        所以除了事件没有第二条获取途径；本方法也不把 ret 当分辨率来源。

        Raises:
            AdbAddressMissing, AdbDisconnected, AdbConnectTimeout, EngineNotReady
        """
        self.bind_loop()
        text = (address or "").strip()
        if not text:
            raise self._fault(AdbAddressMissing())
        if not self._handle:
            raise self._fault(EngineNotReady(state=STATE_ABSENT, required=("handle",)))

        self._address = text
        self._adb_path = adb_path
        self._reset_session()

        try:
            call_id = self._wrapper.async_connect(
                self._handle, adb_path=adb_path, address=text, config=config
            )
        except MaaCallError as exc:
            raise self._fault(self._translate(exc, call_id=0)) from exc

        slot = self._register(call_id, "Connect", self._connect_timeout)
        try:
            details = await self._await_call(
                slot,
                on_timeout=lambda: AdbConnectTimeout(
                    address=text, timeout_s=self._connect_timeout, adb_path=adb_path
                ),
            )
        except AdbConnectTimeout:
            # 超时**不等于没连上**。`AsyncCallInfo(Connect)` 只是"回执"，MaaCore 的
            # connect 线程（adb server 冷启动 / 首次握手）可能已经把 controller 建好了，
            # 只是这条回执晚到。而 `_await_call` 超时会把 slot 摘掉（`abandoned=True`），
            # 迟到的回执按 `dropped_late` 丢弃 —— 也就是说**事后没有任何事件能纠正我们**，
            # 唯一能问的是 `AsstConnected` 这个不依赖回调的探针（同 `is_healthy`，
            # 见其 docstring：`Assistant::connected()`，权威且同步）。
            #
            # **两个证据都要**（不是只信探针）：
            #   * `AsstConnected` 为真 ⇒ controller 已建好；
            #   * `ConnectionInfo{what:"Connected"}` 到过（`link_state is CONNECTED`）
            #     ⇒ 这条通知是**本次会话**发的（`_reset_session()` 每次 Connect 都把它
            #     清回 UNKNOWN，所以上一轮连过也不会留下假的 CONNECTED）。
            # 只凭探针会误判：`AsstConnected` 是**同步状态**，无法区分"这次刚连上"与
            # "controller 早就在、这次 Connect 其实失败了"；把一条链路通知拉进判据，
            # 假阳性面就没了。反过来，两条都齐了还不认，就变成"宁可让用户手点重连"，
            # 那是本方法要消除的体验。
            #
            # 为什么不干脆把超时加到 30s：那会把"端口填错"这种最常见失败也变成半分钟
            # 黑屏，而它救不了"回执晚但 controller 已好"以外的任何情况。
            if self._link is not LinkState.CONNECTED or not self.is_healthy():
                raise
            logger.warning(
                "AsyncCallInfo(Connect) timed out after %.1fs but the link is CONNECTED "
                "and AsstConnected is true; treating as connected "
                "(resolution may stay unknown)",
                self._connect_timeout,
            )
            # 超时已经被 `on_timeout` 里的 `_fault()` 记进 last_error。既然连上了，
            # 这条记录就是错的：留着它会出现 "state=ready + error_code=adb_connect_timeout"
            # 的自相矛盾快照（status 的 error 字段来自 runtime，adapter 的这条是诊断面）。
            self._last_error = None
            resolution = await self._await_resolution(self._resolution_grace)
            return DeviceProfile(
                connected=True,
                uuid=self._uuid,
                resolution=resolution,
                # `reason` 只对失败有意义，这里用它留痕"这次是复查救回来的"，
                # 绝不把 `AsstConnected` 当成 `ret=True` 那种"连上且首次截图成功"。
                reason="connected but AsyncCallInfo(Connect) timed out",
                call_id=call_id,
            )

        if details.get("ret") is not True:
            why = self._failure_reason(details)
            raise self._fault(AdbDisconnected(address=text, why=why, adb_path=adb_path))

        resolution = await self._await_resolution(self._resolution_grace)
        return DeviceProfile(
            connected=True,
            uuid=self._uuid,
            resolution=resolution,
            reason="",
            call_id=call_id,
        )

    async def attach_window(
        self,
        *,
        hwnd: int,
        title: str,
        screencap_method: int,
        mouse_method: int,
        keyboard_method: int,
    ) -> DeviceProfile:
        """通过 ``AsstAsyncAttachWindow`` 附着到 Windows PC 端游戏窗口。

        与 :meth:`connect` 对称：以 ``AsyncCallInfo(AttachWindow).details.ret`` 为权威终态，
        超时后做一次 ``CONNECTED`` + ``AsstConnected`` 联合复查，绝不缓存句柄。
        """
        self.bind_loop()
        if not self._handle:
            raise self._fault(EngineNotReady(state=STATE_ABSENT, required=("loaded", "ready")))
        if not hwnd or int(hwnd) <= 0:
            raise self._fault(Win32WindowNotFound(title=title, hwnd=0))

        self._reset_session()
        self._address = f"win32:{title}"
        self._adb_path = ""

        try:
            call_id = self._wrapper.async_attach_window(
                self._handle,
                hwnd=int(hwnd),
                screencap_method=int(screencap_method),
                mouse_method=int(mouse_method),
                keyboard_method=int(keyboard_method),
            )
        except MaaCallError as exc:
            raise self._fault(
                Win32AttachFailed(title=title, hwnd=int(hwnd), why=str(exc))
            ) from exc

        slot = self._register(call_id, "AttachWindow", self._connect_timeout)
        try:
            details = await self._await_call(
                slot,
                on_timeout=lambda: Win32AttachTimeout(
                    title=title, timeout_s=self._connect_timeout, hwnd=int(hwnd)
                ),
            )
        except Win32AttachTimeout:
            if self._link is not LinkState.CONNECTED or not self.is_healthy():
                raise
            logger.warning(
                "AsyncCallInfo(AttachWindow) timed out after %.1fs but the link is CONNECTED "
                "and AsstConnected is true; treating as attached",
                self._connect_timeout,
            )
            self._last_error = None
            resolution = await self._await_resolution(self._resolution_grace)
            return DeviceProfile(
                connected=True,
                uuid=self._uuid,
                resolution=resolution,
                reason="attached but AsyncCallInfo(AttachWindow) timed out",
                call_id=call_id,
            )

        if details.get("ret") is not True:
            why = self._failure_reason(details)
            raise self._fault(Win32AttachFailed(title=title, hwnd=int(hwnd), why=why))

        resolution = await self._await_resolution(self._resolution_grace)
        return DeviceProfile(
            connected=True,
            uuid=self._uuid,
            resolution=resolution,
            reason="",
            call_id=call_id,
        )

    def _reset_session(self) -> None:
        """每次 Connect 都是新会话：分辨率/uuid/失败原因/链路状态都必须从头来。"""
        self._resolution = Resolution(ResolutionStatus.UNKNOWN)
        self._uuid = ""
        self._connect_failed_why = ""
        self._link = LinkState.UNKNOWN
        self._link_reason = ""
        self._resolution_event = asyncio.Event()

    def _fail_pending_calls(self, whats: tuple[str, ...], reason: str) -> int:
        """把 ``what`` 命中且仍在等的调用**立刻**置为失败，返回条数。

        为什么"置失败"而不是"取消 Future"：取消会让调用方拿到
        ``CancelledError``，那是"被外部打断"的语义；断线的语义是"这次调用输了"，
        必须与"真的 ret=False"走同一条错误分支（``AdbDisconnected`` / ``CaptureFailed``），
        否则用户会在服务层看到两种不同的失败，而它们其实是同一件事。

        注入的 payload 刻意与 MAA 自己发的 ``AsyncCallInfo`` 同形
        （``{"ret": False, "error": ..., "cost": None}``），这样下游一行分支都不用改。
        """
        with self._lock:
            victims = [cid for cid, slot in self._pending.items() if slot.what in whats]
            slots = [self._pending.pop(cid) for cid in victims]
        failed = 0
        for slot in slots:
            if slot.abandoned or slot.future.done():
                continue
            slot.future.set_result({"ret": False, "error": reason, "cost": None})
            failed += 1
        if failed:
            logger.debug("failed %d pending call(s) early: %s", failed, reason)
        return failed

    async def wait_resolution(self, *, timeout: float) -> Resolution:
        """等待分辨率落定。

        返回三态；**超时返回 ``Resolution(UNKNOWN)``，不抛错** —— "没读到分辨率"
        是事实，不是异常。若已有 ``FAILED`` 记录则直接返回它，不重复等。
        """
        self.bind_loop()
        return await self._await_resolution(timeout)

    def resolution(self) -> Resolution:
        """同步读当前分辨率快照（不等待）。供 ``runtime.health()`` 用。"""
        return self._resolution

    @property
    def link_state(self) -> LinkState:
        """链路四态快照（``Disconnect`` 之后立刻是 ``DISCONNECTED``，不等超时）。"""
        return self._link

    @property
    def link_reason(self) -> str:
        """最近一次链路事件的原因原文（上游机器值，**给用户前必须消毒**）。"""
        return self._link_reason

    # --- 捕获 ---
    async def capture(self) -> bytes:
        """完整一次截图：发号 → 等 AsyncCallInfo(Screencap) → ``AsstGetImage`` → 校验魔数。

        返回 **PNG 原样字节**；不做任何二次编码。

        Raises:
            EngineNotReady: 句柄为空（实例没起来）。
            AdbDisconnected: ``async_screencap`` 返回 InvalidId(0)。
            CaptureTimeout: 超过 ``capture_timeout`` 未见 AsyncCallInfo。
            CaptureFailed: ``AsyncCallInfo.ret != True``，或拿图时缓冲不足/被拒。
            CaptureEmpty: ``AsstGetImage`` 返回 0（`[INFERENCE]` 等价于未连接）。
            CaptureFormatUnexpected: 首 8 字节不是 PNG 签名（**绝不兜底重编码**）。
        """
        self.bind_loop()
        call_id = await self._trigger_screencap()
        return self._fetch_image(call_id)

    async def screencap_only(self) -> None:
        """只触发截图、不取图（供"预热/探活"用，避免多一次 imencode）。

        仍然等 ``AsyncCallInfo(Screencap)``：不等就会留下一个无人认领的
        ``async_call_id``，被 ``_dispatch`` 记成"迟到事件"，把真实统计污染成噪声。
        """
        self.bind_loop()
        await self._trigger_screencap()

    async def _trigger_screencap(self) -> AsyncCallId:
        if not self._handle:
            raise self._fault(EngineNotReady(state=STATE_ABSENT, required=("handle",)))
        try:
            call_id = self._wrapper.async_screencap(self._handle)
        except MaaCallError as exc:
            raise self._fault(self._translate(exc, call_id=0)) from exc

        slot = self._register(call_id, "Screencap", self._capture_timeout)
        details = await self._await_call(
            slot,
            on_timeout=lambda: CaptureTimeout(
                timeout_s=self._capture_timeout, address=self._address, call_id=call_id
            ),
        )
        if details.get("ret") is not True:
            cost = details.get("cost")
            raise self._fault(
                CaptureFailed(
                    call_id=call_id,
                    ret=False,
                    cost_ms=float(cost) if isinstance(cost, (int, float)) else None,
                )
            )
        return call_id

    def _fetch_image(self, call_id: AsyncCallId) -> bytes:
        try:
            data = self._wrapper.get_image(self._handle)
        except MaaCallError as exc:
            raise self._fault(self._translate(exc, call_id=call_id)) from exc
        if len(data) < len(PNG_SIGNATURE) or not data.startswith(PNG_SIGNATURE):
            # 原始字节必须随异常带出：service 负责落盘（adapter 不做文件 I/O）。
            # 为什么不在这里落盘：本类没有 cache_dir，加参数就是改 §3.3 的构造契约。
            raise self._fault(
                CaptureFormatUnexpected(magic=data[:8], length=len(data), payload=data)
            )
        return data

    # --- 任务发号（只读白名单第一层，**先校验后触碰 wrapper**） ---
    async def append_readonly_task(self, task_type: str, *, mode: str | None = None) -> int:
        """追加一个只读任务并返回 task id（``0`` 表示 C 侧拒绝）。

        守卫必须在**任何 wrapper 调用之前**：写任务（``Fight`` / ``Infrast`` /
        ``Recruit`` / ``Mall`` / ``Award`` / ``Roguelike`` / ``Copilot`` …）一律
        ``TaskNotAllowed``；``Debug`` 只放行 ``mode="ocr"``。这条是本项目唯一
        "错了会越过安全边界"的地方，所以拒绝时 fake lib 的调用计数必须仍是 0。

        本方法**只 append、不 start**：启动时机属于调用方（真跑起来之前还要过
        runtime 的第二层白名单）。
        """
        self.bind_loop()
        # ⚠️ 下面是安全边界：不得下移到 wrapper 或"先 append 再检查"。
        allowlist = tuple(sorted(READONLY_TASK_TYPES))
        if task_type not in READONLY_TASK_TYPES:
            raise self._fault(TaskNotAllowed(task_type=task_type, allowlist=allowlist))
        if task_type == "Debug" and mode not in ALLOWED_DEBUG_MODES:
            raise self._fault(TaskNotAllowed(task_type=task_type, allowlist=allowlist))
        if not self._handle:
            raise self._fault(EngineNotReady(state=STATE_ABSENT, required=("handle",)))

        params = json.dumps({"mode": mode}) if task_type == "Debug" else "{}"
        return self._wrapper.append_task(self._handle, task_type, params)

    # --- 第二档：操控试金石任务（先预检、先登记、再发号） ---
    @property
    def task_active(self) -> bool:
        """当前是否有操控任务在飞。"""
        return self._run is not None

    @property
    def task_stop_pending(self) -> bool:
        """是否仍处于未确认停止的锁窗内（或锁窗到期但原生任务仍在运行）。"""
        if self._closed or not self._stop_pending_run_id:
            return False
        if time.monotonic() < self._stop_pending_until:
            return True
        if self._handle:
            try:
                if self._wrapper.is_running(self._handle) is True:
                    return True
            except MaaCallError:
                pass
        self._stop_pending_run_id = ""
        self._stop_pending_task_id = 0
        self._stop_pending_until = 0.0
        return False

    @property
    def task_busy(self) -> bool:
        """任务在飞或处于未确认停止锁窗时返回 ``True``（供 runtime 互斥 capture/connect）。"""
        return self._run is not None or self.task_stop_pending

    def task_snapshot(self) -> dict[str, Any]:
        """操控任务诊断快照（闭集标量，不含 MAA 原文或本地路径）。"""
        run = self._run
        stop_pending = self.task_stop_pending
        last = self._last_task
        last_dict: dict[str, Any] | None = None
        if last is not None:
            last_dict = {
                "run_id": last.run_id,
                "task_type": last.task_type,
                "task_id": last.task_id,
                "status": last.status,
                "stage": last.stage,
                "elapsed_s": round(last.elapsed_s, 3),
                "events": last.events,
                "all_completed_seen": last.all_completed_seen,
                "stop_confirmed": last.stop_confirmed,
            }
            if last.fight is not None:
                last_dict["fight"] = {
                    "battles_done": last.fight.battles_done,
                    "medicine_used": last.fight.medicine_used,
                    "stop_reason": last.fight.stop_reason,
                }
        elapsed = 0.0
        if run is not None and self._loop is not None:
            try:
                elapsed = max(0.0, self._loop.time() - run.started_at)
            except Exception:  # noqa: BLE001
                elapsed = 0.0
        return {
            "active": run is not None,
            "run_id": run.run_id if run is not None else "",
            "task_type": run.task_type if run is not None else "",
            "task_id": run.task_id if run is not None else 0,
            "stage": run.stage if run is not None else "",
            "elapsed_s": round(elapsed, 3),
            "events": run.events if run is not None else 0,
            "stop_pending": stop_pending,
            "fight": run.fight.snapshot() if (run is not None and run.fight is not None) else None,
            "last": last_dict,
        }

    def _validate_control_task(
        self,
        task_type: str,
        client_type: str,
        confirm: bool,
        mode: str,
        *,
        fight: FightRequest | None = None,
        award: AwardRequest | None = None,
        roguelike: RoguelikeRequest | None = None,
    ) -> ControlTaskSpec:
        """P3 白名单与参数预检（0 次 C 调用）。"""
        spec = CONTROL_TASK_SPECS.get(task_type)
        if spec is None:
            raise self._fault(
                TaskNotAllowed(task_type=task_type, allowlist=sorted(CONTROL_TASK_SPECS))
            )
        if client_type not in ALLOWED_CLIENT_TYPES:
            raise self._fault(
                TaskParamsInvalid(task_type=task_type, reason="bad_client_type")
            )
        if spec.needs_confirm and not confirm:
            raise self._fault(
                TaskParamsInvalid(task_type=task_type, reason="confirm_required")
            )
        if spec.adb_only and str(mode or "adb").strip().lower() == "win32":
            raise self._fault(
                TaskParamsInvalid(task_type=task_type, reason="mode_unsupported")
            )
        if spec.params_kind == "fight":
            if not isinstance(fight, FightRequest):
                raise self._fault(
                    TaskParamsInvalid(task_type=task_type, reason="fight_params_required")
                )
            try:
                FightRequest.parse(
                    fight.stage,
                    fight.times,
                    fight.medicine,
                    task_type=task_type,
                )
            except EngineError as exc:
                raise self._fault(exc) from None
        elif fight is not None:
            raise self._fault(
                TaskParamsInvalid(task_type=task_type, reason="unexpected_fight_params")
            )
        if spec.params_kind == "award":
            if not isinstance(award, AwardRequest):
                raise self._fault(
                    TaskParamsInvalid(task_type=task_type, reason="award_params_required")
                )
            try:
                AwardRequest.parse(
                    {k: True for k in award.options},
                    task_type=task_type,
                )
            except EngineError as exc:
                raise self._fault(exc) from None
        elif award is not None:
            raise self._fault(
                TaskParamsInvalid(task_type=task_type, reason="unexpected_award_params")
            )
        if spec.params_kind == "roguelike":
            if not isinstance(roguelike, RoguelikeRequest):
                raise self._fault(
                    TaskParamsInvalid(task_type=task_type, reason="roguelike_params_required")
                )
            try:
                RoguelikeRequest.parse(
                    roguelike.to_options(),
                    task_type=task_type,
                )
            except EngineError as exc:
                raise self._fault(exc) from None
        elif roguelike is not None:
            raise self._fault(
                TaskParamsInvalid(task_type=task_type, reason="unexpected_roguelike_params")
            )
        return spec

    def _preflight_run(self, task_type: str) -> None:
        """P4 链路、健康、单飞与 AsstRunning 预检（0 次 append/start 调用）。"""
        if not self._handle:
            raise self._fault(EngineNotReady(state=STATE_ABSENT, required=("handle",)))
        if self._link is LinkState.DISCONNECTED:
            raise self._fault(
                TaskLinkLost(
                    task_type=task_type,
                    run_id="",
                    why=self._link_reason,
                    phase="preflight",
                )
            )
        if self._link is LinkState.RECONNECTING:
            raise self._fault(
                TaskBusy(task_type=task_type, reason="link_reconnecting", active_run_id="")
            )
        if not self.is_healthy():
            raise self._fault(
                TaskLinkLost(
                    task_type=task_type,
                    run_id="",
                    why="AsstConnected=false",
                    phase="preflight",
                )
            )
        if self._run is not None:
            raise self._fault(
                TaskBusy(
                    task_type=task_type,
                    reason="run_active",
                    active_run_id=self._run.run_id,
                )
            )
        if self.task_stop_pending:
            raise self._fault(
                TaskBusy(
                    task_type=task_type,
                    reason="stop_pending",
                    active_run_id=self._stop_pending_run_id,
                )
            )
        try:
            running = self._wrapper.is_running(self._handle)
        except MaaCallError:
            running = None
        if running is True:
            raise self._fault(
                TaskBusy(task_type=task_type, reason="engine_running", active_run_id="")
            )

    async def run_task(
        self,
        task_type: str,
        *,
        client_type: str = "Official",
        confirm: bool = False,
        mode: str = "adb",
        fight: FightRequest | None = None,
        award: AwardRequest | None = None,
        roguelike: RoguelikeRequest | None = None,
        on_status: Callable[[TaskEvent], None] | None = None,
        deadline_s: float | None = None,
    ) -> TaskResult:
        """下发并等待一个白名单操控任务，回传结构化状态与终态结果。"""
        self.bind_loop()
        spec = self._validate_control_task(
            task_type,
            client_type,
            confirm,
            mode,
            fight=fight,
            award=award,
            roguelike=roguelike,
        )
        self._preflight_run(task_type)
        if not self._run_gate.acquire(blocking=False):
            active_id = self._run.run_id if self._run is not None else ""
            raise self._fault(
                TaskBusy(task_type=task_type, reason="run_active", active_run_id=active_id)
            )
        loop = self._loop
        assert loop is not None
        now = loop.time()
        run = _TaskRun(
            run_id=uuid.uuid4().hex[:8],
            task_type=task_type,
            spec=spec,
            on_status=on_status,
            started_at=now,
            last_event_at=now,
            future=loop.create_future(),
            stopped_evt=asyncio.Event(),
            all_done_evt=asyncio.Event(),
            gate_held=True,
            fight=FightAccumulator(fight) if fight is not None else None,
        )
        # 必须先登记 self._run 再 append/start（此后到 await 之前无 await，不会让出事件循环）。
        self._run = run
        if spec.params_kind == "fight":
            assert fight is not None
            params_dict = build_fight_params(fight)
        elif spec.params_kind == "award":
            assert award is not None
            params_dict = build_award_params(award)
        elif spec.params_kind == "roguelike":
            assert roguelike is not None
            params_dict = build_roguelike_params(roguelike)
        else:
            params_dict = dict(spec.fixed_params)
            if spec.forward_client_type:
                params_dict["client_type"] = client_type
        params = json.dumps(
            params_dict,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        eff_deadline = (
            deadline_s
            if deadline_s is not None
            else (
                fight.deadline_s()
                if fight is not None
                else (roguelike.deadline_s() if roguelike is not None else None)
            )
        )
        try:
            task_id = self._wrapper.append_task(self._handle, task_type, params)
            if task_id <= 0:
                raise self._fault(
                    TaskRejected(task_type=task_type, reason="append_returned_0")
                )
            run.task_id = task_id
            self._emit_task(run, TaskPhase.QUEUED, -1)
            if not self._wrapper.start(self._handle):
                self._stop_quiet()
                raise self._fault(
                    TaskBusy(task_type=task_type, reason="start_rejected", active_run_id="")
                )
            verdict = await self._wait_run(run, eff_deadline)
            return await self._conclude(run, verdict)
        except asyncio.CancelledError:
            if not self._closed:
                self._stop_quiet()
                self._mark_stop_pending(run)
            raise
        finally:
            self._release_run(run)

    async def stop_task(self, reason: str = "user") -> bool:
        """主动停止当前在飞任务（无任务返回 ``False``；有任务则发 ``AsstStop`` 并等确认）。"""
        self.bind_loop()
        run = self._run
        if run is None:
            return False
        logger.debug("stop_task requested (run_id=%s, reason=%s)", run.run_id, reason)
        await self._request_stop(run)
        return True

    async def _wait_run(
        self,
        run: _TaskRun,
        deadline_s: float | None,
    ) -> tuple[str, Mapping[str, Any]]:
        loop = self._loop
        assert loop is not None
        effective_deadline = float(deadline_s if deadline_s is not None else run.spec.deadline_s)
        hard = run.started_at + effective_deadline
        while True:
            now = loop.time()
            rem_hard = hard - now
            if rem_hard <= 0:
                await self._timeout(run, "deadline", effective_deadline)
            stalled = now - run.last_event_at
            rem_stall = run.spec.stall_s - stalled
            if rem_stall <= 0:
                await self._timeout(run, "stall", run.spec.stall_s)
            step = max(0.01, min(rem_hard, rem_stall, TASK_STALL_POLL_S))
            try:
                return await asyncio.wait_for(asyncio.shield(run.future), step)
            except (asyncio.TimeoutError, TimeoutError):
                continue

    def _mark_stop_pending(self, run: _TaskRun) -> None:
        """登记停止待确认锁窗，防止 AsstStop 返回后旧任务链仍在跑时立即下发新任务。"""
        self._stop_pending_run_id = run.run_id
        self._stop_pending_task_id = run.task_id
        self._stop_pending_until = time.monotonic() + TASK_STOP_PENDING_TTL_S

    async def _request_stop(self, run: _TaskRun) -> bool:
        run.stop_requested = True
        self._emit_task(run, TaskPhase.STOPPING, -1)
        self._stop_quiet()
        try:
            await asyncio.wait_for(run.stopped_evt.wait(), TASK_STOP_GRACE_S)
            return True
        except (asyncio.TimeoutError, TimeoutError):
            self._mark_stop_pending(run)
            return False

    async def _timeout(self, run: _TaskRun, kind: str, timeout_s: float) -> None:
        stop_confirmed = await self._request_stop(run)
        raise self._fault(
            TaskTimeout(
                task_type=run.task_type,
                run_id=run.run_id,
                task_id=run.task_id,
                timeout_s=timeout_s,
                kind=kind,
                stage=run.stage,
                stop_confirmed=stop_confirmed,
            )
        )

    def _stop_quiet(self) -> None:
        if self._closed or not self._handle:
            return
        try:
            self._wrapper.stop_tasks(self._handle)
        except MaaCallError:
            logger.debug("stop_tasks raised during quiet stop", exc_info=True)

    async def _wait_native_idle(self) -> None:
        """在 ``AllTasksCompleted`` 后做有界等待，直至 ``AsstRunning`` 归零。

        MaaCore v6.22.0 在任务收尾后有约 500ms 延迟才清空 ``m_running``；若不等待，
        串行队列的下一个 Fight 任务会撞上 ``TaskBusy(engine_running)`` 并误触发 fail-stop。
        """
        if self._closed or not self._handle:
            return
        loop = self._loop
        if loop is None:
            return
        deadline = loop.time() + max(0.0, float(TASK_IDLE_GRACE_S))
        while not self._closed and self._handle:
            try:
                running = self._wrapper.is_running(self._handle)
            except MaaCallError:
                return
            if running is not True:
                return
            rem = deadline - loop.time()
            if rem <= 0:
                return
            await asyncio.sleep(min(TASK_IDLE_POLL_S, rem))

    async def _settle(self, run: _TaskRun) -> None:
        if not (run.all_completed_seen or run.all_done_evt.is_set()):
            try:
                await asyncio.wait_for(run.all_done_evt.wait(), TASK_SETTLE_GRACE_S)
            except (asyncio.TimeoutError, TimeoutError):
                pass
        await self._wait_native_idle()

    async def _conclude(
        self,
        run: _TaskRun,
        verdict: tuple[str, Mapping[str, Any]],
    ) -> TaskResult:
        kind, info = verdict
        loop = self._loop
        elapsed = max(0.0, (loop.time() - run.started_at) if loop is not None else 0.0)
        if kind == "guard_trip":
            await self._request_stop(run)
            reason = str(info.get("reason") or run.guard_reason or "")
            acc = run.fight
            if reason == "stage_mismatch":
                raise self._fault(
                    TaskStageNotAllowed(
                        task_type=run.task_type,
                        stage=acc.observed_stage if acc is not None else "",
                        reason="runtime_mismatch",
                        allowlist=sorted(FIGHT_STAGE_ALLOWLIST),
                    )
                )
            used = (acc.medicine_used + acc.expiring_used) if acc is not None else 0
            requested = acc.req.medicine if acc is not None else 0
            raise self._fault(
                TaskMedicineOverCap(
                    task_type=run.task_type,
                    requested=requested,
                    cap=FIGHT_MEDICINE_CAP,
                    used=used,
                    phase="runtime",
                )
            )
        if kind == "completed":
            await self._settle(run)
            fight_summary: FightSummary | None = None
            if run.fight is not None:
                fight_summary = run.fight.summary(outcome="completed")
                if fight_summary.battles_done == 0 and fight_summary.saw_sanity_prompt:
                    raise self._fault(
                        TaskSanityInsufficient(
                            task_type=run.task_type,
                            run_id=run.run_id,
                            stage=fight_summary.stage,
                            sanity_before=fight_summary.sanity_before,
                        )
                    )
            result = TaskResult(
                run_id=run.run_id,
                task_type=run.task_type,
                task_id=run.task_id,
                status="succeeded",
                stage=run.stage,
                elapsed_s=elapsed,
                events=run.events,
                all_completed_seen=run.all_completed_seen,
                stop_confirmed=None,
                fight=fight_summary,
            )
            self._last_task = result
            return result
        if kind == "chain_error":
            await self._settle(run)
            raise self._fault(
                TaskChainFailed(
                    task_type=run.task_type,
                    run_id=run.run_id,
                    task_id=run.task_id,
                    stage=run.stage,
                    elapsed_s=elapsed,
                )
            )
        if kind == "stopped":
            if run.stop_requested:
                fight_summary = (
                    run.fight.summary(outcome="stopped") if run.fight is not None else None
                )
                result = TaskResult(
                    run_id=run.run_id,
                    task_type=run.task_type,
                    task_id=run.task_id,
                    status="stopped",
                    stage=run.stage,
                    elapsed_s=elapsed,
                    events=run.events,
                    all_completed_seen=run.all_completed_seen,
                    stop_confirmed=True,
                    fight=fight_summary,
                )
                self._last_task = result
                return result
            raise self._fault(
                TaskInterrupted(
                    task_type=run.task_type,
                    run_id=run.run_id,
                    task_id=run.task_id,
                    stage=run.stage,
                )
            )
        if kind == "link_lost":
            self._stop_quiet()
            self._mark_stop_pending(run)
            raise self._fault(
                TaskLinkLost(
                    task_type=run.task_type,
                    run_id=run.run_id,
                    why=self._link_reason,
                    phase="running",
                )
            )
        msg_code = int(info.get("msg", AsstMsg.INTERNAL_ERROR))
        why = str(info.get("why", ""))
        raise self._fault(
            TaskEngineError(
                task_type=run.task_type,
                run_id=run.run_id,
                msg=msg_code,
                why=why,
            )
        )

    def _release_run(self, run: _TaskRun) -> None:
        if self._run is run:
            self._run = None
        if run.gate_held:
            run.gate_held = False
            try:
                self._run_gate.release()
            except RuntimeError:
                pass

    def _resolve_task(
        self,
        run: _TaskRun,
        kind: str,
        info: Mapping[str, Any],
    ) -> None:
        if not run.future.done():
            run.future.set_result((kind, dict(info)))

    def _emit_task(
        self,
        run: _TaskRun,
        phase: TaskPhase,
        msg: int,
        *,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        cb = run.on_status
        if cb is None:
            return
        loop = self._loop
        elapsed = max(0.0, (loop.time() - run.started_at) if loop is not None else 0.0)
        evt = TaskEvent(
            run_id=run.run_id,
            task_type=run.task_type,
            task_id=run.task_id,
            phase=phase,
            stage=run.stage,
            elapsed_s=elapsed,
            msg=int(msg),
            detail=dict(detail) if detail else {},
        )
        try:
            cb(evt)
        except BaseException:  # noqa: BLE001 - K4: 回调方故障不得打断事件派发
            self._dispatch_errors += 1
            logger.debug("task on_status callback raised", exc_info=True)

    def _observe_task(self, event: MaaEvent) -> None:
        """在 ``_observe`` 末尾消费任务相关回调（读 ``event.raw`` 顶层字段）。"""
        run = self._run
        msg = int(event.msg)
        raw = event.raw

        # 无活跃任务时：仅用于清理 stop_pending
        if run is None:
            if self._stop_pending_run_id:
                if msg == AsstMsg.TASK_CHAIN_STOPPED:
                    tid = raw.get("taskid")
                    if self._stop_pending_task_id == 0 or tid == self._stop_pending_task_id:
                        self._stop_pending_run_id = ""
                        self._stop_pending_task_id = 0
                        self._stop_pending_until = 0.0
                elif msg == AsstMsg.ALL_TASKS_COMPLETED:
                    finished = raw.get("finished_tasks")
                    if isinstance(finished, list) and (
                        self._stop_pending_task_id == 0 or self._stop_pending_task_id in finished
                    ):
                        self._stop_pending_run_id = ""
                        self._stop_pending_task_id = 0
                        self._stop_pending_until = 0.0
            return

        loop = self._loop
        now = loop.time() if loop is not None else run.last_event_at

        # 1) 连接类事件按 what 判
        if event.what == "Disconnect":
            run.last_event_at = now
            run.events += 1
            self._emit_task(run, TaskPhase.LINK_LOST, msg, detail={"why_code": "disconnect"})
            self._resolve_task(run, "link_lost", {})
            return
        if event.what == "Reconnecting":
            run.last_event_at = now
            run.events += 1
            self._emit_task(run, TaskPhase.RECONNECTING, msg)
            return
        if event.what == "Reconnected":
            run.last_event_at = now
            run.events += 1
            return

        # 2) 引擎致命错误（仅在有任务时处理，且排除连接类 what 以免误伤旧测试默认 msg=0/1）
        if msg in (AsstMsg.INTERNAL_ERROR, AsstMsg.INIT_FAILED) and event.what not in _CONN_WHATS:
            run.last_event_at = now
            run.events += 1
            self._emit_task(run, TaskPhase.FAILED, msg, detail={"why_code": f"msg_{msg}"})
            self._resolve_task(run, "engine_error", {"msg": msg, "why": str(raw.get("why") or "")})
            return
        if msg == AsstMsg.DESTROYED:
            run.last_event_at = now
            run.events += 1
            self._emit_task(run, TaskPhase.FAILED, msg, detail={"why_code": "destroyed"})
            self._resolve_task(run, "engine_error", {"msg": msg, "why": "destroyed"})
            return

        # 3) AllTasksCompleted (msg=3)：按 finished_tasks 匹配
        if msg == AsstMsg.ALL_TASKS_COMPLETED:
            finished_raw = raw.get("finished_tasks")
            finished = [x for x in finished_raw if isinstance(x, int) and not isinstance(x, bool)] if isinstance(finished_raw, list) else []
            if run.task_id not in finished:
                self._task_events_foreign += 1
                return
            run.last_event_at = now
            run.events += 1
            run.all_completed_seen = True
            run.all_done_evt.set()
            self._emit_task(run, TaskPhase.ALL_DONE, msg, detail={"finished": finished})
            # 若 TaskChainCompleted 丢失，AllTasksCompleted 作为兜底终态
            self._resolve_task(run, "completed", {})
            return

        # 4) TaskChain* / SubTask* (10000..10004, 20000..20004)：按 taskid 精确匹配
        if msg not in (
            AsstMsg.TASK_CHAIN_ERROR,
            AsstMsg.TASK_CHAIN_START,
            AsstMsg.TASK_CHAIN_COMPLETED,
            AsstMsg.TASK_CHAIN_EXTRA_INFO,
            AsstMsg.TASK_CHAIN_STOPPED,
            AsstMsg.SUB_TASK_ERROR,
            AsstMsg.SUB_TASK_START,
            AsstMsg.SUB_TASK_COMPLETED,
            AsstMsg.SUB_TASK_EXTRA_INFO,
            AsstMsg.SUB_TASK_STOPPED,
        ):
            return

        tid = raw.get("taskid")
        if not isinstance(tid, int) or isinstance(tid, bool) or tid != run.task_id:
            self._task_events_foreign += 1
            return

        run.last_event_at = now
        run.events += 1

        if msg == AsstMsg.TASK_CHAIN_START:
            self._emit_task(run, TaskPhase.STARTED, msg)
        elif msg in (AsstMsg.SUB_TASK_START, AsstMsg.SUB_TASK_COMPLETED, AsstMsg.SUB_TASK_ERROR):
            subtask = str(raw.get("subtask") or "")
            cand: str | None = None
            if subtask == "ProcessTask":
                details = raw.get("details")
                if isinstance(details, Mapping):
                    raw_cand = details.get("task")
                    if isinstance(raw_cand, str) and _STAGE_RE.fullmatch(raw_cand):
                        cand = raw_cand
                        run.stage = cand
            if run.fight is not None:
                if msg == AsstMsg.SUB_TASK_ERROR:
                    run.fight.on_subtask_error(subtask)
                elif cand is not None:
                    run.fight.on_process_task(cand)
            self._emit_task(run, TaskPhase.SUBTASK, msg, detail={"subtask": subtask[:32]})
        elif msg == AsstMsg.SUB_TASK_EXTRA_INFO and run.fight is not None:
            what = event.what or ""
            progress, guard = run.fight.on_extra(what, event.details)
            if progress is not None:
                self._emit_task(run, TaskPhase.PROGRESS, msg, detail=progress)
            if guard and FIGHT_RUNTIME_GUARDS:
                run.guard_reason = guard
                self._emit_task(
                    run,
                    TaskPhase.FAILED,
                    msg,
                    detail={"why_code": f"guard_{guard}"},
                )
                self._resolve_task(run, "guard_trip", {"reason": guard})
        elif msg == AsstMsg.TASK_CHAIN_COMPLETED:
            self._emit_task(run, TaskPhase.COMPLETED, msg)
            self._resolve_task(run, "completed", {})
        elif msg == AsstMsg.TASK_CHAIN_ERROR:
            self._emit_task(run, TaskPhase.FAILED, msg, detail={"why_code": "chain_error"})
            self._resolve_task(run, "chain_error", {})
        elif msg == AsstMsg.TASK_CHAIN_STOPPED:
            run.stopped_evt.set()
            self._emit_task(run, TaskPhase.STOPPED, msg)
            self._resolve_task(run, "stopped", {})

    # --- 健康与统计 ---
    def is_healthy(self) -> bool:
        """``wrapper.is_connected(handle)`` —— 同步、无锁、不依赖事件。

        `[FACT]` ``AsstConnected`` 返回 ``Assistant::connected()``，即 controller
        存在且已初始化；这是**不依赖回调**的权威探针。
        """
        if not self._handle:
            return False
        try:
            return bool(self._wrapper.is_connected(self._handle))
        except MaaCallError:
            logger.debug("is_connected probe failed", exc_info=True)
            return False

    def stats(self) -> AdapterStats:
        with self._lock:
            pending = len(self._pending)
            return AdapterStats(
                events_received=self._events_received,
                events_dropped_late=self._dropped_late,
                events_dropped_broken=self._dropped_broken,
                pending_calls=pending,
                loop_binds=self._loop_binds,
                resolution_events=self._resolution_events,
            )

    @property
    def last_error(self) -> EngineError | None:
        """最近一次**由本对象记录**的失败；只读快照。

        只有"正在等结果的那次调用"会写它（``_fault``）。迟到事件在 ``_dispatch``
        里按 call_id 就被丢弃，走不到这里 —— 这正是上一版"孤儿线程覆盖 last_error"
        的结构性修复。
        """
        return self._last_error

    @property
    def dispatch_errors(self) -> int:
        """派发期被吞掉的异常数（K4）：订阅方抛错不打断派发，但必须可观测。"""
        return self._dispatch_errors

    @property
    def error_seq(self) -> int:
        """单调递增的失败序号（仅递增，不参与"谁更权威"的比较）。

        存在意义是让"这次失败是哪一次提交的"在日志/测试里可对账；
        协程之间的顺序由 asyncio 保证，不需要版本号比对。
        """
        return self._error_seq

    # --- 内部（仅供单测断言，前缀下划线） ---
    def _on_thread_event(
        self,
        msg: int,
        details_json: str | bytes | None,
        custom_arg: int | None,
    ) -> None:
        """**运行在 MaaCore 的 C++ 线程上**。只做三件事：

        ① ``json.loads``（失败 → 计 ``dropped_broken`` 并 return，**绝不抛**）；
        ② 追加到线程安全缓冲（deque + Lock）；
        ③ ``loop.call_soon_threadsafe(self._dispatch)`` 唤醒（loop 未绑定/已关闭时
           把事件留在缓冲里，等下一次 ``bind_loop()`` 补敲门）。
        """
        if not details_json:
            with self._lock:
                self._dropped_broken += 1
            return
        try:
            raw = json.loads(details_json)
        except Exception:  # noqa: BLE001 - C 线程里抛异常 = 未定义行为
            with self._lock:
                self._dropped_broken += 1
            return
        if not isinstance(raw, dict):
            with self._lock:
                self._dropped_broken += 1
            return

        details = raw.get("details")
        if not isinstance(details, dict):
            details = {}
        raw_id = raw.get("async_call_id")
        event = MaaEvent(
            msg=int(msg),
            what=raw.get("what") if isinstance(raw.get("what"), str) else None,
            async_call_id=raw_id if isinstance(raw_id, int) and not isinstance(raw_id, bool) else None,
            details=details,
            uuid=raw.get("uuid") if isinstance(raw.get("uuid"), str) else None,
            raw=raw,
        )
        with self._lock:
            self._inbox.append(event)
            self._events_received += 1
            loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._dispatch)
        except RuntimeError:
            # loop 已关闭：事件仍在 deque 里，不会丢；下一次 bind_loop 补敲门。
            logger.debug("event loop is closed; event kept in inbox", exc_info=True)

    def _dispatch(self) -> None:
        """**运行在事件循环线程上**。按 ``async_call_id`` 派发挂起 Future，
        再广播给 on_event 订阅者。未知 call_id → 计 ``dropped_late`` 并丢弃。"""
        while True:
            with self._lock:
                if not self._inbox:
                    return
                event = self._inbox.popleft()

            try:
                self._dispatch_one(event)
            except BaseException:  # noqa: BLE001 - K4：派发循环不得被任何订阅方打断
                self._dispatch_errors += 1
                logger.debug("dispatch failed for event %r", event.what, exc_info=True)

    def _dispatch_one(self, event: MaaEvent) -> None:
        """处理单条事件：先按 id 派发 Future（未命中即迟到），再记事实、再广播。"""
        late = False
        if event.async_call_id is not None:
            with self._lock:
                slot = self._pending.pop(event.async_call_id, None)
            if slot is None or slot.abandoned or slot.future.done():
                late = True
                with self._lock:
                    self._dropped_late += 1
            else:
                slot.future.set_result(event.details)

        self._observe(event)
        if late:
            logger.debug("dropped late async event id=%s", event.async_call_id)
            return
        self._broadcast(event)

    def _observe(self, event: MaaEvent) -> None:
        """记录"只该记、不该判"的事实：uuid / 分辨率三态 / 链路状态。

        **不做终态判定**：终态只有 ``AsyncCallInfo.ret`` 一条路。
        唯一的例外是 ``Disconnect`` / ``ScreencapFailed``：它们不是"结果未到"，
        而是"结果不会来了"，此时把挂起的调用**立刻**置为失败，
        而不是让调用方陪着 8~10 秒的超时一起干等。走的是同一条
        ``ret is not True`` 分支，所以错误类型与文案与"真失败"完全一致
        （不新增错误语义，只是缩短发现时间）。
        """
        if event.uuid and not self._uuid:
            self._uuid = event.uuid

        what = event.what
        if what in ("Connected", "Reconnected"):
            self._link = LinkState.CONNECTED
            self._link_reason = ""
        elif what == "Reconnecting":
            self._link = LinkState.RECONNECTING
            self._link_reason = _event_reason(event, "MAA is reconnecting")
        elif what == "Disconnect":
            self._link = LinkState.DISCONNECTED
            self._link_reason = _event_reason(event, "device disconnected")
            # 链路没了：Connect / AttachWindow（还在等 ret）与 Screencap（还在等回调）都不会再有结果。
            self._fail_pending_calls(
                ("Connect", "AttachWindow", "Screencap"), self._link_reason
            )
        elif what == "ScreencapFailed":
            # 单次截图失败不等于断线，但挂起的那次截图已经没救了。
            self._link_reason = _event_reason(event, "screencap failed")
            self._fail_pending_calls(("Screencap",), self._link_reason)
        elif what == "TouchModeNotAvailable":
            # 触摸模式不被设备接受：记事实，不改链路状态（连接本身是好的）。
            self._link_reason = _event_reason(event, "touch mode not available")
        elif what == "ResolutionGot":
            width, height = _resolution_dims(event.details)
            resolution: Resolution
            if _is_positive_int(width) and _is_positive_int(height):
                resolution = Resolution(ResolutionStatus.KNOWN, width, height)
            else:
                # 形状不对就当失败记录，绝不用 0×0 造一个"已知"。
                resolution = Resolution(
                    ResolutionStatus.FAILED,
                    reason=str(event.raw.get("why") or "ResolutionGot without positive width/height"),
                )
            self._set_resolution(resolution)
        elif what == "ResolutionError":
            reason = str(
                event.raw.get("why")
                or event.details.get("why")
                or event.details.get("error")
                or "Get resolution failed"
            )
            self._set_resolution(Resolution(ResolutionStatus.FAILED, reason=reason))
        elif what == "UuidGot":
            uuid = event.details.get("uuid") or event.raw.get("uuid")
            if isinstance(uuid, str) and uuid:
                self._uuid = uuid
        elif what == "ConnectFailed":
            why = event.raw.get("why") or event.details.get("why")
            if isinstance(why, str) and why:
                self._connect_failed_why = why

        if self._run is not None or self._stop_pending_run_id:
            self._observe_task(event)

    def _set_resolution(self, resolution: Resolution) -> None:
        self._resolution = resolution
        self._resolution_events += 1
        event = self._resolution_event
        if event is not None and not event.is_set():
            event.set()

    def _broadcast(self, event: MaaEvent) -> None:
        with self._lock:
            handlers = tuple(self._handlers)
        for handler in handlers:
            try:
                handler(event)
            except BaseException:  # noqa: BLE001 - 订阅方故障不得打断事件派发（K4）
                self._dispatch_errors += 1
                logger.debug("event handler raised", exc_info=True)

    def _register(self, call_id: AsyncCallId, what: str, timeout: float) -> _CallSlot:
        loop = self._loop
        if loop is None:  # bind_loop() 已保证，防御性兜底
            raise self._fault(EngineNotReady(state=STATE_ABSENT, required=("event_loop",)))
        with self._lock:
            if len(self._pending) >= self._max_pending_calls:
                raise self._fault(
                    AdbDisconnected(
                        address=self._address,
                        why=f"too many pending async calls (max_pending_calls={self._max_pending_calls})",
                        adb_path=self._adb_path,
                    )
                )
            slot = _CallSlot(
                call_id=call_id,
                what=what,
                future=loop.create_future(),
                deadline=loop.time() + max(float(timeout), 0.0),
            )
            self._pending[call_id] = slot
        return slot

    async def _await_call(
        self,
        slot: _CallSlot,
        *,
        on_timeout: Callable[[], EngineError],
    ) -> Mapping[str, Any]:
        """等一次 async call 的终态；超时/取消时把 slot 标记 abandoned 并**必定**摘除。

        ``asyncio.shield`` 保证外层取消不会连带取消 slot.future（否则 ``_dispatch``
        里 ``set_result`` 会撞上已取消的 Future）。超时后 future 还活着但没人等，
        于是**迟到事件只会走"查不到 id"那条路**，不可能覆盖任何共享状态。
        """
        loop = self._loop
        assert loop is not None
        remaining = max(slot.deadline - loop.time(), 0.0)
        try:
            return await asyncio.wait_for(asyncio.shield(slot.future), remaining)
        except (asyncio.TimeoutError, TimeoutError):
            slot.abandoned = True
            raise self._fault(on_timeout()) from None
        except asyncio.CancelledError:
            slot.abandoned = True
            raise
        finally:
            with self._lock:
                if self._pending.get(slot.call_id) is slot:
                    self._pending.pop(slot.call_id, None)

    async def _await_resolution(self, timeout: float) -> Resolution:
        """在三态上等一个结果；**超时返回 UNKNOWN，不抛错**。"""
        if self._resolution.status is not ResolutionStatus.UNKNOWN:
            return self._resolution
        event = self._resolution_event
        if event is None or timeout <= 0:
            return self._resolution
        try:
            await asyncio.wait_for(event.wait(), timeout)
        except (asyncio.TimeoutError, TimeoutError):
            return self._resolution
        return self._resolution

    def _failure_reason(self, details: Mapping[str, Any]) -> str:
        for key in ("error", "why", "message"):
            value = details.get(key)
            if isinstance(value, str) and value:
                return value
        return self._connect_failed_why or "AsyncCallInfo(Connect) returned ret=false"

    def _translate(self, exc: MaaCallError, *, call_id: AsyncCallId) -> EngineError:
        """把 wrapper 的机械异常翻译成业务异常。**不允许 MaaCallError 越过本类。**"""
        address = self._address
        if exc.status is MaaCallStatus.EMPTY:
            buffer_size = exc.detail.get("buffer_size")
            return CaptureEmpty(
                buffer_size=int(buffer_size) if isinstance(buffer_size, int) else 0,
                address=address,
            )
        if exc.status is MaaCallStatus.NULL_SIZE:
            # 缓冲不足 / 句柄失效 / 未 inited 在 C 侧是同一个哨兵，不猜。
            # 特别注意：**绝不能**报成 AdbDisconnected（旧实现就这么错，害用户去查端口）。
            return CaptureFailed(call_id=call_id, ret=False, cost_ms=None)
        return AdbDisconnected(
            address=address,
            why=f"{exc.api} -> {exc.status.value} {exc.detail}".strip(),
            adb_path=self._adb_path,
        )

    def _fault(self, exc: EngineError) -> EngineError:
        """记录（单调序号 + 只读快照）并返回异常，便于 ``raise self._fault(...)``。"""
        self._error_seq += 1
        self._last_error = exc
        return exc


def _event_reason(event: MaaEvent, default: str) -> str:
    """链路事件的原因原文：``raw.why`` → ``details.why`` → ``details.error`` → 默认值。

    三种来源都试，是因为 MAA 不同版本的 ``ConnectionInfo`` 把原因放在不同层
    （``details`` 里有，也有直接平铺的）。**只取非空字符串**，绝不 ``str()`` 一个对象
    —— 那会把 ``None`` 变成 ``"None"`` 混进给用户看的文本里。
    """
    for value in (
        event.raw.get("why"),
        event.details.get("why"),
        event.details.get("error"),
    ):
        if isinstance(value, str) and value.strip():
            return value
    return default


def _resolution_dims(details: Mapping[str, Any]) -> tuple[Any, Any]:
    """``ResolutionGot`` 的宽高。`[FACT]` MAA 把它放在内层 ``details`` 里；
    部分版本平铺在同一层，两种都认（只认嵌套会让默认值悄悄留着）。"""
    nested = details.get("details")
    if isinstance(nested, Mapping):
        return nested.get("width"), nested.get("height")
    return details.get("width"), details.get("height")
