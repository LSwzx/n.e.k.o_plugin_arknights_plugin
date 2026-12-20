"""Fight 刷关护栏、事件累计器与内存串行队列（纯同步、零 I/O）。

依赖方向（单向、不可反向）：
    maa/fight.py  -->  maa/errors.py
    maa/adapter.py --> maa/fight.py
    companion/service.py --> maa/fight.py

本模块刻意不 import ``asyncio`` / ``ctypes`` / ``adapter`` / ``wrapper`` / ``runtime``，
所有参数护栏、``SubTaskExtraInfo (20003)`` 解析与串行队列状态迁移都在纯 Python 层完成，
既不碰 C 回调线程，也不把任意 MAA 原文放进输出字段。
"""

from __future__ import annotations

import enum
import math
import re
import time
import uuid
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from .errors import (
    TaskMedicineOverCap,
    TaskParamsInvalid,
    TaskQueueFull,
    TaskStageNotAllowed,
)

__all__ = [
    "FIGHT_STAGE_ALLOWLIST",
    "FIGHT_MEDICINE_CAP",
    "FIGHT_TIMES_MAX",
    "FIGHT_SERIES",
    "FIGHT_STALL_S",
    "FIGHT_DEADLINE_BASE_S",
    "FIGHT_DEADLINE_PER_TIME_S",
    "FIGHT_DEADLINE_CAP_S",
    "FIGHT_QUEUE_MAX_PENDING",
    "FIGHT_QUEUE_HISTORY",
    "FIGHT_RUNTIME_GUARDS",
    "FIGHT_SANITY_PROMPT_TASKS",
    "FIGHT_EXTRA_WHATS",
    "FightRequest",
    "build_fight_params",
    "FightSummary",
    "FightAccumulator",
    "FightJobState",
    "FightJob",
    "FightQueue",
]

# ---------------------------------------------------------------------------
# 硬护栏常量（仅允许改源码，不从外部配置注入）
# ---------------------------------------------------------------------------
FIGHT_STAGE_ALLOWLIST: Final[frozenset[str]] = frozenset({
    "1-7",
    "CE-5",
    "LS-5",
    "CA-5",
    "SK-5",
    "AP-5",
})
FIGHT_MEDICINE_CAP: Final[int] = 3
FIGHT_TIMES_MAX: Final[int] = 10
FIGHT_SERIES: Final[int] = 1

FIGHT_STALL_S: Final[float] = 300.0
FIGHT_DEADLINE_BASE_S: Final[float] = 180.0
FIGHT_DEADLINE_PER_TIME_S: Final[float] = 300.0
FIGHT_DEADLINE_CAP_S: Final[float] = 3600.0

FIGHT_QUEUE_MAX_PENDING: Final[int] = 3
FIGHT_QUEUE_HISTORY: Final[int] = 5
FIGHT_RUNTIME_GUARDS: Final[bool] = True

_STAGE_INPUT_RE: Final = re.compile(r"[A-Za-z0-9\-]{1,16}")
_ITEM_ID_RE: Final = re.compile(r"[A-Za-z0-9_]{1,32}")
_INT_STR_RE: Final = re.compile(r"[+-]?\d{1,4}")
_MAX_DROP_ROWS: Final[int] = 16
_MAX_SAFE_INT: Final[int] = 1_000_000

FIGHT_SANITY_PROMPT_TASKS: Final[frozenset[str]] = frozenset({
    "MedicineConfirm",
    "ExpiringMedicineConfirm",
    "StoneConfirm",
    "CloseStonePage",
})

FIGHT_EXTRA_WHATS: Final[frozenset[str]] = frozenset({
    "SanityBeforeStage",
    "FightTimes",
    "UseMedicine",
    "StageDrops",
    "StageInfoError",
})


# ---------------------------------------------------------------------------
# 参数校验与构造
# ---------------------------------------------------------------------------
def _coerce_int(raw: Any) -> int | None:
    """严格整数收敛：拒绝 ``bool``、非有限浮点、非整数浮点、超长/非数字串。"""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        if math.isfinite(raw) and raw.is_integer():
            return int(raw)
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if _INT_STR_RE.fullmatch(text):
            return int(text)
    return None


