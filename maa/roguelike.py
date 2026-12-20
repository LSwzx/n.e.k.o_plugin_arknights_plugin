"""白名单肉鸽自动投资（``Roguelike``，仅 ``mode=1`` 刷源石锭）任务模型、参数护栏与单槽状态追踪。

本模块是**纯同步、零 I/O** 逻辑层：不 import ``asyncio`` / ``adapter`` / ``runtime`` / ``ctypes``，
可脱离宿主直接单测。

安全护栏：
- 仅放行 ``mode=1``（每局第一层投资完即退出）与 5 个主题白名单（精确匹配，不做大小写归一）；
- 写死 ``starts_count = ROGUELIKE_STARTS_CAP = 5``，不暴露给调用方（防 MAA 默认无限开局）；
- 仅放行 4 个白名单输入键（``theme`` / ``investments_count`` / ``stop_when_investment_full`` /
  ``investment_with_more_score``），任何其余键一律拒绝（不静默忽略）；
- 下发参数全部显式写明，不写 ``client_type``；
- 单槽 :class:`RoguelikeTracker` 无队列，``finish()`` 严格幂等，且携带实测校准字段。
"""

from __future__ import annotations

import enum
import math
import time
import uuid
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from .errors import TaskBusy, TaskParamsInvalid

__all__ = [
    "ROGUELIKE_MODE",
    "ROGUELIKE_THEME_ORDER",
    "ROGUELIKE_THEME_ALLOWLIST",
    "ROGUELIKE_THEME_LABELS",
    "ROGUELIKE_OPTION_ALLOWLIST",
    "ROGUELIKE_INVEST_MIN",
    "ROGUELIKE_INVEST_DEFAULT",
    "ROGUELIKE_INVEST_MAX",
    "ROGUELIKE_STARTS_CAP",
    "ROGUELIKE_DEADLINE_BASE_S",
    "ROGUELIKE_DEADLINE_PER_START_S",
    "ROGUELIKE_DEADLINE_CAP_S",
    "ROGUELIKE_DEADLINE_S",
    "ROGUELIKE_STALL_S",
    "ROGUELIKE_RECENT",
    "RoguelikeRequest",
    "build_roguelike_params",
    "RoguelikeJobState",
    "RoguelikeJob",
    "RoguelikeTracker",
]

ROGUELIKE_MODE: Final[int] = 1  # 恒 1，不是参数
ROGUELIKE_THEME_ORDER: Final[tuple[str, ...]] = (
    "Phantom",
    "Mizuki",
    "Sami",
    "Sarkaz",
    "JieGarden",
)
ROGUELIKE_THEME_ALLOWLIST: Final[frozenset[str]] = frozenset(ROGUELIKE_THEME_ORDER)
ROGUELIKE_THEME_LABELS: Final[Mapping[str, str]] = {
    "Phantom": "傀影与猩红血钻",
    "Mizuki": "水月与深蓝之树",
    "Sami": "探索者的银凇止境",
    "Sarkaz": "萨卡兹的无终奇语",
    "JieGarden": "岁的界园志异",
}
ROGUELIKE_OPTION_ALLOWLIST: Final[frozenset[str]] = frozenset({
    "theme",
    "investments_count",
    "stop_when_investment_full",
    "investment_with_more_score",
})
ROGUELIKE_INVEST_MIN: Final[int] = 1
ROGUELIKE_INVEST_DEFAULT: Final[int] = 20  # 未实机验证的估计初值，待老王实测后校准
ROGUELIKE_INVEST_MAX: Final[int] = 100  # 未实机验证的估计初值，待老王实测后校准
ROGUELIKE_STARTS_CAP: Final[int] = 5  # 未实机验证的估计初值，待老王实测后校准（写死，不暴露给调用方）
ROGUELIKE_DEADLINE_BASE_S: Final[float] = 300.0  # 未实机验证的估计初值，待老王实测后校准
ROGUELIKE_DEADLINE_PER_START_S: Final[float] = 600.0  # 未实机验证的估计初值，待老王实测后校准
ROGUELIKE_DEADLINE_CAP_S: Final[float] = 3600.0  # 未实机验证的估计初值，待老王实测后校准
ROGUELIKE_DEADLINE_S: Final[float] = ROGUELIKE_DEADLINE_CAP_S  # 未实机验证的估计初值，待老王实测后校准
ROGUELIKE_STALL_S: Final[float] = 600.0  # 未实机验证的估计初值，待老王实测后校准
ROGUELIKE_RECENT: Final[int] = 5

