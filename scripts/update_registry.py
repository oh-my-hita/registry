#!/usr/bin/env python3
"""Refresh the official plugin registry from oh-my-hita/ui-* releases.

Two modes:

* online (default): enumerate ``oh-my-hita/ui-*`` releases, download each APK,
  hash it, and rebuild ``uiPlugins``.  Requires ``GH_TOKEN``.
* ``--refresh --manifest-dir <dir>``: rewrite the manifest-v2 fields of the
  existing index from local ``plugin.json`` files.  No network access.

Both modes keep the legacy fields old hosts read (``url`` / ``sha256`` /
``size`` / ``minHostApi`` / ``apiVersion`` / ``entryClass``) and add the v2
fields (``schema`` / ``type`` / ``requiresApi`` / ``provides`` /
``dependencies`` / ``entryClass``).  When a manifest declares ``versions``,
every version gets the same v2 shape.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

ORG = "oh-my-hita"

# Every official core provider owns exactly one capability.
PROVIDES_BY_ID = {
    "com.stupidtree.hitax.timetable": ["hita.core.timetable"],
    "com.stupidtree.hitax.eas": ["hita.core.eas"],
    "com.stupidtree.hitax.resource": ["hita.core.resource"],
    "com.stupidtree.hitax.theta": ["hita.core.theta"],
    "com.stupidtree.hitax.user": ["hita.core.user"],
    "com.stupidtree.hita.plugin.campus": ["hita.core.campus"],
    "com.stupidtree.hita.plugin.todo": ["hita.core.todo"],
}


def gh(*args: str) -> str:
    return subprocess.check_output(["gh", *args], text=True)


def get_json(*args: str) -> Any:
    return json.loads(gh("api", *args))


def effective_requires_api(meta: Dict[str, Any], fallback: Dict[str, Any]) -> int:
    values = [
        meta.get("requiresApi"),
        meta.get("apiVersion"),
        fallback.get("requiresApi"),
        fallback.get("apiVersion"),
        fallback.get("minHostApi"),
    ]
    numbers = [v for v in values if isinstance(v, int) and not isinstance(v, bool)]
    return max(numbers) if numbers else 1


def v2_fields(meta: Dict[str, Any], entry_type: str, fallback: Dict[str, Any]) -> Dict[str, Any]:
    """Build the v2 field subset from a plugin.json document.

    ``provides`` falls back to UI ``capabilities``; for known dex providers it
    falls back to the contract table.  Missing optional fields are omitted,
    so callers can merge the result into a legacy entry without nulls.
    """
    entry_id = meta.get("id") or fallback.get("id")
    provides = meta.get("provides")
    if provides is None:
        provides = meta.get("capabilities")
    if not provides and entry_id in PROVIDES_BY_ID:
        provides = PROVIDES_BY_ID[entry_id]
    fields: Dict[str, Any] = {
        "schema": 2,
        "type": meta.get("type", entry_type),
        "requiresApi": effective_requires_api(meta, fallback),
        "provides": list(provides or []),
        "dependencies": meta.get("dependencies") or [],
    }
    if meta.get("entryClass") or fallback.get("entryClass"):
        fields["entryClass"] = meta.get("entryClass") or fallback.get("entryClass")
    for key in ("conflicts", "replaces", "permissions"):
        if key in meta:
            fields[key] = meta[key]
    artifact = meta.get("artifact")
    if isinstance(artifact, dict):
        fields["artifact"] = artifact
    return {key: value for key, value in fields.items() if value is not None}


def with_versions(entry: Dict[str, Any], meta: Dict[str, Any], entry_type: str) -> None:
    versions = meta.get("versions")
    if not isinstance(versions, list):
        return
    shaped: List[Dict[str, Any]] = []
    for version in versions:
        if not isinstance(version, dict):
            continue
        merged = dict(meta)
        merged.update(version)
        item = dict(version)
        item.update(v2_fields(merged, entry_type, {**entry, **version}))
        shaped.append(item)
    if shaped:
        entry["versions"] = shaped


def load_manifests(directories: Iterable[Path]) -> Dict[str, Dict[str, Any]]:
    manifests: Dict[str, Dict[str, Any]] = {}
    for directory in directories:
        if not directory.exists():
            raise SystemExit(f"manifest directory not found: {directory}")
        for path in sorted(directory.rglob("plugin.json")):
            if "/build/" in path.as_posix():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                print(f"WARN  skip unreadable {path}: {exc}")
                continue
            if isinstance(data.get("id"), str):
                manifests[data["id"]] = data
    return manifests


def refresh_entries(
    index: Dict[str, Any],
    manifests: Dict[str, Dict[str, Any]],
    allow_version_drift: bool,
) -> int:
    changed = 0
    for key, entry_type in (("plugins", "dex"), ("uiPlugins", "ui")):
        for entry in index.get(key, []):
            entry_id = entry.get("id")
            meta = manifests.get(entry_id)
            if not meta:
                continue
            if str(meta.get("version")) != str(entry.get("version")):
                message = (
                    f"{entry_id}: version drift index={entry.get('version')} "
                    f"manifest={meta.get('version')}"
                )
                if not allow_version_drift:
                    print(f"SKIP  {message}")
                    continue
                print(f"WARN  {message}")
            before = json.dumps(entry, sort_keys=True)
            entry.update(v2_fields(meta, entry_type, entry))
            with_versions(entry, meta, entry_type)
            if json.dumps(entry, sort_keys=True) != before:
                changed += 1
    return changed


def build_online_index(index_path: Path) -> int:
    repos = get_json(f"orgs/{ORG}/repos?per_page=100")
    entries = []
    for repo in repos:
        name = repo.get("name", "")
        if not name.startswith("ui-") or repo.get("archived"):
            continue
        full = f"{ORG}/{name}"
        try:
            meta_b64 = get_json(
                f"repos/{full}/contents/ui-plugin/src/main/assets/plugin.json"
            )["content"]
            meta = json.loads(base64.b64decode(meta_b64).decode("utf-8"))
            release = get_json(f"repos/{full}/releases/latest")
        except subprocess.CalledProcessError as exc:
            print(f"skip {full}: {exc}")
            continue
        assets = [a for a in release.get("assets", []) if a.get("name", "").endswith(".apk")]
        if not assets:
            print(f"skip {full}: no APK asset")
            continue
        asset = assets[0]
        with tempfile.NamedTemporaryFile(suffix=".apk") as tmp:
            req = urllib.request.Request(
                asset["browser_download_url"],
                headers={"User-Agent": "oh-my-hita-registry"},
            )
            with urllib.request.urlopen(req, timeout=120) as response:
                data = response.read()
            tmp.write(data)
            tmp.flush()
            sha = hashlib.sha256(data).hexdigest()
        entry: Dict[str, Any] = {
            "id": meta.get("id", name),
            "name": meta.get("name", name),
            "version": meta.get("version", release.get("tag_name", "").removeprefix("v")),
            "url": asset["browser_download_url"],
            "sha256": sha,
            "size": len(data),
            "minHostApi": meta.get("minHostApi", 10),
            "description": meta.get("description", "OH-MY-HITA 官方界面插件"),
            "author": "OH-MY-HITA",
            "tags": ["HITA", "official"],
            "repo": f"https://github.com/{full}",
        }
        for key in ("capabilities", "mainTabs", "composeVersion"):
            if key in meta:
                entry[key] = meta[key]
        entry.update(v2_fields(meta, "ui", entry))
        with_versions(entry, meta, "ui")
        entries.append(entry)
        print(f"ok {full} {entry['version']}")

    entries.sort(key=lambda item: item["id"])
    old = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    # Manual UI entries (for example the 3.3.x campus/todo APKs uploaded by the
    # registry release) must survive an automatic refresh.
    manual = [entry for entry in old.get("uiPlugins", []) if entry.get("manual")]
    auto_ids = {entry["id"] for entry in entries}
    entries.extend(entry for entry in manual if entry["id"] not in auto_ids)
    entries.sort(key=lambda item: item["id"])
    index = {
        "plugins": old.get("plugins", []),
        "uiPlugins": entries,
        "presets": old.get("presets", []),
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(entries)} UI plugins ({len(manual)} manual)")
    return 0


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, default=root / "registry/index.json")
    parser.add_argument(
        "--manifest-dir",
        type=Path,
        action="append",
        default=[],
        help="directory scanned recursively for plugin.json (repeatable)",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="rewrite v2 fields from --manifest-dir instead of fetching releases",
    )
    parser.add_argument(
        "--allow-version-drift",
        action="store_true",
        help="refresh v2 fields even when manifest and index versions differ",
    )
    parser.add_argument("--check", action="store_true", help="print only; do not write")
    args = parser.parse_args()

    if args.refresh:
        if not args.manifest_dir:
            raise SystemExit("--refresh 需要至少一个 --manifest-dir")
        index = json.loads(args.index.read_text(encoding="utf-8"))
        manifests = load_manifests(args.manifest_dir)
        changed = refresh_entries(index, manifests, args.allow_version_drift)
        print(f"refreshed {changed} entries from {len(manifests)} manifests")
        if changed and not args.check:
            args.index.write_text(
                json.dumps(index, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            print(f"wrote {args.index}")
        return 0

    if not os.environ.get("GH_TOKEN"):
        raise SystemExit("GH_TOKEN is required (or use --refresh --manifest-dir)")
    return build_online_index(args.index)


if __name__ == "__main__":
    raise SystemExit(main())