def _opt_int(mapping: Mapping[str, Any], key: str, *, lo: int = 0, hi: int = _MAX_SAFE_INT) -> int | None:
    val = mapping.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        return None
    if lo <= val <= hi:
        return val
    return None


@dataclass(frozen=True, slots=True)
class FightRequest:
    """经三道护栏校验后的 Fight 刷关请求。"""

    stage: str
    times: int = 1
    medicine: int = 0

    @classmethod
    def parse(
        cls,
        stage: Any,
        times: Any = 1,
        medicine: Any = 0,
        *,
        task_type: str = "Fight",
    ) -> FightRequest:
        allow = tuple(sorted(FIGHT_STAGE_ALLOWLIST))

        if not isinstance(stage, str):
            raise TaskStageNotAllowed(
                task_type=task_type,
                stage=str(stage)[:32],
                reason="bad_format",
                allowlist=allow,
            )
        stage_text = stage.strip()
        if not stage_text:
            raise TaskStageNotAllowed(
                task_type=task_type,
                stage="",
                reason="empty",
                allowlist=allow,
            )
        if not _STAGE_INPUT_RE.fullmatch(stage_text):
            raise TaskStageNotAllowed(
                task_type=task_type,
                stage=stage_text[:32],
                reason="bad_format",
                allowlist=allow,
            )
        if stage_text not in FIGHT_STAGE_ALLOWLIST:
            raise TaskStageNotAllowed(
                task_type=task_type,
                stage=stage_text[:32],
                reason="not_in_allowlist",
                allowlist=allow,
            )

        parsed_times = _coerce_int(times)
        if parsed_times is None:
            raise TaskParamsInvalid(task_type=task_type, reason="times_not_int")
        if not (1 <= parsed_times <= FIGHT_TIMES_MAX):
            raise TaskParamsInvalid(task_type=task_type, reason="times_out_of_range")

        parsed_medicine = _coerce_int(medicine)
        if parsed_medicine is None:
            raise TaskParamsInvalid(task_type=task_type, reason="medicine_not_int")
        if parsed_medicine < 0:
            raise TaskParamsInvalid(task_type=task_type, reason="medicine_negative")
        if parsed_medicine > FIGHT_MEDICINE_CAP:
            raise TaskMedicineOverCap(
                task_type=task_type,
                requested=parsed_medicine,
                cap=FIGHT_MEDICINE_CAP,
                used=0,
                phase="preflight",
            )

        return cls(stage=stage_text, times=parsed_times, medicine=parsed_medicine)

    def deadline_s(self) -> float:
        """按次线性放大硬上限，并封顶在 ``FIGHT_DEADLINE_CAP_S``。"""
        return min(
            FIGHT_DEADLINE_CAP_S,
            FIGHT_DEADLINE_BASE_S + FIGHT_DEADLINE_PER_TIME_S * self.times,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "times": self.times,
            "medicine": self.medicine,
        }


def build_fight_params(req: FightRequest) -> dict[str, Any]:
    """构造下发给 MAA ``AsstAppendTask("Fight", ...)`` 的最终参数字典。

    固定锁死 ``stone=0``、``expiring_medicine=0``、``series=1``、``server="CN"``、
    关闭企鹅物流/一图流上报；绝不透传 ``drops`` / ``client_type`` / ``medicine_expire_days``。
    """
    return {
        "enable": True,
        "stage": req.stage,
        "times": req.times,
        "medicine": req.medicine,
        "expiring_medicine": 0,
        "stone": 0,
        "series": FIGHT_SERIES,
        "report_to_penguin": False,
        "report_to_yituliu": False,
        "server": "CN",
        "DrGrandet": False,
    }


# ---------------------------------------------------------------------------
# 刷关结果摘要与事件累计器
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class FightSummary:
    """一次 Fight 任务终态时的结构化摘要（仅闭合词表与计数，无 MAA 原文）。"""

    stage: str
    times_requested: int
    medicine_requested: int
    battles_done: int
    medicine_used: int
    expiring_used: int
    sanity_before: int | None
    sanity_cost: int | None
    drops: tuple[tuple[str, int], ...]
    drop_errors: int
    saw_sanity_prompt: bool
    stop_reason: str
    observed_stage: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "times_requested": self.times_requested,
            "medicine_requested": self.medicine_requested,
            "battles_done": self.battles_done,
            "medicine_used": self.medicine_used,
            "expiring_used": self.expiring_used,
            "sanity_before": self.sanity_before,
            "sanity_cost": self.sanity_cost,
            "drops": dict(self.drops),
            "drop_errors": self.drop_errors,
            "saw_sanity_prompt": self.saw_sanity_prompt,
            "stop_reason": self.stop_reason,
            "observed_stage": self.observed_stage,
        }


