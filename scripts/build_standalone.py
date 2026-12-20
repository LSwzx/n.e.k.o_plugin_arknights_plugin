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
import re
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
    "award.view.",
    "rogue.view.",
    "footer.",
)
I18N_EXACT = frozenset({"fight.form.stoneNever"})
FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("intent_id", re.compile(r"intent_id")),
    ("windows_drive_path", re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]")),
    ("unc_path", re.compile(r"\\\\[A-Za-z0-9_.-]+\\")),
    ("unix_abs_path", re.compile(r"/(?:home|Users|tmp|var|opt|root|etc|mnt)/")),
    ("http_url", re.compile(r"https?://", re.IGNORECASE)),
)
_EXTERNAL_REF_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("external_src", re.compile(r"""\bsrc\s*=\s*["']https?:""", re.IGNORECASE)),
    ("external_href", re.compile(r"""\bhref\s*=\s*["']https?:""", re.IGNORECASE)),
    ("es_module", re.compile(r"""type\s*=\s*["']module["']""", re.IGNORECASE)),
)
_INLINE_MARKER_RE = re.compile(r"/\*__INLINE:(SCHEMA|DICT|SNAPSHOT)__\*/")
_EXPORTED_AT_RE = re.compile(r'"exported_at":"[^"]*"')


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
    award = cleaned.get("award")
    if isinstance(award, dict):
        award.pop("pending_intent", None)
    rogue = cleaned.get("roguelike_run")
    if isinstance(rogue, dict):
        rogue.pop("pending_intent", None)
    shot = cleaned.get("last_screenshot")
    if isinstance(shot, dict) and "url" in shot:
        shot["url"] = None
    return cleaned


def _scan_forbidden(serialized: str) -> list[tuple[str, int]]:
    hits: list[tuple[str, int]] = []
    for label, pattern in FORBIDDEN_PATTERNS:
        match = pattern.search(serialized)
        if match is not None:
            hits.append((label, match.start()))
    return hits


def _validate_template_i18n(template: str, inlined_dict: Mapping[str, Mapping[str, str]]) -> None:
    """Verify every literal t('...') key in template exists in both zh-CN and en."""
    used_keys = set(re.findall(r'\bt\(\s*"([^"]+)"', template))
    standalone_keys = set(re.findall(r'"((?:standalone|overview|fight)\.[A-Za-z0-9_.]+)"\s*:', template))
    for locale in ("zh-CN", "en"):
        available = set(inlined_dict.get(locale, ())) | standalone_keys
        missing = sorted(used_keys - available)
        if missing:
            raise SystemExit(f"ERROR: template uses missing i18n key(s) for {locale}: {missing}")


def _validate_rendered_html(html: str) -> None:
    for label, pattern in _EXTERNAL_REF_PATTERNS:
        match = pattern.search(html)
        if match is not None:
            raise SystemExit(f"ERROR: rendered HTML contains forbidden {label} at offset {match.start()}")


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
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def render(template: str, data: Mapping[str, Any]) -> str:
    """Replace all three /*__INLINE:...__*/ placeholders in a single pass."""
    mapping = {
        "SCHEMA": _inline_json(data["schema"]),
        "DICT": _inline_json(data["dict"]),
        "SNAPSHOT": _inline_json(data["snapshot"]),
    }
    found: set[str] = set()

    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        found.add(name)
        return mapping[name]

    rendered = _INLINE_MARKER_RE.sub(_sub, template)
    missing = sorted(set(mapping) - found)
    if missing:
        raise ValueError(f"missing placeholder(s) in template: {missing}")
    return rendered


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build ui/standalone/index.html")
    parser.add_argument("--snapshot", type=Path, default=DEFAULT_SNAPSHOT, help="Snapshot JSON path")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output HTML path")
    parser.add_argument("--check", action="store_true", help="Exit 1 if output differs from built HTML")
    args = parser.parse_args(argv)

    template = DEFAULT_TEMPLATE.read_text(encoding="utf-8")
    inlined_dict = load_i18n()
    _validate_template_i18n(template, inlined_dict)
    html = render(
        template,
        {
            "schema": load_schema(),
            "dict": inlined_dict,
            "snapshot": load_snapshot(args.snapshot),
        },
    )
    _validate_rendered_html(html)

    if args.check:
        if not args.out.is_file():
            print(f"MISSING: {args.out}", file=sys.stderr)
            return 1
        existing = args.out.read_text(encoding="utf-8")
        norm_existing = _EXPORTED_AT_RE.sub('"exported_at":"<ts>"', existing)
        norm_html = _EXPORTED_AT_RE.sub('"exported_at":"<ts>"', html)
        if norm_existing != norm_html:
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
