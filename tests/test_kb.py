"""结构化知识库测试（K 组，零第三方依赖，不访问真实外网）。

覆盖调研文档第 1~5 步的核心契约：
* K01 · 四条数据清洗红线（先填值再去标签保留 <获得时>、TIER_x/整数星级、过滤 token_/trap_/isNotObtainable、属性关键帧线性插值）；
* K02 · 敌人数值 {m_defined: false} 解包为 None（绝不当 0）与 0 级基线继承；
* K03 · SQLite 建库 + Markdown 干员卡片 + 阿米娅三形态（character_table + char_patch_table）+ battle_data 别名 + 外号/异格隔离；
* K04 · 四个确定性查询接口（find_operator / get_operator / stage_enemies / material_stages）；
* K05 · 版本守卫（ak-conf resVersion 对比与 stale_notice）+ 主源失败自动切热备（Kengxxiao → ArknightsAssets）+ 增量跳过；
* K06 · CompanionService 知识库入口集成（未建库报错不编造、建库后精确查数、不泄漏本地路径）。
"""

from __future__ import annotations

import asyncio
import http.server
import importlib
import json
import sys
import tempfile
import threading
import types
import urllib.request
from pathlib import Path
from typing import Any

import _bootstrap
import _runner as R
from _runner import case

PLUGIN_ROOT = _bootstrap.PLUGIN_ROOT


def _ensure_stub_pkg() -> None:
    if "arknights_plugin" not in sys.modules:
        stub = types.ModuleType("arknights_plugin")
        stub.__path__ = [str(PLUGIN_ROOT)]
        stub.__package__ = "arknights_plugin"
        sys.modules["arknights_plugin"] = stub


def _kb_mod() -> Any:
    _ensure_stub_pkg()
    return importlib.import_module("arknights_plugin.companion.kb")


