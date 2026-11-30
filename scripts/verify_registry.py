#!/usr/bin/env python3
"""Validate registry/index.json against manifest schema v2.

Checks (all offline):

  1. The file parses and has ``plugins`` / ``uiPlugins`` / ``presets`` arrays.
  2. Plugin ids are globally unique across both channels.
  3. Every downloadable entry keeps the legacy fields old hosts still read
     (``url`` / ``sha256`` / ``size`` / ``minHostApi``; dex also
     ``apiVersion`` / ``entryClass``).
  4. Every entry carries ``schema: 2``, the channel ``type``, ``requiresApi``
     and ``provides``; UI entries also carry ``entryClass`` and
     ``dependencies``.
  5. ``dependencies`` use exactly one of ``id`` / ``capability``. A required
     ``capability`` must be provided by some entry in this index, or be a
     ``hita.host.*`` capability satisfied by the host. Missing optional
     capabilities are warnings, not errors.
  6. Provider ids map to their contracted ``hita.core.*`` capability, and no
     non-official plugin declares a ``hita.*`` capability.
  7. ``versions[]`` (when present) repeats the same v2 + legacy fields.

Usage:
  python3 scripts/verify_registry.py
  python3 scripts/verify_registry.py --index registry/index.json

Exit code 1 when any error is reported.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

CAPABILITY_RE = re.compile(r"^[a-z][a-z0-9]*(\.[A-Za-z0-9][A-Za-z0-9_-]*)+$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

# Dex provider contract: plugin id -> the single hita.core.* capability it owns.
OFFICIAL_PROVIDERS = {
    "com.stupidtree.hitax.timetable": "hita.core.timetable",
    "com.stupidtree.hitax.eas": "hita.core.eas",
    "com.stupidtree.hitax.resource": "hita.core.resource",
    "com.stupidtree.hitax.theta": "hita.core.theta",
    "com.stupidtree.hitax.user": "hita.core.user",
    "com.stupidtree.hita.plugin.campus": "hita.core.campus",
    "com.stupidtree.hita.plugin.todo": "hita.core.todo",
}

# Mirrors plugin-resolver CapabilityCatalog: host-owned capabilities do not
# need a downloadable provider.
HOST_CAPABILITIES = {
    "hita.host.environment",
    "hita.host.theme",
    "hita.host.motion",
    "hita.host.feedback",
    "hita.host.reminder",
    "hita.host.background",
    "hita.host.live",
    "hita.host.ui",
    "hita.host.runtimeUi",
}

# Capabilities the host knows but that currently have no provider. They may
# only appear as optional dependencies.
KNOWN_UNPROVIDED = {
    "hita.core.courseCatalog",
}

# Minimal regression guard for the P1 acceptance chain.
EXPECTED_UI_DEPENDENCIES = {
    "com.stupidtree.hita.ui.score": "hita.core.eas",
    "com.stupidtree.hita.ui.training": "hita.core.eas",
    "com.stupidtree.hita.ui.timetable": "hita.core.timetable",
    "com.stupidtree.hita.ui.resource": "hita.core.resource",
    "com.stupidtree.hita.ui.theta": "hita.core.theta",
    "com.stupidtree.hita.ui.user": "hita.core.user",
}


class Report:
    def __init__(self) -> None:
        self.errors: List[str] = []
        self.warnings: List[str] = []
        self.ok = 0

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def emit(self) -> None:
        for message in self.warnings:
            print(f"WARN  {message}")
        for message in self.errors:
            print(f"ERROR {message}")
        print(
            f"\n{self.ok} entries ok, {len(self.warnings)} warning(s), "
            f"{len(self.errors)} error(s)"
        )


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_capability(value: Any, owner: str, report: Report, field: str) -> None:
    if not isinstance(value, str) or not CAPABILITY_RE.match(value):
        report.error(f"{owner}: {field} 非法 capability {value!r}")


def validate_legacy(entry: Dict[str, Any], kind: str, label: str, report: Report) -> None:
    url = entry.get("url")
    if not isinstance(url, str) or not url:
        report.error(f"{label}: 缺少旧字段 url")
    sha = entry.get("sha256")
    if not isinstance(sha, str) or not SHA256_RE.match(sha):
        report.error(f"{label}: sha256 不是 64 位十六进制")
    size = entry.get("size")
    if not is_int(size) or size < 0:
        report.error(f"{label}: size 必须是非负整数")
    if not is_int(entry.get("minHostApi")):
        report.error(f"{label}: 缺少旧字段 minHostApi")
    if kind == "dex":
        if not is_int(entry.get("apiVersion")):
            report.error(f"{label}: 缺少旧字段 apiVersion")
        if not isinstance(entry.get("entryClass"), str) or not entry.get("entryClass"):
            report.error(f"{label}: 缺少旧字段 entryClass")
    else:
        if not isinstance(entry.get("entryClass"), str) or not entry.get("entryClass"):
            report.error(f"{label}: 缺少 v2 字段 entryClass")


def validate_dependencies(
    entry: Dict[str, Any],
    label: str,
    providers: Dict[str, List[str]],
    plugin_ids: set,
    report: Report,
) -> None:
    deps = entry.get("dependencies")
    if deps is None:
        deps = []
    if not isinstance(deps, list):
        report.error(f"{label}: dependencies 必须是数组")
        return
    seen = set()
    for dep in deps:
        if not isinstance(dep, dict):
            report.error(f"{label}: dependency 必须是对象")
            continue
        has_id = "id" in dep
        has_cap = "capability" in dep
        if has_id == has_cap:
            report.error(f"{label}: dependency 必须且只能指定 id 或 capability")
            continue
        optional = dep.get("optional") is True
        if has_cap:
            cap = dep.get("capability")
            check_capability(cap, label, report, "dependency")
            if not isinstance(cap, str):
                continue
            key = f"capability:{cap}"
            if key in seen:
                report.error(f"{label}: 重复的 dependency {cap}")
            seen.add(key)
            if cap in HOST_CAPABILITIES:
                continue
            if cap in providers:
                continue
            if optional:
                report.warn(f"{label}: 可选依赖缺少提供者 {cap}")
                continue
            if cap in KNOWN_UNPROVIDED:
                report.error(
                    f"{label}: {cap} 当前没有提供者，必须声明 optional=true"
                )
            else:
                report.error(f"{label}: required 依赖缺少提供者 {cap}")
        else:
            dep_id = dep.get("id")
            if not isinstance(dep_id, str) or not dep_id:
                report.error(f"{label}: dependency id 非法 {dep_id!r}")
                continue
            key = f"id:{dep_id}"
            if key in seen:
                report.error(f"{label}: 重复的 dependency {dep_id}")
            seen.add(key)
            if dep_id == entry.get("id"):
                report.error(f"{label}: 插件不能依赖自身")
            elif dep_id not in plugin_ids:
                if optional:
                    report.warn(f"{label}: 可选依赖条目缺失 {dep_id}")
                else:
                    report.error(f"{label}: required 依赖条目缺失 {dep_id}")
        version = dep.get("version")
        if version is not None and (not isinstance(version, str) or not version):
            report.error(f"{label}: dependency version 必须是非空字符串")


def validate_entry(
    entry: Dict[str, Any],
    kind: str,
    providers: Dict[str, List[str]],
    plugin_ids: set,
    report: Report,
    prefix: str = "",
) -> None:
    entry_id = entry.get("id")
    label = f"{prefix}{entry_id}"
    if not isinstance(entry_id, str) or not entry_id:
        report.error(f"{prefix}<missing id>: 缺少 id")
        return
    if entry.get("schema") != 2:
        report.error(f"{label}: schema 必须为 2")
    if entry.get("type") != kind:
        report.error(f"{label}: type 必须为 {kind}")
    if not is_int(entry.get("requiresApi")):
        report.error(f"{label}: 缺少 requiresApi")
    provides = entry.get("provides")
    if not isinstance(provides, list) or not provides:
        report.error(f"{label}: provides 必须是非空数组")
    else:
        for cap in provides:
            check_capability(cap, label, report, "provides")
            if isinstance(cap, str) and cap.startswith("hita.host."):
                report.error(f"{label}: provides 不得声明宿主保留能力 {cap}")
            if (
                isinstance(cap, str)
                and cap.startswith("hita.core.")
                and entry_id not in OFFICIAL_PROVIDERS
            ):
                report.error(f"{label}: 非官方插件不得声明 {cap}")
    expected = OFFICIAL_PROVIDERS.get(entry_id)
    if expected and (not isinstance(provides, list) or expected not in provides):
        report.error(f"{label}: provides 缺少契约能力 {expected}")
    if kind == "ui" and isinstance(provides, list):
        capabilities = entry.get("capabilities")
        if isinstance(capabilities, list):
            missing = [cap for cap in capabilities if cap not in provides]
            if missing:
                report.error(f"{label}: capabilities 未写入 provides: {missing}")
    validate_dependencies(entry, label, providers, plugin_ids, report)
    validate_legacy(entry, kind, label, report)

    versions = entry.get("versions")
    if versions is not None:
        if not isinstance(versions, list):
            report.error(f"{label}: versions 必须是数组")
        else:
            for i, version in enumerate(versions):
                if not isinstance(version, dict):
                    report.error(f"{label}: versions[{i}] 必须是对象")
                    continue
                merged = dict(entry)
                merged.update(version)
                validate_entry(
                    merged,
                    kind,
                    providers,
                    plugin_ids,
                    report,
                    prefix=f"{label}#versions[{i}] ",
                )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    root = Path(__file__).resolve().parent.parent
    parser.add_argument("--index", type=Path, default=root / "registry/index.json")
    args = parser.parse_args()

    try:
        index = json.loads(args.index.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"无法解析 {args.index}: {exc}")

    report = Report()
    sections = {}
    for key in ("plugins", "uiPlugins", "presets"):
        value = index.get(key)
        if not isinstance(value, list):
            raise SystemExit(f"index.{key} 缺失或不是数组")
        sections[key] = value

    providers: Dict[str, List[str]] = {}
    seen_ids: Dict[str, str] = {}
    entries: List[tuple] = []
    for key, kind in (("plugins", "dex"), ("uiPlugins", "ui")):
        for entry in sections[key]:
            if not isinstance(entry, dict):
                report.error(f"{key} 中存在非对象条目")
                continue
            entry_id = entry.get("id")
            if isinstance(entry_id, str):
                if entry_id in seen_ids:
                    report.error(
                        f"重复 id {entry_id}: {seen_ids[entry_id]} 与 {key}"
                    )
                else:
                    seen_ids[entry_id] = key
                for cap in entry.get("provides") or []:
                    if isinstance(cap, str):
                        providers.setdefault(cap, []).append(entry_id)
            entries.append((entry, kind))

    plugin_ids = set(seen_ids)
    for entry, kind in entries:
        validate_entry(entry, kind, providers, plugin_ids, report)
        report.ok += 1

    for preset in sections["presets"]:
        preset_id = preset.get("id") if isinstance(preset, dict) else None
        if not isinstance(preset_id, str) or not preset_id:
            report.error("presets 中存在缺少 id 的条目")
            continue
        if preset_id in seen_ids:
            report.error(f"重复 id {preset_id}: presets 与 {seen_ids[preset_id]}")
        seen_ids[preset_id] = "presets"

    for entry_id, cap in EXPECTED_UI_DEPENDENCIES.items():
        entry = next(
            (e for e, _ in entries if e.get("id") == entry_id), None
        )
        if entry is None:
            report.error(f"{entry_id}: 缺少验收条目")
            continue
        declared = {
            dep.get("capability")
            for dep in entry.get("dependencies") or []
            if isinstance(dep, dict)
        }
        if cap not in declared:
            report.error(f"{entry_id}: 未声明依赖 {cap}")

    report.emit()
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
