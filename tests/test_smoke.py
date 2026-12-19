"""冒烟测试：只验"这个目录确实是一个可识别的 N.E.K.O 插件包"。

为什么需要它（2026-11-14）：市场发布检查 `neko_plugin_cli check -r` 在 strict 模式下
把 `tests/test_smoke.py` 列为必需文件（`validate_cmd.py::_check_optional_file`），
缺了直接 exit 1。本文件按官方模板（`templates/generator.py::_render_smoke_test`）的形状写，
只断言清单自洽，**不导入 SDK、不建运行时**——它要能在任何机器上零依赖跑过，
真正的行为验证在 `tests/test_contract.py` 与 `tests/test_service.py`。
"""
import importlib.util
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]


def test_plugin_manifest_exists() -> None:
    manifest = PLUGIN_ROOT / "plugin.toml"
    assert manifest.is_file(), f"plugin.toml 不在插件根：{manifest}"
    text = manifest.read_text(encoding="utf-8")
    assert 'id = "arknights_plugin"' in text, "plugin.toml 的 id 与目录/市场登记不一致"
    assert "entry = \"plugin.plugins.arknights_plugin:ArknightsNekoCompanion\"" in text, (
        "plugin.toml 的 entry 指向变了：宿主按这个字符串找入口，写错就是启动即失败"
    )


def test_standalone_html_preview_check_and_sanitizer() -> None:
    builder_path = PLUGIN_ROOT / "scripts" / "build_standalone.py"
    spec = importlib.util.spec_from_file_location("_build_standalone_smoke", builder_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # 1) 生成物必须与模板/配置/示例快照保持一致
    assert mod.main(["--check"]) == 0, "ui/standalone/index.html 已过期，请运行 python scripts/build_standalone.py"

    # 2) 转义必须封住 </script> 与 <!--
    escaped = mod._inline_json({"x": "</script><!--"})
    assert "<" not in escaped and "\\u003c" in escaped

    # 3) 敏感信息扫描必须拦截 intent_id / 盘符 / UNC / Unix 路径 / http(s)
    for bad in ('{"intent_id":"abc"}', '{"p":"E:\\\\secret"}', '{"p":"/home/u/a"}', '{"u":"https://a.b"}'):
        assert mod._scan_forbidden(bad), f"未能拦截敏感内容：{bad}"

    # 4) 单次替换不串位
    tpl = "A=/*__INLINE:SCHEMA__*/;B=/*__INLINE:DICT__*/;C=/*__INLINE:SNAPSHOT__*/"
    out = mod.render(tpl, {"schema": {"k": "/*__INLINE:DICT__*/"}, "dict": {"d": 1}, "snapshot": {"s": 2}})
    assert 'B={"d":1};C={"s":2}' in out


if __name__ == "__main__":
    test_plugin_manifest_exists()
    test_standalone_html_preview_check_and_sanitizer()
    print("smoke ok: plugin.toml 自洽且 standalone HTML 预览最新")
