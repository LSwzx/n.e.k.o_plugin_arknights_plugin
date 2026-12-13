"""明日方舟国服 GameData 同步、热备回退链与版本守卫（零第三方依赖）。

数据源分工（遵循调研结论）：
* 主数据源：``Kengxxiao/ArknightsGameData``（``zh_CN/gamedata/``）；
* 热备数据源：``ArknightsAssets/ArknightsGamedata``（``cn/gamedata/``，同源同格式）；
* 镜像回退：通过配置传入 HTTPS 镜像前缀列表（不写死短命镜像）；
* 版本守卫：轮询 85 字节 ``data_version.txt`` 并对照鹰角官方 ``ak-conf`` 接口的
  ``resVersion`` / ``clientVersion``；不一致时标明"数据可能不是最新"。
* 合规边界：只在运行期下载到本地 ``data_path("kb")`` 缓存，绝不将原始 JSON 或图片打进发布包。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from ._http import build_kb_opener, fetch_limited
from .builder import KB_ATTRIBUTION, KBDatabaseBusyError, build_knowledge_db, extract_stage_enemy_refs

logger = logging.getLogger(__name__)

__all__ = [
    "KB_ALLOWED_HOSTS",
    "GAMEDATA_FILES",
    "AK_CONF_VERSION_URL",
    "GameDataSource",
    "PRIMARY_SOURCE",
    "BACKUP_SOURCE",
    "VersionCheckResult",
    "SyncResult",
    "GameDataSyncer",
    "is_kb_syncing",
]

_SYNC_LOCK = threading.Lock()
_DEFAULT_SYNC_DEADLINE_S: Final[float] = 240.0
_MAX_EXCEL_BYTES: Final[int] = 128 * 1024 * 1024
_MAX_SMALL_BYTES: Final[int] = 8 * 1024 * 1024
_SAFE_LEVEL_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_./-]+$")


def is_kb_syncing() -> bool:
    """是否有知识库同步线程正在执行。"""
    return _SYNC_LOCK.locked()


def _safe_level_rel(level_id: str) -> str | None:
    """校验上游 ``level_id``，拒绝前导 ``/``、``..`` 段与非法字符，防路径穿越。"""
    if not level_id or not isinstance(level_id, str):
        return None
    norm = level_id.replace("\\", "/").strip()
    if not norm or norm.startswith("/") or not _SAFE_LEVEL_RE.fullmatch(norm):
        return None
    parts = [p for p in norm.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return None
    joined = "/".join(parts)
    if not joined.endswith(".json"):
        joined += ".json"
    return joined

KB_ALLOWED_HOSTS: Final[frozenset[str]] = frozenset({
    "raw.githubusercontent.com",
    "ak-conf.hypergryph.com",
    "prts.wiki",
    "prts.maa.plus",
})
"""知识库模块默认直连的 HTTPS 主机白名单（供 ``plugin.toml`` 与测试单源对齐）。"""

AK_CONF_VERSION_URL: Final[str] = (
    "https://ak-conf.hypergryph.com/config/prod/official/Android/version"
)

KB_USER_AGENT: Final[str] = "YuiKB/0.1 (Arknights companion plugin; non-commercial)"

GAMEDATA_FILES: Final[tuple[str, ...]] = (
    "excel/data_version.txt",
    "excel/character_table.json",
    "excel/char_patch_table.json",
    "excel/skill_table.json",
    "excel/uniequip_table.json",
    "excel/battle_equip_table.json",
    "excel/range_table.json",
    "excel/item_table.json",
    "excel/stage_table.json",
    "excel/enemy_handbook_table.json",
    "excel/gacha_table.json",
    "levels/enemydata/enemy_database.json",
)
"""核心只读拉取清单（总量约 100 MB；单关 JSON 走按需单拉）。"""

_DATA_DATE_RE: Final[re.Pattern[str]] = re.compile(r"on\s+(\d{4}/\d{2}/\d{2})")
_HTML_ERROR_MARKERS: Final[tuple[str, ...]] = ("<!doctype", "<html", "<head", "<body")


def _validate_downloaded_file(rel_path: str, data: bytes) -> None:
    """落盘前校验下载字节：拦截镜像返回的 200 HTML 错误页或损坏 JSON。"""
    if not data:
        raise ValueError(f"下载内容为空: {rel_path}")
    lowered_path = rel_path.lower()
    if lowered_path.endswith(".json"):
        text = data.decode("utf-8")
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError(f"JSON 顶层不是对象: {rel_path} ({type(parsed).__name__})")
        return
    if lowered_path.endswith("data_version.txt"):
        if len(data) > 4096:
            raise ValueError(f"data_version.txt 体积异常: {len(data)} bytes")
        text = data.decode("utf-8").strip()
        low = text.lower()
        if any(marker in low for marker in _HTML_ERROR_MARKERS):
            raise ValueError("data_version.txt 疑似 HTML 错误页")
        if "change:" not in low and "versioncontrol:" not in low:
            raise ValueError("data_version.txt 缺少版本标记")


@dataclass(frozen=True, slots=True)
class GameDataSource:
    """一个上游 GameData 源定义。"""

    name: str
    raw_base_url: str

    def url_for(self, rel_path: str) -> str:
        rel = rel_path.lstrip("/")
        return f"{self.raw_base_url.rstrip('/')}/{rel}"


PRIMARY_SOURCE: Final[GameDataSource] = GameDataSource(
    name="Kengxxiao/ArknightsGameData",
    raw_base_url="https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata",
)

BACKUP_SOURCE: Final[GameDataSource] = GameDataSource(
    name="ArknightsAssets/ArknightsGamedata",
    raw_base_url="https://raw.githubusercontent.com/ArknightsAssets/ArknightsGamedata/master/cn/gamedata",
)


@dataclass(frozen=True, slots=True)
class VersionCheckResult:
    """版本守卫结果。"""

    local_data_version: str
    remote_data_version: str
    remote_source: str
    official_res_version: str
    official_client_version: str
    needs_update: bool
    is_stale: bool
    stale_notice: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "local_data_version": self.local_data_version,
            "remote_data_version": self.remote_data_version,
            "remote_source": self.remote_source,
            "official_res_version": self.official_res_version,
            "official_client_version": self.official_client_version,
            "needs_update": self.needs_update,
            "is_stale": self.is_stale,
            "stale_notice": self.stale_notice,
        }


@dataclass(frozen=True, slots=True)
class SyncResult:
    """一次同步 + 重建的结果。"""

    ok: bool
    updated: bool
    source: str
    data_version: str
    official_res_version: str
    official_client_version: str
    is_stale: bool
    stale_notice: str
    counts: dict[str, int]
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "updated": self.updated,
            "source": self.source,
            "data_version": self.data_version,
            "official_res_version": self.official_res_version,
            "official_client_version": self.official_client_version,
            "is_stale": self.is_stale,
            "stale_notice": self.stale_notice,
            "counts": dict(self.counts),
            "error": self.error,
            "attribution": KB_ATTRIBUTION,
        }


def _normalize_mirrors(mirrors: Sequence[str] | str | None) -> tuple[str, ...]:
    if not mirrors:
        return ()
    if isinstance(mirrors, str):
        items = [part.strip() for part in mirrors.split(",") if part.strip()]
    else:
        items = [str(part).strip() for part in mirrors if str(part).strip()]
    out: list[str] = []
    for item in items:
        parsed = urllib.parse.urlparse(item)
        if parsed.scheme.lower() == "https" and parsed.netloc:
            out.append(item.rstrip("/") + "/")
    return tuple(out)


def _mirror_hosts(mirrors: Sequence[str]) -> frozenset[str]:
    hosts: set[str] = set()
    for prefix in mirrors:
        h = (urllib.parse.urlparse(prefix).hostname or "").lower()
        if h:
            hosts.add(h)
    return frozenset(hosts)


def _extract_version_date(data_version: str) -> str:
    m = _DATA_DATE_RE.search(data_version or "")
    return m.group(1) if m else ""


def _compute_stale_notice(
    *,
    data_version: str,
    official_res_version: str,
    official_client_version: str,
) -> tuple[bool, str]:
    """比较官方 ``resVersion`` 日期（``YY-MM-DD-...``）与本地 ``data_version.txt`` 日期。

    ``data_version.txt`` 格式为 ``Change:130334 on 2026/12/04``，``resVersion`` 头部为
    ``26-12-04-...``。两者日期不同即提示"数据可能不是最新"。
    """
    if not official_res_version or not data_version:
        return (False, "")
    local_date = _extract_version_date(data_version)
    m_res = re.match(r"^(\d{2})-(\d{2})-(\d{2})-", official_res_version.strip())
    if not local_date or not m_res:
        return (False, "")
    official_date = f"20{m_res.group(1)}/{m_res.group(2)}/{m_res.group(3)}"
    if local_date == official_date:
        return (False, "")
    client_hint = f"（客户端 {official_client_version}）" if official_client_version else ""
    return (
        True,
        f"当前知识库数据截至 {local_date}，官方最新资源版本日期为 {official_date}{client_hint}，数据可能不是最新。",
    )


class GameDataSyncer:
    """GameData 拉取、热备切换、镜像回退与版本守卫。"""

    def __init__(
        self,
        kb_dir: Path,
        *,
        sources: Sequence[GameDataSource] = (PRIMARY_SOURCE, BACKUP_SOURCE),
        mirror_prefixes: Sequence[str] | str | None = None,
        use_env_proxy: bool = True,
        timeout: float = 30.0,
        official_version_url: str = AK_CONF_VERSION_URL,
        battle_data_path: Path | None = None,
        opener: urllib.request.OpenerDirector | None = None,
    ) -> None:
        self._kb_dir = Path(kb_dir)
        self._raw_dir = self._kb_dir / "raw"
        self._db_path = self._kb_dir / "arknights_kb.sqlite"
        self._sources = tuple(sources) or (PRIMARY_SOURCE, BACKUP_SOURCE)
        self._mirrors = _normalize_mirrors(mirror_prefixes)
        self._allowed_hosts = frozenset({"raw.githubusercontent.com", "ak-conf.hypergryph.com"}) | _mirror_hosts(
            self._mirrors
        )
        self._use_env_proxy = bool(use_env_proxy)
        self._timeout = float(timeout)
        self._official_version_url = official_version_url
        self._battle_data_path = battle_data_path
        self._custom_opener = opener
        self._opener = (
            opener
            if opener is not None
            else build_kb_opener(allowed_hosts=self._allowed_hosts, use_env_proxy=self._use_env_proxy)
        )

    @property
    def kb_dir(self) -> Path:
        return self._kb_dir

    @property
    def raw_dir(self) -> Path:
        return self._raw_dir

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _candidate_urls(self, source: GameDataSource, rel_path: str) -> list[str]:
        direct = source.url_for(rel_path)
        urls = [direct]
        for prefix in self._mirrors:
            urls.append(f"{prefix}{direct}")
        return urls

    def _fetch_bytes(
        self,
        url: str,
        *,
        max_bytes: int = _MAX_SMALL_BYTES,
        timeout: float | None = None,
    ) -> bytes:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": KB_USER_AGENT,
                "Accept-Encoding": "identity",
            },
        )
        effective_timeout = self._timeout if timeout is None else max(0.1, float(timeout))
        body, _headers, _final = fetch_limited(
            self._opener,
            req,
            max_bytes=max_bytes,
            timeout=effective_timeout,
            allowed_hosts=self._allowed_hosts,
            enforce_https=(self._custom_opener is None),
        )
        return body

    def _fetch_from_sources(
        self,
        rel_path: str,
        *,
        preferred_source: GameDataSource | None = None,
        timeout: float | None = None,
        max_bytes: int | None = None,
    ) -> tuple[bytes, GameDataSource]:
        ordered: list[GameDataSource] = []
        if preferred_source is not None:
            ordered.append(preferred_source)
        for src in self._sources:
            if src not in ordered:
                ordered.append(src)

        limit = (
            max_bytes
            if max_bytes is not None
            else (_MAX_EXCEL_BYTES if rel_path.endswith(".json") and "levels/obt/" not in rel_path else _MAX_SMALL_BYTES)
        )
        last_exc: Exception | None = None
        for src in ordered:
            for url in self._candidate_urls(src, rel_path):
                try:
                    data = self._fetch_bytes(url, max_bytes=limit, timeout=timeout)
                    _validate_downloaded_file(rel_path, data)
                    return data, src
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    logger.debug("kb fetch/validate failed (%s): %s", src.name, type(exc).__name__)
        raise RuntimeError(f"拉取 {rel_path} 失败：{type(last_exc).__name__ if last_exc else 'unknown'}")

    def read_local_data_version(self) -> str:
        ver_path = self._raw_dir / "excel" / "data_version.txt"
        if not ver_path.is_file():
            return ""
        return ver_path.read_text(encoding="utf-8", errors="replace").strip()

    def fetch_official_version(self) -> tuple[str, str]:
        """读取鹰角官方 ``ak-conf`` 版本接口，返回 ``(resVersion, clientVersion)``。失败返回空串。"""
        try:
            raw = self._fetch_bytes(self._official_version_url)
            payload = json.loads(raw.decode("utf-8"))
            if isinstance(payload, Mapping):
                return (
                    str(payload.get("resVersion") or "").strip(),
                    str(payload.get("clientVersion") or "").strip(),
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("ak-conf version check failed: %s", type(exc).__name__)
        return ("", "")

    def check_version(self) -> VersionCheckResult:
        """版本守卫：对比本地 ``data_version.txt``、远端 ``data_version.txt`` 与官方 ``ak-conf``。"""
        local_ver = self.read_local_data_version()
        remote_ver = ""
        remote_src = ""
        try:
            raw, src = self._fetch_from_sources("excel/data_version.txt")
            remote_ver = raw.decode("utf-8", errors="replace").strip()
            remote_src = src.name
        except Exception as exc:  # noqa: BLE001
            logger.warning("remote data_version check failed: %s", type(exc).__name__)

        official_res, official_client = self.fetch_official_version()
        effective_ver = remote_ver or local_ver
        is_stale, stale_notice = _compute_stale_notice(
            data_version=effective_ver,
            official_res_version=official_res,
            official_client_version=official_client,
        )
        needs_update = (not self._db_path.is_file()) or (bool(remote_ver) and remote_ver != local_ver)
        return VersionCheckResult(
            local_data_version=local_ver,
            remote_data_version=remote_ver,
            remote_source=remote_src,
            official_res_version=official_res,
            official_client_version=official_client,
            needs_update=needs_update,
            is_stale=is_stale,
            stale_notice=stale_notice,
        )

    def sync(
        self,
        *,
        force: bool = False,
        files: Sequence[str] = GAMEDATA_FILES,
        deadline_s: float = _DEFAULT_SYNC_DEADLINE_S,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> SyncResult:
        """先查 85 字节 ``data_version.txt``，有变更（或 ``force=True``）时拉取并原子重建 SQLite。"""
        if not _SYNC_LOCK.acquire(blocking=False):
            return SyncResult(
                ok=False,
                updated=False,
                source="",
                data_version=self.read_local_data_version(),
                official_res_version="",
                official_client_version="",
                is_stale=False,
                stale_notice="",
                counts={},
                error="sync_in_progress",
            )
        try:
            return self._sync_locked(
                force=force,
                files=files,
                deadline_s=deadline_s,
                on_progress=on_progress,
            )
        finally:
            _SYNC_LOCK.release()

    def _sync_locked(
        self,
        *,
        force: bool,
        files: Sequence[str],
        deadline_s: float,
        on_progress: Callable[[int, int, str], None] | None,
    ) -> SyncResult:
        deadline = time.monotonic() + max(1.0, float(deadline_s))
        check = self.check_version()
        if not force and not check.needs_update and self._db_path.is_file():
            return SyncResult(
                ok=True,
                updated=False,
                source=check.remote_source or "local",
                data_version=check.local_data_version,
                official_res_version=check.official_res_version,
                official_client_version=check.official_client_version,
                is_stale=check.is_stale,
                stale_notice=check.stale_notice,
                counts={},
            )

        preferred: GameDataSource | None = None
        for src in self._sources:
            if src.name == check.remote_source:
                preferred = src
                break

        used_source = check.remote_source or self._sources[0].name
        total = len(files)
        self._kb_dir.mkdir(parents=True, exist_ok=True)
        staging_dir = Path(tempfile.mkdtemp(prefix="raw.staging-", dir=self._kb_dir))
        staged_rels: list[str] = []
        try:
            # 1) 全部先下载并校验到唯一暂存目录；任一文件失败不碰 live raw_dir 与 data_version.txt
            for idx, rel in enumerate(files, start=1):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("kb sync deadline exceeded")
                data, src = self._fetch_from_sources(
                    rel,
                    preferred_source=preferred,
                    timeout=min(self._timeout, remaining),
                )
                preferred = src
                used_source = src.name
                dest = staging_dir / Path(rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                staged_rels.append(rel)
                if on_progress is not None:
                    on_progress(idx, total, rel)

            ver_staged = staging_dir / "excel" / "data_version.txt"
            data_version = (
                ver_staged.read_text(encoding="utf-8", errors="replace").strip()
                if ver_staged.is_file()
                else check.remote_data_version
            )
            is_stale, stale_notice = _compute_stale_notice(
                data_version=data_version,
                official_res_version=check.official_res_version,
                official_client_version=check.official_client_version,
            )

            # 2) 从已校验的 staging_dir 原子构建 SQLite（失败时不触碰 live raw_dir）
            counts = build_knowledge_db(
                raw_dir=staging_dir,
                db_path=self._db_path,
                battle_data_path=self._battle_data_path,
                meta={
                    "source": used_source,
                    "data_version": data_version,
                    "official_res_version": check.official_res_version,
                    "official_client_version": check.official_client_version,
                    "is_stale": "1" if is_stale else "0",
                    "stale_notice": stale_notice,
                    "synced_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                },
            )

            # 3) 建库成功后再清理旧单关缓存并晋升到 raw_dir，且 excel/data_version.txt 最后写入
            levels_dir = self._raw_dir / "levels"
            if levels_dir.is_dir():
                for child in levels_dir.iterdir():
                    if child.name == "enemydata":
                        continue
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)

            ordered_promote = [r for r in staged_rels if not r.lower().endswith("data_version.txt")]
            ordered_promote.extend(r for r in staged_rels if r.lower().endswith("data_version.txt"))
            for rel in ordered_promote:
                src_file = staging_dir / Path(rel)
                dst_file = self._raw_dir / Path(rel)
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src_file, dst_file)

            return SyncResult(
                ok=True,
                updated=True,
                source=used_source,
                data_version=data_version,
                official_res_version=check.official_res_version,
                official_client_version=check.official_client_version,
                is_stale=is_stale,
                stale_notice=stale_notice,
                counts=counts,
            )
        except KBDatabaseBusyError:
            logger.warning("GameData sync failed: database file busy during replace")
            return SyncResult(
                ok=False,
                updated=False,
                source=used_source,
                data_version=check.local_data_version,
                official_res_version=check.official_res_version,
                official_client_version=check.official_client_version,
                is_stale=check.is_stale,
                stale_notice=check.stale_notice,
                counts={},
                error="db_busy",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("GameData sync failed: %s", type(exc).__name__)
            return SyncResult(
                ok=False,
                updated=False,
                source=used_source,
                data_version=check.local_data_version,
                official_res_version=check.official_res_version,
                official_client_version=check.official_client_version,
                is_stale=check.is_stale,
                stale_notice=check.stale_notice,
                counts={},
                error=type(exc).__name__,
            )
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

    def fetch_stage_enemy_refs(self, stage_id: str, level_id: str = "") -> list[dict[str, Any]]:
        """按需单拉单关 JSON（严格防路径穿越；先 ``levels/<levelId>.json``，回退 ``levels/obt/main/level_<stageId>.json``）。"""
        rel_candidates: list[str] = []
        safe_lvl = _safe_level_rel(level_id)
        if safe_lvl is not None:
            rel_candidates.append(f"levels/{safe_lvl}")
            lowered = safe_lvl.lower()
            if lowered != safe_lvl:
                rel_candidates.append(f"levels/{lowered}")
        safe_stage = _safe_level_rel(f"obt/main/level_{stage_id}")
        if safe_stage is not None:
            rel_candidates.append(f"levels/{safe_stage}")

        levels_root = (self._raw_dir / "levels").resolve()
        for rel in rel_candidates:
            local_path = (self._raw_dir / Path(rel)).resolve()
            if not local_path.is_relative_to(levels_root):
                continue
            if local_path.is_file():
                try:
                    return extract_stage_enemy_refs(json.loads(local_path.read_text(encoding="utf-8")))
                except Exception:
                    pass
            try:
                raw, _src = self._fetch_from_sources(rel, max_bytes=_MAX_SMALL_BYTES)
                payload = json.loads(raw.decode("utf-8"))
                if not isinstance(payload, Mapping):
                    continue
                local_path.parent.mkdir(parents=True, exist_ok=True)
                part = local_path.with_name(f"{local_path.name}.part")
                part.write_bytes(raw)
                os.replace(part, local_path)
                return extract_stage_enemy_refs(payload)
            except Exception:
                continue
        return []