def _sample_gamedata() -> dict[str, Any]:
    """构造最小真实形态的 GameData 样本集（覆盖干员、升变、技能、模组、材料、关卡、敌人）。"""
    return {
        "excel/data_version.txt": "VersionControl:80.2.0\nChange:130334 on 2026/12/04\n",
        "excel/character_table.json": {
            "char_002_amiya": {
                "name": "阿米娅",
                "appellation": "Amiya",
                "profession": "CASTER",
                "subProfessionId": "corecaster",
                "position": "RANGED",
                "tagList": ["输出"],
                "rarity": "TIER_5",
                "isNotObtainable": False,
                "description": "攻击造成<@ba.vup>法术伤害</>，<获得时>可切换形态",
                "talents": [
                    {
                        "candidates": [
                            {
                                "name": "情绪吸收",
                                "description": "攻击敌人时额外回复<@ba.vup>{sp}</>点技力",
                                "blackboard": [{"key": "sp", "value": 2}],
                                "unlockCondition": {"phase": 2, "level": 1},
                                "requiredPotentialRank": 0,
                            }
                        ]
                    }
                ],
                "phases": [
                    {
                        "maxLevel": 50,
                        "attributesKeyFrames": [
                            {"level": 1, "data": {"maxHp": 699, "atk": 276, "def": 48, "magicResistance": 10.0, "cost": 18, "blockCnt": 1}},
                            {"level": 50, "data": {"maxHp": 958, "atk": 390, "def": 81, "magicResistance": 10.0, "cost": 18, "blockCnt": 1}},
                        ],
                        "evolveCost": None,
                    },
                    {
                        "maxLevel": 70,
                        "attributesKeyFrames": [
                            {"level": 1, "data": {"maxHp": 958, "atk": 390, "def": 81, "magicResistance": 15.0, "cost": 20, "blockCnt": 1}},
                            {"level": 70, "data": {"maxHp": 1198, "atk": 502, "def": 108, "magicResistance": 15.0, "cost": 20, "blockCnt": 1}},
                        ],
                        "evolveCost": [{"id": "30012", "count": 4}],
                    },
                ],
                "skills": [
                    {
                        "skillId": "skcom_magic_rage[3]",
                        "levelUpCostCond": [
                            {"levelUpCost": [{"id": "30012", "count": 6}]},
                        ],
                    }
                ],
                "allSkillLvlup": [
                    {"lvlUpCost": [{"id": "30012", "count": 2}]},
                ],
            },
            "char_1013_chen2": {
                "name": "假日威龙陈",
                "appellation": "Ch'en the Holungday",
                "profession": "SNIPER",
                "subProfessionId": "aoesniper",
                "position": "RANGED",
                "tagList": ["输出", "爆发"],
                "rarity": "TIER_6",
                "isNotObtainable": False,
                "description": "攻击范围内的所有敌人",
                "phases": [
                    {
                        "maxLevel": 50,
                        "attributesKeyFrames": [
                            {"level": 1, "data": {"maxHp": 1000, "atk": 400, "def": 100, "magicResistance": 0.0, "cost": 32, "blockCnt": 1}},
                            {"level": 50, "data": {"maxHp": 1500, "atk": 600, "def": 150, "magicResistance": 0.0, "cost": 32, "blockCnt": 1}},
                        ],
                    }
                ],
                "skills": [],
            },
            "token_10002_kalts_mon3tr": {
                "name": "Mon3tr",
                "profession": "TOKEN",
                "rarity": "TIER_6",
            },
            "trap_001_crate": {
                "name": "障碍物",
                "profession": "TRAP",
                "rarity": "TIER_1",
            },
            "char_999_npc": {
                "name": "不可获取测试",
                "profession": "WARRIOR",
                "rarity": "TIER_6",
                "isNotObtainable": True,
            },
        },
        "excel/char_patch_table.json": {
            "patchChars": {
                "char_1001_amiya2": {
                    "name": "阿米娅",
                    "appellation": "Amiya (Guard)",
                    "profession": "WARRIOR",
                    "subProfessionId": "artsfghter",
                    "position": "MELEE",
                    "tagList": ["输出", "支援"],
                    "rarity": "TIER_5",
                    "isNotObtainable": False,
                    "description": "攻击造成法术伤害",
                    "phases": [],
                    "skills": [],
                },
                "char_1037_amiya3": {
                    "name": "阿米娅",
                    "appellation": "Amiya (Medic)",
                    "profession": "MEDIC",
                    "subProfessionId": "incantationmedic",
                    "position": "RANGED",
                    "tagList": ["治疗", "输出"],
                    "rarity": "TIER_5",
                    "isNotObtainable": False,
                    "description": "攻击造成法术伤害并治疗友方",
                    "phases": [],
                    "skills": [],
                },
            }
        },
        "excel/skill_table.json": {
            "skcom_magic_rage[3]": {
                "levels": [
                    {
                        "name": "战术咏唱·γ型",
                        "skillType": "MANUAL",
                        "duration": 30.0,
                        "spData": {"spCost": 35, "initSp": 10, "spType": "INCREASE_WITH_TIME"},
                        "description": "攻击力提升<@ba.vup>{atk_scale:0%}</>，使目标<$ba.stun>晕眩</>{stun}秒，防御力降低{-def:0%}，<获得时>生效",
                        "blackboard": [
                            {"key": "atk_scale", "value": 1.8},
                            {"key": "stun", "value": 2.5},
                            {"key": "def", "value": -0.3},
                        ],
                    }
                ]
            }
        },
        "excel/uniequip_table.json": {
            "equipDict": {
                "uniequip_002_amiya": {
                    "charId": "char_002_amiya",
                    "uniEquipName": "兔子的旅途",
                    "type": "ADVANCED",
                    "typeName1": "SPC",
                    "typeName2": "X",
                    "unlockEvolvePhase": 2,
                    "unlockLevel": 50,
                    "unlockFavorPoint": 100,
                    "itemCost": {},
                }
            }
        },
        "excel/battle_equip_table.json": {
            "uniequip_002_amiya": {
                "phases": [
                    {
                        "equipLevel": 1,
                        "attributeBlackboard": [{"key": "atk", "value": 45}],
                    }
                ]
            }
        },
        "excel/range_table.json": {},
        "excel/item_table.json": {
            "items": {
                "30012": {
                    "name": "固源岩",
                    "itemType": "MATERIAL",
                    "rarity": "TIER_2",
                    "description": "从地表开采的岩石固块。",
                    "usage": "可用于干员精英化与技能专精。",
                    "stageDropList": [
                        {"stageId": "main_01-07", "occPer": "ALWAYS"},
                    ],
                }
            }
        },
        "excel/stage_table.json": {
            "stages": {
                "main_01-07": {
                    "code": "1-7",
                    "name": "暴君",
                    "zoneId": "main_1",
                    "apCost": 6,
                    "dangerLevel": "Lv.14",
                    "levelId": "obt/main/level_main_01-07",
                    "stageDropInfo": {
                        "displayDetailRewards": [
                            {"id": "30012", "occPercent": "ALWAYS", "dropType": "NORMAL"},
                        ]
                    },
                }
            }
        },
        "excel/enemy_handbook_table.json": {
            "enemyData": {
                "enemy_1000_gopro": {
                    "name": "源石虫",
                    "enemyLevel": "NORMAL",
                    "description": "感染了源石的昆虫。",
                    "ability": "无特殊能力",
                    "damageType": ["PHYSIC"],
                }
            }
        },
        "excel/gacha_table.json": {"recruitDetail": ""},
        "levels/enemydata/enemy_database.json": {
            "enemies": [
                {
                    "Key": "enemy_1000_gopro",
                    "Value": [
                        {
                            "level": 0,
                            "enemyData": {
                                "name": {"m_defined": True, "m_value": "源石虫"},
                                "rangeRadius": {"m_defined": False, "m_value": 0.0},
                                "lifePointReduce": {"m_defined": True, "m_value": 1},
                                "attributes": {
                                    "maxHp": {"m_defined": True, "m_value": 1050},
                                    "atk": {"m_defined": True, "m_value": 130},
                                    "def": {"m_defined": True, "m_value": 0},
                                    "magicResistance": {"m_defined": False, "m_value": 0.0},
                                    "moveSpeed": {"m_defined": True, "m_value": 1.0},
                                },
                            },
                        },
                        {
                            "level": 1,
                            "enemyData": {
                                "name": {"m_defined": False, "m_value": ""},
                                "attributes": {
                                    "maxHp": {"m_defined": True, "m_value": 1500},
                                    "atk": {"m_defined": False, "m_value": 0},
                                    "magicResistance": {"m_defined": False, "m_value": 0.0},
                                },
                            },
                        },
                    ],
                }
            ]
        },
        "levels/obt/main/level_main_01-07.json": {
            "enemyDbRefs": [
                {"id": "enemy_1000_gopro", "level": 0},
            ]
        },
    }


def _write_raw_fixture(raw_dir: Path, sample: dict[str, Any]) -> None:
    for rel, content in sample.items():
        path = raw_dir / Path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            path.write_text(content, encoding="utf-8")
        else:
            path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")


@case("K01", "kb", "cleaner")
def test_k01_data_cleaning_four_rules():
    """K01 · 四条清洗红线：先填值再去标签保留 <获得时>、星级兼容、过滤非干员、属性线性插值。"""
    kb = _kb_mod()

    # 1) 先填值再去标签，保留字面 <获得时>
    rendered = kb.render_description(
        "攻击力提升<@ba.vup>{atk_scale:0%}</>，<$ba.stun>晕眩</>{stun}秒，降低{-def:0%}，<获得时>生效",
        [
            {"key": "atk_scale", "value": 1.8},
            {"key": "stun", "value": 2.5},
            {"key": "def", "value": -0.3},
        ],
    )
    assert rendered == "攻击力提升180%，晕眩2.5秒，降低30%，<获得时>生效", f"清洗结果不符：{rendered!r}"

    # 2) rarity 兼容 TIER_x 与整数
    assert kb.parse_rarity("TIER_6") == 6
    assert kb.parse_rarity("TIER_1") == 1
    assert kb.parse_rarity(5) == 6
    assert kb.parse_rarity(0) == 1
    assert kb.parse_rarity(6) == 6
    assert kb.parse_rarity(True) == 0

    # 3) 过滤 token_ / trap_ / isNotObtainable
    assert kb.is_playable_operator("char_002_amiya", {"name": "阿米娅", "isNotObtainable": False}) is True
    assert kb.is_playable_operator("token_10002_kalts_mon3tr", {"name": "Mon3tr"}) is False
    assert kb.is_playable_operator("trap_001_crate", {"name": "障碍物"}) is False
    assert kb.is_playable_operator("char_999_npc", {"name": "NPC", "isNotObtainable": True}) is False

    # 4) 属性关键帧线性插值（每个精英阶段从 1 重新计数）
    keyframes = [
        {"level": 1, "data": {"maxHp": 1000, "atk": 400, "magicResistance": 10.0}},
        {"level": 51, "data": {"maxHp": 1500, "atk": 600, "magicResistance": 20.0}},
    ]
    mid = kb.interpolate_attributes(keyframes, 26)
    assert mid["maxHp"] == 1250 and mid["atk"] == 500 and mid["magicResistance"] == 15.0, f"插值不对：{mid!r}"


