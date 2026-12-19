"""Build the standalone offline HTML preview (ui/standalone/index.html).

Zero third-party dependencies (Python 3.11+ stdlib only).
Reads:
- ui/standalone/template.html
- config.schema.json + plugin.toml [arknights] defaults
- i18n/zh-CN.json + i18n/en.json (filtered subset)
- snapshot JSON (default: ui/standalone/snapshot.sample.json)

Sanitizes snapshot data before inlining (removes fight.pending_intent and
last_screenshot.url, and rejects intent_id / local paths / http(s) URLs).
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TEMPLATE = REPO_ROOT / "ui" / "standalone" / "template.html"
DEFAULT_SNAPSHOT = REPO_ROOT / "ui" / "standalone" / "snapshot.sample.json"
DEFAULT_OUT = REPO_ROOT / "ui" / "standalone" / "index.html"

I18N_PREFIXES = (
    "panel.",
    "overview.",
    "screenshot.",
    "stage.",
    "roguelike.",
    "memory.",
    "config.",
    "fight.state.",
    "fight.blocked.",
    "fight.queue.",
    "fight.progress.",
    "fight.events.",
    "footer.",
)
I18N_EXACT = frozenset({"fight.form.stoneNever"})
FORBIDDEN_TOKENS = ("intent_id", "D:\\", "C:\\", "D:/", "C:/", "http://", "https://")


def load_schema() -> dict[str, Any]:
    """Load config.schema.json arknights properties and plugin.toml defaults."""
    schema_path = REPO_ROOT / "config.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    props = schema.get("properties", {}).get("arknights", {}).get("properties", {})

    toml_path = REPO_ROOT / "plugin.toml"
    manifest = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    toml_defaults = manifest.get("arknights", {})
    if not isinstance(toml_defaults, Mapping):
        toml_defaults = {}

    return {
        "properties": props,
        "toml_defaults": dict(toml_defaults),
    }


def _keep_i18n_key(key: str) -> bool:
    if key in I18N_EXACT:
        return True
    return any(key.startswith(prefix) for prefix in I18N_PREFIXES)


def load_i18n() -> dict[str, dict[str, str]]:
    """Load filtered zh-CN and en i18n dictionaries (read-only)."""
    out: dict[str, dict[str, str]] = {}
    for locale in ("zh-CN", "en"):
        path = REPO_ROOT / "i18n" / f"{locale}.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        out[locale] = {k: str(v) for k, v in raw.items() if _keep_i18n_key(k)}
    return out


def _sanitize_snapshot(data: dict[str, Any]) -> dict[str, Any]:
    """Strip sensitive or online-only fields before inlining."""
    cleaned = json.loads(json.dumps(data, ensure_ascii=False))
    fight = cleaned.get("fight")
    if isinstance(fight, dict):
        fight.pop("pending_intent", None)
    shot = cleaned.get("last_screenshot")
    if isinstance(shot, dict) and "url" in shot:
        shot["url"] = None
    return cleaned


def _scan_forbidden(serialized: str) -> list[tuple[str, int]]:
    hits: list[tuple[str, int]] = []
    for token in FORBIDDEN_TOKENS:
        idx = serialized.find(token)
        if idx != -1:
            hits.append((token, idx))
    return hits


def load_snapshot(path: Path) -> dict[str, Any]:
    """Read, sanitize, scan, and stamp _meta on a snapshot JSON file."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("state"), dict) and "engine" not in raw:
        raw = raw["state"]
    if not isinstance(raw, dict):
        raise ValueError(f"snapshot root must be a JSON object: {path}")

    cleaned = _sanitize_snapshot(raw)
    serialized = json.dumps(cleaned, ensure_ascii=False)
    hits = _scan_forbidden(serialized)
    if hits:
        details = ", ".join(f"{tok!r} at offset {pos}" for tok, pos in hits)
        raise SystemExit(f"ERROR: forbidden token(s) found in sanitized snapshot: {details}")

    is_sample = path.resolve() == DEFAULT_SNAPSHOT.resolve()
    cleaned["_meta"] = {
        "source": "sample" if is_sample else "export",
        "exported_at": "sample" if is_sample else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return cleaned


def _inline_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def render(template: str, data: Mapping[str, Any]) -> str:
    """Replace the three /*__INLINE:...__*/ placeholders with escaped JSON."""
    rendered = template
    replacements = {
        "/*__INLINE:SCHEMA__*/": _inline_json(data["schema"]),
        "/*__INLINE:DICT__*/": _inline_json(data["dict"]),
        "/*__INLINE:SNAPSHOT__*/": _inline_json(data["snapshot"]),
    }
    for marker, payload in replacements.items():
        if marker not in rendered:
            raise ValueError(f"missing placeholder in template: {marker}")
        rendered = rendered.replace(marker, payload, 1)
    return rendered


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build ui/standalone/index.html")
    parser.add_argument("--snapshot", type=Path, default=DEFAULT_SNAPSHOT, help="Snapshot JSON path")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output HTML path")
    parser.add_argument("--check", action="store_true", help="Exit 1 if output differs from built HTML")
    args = parser.parse_args(argv)

    template = DEFAULT_TEMPLATE.read_text(encoding="utf-8")
    html = render(
        template,
        {
            "schema": load_schema(),
            "dict": load_i18n(),
            "snapshot": load_snapshot(args.snapshot),
        },
    )

    if args.check:
        if not args.out.is_file():
            print(f"MISSING: {args.out}", file=sys.stderr)
            return 1
        existing = args.out.read_text(encoding="utf-8")
        if existing != html:
            print(f"OUT OF DATE: {args.out} differs from generated output", file=sys.stderr)
            return 1
        print(f"OK: {args.out} is up to date")
        return 0

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html, encoding="utf-8", newline="\n")
    print(f"WROTE: {args.out} ({len(html.encode('utf-8'))} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
