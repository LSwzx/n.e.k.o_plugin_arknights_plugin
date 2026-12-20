"""白名单领奖（``Award``）任务模型、参数护栏与单槽状态追踪。

本模块是**纯同步、零 I/O** 逻辑层：不 import ``asyncio`` / ``adapter`` / ``runtime``，
可脱离宿主直接单测。

MAA ``Award`` 任务（``docs/zh-cn/protocol/integration.md``）接受六个布尔选项：
``award``（默认 true）、``mail``、``recruit``、``orundum``、``mining``、
``specialaccess``（默认均 false）。

安全护栏：
- **v1 不放行 ``recruit``**（会用掉限定池免费单抽，不可逆）；
- **六个选项全部显式下发**（未选的显式写 ``False``，``recruit`` 恒为 ``False``），
  防止 MAA 侧 ``award`` 默认 ``true`` 把未选选项带偏；
- **不做队列**：单槽 :class:`AwardTracker` 最多同时运行一个任务，保留最近 5 条终态记录。
"""

from __future__ import annotations

import enum
import time
import uuid
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from .errors import TaskBusy, TaskParamsInvalid

__all__ = [
    "AWARD_OPTION_ALLOWLIST",
    "AWARD_OPTION_ORDER",
    "AWARD_ALL_MAA_KEYS",
    "AWARD_DEFAULT_OPTIONS",
    "AWARD_OPTION_LABELS",
    "AWARD_DEADLINE_S",
    "AWARD_STALL_S",
    "AWARD_RECENT",
    "AwardRequest",
    "build_award_params",
    "AwardJobState",
    "AwardJob",
    "AwardTracker",
]

AWARD_OPTION_ORDER: Final[tuple[str, ...]] = (
    "award",
    "mail",
    "orundum",
    "mining",
    "specialaccess",
)
AWARD_OPTION_ALLOWLIST: Final[frozenset[str]] = frozenset(AWARD_OPTION_ORDER)
AWARD_ALL_MAA_KEYS: Final[tuple[str, ...]] = (
    "award",
    "mail",
    "recruit",
    "orundum",
    "mining",
    "specialaccess",
)
AWARD_DEFAULT_OPTIONS: Final[tuple[str, ...]] = ("award",)
AWARD_OPTION_LABELS: Final[Mapping[str, str]] = {
    "award": "日常/周常任务奖励",
    "mail": "邮件",
    "orundum": "合成玉",
    "mining": "采矿",
    "specialaccess": "特殊通行证/签到奖励",
}
AWARD_DEADLINE_S: Final[float] = 180.0  # 经验初值，待实机验证后调整
AWARD_STALL_S: Final[float] = 90.0  # 经验初值，待实机验证后调整
AWARD_RECENT: Final[int] = 5


@dataclass(frozen=True, slots=True)
class AwardRequest:
    """经白名单校验的 ``Award`` 领奖请求（不可变值对象）。"""

    options: tuple[str, ...]

    @classmethod
    def parse(
        cls,
        options: Mapping[str, Any] | None = None,
        *,
        task_type: str = "Award",
    ) -> AwardRequest:
        """严格解析领奖选项：仅允许白名单键与严格 ``bool`` 值，至少勾选一项。"""
        if options is None:
            return cls(options=AWARD_DEFAULT_OPTIONS)
        if not isinstance(options, Mapping):
            raise TaskParamsInvalid(task_type=task_type, reason="award_option_not_bool")
        if len(options) == 0:
            return cls(options=AWARD_DEFAULT_OPTIONS)

        for key, value in options.items():
            if not isinstance(key, str) or key not in AWARD_OPTION_ALLOWLIST:
                raise TaskParamsInvalid(task_type=task_type, reason="award_option_not_allowed")
            if not isinstance(value, bool):
                raise TaskParamsInvalid(task_type=task_type, reason="award_option_not_bool")

        selected = tuple(k for k in AWARD_OPTION_ORDER if options.get(k) is True)
        if not selected:
            raise TaskParamsInvalid(task_type=task_type, reason="award_nothing_selected")
        return cls(options=selected)

    def to_dict(self) -> dict[str, Any]:
        return {
            "options": list(self.options),
        }

    def labels(self) -> list[str]:
        return [AWARD_OPTION_LABELS[k] for k in self.options if k in AWARD_OPTION_LABELS]


def build_award_params(req: AwardRequest) -> dict[str, Any]:
    """构造下发给 ``AsstAppendTask("Award", ...)`` 的精确参数字典。

    六个 MAA 选项全部显式写明（未选的写 ``False``，``recruit`` 恒为 ``False``），
    不写 ``client_type``，不透传任何额外字段。
    """
    chosen = set(req.options)
    params: dict[str, Any] = {"enable": True}
    for key in AWARD_ALL_MAA_KEYS:
        params[key] = (key in chosen) if key in AWARD_OPTION_ALLOWLIST else False
    params["recruit"] = False
    return params


class AwardJobState(str, enum.Enum):
    """单槽领奖任务终态与运行态。"""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    STOPPED = "stopped"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(slots=True)
class AwardJob:
    """一次领奖任务的生命周期记录。"""

    job_id: str
    request: AwardRequest
    state: AwardJobState = AwardJobState.RUNNING
    started_at: float = 0.0
    finished_at: float = 0.0
    run_id: str = ""
    error_code: str = ""
    cancel_reason: str = ""
    session_id: int | None = None
    origin: str = "panel"

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "options": list(self.request.options),
            "state": self.state.value,
            "origin": self.origin,
            "run_id": self.run_id,
            "error_code": self.error_code,
            "cancel_reason": self.cancel_reason,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class AwardTracker:
    """单槽领奖状态追踪器（当前任务 + 最近 5 条终态记录，无队列）。"""

    __slots__ = ("_running", "_recent")

    def __init__(self, *, max_recent: int = AWARD_RECENT) -> None:
        self._running: AwardJob | None = None
        self._recent: deque[AwardJob] = deque(maxlen=max(1, int(max_recent)))

    @property
    def running(self) -> AwardJob | None:
        return self._running

    def start(self, job: AwardJob) -> AwardJob:
        if self._running is not None:
            raise TaskBusy(
                task_type="Award",
                reason="award_running",
                active_run_id=self._running.run_id or self._running.job_id,
            )
        if not job.job_id:
            job.job_id = uuid.uuid4().hex[:8]
        if job.started_at <= 0.0:
            job.started_at = time.time()
        job.state = AwardJobState.RUNNING
        self._running = job
        return job

    def finish(
        self,
        job: AwardJob,
        state: AwardJobState,
        *,
        error_code: str = "",
        cancel_reason: str = "",
    ) -> AwardJob:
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