@case("K02", "kb", "cleaner")
def test_k02_enemy_m_defined_false_is_none_not_zero():
    """K02 · enemy_database 的 {m_defined: false} 必须解包为 None，绝不当 0。"""
    kb = _kb_mod()
    assert kb.unwrap_defined_value({"m_defined": False, "m_value": 0}) is None
    assert kb.unwrap_defined_value({"m_defined": True, "m_value": 0}) == 0

    entry = _sample_gamedata()["levels/enemydata/enemy_database.json"]["enemies"][0]
    stats = kb.extract_enemy_stats(entry)
    assert len(stats) == 2
    lv0 = stats[0]["attributes"]
    assert lv0["maxHp"] == 1050
    assert lv0["def"] == 0, "m_defined=True 且 m_value=0 应保留 0"
    assert lv0["magicResistance"] is None, "m_defined=False 必须返回 None，不能当 0"
    lv1 = stats[1]["attributes"]
    assert lv1["maxHp"] == 1500
    assert lv1["atk"] == 130, "1 级未重定义的字段应继承 0 级基线"
    assert lv1["magicResistance"] is None


@case("K03", "kb", "builder")
def test_k03_build_sqlite_cards_and_amiya_three_forms():
    """K03 · 建库 + Markdown 干员卡片 + 阿米娅三形态 + battle_data 多语言叠加 + 异格隔离。"""
    kb = _kb_mod()
    sample = _sample_gamedata()
    with tempfile.TemporaryDirectory(prefix="neko-kb-") as td:
        root = Path(td)
        raw_dir = root / "raw"
        _write_raw_fixture(raw_dir, sample)
        battle_data = root / "battle_data.json"
        # 真实 MAA battle_data.json 顶层包了一层 {"chars": {...}}
        battle_data.write_text(
            json.dumps(
                {
                    "chars": {
                        "char_002_amiya": {
                            "name": "阿米娅",
                            "name_en": "Amiya",
                            "name_jp": "アーミヤ",
                            "name_tw": "阿米婭",
                        }
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        db_path = root / "arknights_kb.sqlite"
        counts = kb.build_knowledge_db(
            raw_dir=raw_dir,
            db_path=db_path,
            battle_data_path=battle_data,
            meta={"source": "Kengxxiao/ArknightsGameData", "data_version": "Change:130334 on 2026/12/04"},
        )
        # 4 个可获取干员（阿米娅 3 形态 + 假日威龙陈），token/trap/npc 已过滤
        assert counts["operators"] == 4, f"应过滤 token/trap/npc，实际 {counts}"

        store = kb.KnowledgeStore(db_path)
        full_amiya = store.get_operator("char_002_amiya", detail="full")
        assert full_amiya is not None
        card_text = full_amiya["card_md"]
        assert "180%" in card_text and "<@ba.vup>" not in card_text and "<获得时>" in card_text
        # 默认 detail="brief" 不返回完整 card_md
        brief_amiya = store.get_operator("char_002_amiya")
        assert brief_amiya is not None and "card_md" not in brief_amiya
        amiya_matches = store.find_operator("阿米娅")
        assert {m["char_id"] for m in amiya_matches} == {
            "char_002_amiya",
            "char_1001_amiya2",
            "char_1037_amiya3",
        }, f"阿米娅应返回全部 3 个形态：{amiya_matches!r}"
        # 繁体 / 日文 / 英文 / 外号都能查到
        assert store.find_operator("阿米婭")[0]["char_id"] == "char_002_amiya"
        assert store.find_operator("アーミヤ")[0]["char_id"] == "char_002_amiya"
        assert store.find_operator("水陈")[0]["char_id"] == "char_1013_chen2"
        assert store.find_operator("剑兔")[0]["char_id"] == "char_1001_amiya2"

        # 兼容扁平结构 battle_data.json
        flat_bd = root / "battle_data_flat.json"
        flat_bd.write_text(
            json.dumps({"char_1013_chen2": {"name_jp": "遊龍チェン"}}, ensure_ascii=False),
            encoding="utf-8",
        )
        kb.build_knowledge_db(raw_dir=raw_dir, db_path=db_path, battle_data_path=flat_bd)
        assert store.find_operator("遊龍チェン")[0]["char_id"] == "char_1013_chen2"


@case("K04", "kb", "store")
def test_k04_deterministic_queries_operator_stage_material():
    """K04 · 四个确定性查询函数：find_operator / get_operator / stage_enemies / material_stages。"""
    kb = _kb_mod()
    sample = _sample_gamedata()
    with tempfile.TemporaryDirectory(prefix="neko-kb-q-") as td:
        root = Path(td)
        raw_dir = root / "raw"
        _write_raw_fixture(raw_dir, sample)
        db_path = root / "arknights_kb.sqlite"
        kb.build_knowledge_db(raw_dir=raw_dir, db_path=db_path)
        store = kb.KnowledgeStore(db_path)

        op = store.get_operator("char_002_amiya", elite=1, level=35)
        assert op is not None
        assert op["rarity"] == 5 and op["profession_cn"] == "术师"
        assert op["stats"]["elite"] == 1 and op["stats"]["level"] == 35
        assert 958 < op["stats"]["attributes"]["maxHp"] < 1198
        assert op["modules"][0]["name"] == "兔子的旅途"
        assert op["evolve_costs"][0]["costs"][0]["name"] == "固源岩"

        stage = store.stage_enemies(
            "1-7",
            level_fetcher=lambda _sid, _lid: kb.extract_stage_enemy_refs(
                sample["levels/obt/main/level_main_01-07.json"]
            ),
        )
        assert stage is not None and stage["stage_id"] == "main_01-07" and stage["ap_cost"] == 6
        assert len(stage["enemies"]) == 1
        assert stage["enemies"][0]["name"] == "源石虫"
        assert stage["enemies"][0]["attributes"]["maxHp"] == 1050
        assert stage["enemies"][0]["attributes"]["magicResistance"] is None

        mat = store.material_stages("固源岩")
        assert mat is not None and mat["item_id"] == "30012"
        assert mat["stages"][0]["code"] == "1-7" and mat["stages"][0]["ap_cost"] == 6
        assert "不含实测掉率" in mat["drop_rate_note"]


@case("K05", "kb", "sync")
def test_k05_sync_backup_failover_and_version_guard():
    """K05 · 主源失败自动切热备（Kengxxiao → ArknightsAssets）、版本守卫过期提示与增量跳过。"""
    kb = _kb_mod()
    sample = _sample_gamedata()
    # 故意让官方版本日期晚于仓库 data_version.txt（2026/12/04 vs 26-12-10），触发 stale_notice
    ak_conf_payload = json.dumps(
        {"resVersion": "26-12-10-09-00-00-12345678", "clientVersion": "2.8.01"}
    ).encode("utf-8")

    hits: list[str] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            hits.append(self.path)
            if self.path == "/ak-conf/version":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(ak_conf_payload)
                return
            # 主源 /primary/... 模拟 503 故障，热备 /backup/... 正常返回
            if self.path.startswith("/primary/"):
                self.send_response(503)
                self.end_headers()
                return
            if self.path.startswith("/backup/"):
                rel = self.path[len("/backup/"):]
                if rel in sample:
                    body = (
                        sample[rel].encode("utf-8")
                        if isinstance(sample[rel], str)
                        else json.dumps(sample[rel], ensure_ascii=False).encode("utf-8")
                    )
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(body)
                    return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="neko-kb-sync-") as td:
            kb_dir = Path(td) / "kb"
            primary = kb.GameDataSource(name="PrimaryMock", raw_base_url=f"http://127.0.0.1:{port}/primary")
            backup = kb.GameDataSource(name="BackupMock", raw_base_url=f"http://127.0.0.1:{port}/backup")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            syncer = kb.GameDataSyncer(
                kb_dir,
                sources=(primary, backup),
                official_version_url=f"http://127.0.0.1:{port}/ak-conf/version",
                opener=opener,
            )

            res1 = syncer.sync()
            assert res1.ok is True and res1.updated is True
            assert res1.source == "BackupMock", f"主源 503 后应切到热备，实际 {res1.source!r}"
            assert res1.is_stale is True and "2026/12/04" in res1.stale_notice and "2026/12/10" in res1.stale_notice
            assert res1.counts["operators"] == 4

            # 第二次 sync：data_version 未变，应增量跳过（不再拉 character_table.json）
            hits.clear()
            res2 = syncer.sync()
            assert res2.ok is True and res2.updated is False
            assert not any("character_table.json" in h for h in hits), f"版本未变不应重拉大表：{hits!r}"
    finally:
        server.shutdown()
        server.server_close()


@case("K06", "kb", "service")
async def test_k06_service_kb_handlers_unready_and_ready():
    """K06 · CompanionService 知识库入口：未建库明确提示不编造，建库后精确查询且不泄漏路径。"""
    _ensure_stub_pkg()
    kb = _kb_mod()
    svc_mod = importlib.import_module("arknights_plugin.companion.service")
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    class _DummyRuntime:
        state = types.SimpleNamespace(value="ready")
        download_progress = None

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready"}

    with tempfile.TemporaryDirectory(prefix="neko-kb-svc-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_DummyRuntime(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **_: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            engine_root=root / "data" / "maa",
        )
        # 未建库时：拒绝编造，明确返回 kb_not_ready（不引导模型自调非 tool 入口 arknights_kb_sync）
        unready = await svc.handle_get_operator(operator="阿米娅")
        assert unready.ok is False and unready.data.get("error") == "kb_not_ready"
        assert "arknights_kb_sync" not in unready.user_text

        # 建库后：四个查询入口全部返回精确结果，且不含本地绝对路径
        raw_dir = root / "data" / "kb" / "raw"
        _write_raw_fixture(raw_dir, _sample_gamedata())
        kb.build_knowledge_db(
            raw_dir=raw_dir,
            db_path=root / "data" / "kb" / "arknights_kb.sqlite",
        )
        found = await svc.handle_find_operator(name="阿米娅")
        assert found.ok is True and len(found.data["matches"]) == 3
        detail = await svc.handle_get_operator(operator="char_002_amiya", elite=1, level=70)
        assert detail.ok is True and detail.data["stats"]["attributes"]["atk"] == 502
        stage = await svc.handle_stage_enemies(stage="1-7", fetch_level=False)
        assert stage.ok is True and stage.data["stage_id"] == "main_01-07"
        mat = await svc.handle_material_stages(material="固源岩")
        assert mat.ok is True and mat.data["stages"][0]["code"] == "1-7"

        dumped = json.dumps(
            [found.to_entry_dict(), detail.to_entry_dict(), stage.to_entry_dict(), mat.to_entry_dict()],
            ensure_ascii=False,
        )
        assert str(root) not in dumped, "知识库出口不得泄漏本地绝对路径"


@case("K07", "kb", "prts")
def test_k07_prts_polite_client_403_stop_and_rag_search():
    """K07 · PRTS 礼貌客户端（≥1.5s 限速、maxlag=5、403 即停）、分块署名与 RAG 检索（重建不丢）。"""
    kb = _kb_mod()
    seen_requests: list[tuple[str, str]] = []
    slept: list[float] = []

    class _PrtsHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            ua = self.headers.get("User-Agent", "")
            seen_requests.append((self.path, ua))
            if "titles=%E9%98%BF%E7%B1%B3%E5%A8%85" in self.path:
                payload = {
                    "query": {
                        "pages": [
                            {
                                "title": "阿米娅",
                                "revisions": [
                                    {
                                        "revid": 987654,
                                        "timestamp": "2026-12-01T00:00:00Z",
                                        "slots": {
                                            "main": {
                                                "content": (
                                                    "== 干员信息 ==\n数值略\n"
                                                    "== 人员档案 ==\n{{人员档案\n|客观履历=罗德岛的公开领袖，[[卡特斯]]族少女。\n}}\n"
                                                    "== 语音记录 ==\n博士，您还有许多事情需要处理。\n"
                                                )
                                            }
                                        },
                                    }
                                ],
                            }
                        ]
                    }
                }
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return
            if "titles=FORBIDDEN" in self.path:
                self.send_response(403)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PrtsHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="neko-prts-") as td:
            root = Path(td)
            clock_val = [100.0]

            def _clock() -> float:
                return clock_val[0]

            def _sleep(sec: float) -> None:
                slept.append(sec)
                clock_val[0] += sec

            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            client = kb.PrtsClient(
                root / "prts_cache",
                api_url=f"http://127.0.0.1:{port}/api.php",
                min_interval_s=1.5,
                opener=opener,
                sleep_fn=_sleep,
                clock_fn=_clock,
            )

            page = client.fetch_page("阿米娅")
            assert page is not None and page["oldid"] == "987654"
            assert any("maxlag=5" in p and "YuiKB/" in ua for p, ua in seen_requests)

            # 第二次读同一页命中本地缓存，不再发请求
            req_count_before = len(seen_requests)
            cached = client.fetch_page("阿米娅")
            assert cached is not None and len(seen_requests) == req_count_before

            # 403 必须立刻抛出 PRTSBlockedError，且两次请求之间触发 ≥1.5s 限速
            try:
                client.fetch_page("FORBIDDEN")
                raise AssertionError("403 未触发 PRTSBlockedError")
            except kb.PRTSBlockedError:
                pass
            assert slept and slept[0] >= 1.5, f"未执行 ≥1.5s 限速：{slept!r}"

            # 抽取分块（只留人员档案与语音记录，不混入干员信息数值）并入库检索
            chunks = kb.extract_prts_chunks(
                title=page["title"],
                wikitext=page["wikitext"],
                oldid=page["oldid"],
                timestamp=page["timestamp"],
                operator_page=True,
            )
            assert chunks and all(c.section != "干员信息" for c in chunks)
            assert all(c.oldid == "987654" and c.license == "CC BY-NC-SA 4.0" for c in chunks)

            db_path = root / "arknights_kb.sqlite"
            store = kb.KnowledgeStore(db_path)
            written = store.upsert_rag_chunks(chunks)
            assert written == len(chunks)

            # GameData 重建库后，已有 rag_chunks 必须保留
            raw_dir = root / "raw"
            _write_raw_fixture(raw_dir, _sample_gamedata())
            kb.build_knowledge_db(raw_dir=raw_dir, db_path=db_path)

            res = store.search_lore("罗德岛 公开领袖")
            assert res["results"], "重建库后应仍可检出 PRTS 设定分块"
            top = res["results"][0]
            assert top["title"] == "阿米娅" and top["oldid"] == "987654"
            assert "prts.wiki/w/" in top["url"] and "CC BY-NC-SA" in res["license"]
    finally:
        server.shutdown()
        server.server_close()


@case("K08", "kb", "copilot")
def test_k08_maa_copilot_stage_id_resolution_and_cache():
    """K08 · MAA 作业站按 stage_id（main_01-07）查询、提取干员与打法说明、带免责声明与本地缓存。"""
    kb = _kb_mod()
    seen_paths: list[str] = []

    class _CopilotHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen_paths.append(self.path)
            if self.path.startswith("/copilot/query"):
                assert "level_keyword=main_01-07" in self.path, f"必须传 stage_id 而非 1-7：{self.path!r}"
                payload = {
                    "data": {
                        "total": 306,
                        "data": [{"id": 12345, "uploader": "热心博士", "views": 9999}],
                    }
                }
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return
            if self.path == "/copilot/get/12345":
                content = {
                    "stage_name": "main_01-07",
                    "doc": {"title": "1-7 单人挂机刷岩", "details": "开局下棘刺朝右即可"},
                    "opers": [{"name": "棘刺", "skill": 3, "skill_usage": 1}],
                    "groups": [{"name": "任意先锋", "opers": [{"name": "桃金娘"}]}],
                }
                payload = {
                    "data": {
                        "id": 12345,
                        "uploader": "热心博士",
                        "views": 9999,
                        "content": json.dumps(content, ensure_ascii=False),
                    }
                }
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CopilotHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="neko-copilot-") as td:
            root = Path(td)
            raw_dir = root / "raw"
            _write_raw_fixture(raw_dir, _sample_gamedata())
            db_path = root / "arknights_kb.sqlite"
            kb.build_knowledge_db(raw_dir=raw_dir, db_path=db_path)

            store = kb.KnowledgeStore(db_path)
            resolved = store.resolve_stage_id("1-7")
            assert resolved == ("main_01-07", "1-7")

            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            client = kb.MaaCopilotClient(
                root / "copilot_cache",
                api_base=f"http://127.0.0.1:{port}",
                opener=opener,
            )
            res1 = client.query_by_stage_id("main_01-07", limit=3)
            assert res1["cached"] is False and len(res1["copilots"]) == 1
            c = res1["copilots"][0]
            assert c["uploader"] == "热心博士" and c["opers"][0]["name"] == "棘刺"
            assert c["groups"][0]["opers"] == ["桃金娘"]
            assert "不代表最优配队" in res1["disclaimer"]

            # 第二次查询命中本地 TTL 缓存，不再发网络请求
            before = len(seen_paths)
            res2 = client.query_by_stage_id("main_01-07", limit=3)
            assert res2["cached"] is True and len(seen_paths) == before
    finally:
        server.shutdown()
        server.server_close()


@case("K09", "kb", "sync")
def test_k09_partial_sync_failure_does_not_poison_version_or_raw():
    """K09 · 中途下载失败不得提前写 data_version.txt 或混入新旧 raw，下次普通 sync 必须自动恢复。"""
    kb = _kb_mod()
    sample_v1 = _sample_gamedata()
    sample_v2 = dict(sample_v1)
    sample_v2["excel/data_version.txt"] = "VersionControl:80.3.0\nChange:130999 on 2026/12/12\n"
    state = {"version": 1, "fail_skill": False}

    class _FlakyHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/ak-conf/version":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"resVersion":"26-12-12-00-00-00-00000000","clientVersion":"2.8.01"}')
                return
            rel = self.path.lstrip("/")
            if state["fail_skill"] and rel == "excel/skill_table.json":
                self.send_response(503)
                self.end_headers()
                return
            source = sample_v1 if state["version"] == 1 else sample_v2
            if rel in source:
                body = (
                    source[rel].encode("utf-8")
                    if isinstance(source[rel], str)
                    else json.dumps(source[rel], ensure_ascii=False).encode("utf-8")
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FlakyHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="neko-kb-atomic-") as td:
            kb_dir = Path(td) / "kb"
            src = kb.GameDataSource(name="FlakyMock", raw_base_url=f"http://127.0.0.1:{port}")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            syncer = kb.GameDataSyncer(
                kb_dir,
                sources=(src,),
                official_version_url=f"http://127.0.0.1:{port}/ak-conf/version",
                opener=opener,
            )

            # 1) 首次同步 v1 成功
            r1 = syncer.sync()
            assert r1.ok is True and r1.updated is True
            assert "130334" in syncer.read_local_data_version()

            # 2) 切到 v2 且 skill_table.json 中途 503：同步必须失败，且本地 data_version.txt 仍为 v1
            state["version"] = 2
            state["fail_skill"] = True
            r2 = syncer.sync()
            assert r2.ok is False and r2.updated is False
            assert "130334" in syncer.read_local_data_version(), (
                "中途失败后 data_version.txt 被提前覆盖，会导致后续同步永远跳过！"
            )
            assert syncer.check_version().needs_update is True
            assert not list(kb_dir.glob("raw.staging*")), "失败后暂存目录应清理干净"

            # 3) 恢复网络，不传 force=True，普通 sync() 应自动完成 v2 升级
            state["fail_skill"] = False
            r3 = syncer.sync()
            assert r3.ok is True and r3.updated is True
            assert "130999" in syncer.read_local_data_version()
    finally:
        server.shutdown()
        server.server_close()


@case("K10", "kb", "sync")
def test_k10_html_200_error_page_rejected_and_falls_back():
    """K10 · 源/镜像返回 HTTP 200 的 HTML 错误页必须在落盘前被校验拒绝，并自动回退到热备源。"""
    kb = _kb_mod()
    sample = _sample_gamedata()

    class _PoisonedHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/ak-conf/version":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"resVersion":"26-12-04-09-48-45-58069949","clientVersion":"2.8.01"}')
                return
            if self.path.startswith("/poisoned/"):
                # 模拟坏镜像返回 HTTP 200 + HTML 错误页
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<!DOCTYPE html><html><body>502 Bad Gateway</body></html>")
                return
            if self.path.startswith("/good/"):
                rel = self.path[len("/good/"):]
                if rel in sample:
                    body = (
                        sample[rel].encode("utf-8")
                        if isinstance(sample[rel], str)
                        else json.dumps(sample[rel], ensure_ascii=False).encode("utf-8")
                    )
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(body)
                    return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PoisonedHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="neko-kb-html-") as td:
            kb_dir = Path(td) / "kb"
            poisoned = kb.GameDataSource(name="PoisonedMirror", raw_base_url=f"http://127.0.0.1:{port}/poisoned")
            good = kb.GameDataSource(name="GoodBackup", raw_base_url=f"http://127.0.0.1:{port}/good")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            syncer = kb.GameDataSyncer(
                kb_dir,
                sources=(poisoned, good),
                official_version_url=f"http://127.0.0.1:{port}/ak-conf/version",
                opener=opener,
            )

            res = syncer.sync()
            assert res.ok is True and res.updated is True
            assert res.source == "GoodBackup", f"200 HTML 假页应被校验拦截并回退热备，实际 {res.source!r}"
            assert res.counts["operators"] == 4
    finally:
        server.shutdown()
        server.server_close()