_MAX_SAFE_INT: Final[int] = 1_000_000


def _coerce_int(raw: Any) -> int | None:
    """严格整数收敛：拒绝 bool、非整数浮点与非数字字符串。"""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if -_MAX_SAFE_INT <= raw <= _MAX_SAFE_INT else None
    if isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            return None
        iv = int(raw)
        return iv if -_MAX_SAFE_INT <= iv <= _MAX_SAFE_INT else None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        if s[0] in ("+", "-"):
            digits = s[1:]
        else:
            digits = s
        if not digits.isdigit():
            return None
        iv = int(s)
        return iv if -_MAX_SAFE_INT <= iv <= _MAX_SAFE_INT else None
    return None


@dataclass(frozen=True, slots=True)
class RoguelikeRequest:
    """经白名单校验的 ``Roguelike`` 自动投资请求（不可变值对象，固定 mode=1）。"""

    theme: str
    investments_count: int = ROGUELIKE_INVEST_DEFAULT
    stop_when_investment_full: bool = True
    investment_with_more_score: bool = False

    @classmethod
    def parse(
        cls,
        options: Mapping[str, Any] | None,
        *,
        task_type: str = "Roguelike",
    ) -> RoguelikeRequest:
        """按严格顺序校验肉鸽自动投资参数。"""
        if options is None:
            raise TaskParamsInvalid(task_type=task_type, reason="roguelike_theme_required")
        if not isinstance(options, Mapping):
            raise TaskParamsInvalid(task_type=task_type, reason="roguelike_option_not_bool")

        for key in options:
            if not isinstance(key, str) or key not in ROGUELIKE_OPTION_ALLOWLIST:
                raise TaskParamsInvalid(task_type=task_type, reason="roguelike_option_not_allowed")

        if "theme" not in options or options["theme"] is None or options["theme"] == "":
            raise TaskParamsInvalid(task_type=task_type, reason="roguelike_theme_required")
        raw_theme = options["theme"]
        if not isinstance(raw_theme, str) or raw_theme not in ROGUELIKE_THEME_ALLOWLIST:
            raise TaskParamsInvalid(task_type=task_type, reason="roguelike_theme_not_allowed")

        raw_count = options.get("investments_count", ROGUELIKE_INVEST_DEFAULT)
        if raw_count is None:
            count = ROGUELIKE_INVEST_DEFAULT
        else:
            coerced = _coerce_int(raw_count)
            if coerced is None or not (ROGUELIKE_INVEST_MIN <= coerced <= ROGUELIKE_INVEST_MAX):
                raise TaskParamsInvalid(task_type=task_type, reason="roguelike_count_invalid")
            count = coerced

        raw_stop_full = options.get("stop_when_investment_full", True)
        if not isinstance(raw_stop_full, bool):
            raise TaskParamsInvalid(task_type=task_type, reason="roguelike_option_not_bool")

        raw_more_score = options.get("investment_with_more_score", False)
        if not isinstance(raw_more_score, bool):
            raise TaskParamsInvalid(task_type=task_type, reason="roguelike_option_not_bool")

        return cls(
            theme=raw_theme,
            investments_count=count,
            stop_when_investment_full=raw_stop_full,
            investment_with_more_score=raw_more_score,
        )

    def to_options(self) -> dict[str, Any]:
        """返回 :meth:`parse` 的严格逆字典。"""
        return {
            "theme": self.theme,
            "investments_count": self.investments_count,
            "stop_when_investment_full": self.stop_when_investment_full,
            "investment_with_more_score": self.investment_with_more_score,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "theme": self.theme,
            "mode": ROGUELIKE_MODE,
            "investments_count": self.investments_count,
            "stop_when_investment_full": self.stop_when_investment_full,
            "investment_with_more_score": self.investment_with_more_score,
        }

    def theme_label(self) -> str:
        return ROGUELIKE_THEME_LABELS.get(self.theme, self.theme)

    def deadline_s(self) -> float:
        return min(
            ROGUELIKE_DEADLINE_CAP_S,
            ROGUELIKE_DEADLINE_BASE_S + ROGUELIKE_DEADLINE_PER_START_S * ROGUELIKE_STARTS_CAP,
        )


