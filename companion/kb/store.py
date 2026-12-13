"""结构化 SQLite 知识库确定性查询接口（第一层硬数据）。

提供调研文档第 4 步要求的四组精确查询函数：
* :meth:`KnowledgeStore.find_operator` —— 名字/外号/多语言查干员（阿米娅返回全部三个形态）；
* :meth:`KnowledgeStore.get_operator` —— 取完整干员结构化数据、指定精/级插值面板与 Markdown 卡片；
* :meth:`KnowledgeStore.stage_enemies` —— 关卡代号 ↔ stageId 解析 + 敌人图鉴与战斗数值；
* :meth:`KnowledgeStore.material_stages` —— 材料 → 掉落关卡与理智消耗（不编造掉率统计）。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ..sanitize import sanitize_external_text
from .builder import KB_ATTRIBUTION
from .cleaner import interpolate_attributes, normalize_query_key
from .prts import PRTS_LICENSE_NOTICE, PrtsChunk

__all__ = ["KnowledgeStore"]


def _like_escape(text: str) -> str:
    """转义 SQLite LIKE 通配符（\\、%、_），配合 ``ESCAPE '\\'`` 使用。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class KnowledgeStore:
    """只读 SQLite 确定性查询层；RAG 独立存放在 ``arknights_lore.sqlite``。"""

    __slots__ = ("_db_path", "_lore_db_path", "_item_map_cache", "_item_map_mtime")

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._lore_db_path = self._db_path.with_name("arknights_lore.sqlite")
        self._item_map_cache: dict[str, str] = {}
        self._item_map_mtime: float = -1.0

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def lore_db_path(self) -> Path:
        return self._lore_db_path

    def is_ready(self) -> bool:
        if not self._db_path.is_file():
            return False
        try:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='operators'"
                ).fetchone()
                return row is not None
            finally:
                conn.close()
        except sqlite3.Error:
            return False

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _connect_lore(self) -> sqlite3.Connection:
        self._migrate_legacy_rag_if_needed()
        conn = sqlite3.connect(str(self._lore_db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _migrate_legacy_rag_if_needed(self) -> None:
        """首次升级兼容：若旧 ``arknights_kb.sqlite`` 里有 ``rag_chunks`` 而新库不存在，则一次性迁移。"""
        if self._lore_db_path.is_file() or not self._db_path.is_file():
            return
        try:
            old_conn = sqlite3.connect(str(self._db_path))
            try:
                has_rag = old_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='rag_chunks'"
                ).fetchone()
            finally:
                old_conn.close()
            if has_rag is None:
                return
            self._lore_db_path.parent.mkdir(parents=True, exist_ok=True)
            new_conn = sqlite3.connect(str(self._lore_db_path))
            try:
                self._ensure_rag_table(new_conn)
                new_conn.execute("ATTACH DATABASE ? AS legacy", (str(self._db_path),))
                new_conn.execute(
                    """
                    INSERT OR IGNORE INTO rag_chunks(
                        chunk_id, source, title, section, url, oldid, updated_at, license, content
                    )
                    SELECT chunk_id, source, title, section, url, oldid, updated_at, license, content
                    FROM legacy.rag_chunks
                    """
                )
                new_conn.commit()
                new_conn.execute("DETACH DATABASE legacy")
            finally:
                new_conn.close()
        except sqlite3.Error:
            return

    def _get_item_map(self, conn: sqlite3.Connection) -> dict[str, str]:
        try:
            mtime = self._db_path.stat().st_mtime
        except OSError:
            mtime = -1.0
        if mtime != self._item_map_mtime or not self._item_map_cache:
            rows = conn.execute("SELECT item_id, name FROM items").fetchall()
            self._item_map_cache = {str(r["item_id"]): str(r["name"]) for r in rows}
            self._item_map_mtime = mtime
        return self._item_map_cache
    def _meta(self, conn: sqlite3.Connection) -> dict[str, str]:
        rows = conn.execute("SELECT key, value FROM meta").fetchall()
        return {str(r["key"]): str(r["value"]) for r in rows}

    def version_status(self) -> dict[str, Any]:
        """返回知识库版本、条目计数与是否过期提示。"""
        if not self.is_ready():
            return {
                "ready": False,
                "source": "",
                "data_version": "",
                "official_res_version": "",
                "official_client_version": "",
                "is_stale": False,
                "stale_notice": "",
                "counts": {},
                "attribution": KB_ATTRIBUTION,
            }
        conn = self._connect()
        try:
            meta = self._meta(conn)
            counts = {}
            for table in ("operators", "items", "stages", "enemies"):
                row = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
                counts[table] = int(row["c"]) if row else 0
            return {
                "ready": True,
                "source": meta.get("source", ""),
                "data_version": meta.get("data_version", ""),
                "official_res_version": meta.get("official_res_version", ""),
                "official_client_version": meta.get("official_client_version", ""),
                "synced_at": meta.get("synced_at", ""),
                "is_stale": meta.get("is_stale") == "1",
                "stale_notice": meta.get("stale_notice", ""),
                "counts": counts,
                "attribution": meta.get("attribution", KB_ATTRIBUTION),
            }
        finally:
            conn.close()

    def find_operator(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        """按中文名 / 外文名 / 繁体 / 外号 / char_id 查找干员。

        精确别名命中优先（如 ``"阿米娅"`` 返回术师/近卫/医疗全部三个形态），未命中再走子串模糊查。
        """
        key = normalize_query_key(query)
        if not key or not self.is_ready():
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT DISTINCT o.char_id, o.name, o.appellation, o.profession, o.profession_cn,
                       o.sub_profession, o.rarity, o.position
                FROM operator_aliases a
                JOIN operators o ON o.char_id = a.char_id
                WHERE a.alias_key = ?
                ORDER BY o.rarity DESC, o.char_id ASC
                LIMIT ?
                """,
                (key, int(limit)),
            ).fetchall()
            if not rows:
                like_pat = f"%{_like_escape(key)}%"
                rows = conn.execute(
                    """
                    SELECT DISTINCT o.char_id, o.name, o.appellation, o.profession, o.profession_cn,
                           o.sub_profession, o.rarity, o.position
                    FROM operator_aliases a
                    JOIN operators o ON o.char_id = a.char_id
                    WHERE a.alias_key LIKE ? ESCAPE '\\'
                    ORDER BY o.rarity DESC, o.char_id ASC
                    LIMIT ?
                    """,
                    (like_pat, int(limit)),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_operator(
        self,
        char_id_or_name: str,
        *,
        elite: int | None = None,
        level: int | None = None,
        detail: str = "brief",
    ) -> dict[str, Any] | None:
        """获取干员完整结构化数据、指定精英阶段与等级的插值属性；``detail='brief'`` 精简技能等级并省略 ``card_md``。"""
        if not char_id_or_name or not self.is_ready():
            return None
        key = normalize_query_key(char_id_or_name)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM operators WHERE lower(char_id) = ?",
                (key,),
            ).fetchone()
            other_forms: list[dict[str, Any]] = []
            if row is None:
                matches = self.find_operator(char_id_or_name, limit=10)
                if not matches:
                    return None
                picked_id = matches[0]["char_id"]
                other_forms = matches[1:]
                row = conn.execute(
                    "SELECT * FROM operators WHERE char_id = ?",
                    (picked_id,),
                ).fetchone()
                if row is None:
                    return None

            meta = self._meta(conn)
            phases = json.loads(row["phases_json"])
            skills = json.loads(row["skills_json"])
            talents = json.loads(row["talents_json"])
            modules = json.loads(row["modules_json"])
            evolve_costs = json.loads(row["evolve_cost_json"])
            skill_lvlup = json.loads(row["skill_lvlup_json"])

            item_map = self._get_item_map(conn)
            for ec in evolve_costs:
                for c in ec.get("costs") or ():
                    c["name"] = item_map.get(c["id"], c["id"])
            for sc in skill_lvlup:
                for c in sc.get("costs") or ():
                    c["name"] = item_map.get(c["id"], c["id"])

            # brief 模式精简技能等级（仅保留 Lv.7 与最高专精，减小 LLM 上下文体积）
            full_mode = str(detail or "brief").strip().lower() == "full"
            if not full_mode:
                compact_skills: list[dict[str, Any]] = []
                for sk in skills:
                    lvs = sk.get("levels") or []
                    picked = [lv for lv in lvs if lv.get("level") in (7, 10)]
                    if not picked and lvs:
                        picked = [lvs[-1]]
                    compact_skills.append({
                        "skill_id": sk.get("skill_id"),
                        "name": sk.get("name"),
                        "levels": picked,
                    })
                skills = compact_skills

            # 属性关键帧线性插值
            stats_view: dict[str, Any] = {}
            if phases:
                phase_idx = (len(phases) - 1) if elite is None else max(0, min(int(elite), len(phases) - 1))
                phase_obj = phases[phase_idx]
                max_lvl = int(phase_obj.get("maxLevel") or 1)
                target_lvl = max_lvl if level is None else max(1, min(int(level), max_lvl))
                stats_view = {
                    "elite": phase_idx,
                    "level": target_lvl,
                    "max_level": max_lvl,
                    "attributes": interpolate_attributes(
                        phase_obj.get("attributesKeyFrames") or (), target_lvl
                    ),
                }

            result: dict[str, Any] = {
                "char_id": row["char_id"],
                "name": row["name"],
                "appellation": row["appellation"],
                "profession": row["profession"],
                "profession_cn": row["profession_cn"],
                "sub_profession": row["sub_profession"],
                "position": row["position"],
                "rarity": row["rarity"],
                "tags": json.loads(row["tags_json"]),
                "trait": row["trait"],
                "talents": talents,
                "stats": stats_view,
                "skills": skills,
                "modules": modules,
                "evolve_costs": evolve_costs,
                "skill_lvlup_costs": skill_lvlup,
                "other_forms": other_forms,
                "detail": "full" if full_mode else "brief",
                "data_version": meta.get("data_version", ""),
                "is_stale": meta.get("is_stale") == "1",
                "stale_notice": meta.get("stale_notice", ""),
                "attribution": meta.get("attribution", KB_ATTRIBUTION),
            }
            if full_mode:
                result["card_md"] = row["card_md"]
            return result
        finally:
            conn.close()

    def stage_enemies(
        self,
        stage_id_or_code: str,
        *,
        level_fetcher: Callable[[str, str], list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any] | None:
        """按关卡 id（``main_01-07``）或代号（``1-7``）查关卡信息与敌人图鉴/数值。

        网络拉取前先关闭 SQLite 连接，避免 Windows 上阻塞 ``os.replace`` 重建库。
        """
        if not stage_id_or_code or not self.is_ready():
            return None
        key = normalize_query_key(stage_id_or_code)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM stages WHERE lower(stage_id) = ? OR code_norm = ? ORDER BY stage_id ASC LIMIT 1",
                (key, key),
            ).fetchone()
            if row is None:
                return None
            stage_info = dict(row)
            meta = self._meta(conn)
        finally:
            conn.close()

        enemy_refs = json.loads(stage_info["enemies_json"])
        if not enemy_refs and level_fetcher is not None:
            fetched = level_fetcher(stage_info["stage_id"], stage_info["level_id"])
            if fetched:
                enemy_refs = fetched
                wconn = self._connect()
                try:
                    wconn.execute(
                        "UPDATE stages SET enemies_json = ? WHERE stage_id = ?",
                        (json.dumps(enemy_refs, ensure_ascii=False), stage_info["stage_id"]),
                    )
                    wconn.commit()
                finally:
                    wconn.close()

        enemies_out: list[dict[str, Any]] = []
        rconn = self._connect()
        try:
            for ref in enemy_refs:
                eid = ref.get("id")
                lvl = int(ref.get("level") or 0)
                erow = rconn.execute(
                    "SELECT * FROM enemies WHERE enemy_id = ?",
                    (eid,),
                ).fetchone()
                if erow is None:
                    enemies_out.append({"enemy_id": eid, "level": lvl, "name": eid})
                    continue
                stats_list = json.loads(erow["stats_json"])
                picked_stats = None
                for st in stats_list:
                    if st.get("level") == lvl:
                        picked_stats = st
                        break
                if picked_stats is None and stats_list:
                    picked_stats = stats_list[0]
                enemies_out.append({
                    "enemy_id": erow["enemy_id"],
                    "level": lvl,
                    "name": erow["name"],
                    "enemy_level": erow["enemy_level"],
                    "damage_type": erow["damage_type"],
                    "description": erow["description"],
                    "ability": erow["ability"],
                    "attributes": picked_stats.get("attributes") if isinstance(picked_stats, dict) else {},
                })
        finally:
            rconn.close()

        return {
            "stage_id": stage_info["stage_id"],
            "code": stage_info["code"],
            "name": stage_info["name"],
            "zone_id": stage_info["zone_id"],
            "ap_cost": stage_info["ap_cost"],
            "danger_level": stage_info["danger_level"],
            "drops": json.loads(stage_info["drops_json"]),
            "enemies": enemies_out,
            "data_version": meta.get("data_version", ""),
            "is_stale": meta.get("is_stale") == "1",
            "stale_notice": meta.get("stale_notice", ""),
            "attribution": meta.get("attribution", KB_ATTRIBUTION),
        }

    def material_stages(self, item_id_or_name: str) -> dict[str, Any] | None:
        """按材料 id 或中文名查询掉落关卡及各关理智消耗（不含掉率统计，绝不编造）。"""
        if not item_id_or_name or not self.is_ready():
            return None
        key = normalize_query_key(item_id_or_name)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM items WHERE lower(item_id) = ? OR lower(name) = ? LIMIT 1",
                (key, key),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT * FROM items WHERE lower(name) LIKE ? ESCAPE '\\' ORDER BY length(name) ASC LIMIT 1",
                    (f"%{_like_escape(key)}%",),
                ).fetchone()
            if row is None:
                return None

            meta = self._meta(conn)
            raw_drops = json.loads(row["stage_drops_json"])
            stages_out: list[dict[str, Any]] = []
            for drop in raw_drops:
                sid = drop.get("stage_id")
                srow = conn.execute(
                    "SELECT stage_id, code, name, ap_cost, danger_level FROM stages WHERE stage_id = ?",
                    (sid,),
                ).fetchone()
                stages_out.append({
                    "stage_id": sid,
                    "code": srow["code"] if srow else sid,
                    "name": srow["name"] if srow else "",
                    "ap_cost": srow["ap_cost"] if srow else None,
                    "danger_level": srow["danger_level"] if srow else "",
                    "occ_per": drop.get("occ_per", ""),
                    "occ_per_cn": drop.get("occ_per_cn", ""),
                })

            return {
                "item_id": row["item_id"],
                "name": row["name"],
                "item_type": row["item_type"],
                "rarity": row["rarity"],
                "description": row["description"],
                "usage": row["usage"],
                "stages": stages_out,
                "drop_rate_note": "游戏原始数据不含实测掉率与期望理智，掉落概率档位仅供参考。",
                "data_version": meta.get("data_version", ""),
                "is_stale": meta.get("is_stale") == "1",
                "stale_notice": meta.get("stale_notice", ""),
                "attribution": meta.get("attribution", KB_ATTRIBUTION),
            }
        finally:
            conn.close()

    def resolve_stage_id(self, stage_id_or_code: str) -> tuple[str, str] | None:
        """把 ``1-7`` 或 ``main_01-07`` 解析为 ``(stage_id, code)``（供 MAA 作业站查询防踩坑）。"""
        if not stage_id_or_code or not self.is_ready():
            return None
        key = normalize_query_key(stage_id_or_code)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT stage_id, code FROM stages WHERE lower(stage_id) = ? OR code_norm = ? "
                "ORDER BY stage_id ASC LIMIT 1",
                (key, key),
            ).fetchone()
            if row is None:
                return None
            return (str(row["stage_id"]), str(row["code"]))
        finally:
            conn.close()

    def _ensure_rag_table(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS rag_chunks (
                chunk_id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                title TEXT NOT NULL,
                section TEXT NOT NULL,
                url TEXT NOT NULL,
                oldid TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                license TEXT NOT NULL,
                content TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rag_chunks_title ON rag_chunks(title)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rag_chunks_source ON rag_chunks(source)")

    def upsert_rag_chunks(self, chunks: Sequence[PrtsChunk | Mapping[str, Any]]) -> int:
        """写入或更新 PRTS 设定/档案/黑话分块到独立 ``arknights_lore.sqlite``（与 GameData 彻底解耦）。"""
        if not chunks:
            return 0
        self._lore_db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect_lore()
        try:
            self._ensure_rag_table(conn)
            rows: list[tuple[str, str, str, str, str, str, str, str, str]] = []
            for item in chunks:
                d = item.to_dict() if isinstance(item, PrtsChunk) else dict(item)
                cid = str(d.get("chunk_id") or "")
                content = str(d.get("content") or "").strip()
                if not cid or not content:
                    continue
                rows.append((
                    cid,
                    str(d.get("source") or "prts"),
                    str(d.get("title") or ""),
                    str(d.get("section") or ""),
                    str(d.get("url") or ""),
                    str(d.get("oldid") or ""),
                    str(d.get("updated_at") or ""),
                    str(d.get("license") or "CC BY-NC-SA 4.0"),
                    content,
                ))
            conn.executemany(
                """
                INSERT OR REPLACE INTO rag_chunks(
                    chunk_id, source, title, section, url, oldid, updated_at, license, content
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.commit()
            return len(rows)
        finally:
            conn.close()

    def search_lore(
        self,
        query: str,
        *,
        limit: int = 5,
        source: str | None = None,
    ) -> dict[str, Any]:
        """在独立 ``arknights_lore.sqlite`` 中做 LIKE 预筛 + 中文二元组打分，输出经消毒且标 ``untrusted_content``。"""
        q_norm = normalize_query_key(query)
        self._migrate_legacy_rag_if_needed()
        if not q_norm or not self._lore_db_path.is_file():
            return {
                "query": query,
                "results": [],
                "untrusted_content": True,
                "license": PRTS_LICENSE_NOTICE,
            }

        tokens = [t for t in q_norm.split(" ") if t]
        compact = q_norm.replace(" ", "")
        bigrams = {compact[i : i + 2] for i in range(len(compact) - 1)} if len(compact) >= 2 else set()

        conn = self._connect_lore()
        try:
            has_table = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='rag_chunks'"
            ).fetchone()
            if has_table is None:
                return {
                    "query": query,
                    "results": [],
                    "untrusted_content": True,
                    "license": PRTS_LICENSE_NOTICE,
                }
            # 用转义后的 LIKE 对 title/content 做预筛，减少全表加载
            pre_terms = list(tokens[:4])
            if not pre_terms and bigrams:
                pre_terms = sorted(bigrams)[:4]
            where_clauses: list[str] = []
            params: list[Any] = []
            if source:
                where_clauses.append("source = ?")
                params.append(source)
            if pre_terms:
                or_parts = []
                for term in pre_terms:
                    pat = f"%{_like_escape(term)}%"
                    or_parts.append("(lower(title) LIKE ? ESCAPE '\\' OR lower(content) LIKE ? ESCAPE '\\')")
                    params.extend([pat, pat])
                where_clauses.append("(" + " OR ".join(or_parts) + ")")
            sql = "SELECT * FROM rag_chunks"
            if where_clauses:
                sql += " WHERE " + " AND ".join(where_clauses)
            rows = conn.execute(sql, params).fetchall()
            if not rows and bigrams:
                # 整词未命中时退回二元组预筛（中文词切分差异兜底）
                bg_list = sorted(bigrams)[:6]
                bg_clauses = []
                bg_params: list[Any] = []
                if source:
                    bg_clauses.append("source = ?")
                    bg_params.append(source)
                or_parts = []
                for bg in bg_list:
                    pat = f"%{_like_escape(bg)}%"
                    or_parts.append("(lower(title) LIKE ? ESCAPE '\\' OR lower(content) LIKE ? ESCAPE '\\')")
                    bg_params.extend([pat, pat])
                bg_clauses.append("(" + " OR ".join(or_parts) + ")")
                rows = conn.execute(
                    "SELECT * FROM rag_chunks WHERE " + " AND ".join(bg_clauses),
                    bg_params,
                ).fetchall()
        finally:
            conn.close()

        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            title_low = str(r["title"]).lower()
            sec_low = str(r["section"]).lower()
            body_low = str(r["content"]).lower()
            haystack = f"{title_low} {sec_low} {body_low}"
            score = 0.0
            if q_norm in title_low:
                score += 10.0
            if q_norm in body_low:
                score += 6.0
            for tok in tokens:
                if tok in title_low:
                    score += 4.0
                if tok in sec_low:
                    score += 2.0
                if tok in body_low:
                    score += 2.0
            if bigrams:
                hits = sum(1 for bg in bigrams if bg in haystack)
                score += (hits / len(bigrams)) * 3.0
            if score > 0.0:
                scored.append((
                    round(score, 3),
                    {
                        "chunk_id": r["chunk_id"],
                        "source": r["source"],
                        "title": sanitize_external_text(r["title"], limit=80),
                        "section": sanitize_external_text(r["section"], limit=60),
                        "url": r["url"],
                        "oldid": r["oldid"],
                        "updated_at": r["updated_at"],
                        "license": r["license"],
                        "content": sanitize_external_text(r["content"], limit=500),
                        "score": round(score, 3),
                    },
                ))
        scored.sort(key=lambda pair: (-pair[0], pair[1]["chunk_id"]))
        capped = max(1, min(int(limit), 10))
        return {
            "query": query,
            "results": [item for _, item in scored[:capped]],
            "untrusted_content": True,
            "license": PRTS_LICENSE_NOTICE,
        }