@case("K11", "kb", "sync")
def test_k11_concurrent_sync_rejected_and_level_cache_cleared():
    """K11 · 并发同步被锁拒绝返回 sync_in_progress；成功同步后清理单关 levels 缓存但保留 enemydata。"""
    kb = _kb_mod()
    sync_mod = importlib.import_module("arknights_plugin.companion.kb.sync")
    sample = _sample_gamedata()

    class _OkHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/ak-conf/version":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"resVersion":"26-12-04-00-00-00-00000000","clientVersion":"2.8.01"}')
                return
            rel = self.path.lstrip("/")
            if rel in sample:
                body = (
                    sample[rel].encode("utf-8")
                    if isinstance(sample[rel], str)
                    else json.dumps(sample[rel], ensure_ascii=False).encode("utf-8")
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OkHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="neko-kb-lock-") as td:
            kb_dir = Path(td) / "kb"
            src = kb.GameDataSource(name="LocalMock", raw_base_url=f"http://127.0.0.1:{port}")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            syncer = kb.GameDataSyncer(
                kb_dir,
                sources=(src,),
                official_version_url=f"http://127.0.0.1:{port}/ak-conf/version",
                opener=opener,
            )

            # 模拟并发：手动持锁时 sync() 必须立刻返回 sync_in_progress
            assert sync_mod._SYNC_LOCK.acquire(blocking=False)
            try:
                assert sync_mod.is_kb_syncing() is True
                busy = syncer.sync()
                assert busy.ok is False and busy.error == "sync_in_progress"
            finally:
                sync_mod._SYNC_LOCK.release()

            # 预埋一个旧单关缓存文件，成功同步后应被清理，但 enemydata 保留
            stale_level = kb_dir / "raw" / "levels" / "obt" / "main" / "level_main_01-07.json"
            stale_level.parent.mkdir(parents=True, exist_ok=True)
            stale_level.write_text('{"enemyDbRefs": []}', encoding="utf-8")

            res = syncer.sync()
            assert res.ok is True and res.updated is True
            assert not stale_level.exists(), "成功同步后旧单关缓存应被清空"
            assert (kb_dir / "raw" / "levels" / "enemydata" / "enemy_database.json").is_file()
    finally:
        server.shutdown()
        server.server_close()