def build_roguelike_params(req: RoguelikeRequest) -> dict[str, Any]:
    """构造下发给 ``AsstAppendTask("Roguelike", ...)`` 的精确参数字典。

    所有关键字段全部显式下发（``mode`` 与 ``starts_count`` 取自模块常量），不写 ``client_type``。
    """
    return {
        "enable": True,
        "theme": req.theme,
        "mode": ROGUELIKE_MODE,
        "squad": "指挥分队",
        "roles": "取长补短",
        "core_char": "",
        "use_support": False,
        "use_nonfriend_support": False,
        "starts_count": ROGUELIKE_STARTS_CAP,
        "difficulty": 0,
        "investment_enabled": True,
        "investments_count": req.investments_count,
        "stop_when_investment_full": req.stop_when_investment_full,
        "investment_with_more_score": req.investment_with_more_score,
        "start_with_seed": False,
    }


class RoguelikeJobState(str, enum.Enum):
    """单槽肉鸽投资任务终态与运行态。"""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    STOPPED = "stopped"
    FAILED = "failed"
    CANCELLED = "cancelled"


_TERMINAL_STATES: Final[frozenset[RoguelikeJobState]] = frozenset({
    RoguelikeJobState.SUCCEEDED,
    RoguelikeJobState.STOPPED,
    RoguelikeJobState.FAILED,
    RoguelikeJobState.CANCELLED,
})


@dataclass(slots=True)
class RoguelikeJob:
    """一次肉鸽自动投资任务的生命周期记录（含实测校准字段）。"""

    job_id: str
    request: RoguelikeRequest
    state: RoguelikeJobState = RoguelikeJobState.RUNNING
    started_at: float = 0.0
    finished_at: float = 0.0
    run_id: str = ""
    error_code: str = ""
    cancel_reason: str = ""
    session_id: int | None = None
    origin: str = "panel"
    last_stage: str = ""
    events: int = 0
    max_gap_s: float = 0.0
    last_event_ts: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "theme": self.request.theme,
            "mode": ROGUELIKE_MODE,
            "investments_count": self.request.investments_count,
            "stop_when_investment_full": self.request.stop_when_investment_full,
            "investment_with_more_score": self.request.investment_with_more_score,
            "state": self.state.value,
            "origin": self.origin,
            "run_id": self.run_id,
            "error_code": self.error_code,
            "cancel_reason": self.cancel_reason,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "last_stage": self.last_stage,
            "events": self.events,
            "max_gap_s": round(self.max_gap_s, 3),
        }


class RoguelikeTracker:
    """单槽肉鸽投资状态追踪器（当前任务 + 最近 5 条终态记录，``finish`` 幂等）。"""

    __slots__ = ("_running", "_recent")

    def __init__(self, *, max_recent: int = ROGUELIKE_RECENT) -> None:
        self._running: RoguelikeJob | None = None
        self._recent: deque[RoguelikeJob] = deque(maxlen=max(1, int(max_recent)))

    @property
    def running(self) -> RoguelikeJob | None:
        return self._running

    def start(self, job: RoguelikeJob) -> RoguelikeJob:
        if self._running is not None:
            raise TaskBusy(
                task_type="Roguelike",
                reason="roguelike_running",
                active_run_id=self._running.run_id or self._running.job_id,
            )
        if not job.job_id:
            job.job_id = uuid.uuid4().hex[:8]
        now = time.time()
        if job.started_at <= 0.0:
            job.started_at = now
        if job.last_event_ts <= 0.0:
            job.last_event_ts = now
        job.state = RoguelikeJobState.RUNNING
        self._running = job
        return job

    def finish(
        self,
        job: RoguelikeJob,
        state: RoguelikeJobState,
        *,
        error_code: str = "",
        cancel_reason: str = "",
    ) -> RoguelikeJob:
        if job.state in _TERMINAL_STATES:
            if self._running is job:
                self._running = None
            return job
        job.state = state
        job.finished_at = time.time()
        if error_code:
            job.error_code = str(error_code)
        if cancel_reason:
            job.cancel_reason = str(cancel_reason)
        if self._running is job:
            self._running = None
        self._recent.append(job)
        return job

    def snapshot(self) -> dict[str, Any]:
        return {
            "running": self._running.to_dict() if self._running is not None else None,
            "recent": [item.to_dict() for item in reversed(self._recent)],
        }
