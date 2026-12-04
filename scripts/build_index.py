#!/usr/bin/env python3
"""Build and verify registry/index.json from sharded manifests and presets.

Directory layout:
  manifests/dex/<plugin-id>.json      -> index.plugins[]      (type: "dex")
  manifests/ui/<plugin-id>.json       -> index.uiPlugins[]    (type: "ui")
  manifests/desktop/<plugin-id>.json  -> index.desktopPlugins[] (type: "jar")
  presets/presets.json                -> index.presets[]
  policy/trusted-providers.json       -> 3-tier trust policy

Modes:
  default               Build registry/index.json from manifests/ + presets/
  --check               Verify registry/index.json matches deterministic build
  --migrate-from-index  Split an existing registry/index.json into shards
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

CHANNEL_SPECS: Tuple[Tuple[str, str, str], ...] = (
    ("dex", "plugins", "dex"),
    ("ui", "uiPlugins", "ui"),
    ("desktop", "desktopPlugins", "jar"),
)


def is_official_repo(repo: Any, official_repos: List[str]) -> bool:
    """Return True if repo matches an official repo exact URL or org prefix."""
    if not isinstance(repo, str) or not repo:
        return False
    normalized = repo.rstrip("/")
    for allowed in official_repos:
        if not isinstance(allowed, str) or not allowed:
            continue
        if allowed.endswith("/"):
            if repo.startswith(allowed) and len(repo) > len(allowed):
                return True
        else:
            allowed_norm = allowed.rstrip("/")
            if normalized == allowed_norm or normalized.startswith(allowed_norm + "/"):
                return True
    return False


def load_policy(policy_path: Path) -> Dict[str, Any]:
    if not policy_path.exists():
        return {"officialRepos": [], "verifiedProviders": {}}
    try:
        data = json.loads(policy_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Failed to parse policy {policy_path}: {exc}")
    if not isinstance(data, dict):
        raise SystemExit(f"Policy must be a JSON object: {policy_path}")
    return data


def infer_trust_tier(entry: Dict[str, Any], policy: Dict[str, Any]) -> str:
    existing = entry.get("trustTier")
    if isinstance(existing, str) and existing in ("official", "verified", "community"):
        return existing
    official_repos = policy.get("officialRepos") or []
    verified_providers = policy.get("verifiedProviders") or {}
    entry_id = entry.get("id")
    repo = entry.get("repo")
    if is_official_repo(repo, official_repos):
        return "official"
    if isinstance(entry_id, str) and entry_id in verified_providers:
        return "verified"
    return "community"


def write_json_lf(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def serialize_index(index: Dict[str, Any]) -> str:
    return json.dumps(index, ensure_ascii=False, indent=2) + "\n"


def migrate_from_index(
    index_path: Path,
    manifests_dir: Path,
    presets_path: Path,
    policy_path: Path,
) -> int:
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Failed to read {index_path}: {exc}")
    if not isinstance(index, dict):
        raise SystemExit(f"Index must be a JSON object: {index_path}")

    policy = load_policy(policy_path)
    written_counts: Dict[str, int] = {}

    for subdir, section_key, _expected_type in CHANNEL_SPECS:
        channel_dir = manifests_dir / subdir
        channel_dir.mkdir(parents=True, exist_ok=True)
        items = index.get(section_key)
        if items is None:
            items = []
        if not isinstance(items, list):
            raise SystemExit(f"index.{section_key} must be an array")
        count = 0
        for raw_entry in items:
            if not isinstance(raw_entry, dict):
                raise SystemExit(f"index.{section_key} contains a non-object item")
            entry_id = raw_entry.get("id")
            if not isinstance(entry_id, str) or not entry_id:
                raise SystemExit(f"index.{section_key} contains an item missing id")
            entry = dict(raw_entry)
            if "trustTier" not in entry:
                entry["trustTier"] = infer_trust_tier(entry, policy)
            shard_path = channel_dir / f"{entry_id}.json"
            write_json_lf(shard_path, entry)
            count += 1
        written_counts[subdir] = count

    gitkeep = manifests_dir / "desktop" / ".gitkeep"
    if not gitkeep.exists():
        gitkeep.parent.mkdir(parents=True, exist_ok=True)
        gitkeep.write_text("", encoding="utf-8")

    presets = index.get("presets")
    if presets is None:
        presets = []
    if not isinstance(presets, list):
        raise SystemExit("index.presets must be an array")
    write_json_lf(presets_path, presets)

    summary = ", ".join(f"{k}={v}" for k, v in written_counts.items())
    print(f"Migrated {index_path} -> {manifests_dir} ({summary}), presets={len(presets)}")
    return 0


def build_index_data(manifests_dir: Path, presets_path: Path) -> Dict[str, Any]:
    if not manifests_dir.exists():
        raise SystemExit(f"Manifests directory not found: {manifests_dir}")

    # Reject stray .json files directly under manifests/ or unknown subdirs.
    for path in sorted(manifests_dir.rglob("*.json")):
        rel = path.relative_to(manifests_dir)
        if len(rel.parts) != 2 or rel.parts[0] not in {c[0] for c in CHANNEL_SPECS}:
            raise SystemExit(
                f"Unexpected manifest path {path}: expected manifests/{{dex,ui,desktop}}/<id>.json"
            )

    seen_ids: Dict[str, Path] = {}
    result: Dict[str, Any] = {}

    for subdir, section_key, expected_type in CHANNEL_SPECS:
        channel_dir = manifests_dir / subdir
        entries: List[Dict[str, Any]] = []
        if channel_dir.exists():
            for shard_path in sorted(channel_dir.glob("*.json")):
                try:
                    entry = json.loads(shard_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise SystemExit(f"Failed to parse shard {shard_path}: {exc}")
                if not isinstance(entry, dict):
                    raise SystemExit(f"Shard {shard_path} must be a JSON object")
                entry_id = entry.get("id")
                if not isinstance(entry_id, str) or not entry_id:
                    raise SystemExit(f"Shard {shard_path} is missing string field 'id'")
                if shard_path.stem != entry_id:
                    raise SystemExit(
                        f"Shard filename mismatch: {shard_path.name} has id={entry_id!r}"
                    )
                if entry.get("type") != expected_type:
                    raise SystemExit(
                        f"Shard {shard_path} has type={entry.get('type')!r}, "
                        f"expected {expected_type!r} for manifests/{subdir}/"
                    )
                if entry_id in seen_ids:
                    raise SystemExit(
                        f"Duplicate plugin id {entry_id!r} in {seen_ids[entry_id]} and {shard_path}"
                    )
                seen_ids[entry_id] = shard_path
                entries.append(entry)
        entries.sort(key=lambda item: item["id"])
        result[section_key] = entries

    if not presets_path.exists():
        raise SystemExit(f"Presets file not found: {presets_path}")
    try:
        presets = json.loads(presets_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Failed to parse presets {presets_path}: {exc}")
    if not isinstance(presets, list):
        raise SystemExit(f"Presets file {presets_path} must contain a JSON array")
    result["presets"] = presets

    return result


def main(argv: List[str] | None = None) -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--index",
        type=Path,
        default=root / "registry/index.json",
        help="Path to compiled registry/index.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output path (defaults to --index)",
    )
    parser.add_argument(
        "--manifests-dir",
        type=Path,
        default=root / "manifests",
        help="Directory containing dex/, ui/, desktop/ shard folders",
    )
    parser.add_argument(
        "--presets",
        type=Path,
        default=root / "presets/presets.json",
        help="Path to presets/presets.json",
    )
    parser.add_argument(
        "--policy",
        type=Path,
        default=root / "policy/trusted-providers.json",
        help="Path to policy/trusted-providers.json (used during --migrate-from-index)",
    )
    parser.add_argument(
        "--migrate-from-index",
        action="store_true",
        help="Split existing registry/index.json into manifests/ and presets/ shards",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify --index matches deterministic output without writing",
    )
    args = parser.parse_args(argv)

    if args.migrate_from_index and args.check:
        raise SystemExit("--migrate-from-index and --check cannot be used together")

    if args.migrate_from_index:
        return migrate_from_index(
            index_path=args.index,
            manifests_dir=args.manifests_dir,
            presets_path=args.presets,
            policy_path=args.policy,
        )

    index_data = build_index_data(args.manifests_dir, args.presets)
    rendered = serialize_index(index_data)
    target = args.output or args.index

    if args.check:
        if not target.exists():
            print(f"ERROR {target} does not exist; run: python3 scripts/build_index.py")
            return 1
        current = target.read_text(encoding="utf-8")
        if current != rendered:
            print(
                f"ERROR {target} is out of sync with {args.manifests_dir} and {args.presets}; "
                "run: python3 scripts/build_index.py"
            )
            return 1
        print(
            f"OK {target} is up to date "
            f"(dex={len(index_data['plugins'])}, ui={len(index_data['uiPlugins'])}, "
            f"desktop={len(index_data['desktopPlugins'])}, presets={len(index_data['presets'])})"
        )
        return 0

    write_json_lf(target, index_data)
    print(
        f"Built {target} "
        f"(dex={len(index_data['plugins'])}, ui={len(index_data['uiPlugins'])}, "
        f"desktop={len(index_data['desktopPlugins'])}, presets={len(index_data['presets'])})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