@case("K12", "kb", "security")
def test_k12_level_id_traversal_and_response_size_cap():
    """K12 · level_id 路径穿越被拒，超限 HTTP 响应抛 ResponseTooLargeError。"""
    kb = _kb_mod()
    http_mod = importlib.import_module("arknights_plugin.companion.kb._http")

    class _BigHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"x" * 2048)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _BigHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="neko-kb-sec-") as td:
            sync_mod = importlib.import_module("arknights_plugin.companion.kb.sync")
            assert sync_mod._safe_level_rel("../../etc/passwd") is None
            assert sync_mod._safe_level_rel("/abs/path") is None
            assert sync_mod._safe_level_rel("obt/../etc/passwd") is None
            syncer = kb.GameDataSyncer(Path(td) / "kb")
            assert syncer.fetch_stage_enemy_refs("../../etc/passwd", "../../etc/passwd") == []

            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(f"http://127.0.0.1:{port}/big")
            # 默认拒绝非 HTTPS
            try:
                http_mod.fetch_limited(opener, req, timeout=5.0, max_bytes=1024)
                raise AssertionError("非 HTTPS 未抛 HostNotAllowedError")
            except http_mod.HostNotAllowedError:
                pass
            # 允许本地 http 时，超限响应必须抛 ResponseTooLargeError
            try:
                http_mod.fetch_limited(opener, req, timeout=5.0, max_bytes=1024, enforce_https=False)
                raise AssertionError("超限响应未抛 ResponseTooLargeError")
            except http_mod.ResponseTooLargeError:
                pass
    finally:
        server.shutdown()
        server.server_close()


