#!/usr/bin/env python3
"""Validate sharded manifests/, policy/trusted-providers.json, and registry/index.json.

Checks (offline by default):

  1. ``policy/trusted-providers.json`` parses and defines ``officialRepos`` and
     ``verifiedProviders``.
  2. All shard files under ``manifests/{dex,ui,desktop}/<id>.json`` parse,
     match their filename and channel ``type`` (``dex`` / ``ui`` / ``jar``),
     and have globally unique plugin ids.
  3. ``registry/index.json`` parses and has ``plugins`` / ``uiPlugins`` /
     ``presets`` arrays (and optional ``desktopPlugins`` array with
     ``type: "jar"``).
  4. Every downloadable entry keeps legacy fields (``url`` / ``sha256`` /
     ``size`` / ``minHostApi``; dex also ``apiVersion`` / ``entryClass``) and
     carries v2 fields (``schema: 2``, ``type``, ``requiresApi``, ``provides``,
     ``dependencies``, ``entryClass``, ``trustTier``).
  5. ``dependencies`` use exactly one of ``id`` / ``capability``. Required
     capabilities must be provided in the catalog or belong to ``hita.host.*``.
  6. 3-tier trust governance:
     - ``official``: ``repo`` belongs to ``officialRepos``; may declare
       non-host ``hita.*`` capabilities (official core providers checked
       against their contracted ``hita.core.*`` capability).
     - ``verified``: ``id`` is allowlisted in ``verifiedProviders`` with
       matching ``repo``; any ``hita.*`` capability declared must be in its
       ``allowedCapabilities``.
     - ``community``: valid ``https://`` ``repo`` required; forbidden from
       declaring any ``hita.*`` capability; may depend on ``hita.core.*`` /
       ``hita.host.*`` and declare custom non-``hita.*`` capabilities.
  7. ``versions[]`` (when present) repeats the same v2 + legacy + trust checks.

Optional remote checks:
  --verify-remote <file1> [...]  Verify HTTP 200, exact size, and sha256 for
                                 manifest file(s).
  --verify-remote-all            Verify HTTP 200, exact size, and sha256 for
                                 all entries in --index.

Usage:
  python3 scripts/verify_registry.py
  python3 scripts/verify_registry.py --index registry/index.json
  python3 scripts/verify_registry.py --verify-remote manifests/ui/com.example.foo.json

Exit code 1 when any error is reported.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

CAPABILITY_RE = re.compile(r"^[a-z][a-z0-9]*(\.[A-Za-z0-9][A-Za-z0-9_-]*)+$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
VALID_TRUST_TIERS = ("official", "verified", "community")
CHANNEL_SPECS: Tuple[Tuple[str, str, str], ...] = (
    ("dex", "plugins", "dex"),
    ("ui", "uiPlugins", "ui"),
    ("desktop", "desktopPlugins", "jar"),
)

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
        self.remote_ok = 0

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def emit(self) -> None:
        for message in self.warnings:
            print(f"WARN  {message}")
        for message in self.errors:
            print(f"ERROR {message}")
        remote_part = f", {self.remote_ok} remote ok" if self.remote_ok else ""
        print(
            f"\n{self.ok} entries ok{remote_part}, {len(self.warnings)} warning(s), "
            f"{len(self.errors)} error(s)"
        )


class TrustPolicy:
    def __init__(
        self,
        official_repos: List[str],
        verified_providers: Dict[str, Dict[str, Any]],
    ) -> None:
        self.official_repos = official_repos
        self.verified_providers = verified_providers

    @classmethod
    def load(cls, path: Path) -> "TrustPolicy":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f"无法解析信任策略 {path}: {exc}")
        if not isinstance(raw, dict):
            raise SystemExit(f"信任策略必须是 JSON 对象: {path}")
        official_repos = raw.get("officialRepos")
        if not isinstance(official_repos, list) or not all(
            isinstance(item, str) and is_https_url(item) for item in official_repos
        ):
            raise SystemExit(f"{path}: officialRepos 必须是合法 https:// URL 数组")
        verified = raw.get("verifiedProviders")
        if not isinstance(verified, dict):
            raise SystemExit(f"{path}: verifiedProviders 必须是对象")
        for plugin_id, spec in verified.items():
            if not isinstance(plugin_id, str) or not plugin_id:
                raise SystemExit(f"{path}: verifiedProviders 包含非法 pluginId {plugin_id!r}")
            if not isinstance(spec, dict):
                raise SystemExit(f"{path}: verifiedProviders[{plugin_id}] 必须是对象")
            repo = spec.get("repo")
            if not is_https_url(repo):
                raise SystemExit(
                    f"{path}: verifiedProviders[{plugin_id}].repo 必须是合法 https:// URL"
                )
            caps = spec.get("allowedCapabilities")
            if not isinstance(caps, list) or not all(
                isinstance(c, str) and CAPABILITY_RE.match(c) for c in caps
            ):
                raise SystemExit(
                    f"{path}: verifiedProviders[{plugin_id}].allowedCapabilities 必须是合法 capability 数组"
                )
        return cls(official_repos=official_repos, verified_providers=verified)

    def is_official_repo(self, repo: Any) -> bool:
        if not is_https_url(repo):
            return False
        assert isinstance(repo, str)
        normalized = repo.rstrip("/")
        for allowed in self.official_repos:
            if allowed.endswith("/"):
                if repo.startswith(allowed) and len(repo) > len(allowed):
                    return True
            else:
                allowed_norm = allowed.rstrip("/")
                if normalized == allowed_norm or normalized.startswith(allowed_norm + "/"):
                    return True
        return False


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_https_url(value: Any) -> bool:
    if not isinstance(value, str) or not value or any(ch.isspace() for ch in value):
        return False
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme != "https" or not parsed.netloc:
        return False
    if ".." in parsed.path.split("/"):
        return False
    return True


def check_capability(value: Any, owner: str, report: Report, field: str) -> None:
    if not isinstance(value, str) or not CAPABILITY_RE.match(value):
        report.error(f"{owner}: {field} 非法 capability {value!r}")


def validate_legacy(entry: Dict[str, Any], kind: str, label: str, report: Report) -> None:
    url = entry.get("url")
    if not is_https_url(url):
        report.error(f"{label}: url 必须是合法 https:// 地址")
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


def validate_trust(
    entry: Dict[str, Any],
    entry_id: str,
    label: str,
    declared_caps: List[str],
    policy: TrustPolicy,
    report: Report,
) -> None:
    trust_tier = entry.get("trustTier")
    if not isinstance(trust_tier, str) or trust_tier not in VALID_TRUST_TIERS:
        report.error(
            f"{label}: trustTier 必须是 {' / '.join(VALID_TRUST_TIERS)} 之一，当前为 {trust_tier!r}"
        )
        return

    repo = entry.get("repo")
    if not is_https_url(repo):
        report.error(f"{label}: 缺少合法 https:// repo 地址")
        return

    assert isinstance(repo, str)
    hita_caps = [cap for cap in declared_caps if cap.startswith("hita.")]

    if trust_tier == "official":
        if not policy.is_official_repo(repo):
            report.error(
                f"{label}: trustTier=official 但 repo {repo!r} 不在 policy.officialRepos 允许范围内"
            )
    elif trust_tier == "verified":
        allow = policy.verified_providers.get(entry_id)
        if allow is None:
            report.error(
                f"{label}: trustTier=verified 但 {entry_id} 未在 policy.verifiedProviders 白名单中"
            )
            return
        expected_repo = allow["repo"].rstrip("/")
        if repo.rstrip("/") != expected_repo:
            report.error(
                f"{label}: trustTier=verified 的 repo {repo!r} 与白名单 {expected_repo!r} 不匹配"
            )
        allowed_caps = set(allow.get("allowedCapabilities") or [])
        for cap in hita_caps:
            if cap.startswith("hita.host."):
                continue  # Already reported as host-reserved.
            if cap not in allowed_caps:
                report.error(
                    f"{label}: verified 插件不得声明未授权的 hita.* 能力 {cap}"
                )
    elif trust_tier == "community":
        for cap in hita_caps:
            if cap.startswith("hita.host."):
                continue  # Already reported as host-reserved.
            report.error(f"{label}: community 插件禁止声明保留命名空间能力 {cap}")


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
    policy: TrustPolicy,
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

    declared_caps: List[str] = []
    provides = entry.get("provides")
    if not isinstance(provides, list) or not provides:
        report.error(f"{label}: provides 必须是非空数组")
    else:
        for cap in provides:
            check_capability(cap, label, report, "provides")
            if isinstance(cap, str):
                declared_caps.append(cap)
                if cap.startswith("hita.host."):
                    report.error(f"{label}: provides 不得声明宿主保留能力 {cap}")

    expected = OFFICIAL_PROVIDERS.get(entry_id)
    if expected and (not isinstance(provides, list) or expected not in provides):
        report.error(f"{label}: provides 缺少契约能力 {expected}")

    if kind == "ui":
        capabilities = entry.get("capabilities")
        if isinstance(capabilities, list):
            for cap in capabilities:
                if isinstance(cap, str) and cap not in declared_caps:
                    declared_caps.append(cap)
            if isinstance(provides, list):
                missing = [cap for cap in capabilities if cap not in provides]
                if missing:
                    report.error(f"{label}: capabilities 未写入 provides: {missing}")

    validate_trust(entry, entry_id, label, declared_caps, policy, report)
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
                merged.pop("versions", None)
                validate_entry(
                    merged,
                    kind,
                    providers,
                    plugin_ids,
                    policy,
                    report,
                    prefix=f"{label}#versions[{i}] ",
                )


def validate_manifests_dir(
    manifests_dir: Path,
    policy: TrustPolicy,
    report: Report,
) -> None:
    if not manifests_dir.exists():
        report.error(f"manifests 目录不存在: {manifests_dir}")
        return

    allowed_channels = {subdir for subdir, _, _ in CHANNEL_SPECS}
    for path in sorted(manifests_dir.rglob("*.json")):
        rel = path.relative_to(manifests_dir)
        if len(rel.parts) != 2 or rel.parts[0] not in allowed_channels:
            report.error(
                f"非法 manifest 路径 {rel.as_posix()}: 必须位于 manifests/{{dex,ui,desktop}}/<id>.json"
            )

    providers: Dict[str, List[str]] = {}
    seen_ids: Dict[str, Path] = {}
    entries: List[Tuple[Dict[str, Any], str, Path]] = []

    for subdir, _section_key, expected_kind in CHANNEL_SPECS:
        channel_dir = manifests_dir / subdir
        if not channel_dir.exists():
            continue
        for shard_path in sorted(channel_dir.glob("*.json")):
            try:
                entry = json.loads(shard_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                report.error(f"无法解析 shard {shard_path}: {exc}")
                continue
            if not isinstance(entry, dict):
                report.error(f"shard {shard_path} 必须是 JSON 对象")
                continue
            entry_id = entry.get("id")
            if not isinstance(entry_id, str) or not entry_id:
                report.error(f"shard {shard_path} 缺少字符串 id")
                continue
            if shard_path.stem != entry_id:
                report.error(
                    f"shard 文件名与 id 不一致: {shard_path.name} != {entry_id}.json"
                )
            if entry_id in seen_ids:
                report.error(
                    f"manifests 中存在重复 id {entry_id}: {seen_ids[entry_id]} 与 {shard_path}"
                )
            else:
                seen_ids[entry_id] = shard_path
            for cap in entry.get("provides") or []:
                if isinstance(cap, str):
                    providers.setdefault(cap, []).append(entry_id)
            entries.append((entry, expected_kind, shard_path))

    plugin_ids = set(seen_ids)
    for entry, expected_kind, shard_path in entries:
        validate_entry(
            entry,
            expected_kind,
            providers,
            plugin_ids,
            policy,
            report,
            prefix=f"[shard:{shard_path.relative_to(manifests_dir).as_posix()}] ",
        )
        report.ok += 1


def validate_index_data(
    index: Dict[str, Any],
    policy: TrustPolicy,
    report: Report,
    check_expected_ui: bool = True,
) -> List[Tuple[Dict[str, Any], str]]:
    sections: Dict[str, List[Any]] = {}
    for key in ("plugins", "uiPlugins", "presets"):
        value = index.get(key)
        if not isinstance(value, list):
            report.error(f"index.{key} 缺失或不是数组")
            return []
        sections[key] = value

    desktop_value = index.get("desktopPlugins")
    if desktop_value is None:
        sections["desktopPlugins"] = []
    elif not isinstance(desktop_value, list):
        report.error("index.desktopPlugins 必须是数组")
        return []
    else:
        sections["desktopPlugins"] = desktop_value

    providers: Dict[str, List[str]] = {}
    seen_ids: Dict[str, str] = {}
    entries: List[Tuple[Dict[str, Any], str]] = []

    for _subdir, key, kind in CHANNEL_SPECS:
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
        validate_entry(entry, kind, providers, plugin_ids, policy, report)
        report.ok += 1

    for preset in sections["presets"]:
        preset_id = preset.get("id") if isinstance(preset, dict) else None
        if not isinstance(preset_id, str) or not preset_id:
            report.error("presets 中存在缺少 id 的条目")
            continue
        if preset_id in seen_ids:
            report.error(f"重复 id {preset_id}: presets 与 {seen_ids[preset_id]}")
        seen_ids[preset_id] = "presets"

    if check_expected_ui:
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

    return entries


def _iter_remote_targets(entry: Dict[str, Any], label: str) -> List[Tuple[str, Any, Any, Any]]:
    targets = [(label, entry.get("url"), entry.get("sha256"), entry.get("size"))]
    versions = entry.get("versions")
    if isinstance(versions, list):
        for i, version in enumerate(versions):
            if not isinstance(version, dict):
                continue
            v_url = version.get("url", entry.get("url"))
            v_sha = version.get("sha256", entry.get("sha256"))
            v_size = version.get("size", entry.get("size"))
            if v_url == entry.get("url") and v_sha == entry.get("sha256") and v_size == entry.get("size"):
                continue
            targets.append((f"{label}#versions[{i}]", v_url, v_sha, v_size))
    return targets


def verify_remote_artifact(
    label: str,
    url: Any,
    expected_sha256: Any,
    expected_size: Any,
    report: Report,
    timeout: int = 120,
    opener: Optional[Callable[..., Any]] = None,
) -> None:
    if not is_https_url(url):
        report.error(f"{label}: remote url 非法 {url!r}")
        return
    if not isinstance(expected_sha256, str) or not SHA256_RE.match(expected_sha256):
        report.error(f"{label}: remote sha256 非法")
        return
    if not is_int(expected_size) or expected_size < 0:
        report.error(f"{label}: remote size 非法")
        return

    open_fn = opener or urllib.request.urlopen
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "oh-my-hita-registry-verifier/1.0"},
    )
    try:
        with open_fn(req, timeout=timeout) as response:
            status = getattr(response, "status", None)
            if status is None and hasattr(response, "getcode"):
                status = response.getcode()
            if status != 200:
                report.error(f"{label}: remote HTTP 状态异常 {status} ({url})")
                return
            hasher = hashlib.sha256()
            actual_size = 0
            with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as tmp_stream:
                while True:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    tmp_stream.write(chunk)
                    hasher.update(chunk)
                    actual_size += len(chunk)
            actual_sha = hasher.hexdigest()
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        report.error(f"{label}: remote 下载失败 ({url}): {exc}")
        return

    mismatch = False
    if actual_size != expected_size:
        report.error(
            f"{label}: remote size 不匹配 expected={expected_size} actual={actual_size} ({url})"
        )
        mismatch = True
    if actual_sha.lower() != expected_sha256.lower():
        report.error(
            f"{label}: remote sha256 不匹配 expected={expected_sha256} actual={actual_sha} ({url})"
        )
        mismatch = True
    if not mismatch:
        report.remote_ok += 1
        print(
            f"REMOTE OK {label}: HTTP 200, size={actual_size}, sha256={actual_sha[:12]}...",
            flush=True,
        )


def verify_remote_files(
    files: Sequence[Path],
    report: Report,
    timeout: int = 120,
    opener: Optional[Callable[..., Any]] = None,
) -> None:
    for path in files:
        if not path.exists():
            report.error(f"remote manifest 文件不存在: {path}")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            report.error(f"无法解析 remote manifest {path}: {exc}")
            continue
        if not isinstance(data, dict):
            report.error(f"remote manifest {path} 必须是 JSON 对象")
            continue
        label = str(data.get("id") or path.name)
        for target_label, url, sha, size in _iter_remote_targets(data, label):
            verify_remote_artifact(
                target_label, url, sha, size, report, timeout=timeout, opener=opener
            )


def main(argv: Optional[List[str]] = None) -> int:
    root = Path(__file__).resolve().parent.parent
    default_index = root / "registry/index.json"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, default=default_index)
    parser.add_argument(
        "--policy",
        type=Path,
        default=None,
        help="Path to policy/trusted-providers.json",
    )
    parser.add_argument(
        "--manifests-dir",
        type=Path,
        default=None,
        help="Path to manifests/ shard directory",
    )
    parser.add_argument(
        "--skip-manifests",
        action="store_true",
        help="Skip validating manifests/ directory",
    )
    parser.add_argument(
        "--no-baseline-check",
        action="store_true",
        help="Skip EXPECTED_UI_DEPENDENCIES baseline check (for synthetic fixtures)",
    )
    parser.add_argument(
        "--verify-remote",
        nargs="+",
        type=Path,
        default=[],
        metavar="MANIFEST_FILE",
        help="Verify HTTP 200, exact size, and sha256 for specific manifest file(s)",
    )
    parser.add_argument(
        "--verify-remote-all",
        action="store_true",
        help="Verify HTTP 200, exact size, and sha256 for all entries in --index",
    )
    parser.add_argument(
        "--remote-timeout",
        type=int,
        default=120,
        help="HTTP timeout in seconds for remote verification (default: 120)",
    )
    args = parser.parse_args(argv)

    is_default_index = args.index.resolve() == default_index.resolve()
    if args.policy is not None:
        policy_path = args.policy
    else:
        candidate = args.index.resolve().parent.parent / "policy/trusted-providers.json"
        policy_path = candidate if candidate.exists() else (root / "policy/trusted-providers.json")

    policy = TrustPolicy.load(policy_path)

    try:
        index = json.loads(args.index.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"无法解析 {args.index}: {exc}")
    if not isinstance(index, dict):
        raise SystemExit(f"{args.index} 必须是 JSON 对象")

    report = Report()

    if not args.skip_manifests:
        if args.manifests_dir is not None:
            validate_manifests_dir(args.manifests_dir, policy, report)
        elif is_default_index:
            validate_manifests_dir(root / "manifests", policy, report)
        else:
            candidate_manifests = args.index.resolve().parent.parent / "manifests"
            if candidate_manifests.exists():
                validate_manifests_dir(candidate_manifests, policy, report)

    entries = validate_index_data(
        index,
        policy,
        report,
        check_expected_ui=not args.no_baseline_check,
    )

    if args.verify_remote:
        verify_remote_files(args.verify_remote, report, timeout=args.remote_timeout)

    if args.verify_remote_all:
        for entry, _kind in entries:
            label = str(entry.get("id") or "<unknown>")
            for target_label, url, sha, size in _iter_remote_targets(entry, label):
                verify_remote_artifact(
                    target_label, url, sha, size, report, timeout=args.remote_timeout
                )

    report.emit()
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
