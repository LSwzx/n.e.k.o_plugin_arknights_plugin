"""Fight 玩家确认意图存储（纯同步、线程安全、单槽、惰性 TTL）。

依赖方向（单向）：
    companion/fight_intent.py --> maa/fight.py, maa/errors.py

刻意不 import ``asyncio`` / ``plugin.sdk`` / ``maa.runtime`` / ``maa.adapter``，
也不起任何后台定时器（TTL 在读取与确认入口处惰性判定）。
"""

from __future__ import annotations

import enum
import math
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from ..maa.errors import TaskConfirmExpired, TaskConfirmPending

__all__ = [
    "FIGHT_INTENT_TTL_S",
    "FIGHT_INTENT_RECENT",
    "FIGHT_EVENTS_RING",
    "IntentState",
    "FightIntent",
    "FightIntentStore",
    "IntentStore",
]

FIGHT_INTENT_TTL_S: Final[float] = 120.0
FIGHT_INTENT_RECENT: Final[int] = 5
FIGHT_EVENTS_RING: Final[int] = 20


class IntentState(enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass(slots=True)
class FightIntent:
    intent_id: str
    request: Any
    session_id: int | None
    created_at: float
    expires_at: float
    state: IntentState = IntentState.PENDING
    resolved_reason: str = ""
    job_id: str = ""
    card: Any = None


def _default_fight_describe(req: Any) -> dict[str, Any]:
    return {
        "stage": req.stage,
        "times": req.times,
        "medicine": req.medicine,
    }


def _intent_id_matches(expected: str, provided: str) -> bool:
    """常量时间比较意图 id；两侧先编码成 bytes。

    ``secrets.compare_digest`` 对含非 ASCII 字符的 ``str`` 会抛 ``TypeError``：
    卡片/面板传进来的任意字符串（如 ``"确认卡"``）因此能把"已失效/未知"
    变成未捕获异常。编码成 bytes 后任意输入都只会得到 False。
    """
    if not provided:
        return False
    return secrets.compare_digest(
        expected.encode("utf-8", "surrogatepass"),
        provided.encode("utf-8", "surrogatepass"),
    )


class FightIntentStore:
    """单槽确认意图存储：同一时刻最多一张 PENDING。"""

    __slots__ = ("_lock", "_slot", "_recent", "_ttl", "_clock", "_task_type", "_describe")

    def __init__(
        self,
        *,
        ttl_s: float = FIGHT_INTENT_TTL_S,
        history: int = FIGHT_INTENT_RECENT,
        clock: Callable[[], float] = time.monotonic,
        task_type: str = "Fight",
        describe: Callable[[Any], dict[str, Any]] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._slot: FightIntent | None = None
        self._recent: deque[FightIntent] = deque(maxlen=max(1, int(history)))
        self._ttl = max(1.0, float(ttl_s))
        self._clock = clock
        self._task_type = str(task_type or "Fight")
        self._describe = describe or _default_fight_describe

    def _expire_locked(self, now: float) -> FightIntent | None:
        slot = self._slot
        if slot is not None and now >= slot.expires_at:
            self._slot = None
            slot.state = IntentState.EXPIRED
            slot.resolved_reason = "expired"
            self._recent.append(slot)
            return slot
        return None

    def expire_due(self) -> FightIntent | None:
        """若槽内意图已过期则归档为 EXPIRED 并返回（供调用方更新卡片）。"""
        with self._lock:
            return self._expire_locked(self._clock())

    def create(self, req: Any, *, session_id: int | None) -> FightIntent:
        """创建单槽确认意图；若已有未过期的待确认则抛 ``TaskConfirmPending``。"""
        with self._lock:
            now = self._clock()
            self._expire_locked(now)
            if self._slot is not None:
                rem = max(1, int(math.ceil(self._slot.expires_at - now)))
                raise TaskConfirmPending(task_type=self._task_type, expires_in_s=rem)
            intent = FightIntent(
                intent_id=secrets.token_urlsafe(16),
                request=req,
                session_id=session_id,
                created_at=now,
                expires_at=now + self._ttl,
            )
            self._slot = intent
            return intent

    def take(self, intent_id: str) -> FightIntent:
        """原子取出并清空槽位；用 ``secrets.compare_digest`` 校验（先编码成 bytes）。"""
        raw_id = intent_id if isinstance(intent_id, str) else ""
        with self._lock:
            now = self._clock()
            slot = self._slot
            if slot is not None and raw_id and _intent_id_matches(slot.intent_id, raw_id):
                self._slot = None
                if now >= slot.expires_at:
                    slot.state = IntentState.EXPIRED
                    slot.resolved_reason = "expired"
                    self._recent.append(slot)
                    raise TaskConfirmExpired(
                        task_type=self._task_type,
                        reason="expired",
                        ttl_s=int(self._ttl),
                    )
                return slot
            self._expire_locked(now)
            if raw_id:
                for item in self._recent:
                    if _intent_id_matches(item.intent_id, raw_id):
                        reason = "expired" if item.state is IntentState.EXPIRED else "resolved"
                        raise TaskConfirmExpired(
                            task_type=self._task_type,
                            reason=reason,
                            ttl_s=int(self._ttl),
                        )
            raise TaskConfirmExpired(
                task_type=self._task_type,
                reason="unknown",
                ttl_s=int(self._ttl),
            )

    def archive(self, intent: FightIntent, state: IntentState, reason: str = "") -> None:
        """写入终态并归档到 recent（已取出的意图绝不复活）。"""
        with self._lock:
            intent.state = state
            intent.resolved_reason = reason
            if self._slot is intent:
                self._slot = None
            if intent not in self._recent:
                self._recent.append(intent)

    def cancel_all(self, reason: str) -> list[FightIntent]:
        """取消槽内待确认意图并返回列表。"""
        with self._lock:
            slot = self._slot
            if slot is None:
                return []
            self._slot = None
            slot.state = IntentState.CANCELLED
            slot.resolved_reason = reason
            self._recent.append(slot)
            return [slot]

    def pending_view(self) -> dict[str, Any] | None:
        """面板专用视图（含 ``intent_id``；调用方须确保绝不外泄给模型或快照）。"""
        with self._lock:
            now = self._clock()
            self._expire_locked(now)
            slot = self._slot
            if slot is None:
                return None
            return {
                "intent_id": slot.intent_id,
                **self._describe(slot.request),
                "expires_in_s": max(0, int(math.ceil(slot.expires_at - now))),
            }

    def recent_view(self) -> list[dict[str, Any]]:
        """最近已处理的确认记录（**不含** ``intent_id``）。"""
        with self._lock:
            return [
                {
                    **self._describe(item.request),
                    "state": item.state.value,
                    "resolved_reason": item.resolved_reason,
                    "job_id": item.job_id,
                }
                for item in self._recent
            ]


IntentStore = FightIntentStore