@case("K13", "kb", "prts")
async def test_k13_prts_maxlag_backoff_and_explicit_titles_mode():
    """K13 · PRTS maxlag 退避重试与 PRTSLagError；显式 titles 不强行按干员页剪裁。"""
    _ensure_stub_pkg()
    kb = _kb_mod()
    svc_mod = importlib.import_module("arknights_plugin.companion.service")
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    calls = {"lag": 0}
    slept: list[float] = []

    class _LagHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if "titles=ALWAYS_LAG" in self.path:
                self.send_response(200)
                self.send_header("Retry-After", "2")
                self.end_headers()
                self.wfile.write(json.dumps({"error": {"code": "maxlag", "info": "lagged"}}).encode("utf-8"))
                return
            if "titles=RECOVER" in self.path:
                calls["lag"] += 1
                if calls["lag"] == 1:
                    self.send_response(200)
                    self.send_header("Retry-After", "3")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": {"code": "maxlag", "info": "lagged"}}).encode("utf-8"))
                    return
                payload = {
                    "query": {
                        "pages": [
                            {
                                "title": "RECOVER",
                                "revisions": [
                                    {
                                        "revid": 42,
                                        "timestamp": "2026-12-01T00:00:00Z",
                                        "slots": {"main": {"content": "== 概述 ==\n泰拉大陆的源石矿脉分布。"}},
                                    }
                                ],
                            }
                        ]
                    }
                }
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LagHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="neko-prts-lag-") as td:
            root = Path(td)
            clock_val = [100.0]

            def _clock() -> float:
                return clock_val[0]

            def _sleep(sec: float) -> None:
                slept.append(sec)
                clock_val[0] += sec

            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            client = kb.PrtsClient(
                root / "prts_cache",
                api_url=f"http://127.0.0.1:{port}/api.php",
                min_interval_s=1.5,
                opener=opener,
                sleep_fn=_sleep,
                clock_fn=_clock,
            )
            page = client.fetch_page("RECOVER")
            assert page is not None and page["oldid"] == "42"
            assert any(s >= 3.0 for s in slept), f"maxlag 应按 Retry-After 退避：{slept!r}"

            try:
                client.fetch_page("ALWAYS_LAG")
                raise AssertionError("连续 maxlag 未抛出 PRTSLagError")
            except kb.PRTSLagError:
                pass

            # 显式传 titles（如世界观词条"泰拉"）时，handle_prts_sync 默认不按干员页剪裁
            class _DummyRuntime:
                state = types.SimpleNamespace(value="ready")
                download_progress = None

                def status_snapshot(self) -> dict[str, Any]:
                    return {"state": "ready"}

            svc = svc_mod.CompanionService(
                runtime=_DummyRuntime(),
                logic=logic_mod.CompanionLogic(),
                push=lambda **_: {"submitted": True},
                cache_dir=root / "cache",
                data_dir=root / "data",
                engine_root=root / "data" / "maa",
            )
            # 预先写入本地缓存页，绕开外网，验证显式 titles 保留 "== 概述 ==" 段落
            cache_dir = root / "data" / "kb" / "prts_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            c2 = kb.PrtsClient(cache_dir)
            c2._cache_file("泰拉").write_text(
                json.dumps(
                    {
                        "title": "泰拉",
                        "oldid": "101",
                        "timestamp": "2026-12-01T00:00:00Z",
                        "wikitext": "== 概述 ==\n泰拉是明日方舟故事发生的星球。",
                        "fetched_at": 9_999_999_999.0,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out = await svc.handle_prts_sync(titles=["泰拉"])
            assert out.ok is True and out.data["chunks_written"] >= 1
    finally:
        server.shutdown()
        server.server_close()


@case("K14", "kb", "store")
async def test_k14_invalid_elite_argument_and_like_escaping():
    """K14 · 非法 elite/level 返回 invalid_argument；LIKE 通配符 %/_ 被正确转义不误命中。"""
    _ensure_stub_pkg()
    kb = _kb_mod()
    svc_mod = importlib.import_module("arknights_plugin.companion.service")
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    class _DummyRuntime:
        state = types.SimpleNamespace(value="ready")
        download_progress = None

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready"}

    with tempfile.TemporaryDirectory(prefix="neko-kb-esc-") as td:
        root = Path(td)
        raw_dir = root / "data" / "kb" / "raw"
        _write_raw_fixture(raw_dir, _sample_gamedata())
        db_path = root / "data" / "kb" / "arknights_kb.sqlite"
        kb.build_knowledge_db(raw_dir=raw_dir, db_path=db_path)

        svc = svc_mod.CompanionService(
            runtime=_DummyRuntime(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **_: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            engine_root=root / "data" / "maa",
        )
        bad = await svc.handle_get_operator(operator="char_002_amiya", elite="bad")
        assert bad.ok is False and bad.data.get("error") == "invalid_argument"

        ok_str = await svc.handle_get_operator(operator="char_002_amiya", elite="1", level="70")
        assert ok_str.ok is True and ok_str.data["stats"]["attributes"]["atk"] == 502

        store = kb.KnowledgeStore(db_path)
        assert store.find_operator("%") == [], "百分号不应作为通配符匹配所有干员"
        assert store.find_operator("阿_娅") == [], "下划线不应作为通配符匹配单字符"
        assert store.material_stages("%") is None


@case("K15", "kb", "entry")
async def test_k15_entry_to_service_chain_kb_status_and_sync_busy():
    """K15 · 入口（__init__.py）→ CompanionService 端到端链路：arknights_kb_status 与并发锁透传。"""
    import importlib.util

    import _fakesdk as fake_sdk

    _ensure_stub_pkg()
    sync_mod = importlib.import_module("arknights_plugin.companion.kb.sync")
    svc_mod = importlib.import_module("arknights_plugin.companion.service")
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")

    fake_sdk.install()
    spec = importlib.util.spec_from_file_location(
        "arknights_plugin._entry_k15",
        PLUGIN_ROOT / "__init__.py",
        submodule_search_locations=[str(PLUGIN_ROOT)],
    )
    assert spec is not None and spec.loader is not None
    plugin_mod = importlib.util.module_from_spec(spec)
    plugin_mod.__package__ = "arknights_plugin"
    spec.loader.exec_module(plugin_mod)

    class _DummyRuntime:
        state = types.SimpleNamespace(value="ready")
        download_progress = None

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready"}

    with tempfile.TemporaryDirectory(prefix="neko-kb-entry-") as td:
        root = Path(td)
        svc = svc_mod.CompanionService(
            runtime=_DummyRuntime(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **_: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            engine_root=root / "data" / "maa",
        )
        plugin = object.__new__(plugin_mod.ArknightsNekoCompanion)
        plugin._service = svc
        plugin._config = {}
        plugin._config_loaded = True
        plugin._trace_enabled = False
        plugin._trace_logger = None
        plugin._trace_sink = None

        st = await plugin.arknights_kb_status()
        assert st.is_ok() and st.value["ready"] is False
        assert "syncing" in st.value

        assert sync_mod._SYNC_LOCK.acquire(blocking=False)
        try:
            busy = await plugin.arknights_kb_sync()
            assert busy.is_err() and "同步" in str(busy.error)
        finally:
            sync_mod._SYNC_LOCK.release()


@case("K16", "kb", "prts")
async def test_k16_prts_sync_lock_held_until_worker_thread_finishes():
    """K16 · PRTS 同步锁在 worker 线程内持有：协程取消不释放，直到线程真正结束（M8）。

    真实故障：锁在协程 ``finally`` 里 release；``await asyncio.to_thread`` 被取消时
    协程立刻抛回 ``CancelledError`` 而线程仍在抓取，第二个同步趁机并发进来。
    """
    _ensure_stub_pkg()
    svc_mod = importlib.import_module("arknights_plugin.companion.service")
    logic_mod = importlib.import_module("arknights_plugin.companion.logic")
    prts_mod = importlib.import_module("arknights_plugin.companion.kb.prts")

    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    fetch_calls: list[str] = []

    class _BlockingClient:
        def read_cached_page(self, title: str) -> Any:
            return None

        def fetch_page(self, title: str, *, use_cache: bool = True, force: bool = False) -> Any:
            fetch_calls.append(title)
            entered.set()
            release.wait(timeout=5.0)
            finished.set()
            return {
                "title": title,
                "wikitext": "== 概述 ==\n泰拉是明日方舟故事发生的星球。",
                "oldid": "1",
                "timestamp": "2026-12-01T00:00:00Z",
            }

    class _DummyRuntime:
        state = types.SimpleNamespace(value="ready")
        download_progress = None

        def status_snapshot(self) -> dict[str, Any]:
            return {"state": "ready"}

    async def _wait_until(cond: Any, *, timeout: float = 2.0, what: str = "") -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not cond():
            if loop.time() >= deadline:
                raise AssertionError(f"等待条件超时（{timeout}s）：{what}")
            await asyncio.sleep(0.005)

    assert prts_mod.is_prts_syncing() is False, "前置：测试开始前 PRTS 同步锁应是空闲的"
    with tempfile.TemporaryDirectory(prefix="neko-prts-lock-") as td:
        root = Path(td)
        client = _BlockingClient()

        class _Svc(svc_mod.CompanionService):
            def _make_prts_client(self) -> Any:
                return client

        svc = _Svc(
            runtime=_DummyRuntime(),
            logic=logic_mod.CompanionLogic(),
            push=lambda **_: {"submitted": True},
            cache_dir=root / "cache",
            data_dir=root / "data",
            engine_root=root / "data" / "maa",
        )
        task = asyncio.create_task(svc.handle_prts_sync(titles=["泰拉"]))
        try:
            await _wait_until(entered.is_set, what="PRTS 抓取线程已进入 fetch_page")
            assert prts_mod.is_prts_syncing() is True, "同步线程运行期间 is_prts_syncing() 应为 True"

            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            else:
                raise AssertionError("取消 handle_prts_sync 应传播 CancelledError")

            # 协程已取消而线程仍在跑：锁必须仍由线程持有，第二个同步被 sync_in_progress 拒绝。
            assert prts_mod.is_prts_syncing() is True, (
                "协程取消后锁被提前释放：后台线程还在抓取，第二个同步会并发进来"
            )
            second = await svc.handle_prts_sync(titles=["泰拉"])
            assert second.ok is False, f"锁被占用时第二次同步应 ok=False：{second!r}"
            assert second.data.get("error") == "sync_in_progress", (
                f"第二次同步应返回 sync_in_progress：{second.data!r}"
            )
            assert fetch_calls == ["泰拉"], f"第二次同步不应进入 fetch_page：{fetch_calls!r}"

            release.set()
            await _wait_until(
                lambda: finished.is_set() and not prts_mod.is_prts_syncing(),
                what="worker 线程结束后锁才释放",
            )
            assert prts_mod.is_prts_syncing() is False
        finally:
            release.set()
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        raise SystemExit(R.selftest())
    raise SystemExit(R.main(sys.modules[__name__]))