def _parse_drop_rows(raw_list: Any) -> list[tuple[str, int]]:
    if not isinstance(raw_list, list):
        return []
    rows: list[tuple[str, int]] = []
    for item in raw_list:
        if len(rows) >= _MAX_DROP_ROWS:
            break
        if not isinstance(item, Mapping):
            continue
        item_id = item.get("itemId")
        if not isinstance(item_id, str) or not _ITEM_ID_RE.fullmatch(item_id):
            continue
        qty = _opt_int(item, "quantity", lo=1, hi=_MAX_SAFE_INT)
        if qty is None:
            continue
        rows.append((item_id, qty))
    return rows


class FightAccumulator:
    """单个 Fight 运行周期的事件累计器与运行期熔断检测器。

    所有解析方法都不抛异常，坏负载直接忽略，确保不会把事件循环拖挂。
    """

    __slots__ = (
        "req",
        "drops_events",
        "times_finished_reported",
        "finished_flag",
        "medicine_used",
        "expiring_used",
        "sanity_before",
        "sanity_cost",
        "drop_totals",
        "drop_errors",
        "stage_check_failed",
        "stage_info_errors",
        "saw_sanity_prompt",
        "observed_stage",
    )

    def __init__(self, req: FightRequest) -> None:
        self.req = req
        self.drops_events: int = 0
        self.times_finished_reported: int | None = None
        self.finished_flag: bool = False
        self.medicine_used: int = 0
        self.expiring_used: int = 0
        self.sanity_before: int | None = None
        self.sanity_cost: int | None = None
        self.drop_totals: dict[str, int] = {}
        self.drop_errors: int = 0
        self.stage_check_failed: bool = False
        self.stage_info_errors: int = 0
        self.saw_sanity_prompt: bool = False
        self.observed_stage: str = ""

    @property
    def battles_done(self) -> int:
        return max(self.drops_events, self.times_finished_reported or 0)

    def on_process_task(self, name: str) -> None:
        if name in FIGHT_SANITY_PROMPT_TASKS:
            self.saw_sanity_prompt = True

    def on_subtask_error(self, subtask: str) -> None:
        if subtask == "RecognizeDrops":
            self.drop_errors += 1
        elif subtask == "CheckStageValid":
            self.stage_check_failed = True

    def on_extra(self, what: str, details: Any) -> tuple[dict[str, Any] | None, str | None]:
        """解析 ``SubTaskExtraInfo (20003)`` 的 ``what`` 与 ``details``。

        返回 ``(progress_payload, guard_reason)``：
        - ``progress_payload`` 非 None 时由 adapter 发出 ``TaskPhase.PROGRESS``；
        - ``guard_reason`` 非 None 时触发运行期熔断（``stage_mismatch`` /
          ``expiring_medicine_used`` / ``medicine_overrun``）。
        """
        if not isinstance(what, str) or what not in FIGHT_EXTRA_WHATS:
            return None, None

        if what == "StageInfoError":
            self.stage_info_errors += 1
            return {"what": what}, None

        if not isinstance(details, Mapping):
            return None, None

        if what == "SanityBeforeStage":
            cur = _opt_int(details, "current_sanity")
            mx = _opt_int(details, "max_sanity")
            if cur is None and mx is None:
                return None, None
            if cur is not None and self.sanity_before is None:
                self.sanity_before = cur
            payload: dict[str, Any] = {"what": what}
            if cur is not None:
                payload["current_sanity"] = cur
            if mx is not None:
                payload["max_sanity"] = mx
            return payload, None

        if what == "FightTimes":
            tf = _opt_int(details, "times_finished")
            series = _opt_int(details, "series")
            cost = _opt_int(details, "sanity_cost")
            raw_fin = details.get("finished")
            fin = raw_fin if isinstance(raw_fin, bool) else None
            if tf is None and series is None and cost is None and fin is None:
                return None, None
            if tf is not None:
                self.times_finished_reported = max(self.times_finished_reported or 0, tf)
            if cost is not None:
                self.sanity_cost = cost
            if fin is True:
                self.finished_flag = True
            payload = {"what": what}
            if tf is not None:
                payload["times_finished"] = tf
            if series is not None:
                payload["series"] = series
            if cost is not None:
                payload["sanity_cost"] = cost
            if fin is not None:
                payload["finished"] = fin
            return payload, None

        if what == "UseMedicine":
            count = _opt_int(details, "count", lo=1, hi=1000)
            if count is None:
                return None, None
            raw_exp = details.get("is_expiring")
            is_exp = raw_exp if isinstance(raw_exp, bool) else False
            if is_exp:
                self.expiring_used += count
            else:
                self.medicine_used += count

            guard: str | None = None
            if is_exp:
                guard = "expiring_medicine_used"
            elif self.medicine_used > self.req.medicine:
                guard = "medicine_overrun"

            payload = {
                "what": what,
                "count": count,
                "is_expiring": is_exp,
                "medicine_used": self.medicine_used,
                "expiring_used": self.expiring_used,
            }
            return payload, guard

        if what == "StageDrops":
            stage_code = ""
            stage_obj = details.get("stage")
            if isinstance(stage_obj, Mapping):
                raw_code = stage_obj.get("stageCode")
                if isinstance(raw_code, str):
                    stripped = raw_code.strip()
                    if _STAGE_INPUT_RE.fullmatch(stripped):
                        stage_code = stripped

            stars = _opt_int(details, "stars", lo=0, hi=3)
            cur_times = _opt_int(details, "cur_times")
            stats_rows = _parse_drop_rows(details.get("stats"))
            drops_rows = _parse_drop_rows(details.get("drops"))

            self.drops_events += 1
            if stats_rows:
                self.drop_totals = dict(stats_rows[:_MAX_DROP_ROWS])
            elif drops_rows:
                for item_id, qty in drops_rows:
                    if item_id in self.drop_totals:
                        self.drop_totals[item_id] += qty
                    elif len(self.drop_totals) < _MAX_DROP_ROWS:
                        self.drop_totals[item_id] = qty

            guard = None
            if stage_code and stage_code != self.req.stage:
                self.observed_stage = stage_code
                guard = "stage_mismatch"

            payload = {
                "what": what,
                "battles_done": self.battles_done,
                "stage_code": stage_code,
            }
            if stars is not None:
                payload["stars"] = stars
            if cur_times is not None:
                payload["cur_times"] = cur_times
            return payload, guard

        return None, None

    def summary(self, *, outcome: str) -> FightSummary:
        if outcome == "stopped":
            stop_reason = "stopped"
        elif self.finished_flag or self.battles_done >= self.req.times:
            stop_reason = "times_reached"
        elif self.saw_sanity_prompt:
            stop_reason = "sanity_exhausted"
        elif self.stage_check_failed:
            stop_reason = "stage_check_failed"
        else:
            stop_reason = "incomplete"

        return FightSummary(
            stage=self.req.stage,
            times_requested=self.req.times,
            medicine_requested=self.req.medicine,
            battles_done=self.battles_done,
            medicine_used=self.medicine_used,
            expiring_used=self.expiring_used,
            sanity_before=self.sanity_before,
            sanity_cost=self.sanity_cost,
            drops=tuple(self.drop_totals.items()),
            drop_errors=self.drop_errors,
            saw_sanity_prompt=self.saw_sanity_prompt,
            stop_reason=stop_reason,
            observed_stage=self.observed_stage,
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "stage": self.req.stage,
            "times_requested": self.req.times,
            "battles_done": self.battles_done,
            "medicine_used": self.medicine_used,
            "expiring_used": self.expiring_used,
            "sanity_before": self.sanity_before,
            "drop_errors": self.drop_errors,
            "observed_stage": self.observed_stage,
        }


