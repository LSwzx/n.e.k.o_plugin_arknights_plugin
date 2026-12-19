# 独立静态预览页（Standalone Static HTML）

- **打开方式**：直接双击 `ui/standalone/index.html`（支持 `file://` 离线打开），非 N.E.K.O 插件界面、不会实时刷新、不能执行操控。
- **重新生成**：`python scripts/build_standalone.py`（可用 `--snapshot <json>` 注入导出的脱敏快照，用 `--check` 校验是否最新）。