# ---------------------------------------------------------------------------
# 内存串行刷关队列
# ---------------------------------------------------------------------------
class FightJobState(enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    STOPPED = "stopped"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(slots=True)
class FightJob:
    job_id: str
    request: FightRequest
    state: FightJobState = FightJobState.QUEUED
    enqueued_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    run_id: str = ""
    summary: FightSummary | None = None
    error_code: str = ""
    cancel_reason: str = ""
    session_id: int | None = None
    origin: str = "manual"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "job_id": self.job_id,
            "stage": self.request.stage,
            "times": self.request.times,
            "medicine": self.request.medicine,
            "state": self.state.value,
            "origin": self.origin,
            "run_id": self.run_id,
            "error_code": self.error_code,
            "cancel_reason": self.cancel_reason,
        }
        if self.summary is not None:
            data["battles_done"] = self.summary.battles_done
            data["medicine_used"] = self.summary.medicine_used
            data["stop_reason"] = self.summary.stop_reason
        return data


class FightQueue:
    """进程内串行 FIFO 刷关队列（不落盘，重启即清空）。"""

    __slots__ = ("_max_pending", "_pending", "_running", "_recent")

    def __init__(
        self,
        *,
        max_pending: int = FIGHT_QUEUE_MAX_PENDING,
        history: int = FIGHT_QUEUE_HISTORY,
    ) -> None:
        self._max_pending = max(1, int(max_pending))
        self._pending: deque[FightJob] = deque()
        self._running: FightJob | None = None
        self._recent: deque[FightJob] = deque(maxlen=max(1, int(history)))

    @property
    def running(self) -> FightJob | None:
        return self._running

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    @property
    def max_pending(self) -> int:
        return self._max_pending

    def assert_can_submit(self) -> None:
        if len(self._pending) >= self._max_pending:
            raise TaskQueueFull(
                task_type="Fight",
                pending=len(self._pending),
                max_pending=self._max_pending,
            )

    def submit(
        self,
        request: FightRequest,
        *,
        session_id: int | None = None,
        origin: str = "manual",
    ) -> tuple[FightJob, int]:
        self.assert_can_submit()
        job = FightJob(
            job_id=uuid.uuid4().hex[:8],
            request=request,
            session_id=session_id,
            origin=origin,
        )
        self._pending.append(job)
        return job, len(self._pending)

    def start_next(self) -> FightJob | None:
        if self._running is not None or not self._pending:
            return None
        job = self._pending.popleft()
        job.state = FightJobState.RUNNING
        job.started_at = time.time()
        self._running = job
        return job

    def finish(
        self,
        job: FightJob,
        *,
        state: FightJobState,
        summary: FightSummary | None = None,
        error_code: str = "",
        cancel_reason: str = "",
    ) -> None:
        job.state = state
        job.finished_at = time.time()
        job.summary = summary
        job.error_code = error_code
        job.cancel_reason = cancel_reason
        if self._running is job:
            self._running = None
        self._recent.append(job)

    def abort_pending(self, reason: str) -> list[FightJob]:
        cancelled: list[FightJob] = []
        now = time.time()
        while self._pending:
            job = self._pending.popleft()
            job.state = FightJobState.CANCELLED
            job.finished_at = now
            job.cancel_reason = reason
            self._recent.append(job)
            cancelled.append(job)
        return cancelled

    def cancel(
        self,
        job_id: str | None = None,
        *,
        reason: str = "user",
    ) -> tuple[list[FightJob], FightJob | None]:
        """取消排队任务，并返回需要叫停的运行中任务（不修改 RUNNING 状态）。"""
        if job_id:
            for idx, job in enumerate(self._pending):
                if job.job_id == job_id:
                    del self._pending[idx]
                    job.state = FightJobState.CANCELLED
                    job.finished_at = time.time()
                    job.cancel_reason = reason
                    self._recent.append(job)
                    return [job], None
            if self._running is not None and self._running.job_id == job_id:
                return [], self._running
            return [], None

        cancelled = self.abort_pending(reason)
        return cancelled, self._running

    def snapshot(self) -> dict[str, Any]:
        return {
            "running": self._running.to_dict() if self._running is not None else None,
            "pending": [job.to_dict() for job in self._pending],
            "recent": [job.to_dict() for job in self._recent],
            "max_pending": self._max_pending,
        }
