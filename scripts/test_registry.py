#!/usr/bin/env python3
"""Offline unit tests for build_index.py and verify_registry.py."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any, Dict, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_index  # noqa: E402
import verify_registry  # noqa: E402

SAMPLE_SHA = "a" * 64


def make_dex_entry(
    plugin_id: str = "com.stupidtree.hitax.eas",
    trust_tier: str = "official",
    repo: str = "https://github.com/oh-my-hita/official-plugins",
    provides: Optional[list] = None,
    dependencies: Optional[list] = None,
    **overrides: Any,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "id": plugin_id,
        "name": "Test DEX",
        "version": "1.0.0",
        "apiVersion": 14,
        "url": "https://github.com/oh-my-hita/official-plugins/releases/download/v1.0.0/test.dex",
        "sha256": SAMPLE_SHA,
        "size": 1234,
        "entryClass": "com.example.TestDexPlugin",
        "minHostApi": 14,
        "description": "Test DEX plugin",
        "author": "Tester",
        "repo": repo,
        "schema": 2,
        "type": "dex",
        "requiresApi": 14,
        "provides": provides if provides is not None else ["hita.core.eas"],
        "dependencies": dependencies if dependencies is not None else [],
        "trustTier": trust_tier,
    }
    entry.update(overrides)
    return entry


def make_ui_entry(
    plugin_id: str = "com.example.ui.demo",
    trust_tier: str = "community",
    repo: str = "https://github.com/example/hita-ui-demo",
    provides: Optional[list] = None,
    dependencies: Optional[list] = None,
    **overrides: Any,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "id": plugin_id,
        "name": "Demo UI",
        "version": "0.1.0",
        "url": "https://github.com/example/hita-ui-demo/releases/download/v0.1.0/plugin.apk",
        "sha256": SAMPLE_SHA,
        "size": 4321,
        "minHostApi": 12,
        "description": "Community UI plugin",
        "author": "CommunityDev",
        "repo": repo,
        "schema": 2,
        "type": "ui",
        "requiresApi": 12,
        "provides": provides if provides is not None else ["com.example.ui.demo"],
        "dependencies": dependencies if dependencies is not None else [],
        "entryClass": "com.example.ui.demo.DemoUiPlugin",
        "trustTier": trust_tier,
    }
    entry.update(overrides)
    return entry


def make_desktop_entry(
    plugin_id: str = "com.example.desktop.exporter",
    trust_tier: str = "community",
    repo: str = "https://github.com/example/hita-desktop-exporter",
    provides: Optional[list] = None,
    dependencies: Optional[list] = None,
    **overrides: Any,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "id": plugin_id,
        "name": "Desktop Exporter",
        "version": "0.1.0",
        "url": "https://github.com/example/hita-desktop-exporter/releases/download/v0.1.0/exporter.jar",
        "sha256": SAMPLE_SHA,
        "size": 9876,
        "minHostApi": 14,
        "description": "Desktop JAR plugin",
        "author": "CommunityDev",
        "repo": repo,
        "schema": 2,
        "type": "jar",
        "requiresApi": 14,
        "provides": provides if provides is not None else ["com.example.desktop.exporter"],
        "dependencies": dependencies if dependencies is not None else [],
        "entryClass": "com.example.desktop.exporter.ExporterPlugin",
        "trustTier": trust_tier,
    }
    entry.update(overrides)
    return entry


def default_policy(verified_providers: Optional[Dict[str, Any]] = None) -> verify_registry.TrustPolicy:
    return verify_registry.TrustPolicy(
        official_repos=[
            "https://github.com/oh-my-hita/official-plugins",
            "https://github.com/oh-my-hita/",
        ],
        verified_providers=verified_providers or {},
    )


class FakeHttpResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._stream = io.BytesIO(body)
        self.status = status

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def __enter__(self) -> "FakeHttpResponse":
        return self

    def __exit__(self, *args: Any) -> None:
        self._stream.close()


class RealRepositoryTests(unittest.TestCase):
    def test_real_repo_shards_build_and_verify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            built_index = Path(tmp) / "index.json"
            rc_build = build_index.main(["--output", str(built_index)])
            self.assertEqual(rc_build, 0)

            rc_check = build_index.main(["--index", str(built_index), "--check"])
            self.assertEqual(rc_check, 0)

            rc_verify = verify_registry.main(
                [
                    "--index",
                    str(built_index),
                    "--manifests-dir",
                    str(REPO_ROOT / "manifests"),
                    "--policy",
                    str(REPO_ROOT / "policy/trusted-providers.json"),
                ]
            )
            self.assertEqual(rc_verify, 0)

    def test_real_repo_verify_registry_passes(self) -> None:
        rc = verify_registry.main([])
        self.assertEqual(rc, 0)

    def test_real_repo_preserves_top_level_contract(self) -> None:
        index = json.loads((REPO_ROOT / "registry/index.json").read_text(encoding="utf-8"))
        self.assertEqual(
            list(index.keys()),
            ["plugins", "uiPlugins", "desktopPlugins", "presets"],
        )
        self.assertIsInstance(index["desktopPlugins"], list)
        self.assertGreaterEqual(len(index["plugins"]), 7)
        self.assertGreaterEqual(len(index["uiPlugins"]), 25)
        self.assertGreaterEqual(len(index["presets"]), 6)
        official_ids = {
            "com.stupidtree.hitax.eas",
            "com.stupidtree.hitax.timetable",
            "com.stupidtree.hita.ui.score",
            "com.stupidtree.hita.ui.timetable",
        }
        seen = {}
        for section in ("plugins", "uiPlugins"):
            for entry in index[section]:
                self.assertIn(entry.get("trustTier"), verify_registry.VALID_TRUST_TIERS)
                seen[entry["id"]] = entry
        for oid in official_ids:
            self.assertIn(oid, seen)
            self.assertEqual(seen[oid]["trustTier"], "official")


class BuildIndexTests(unittest.TestCase):
    def test_deterministic_build_and_check_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifests = root / "manifests"
            presets_path = root / "presets/presets.json"
            index_path = root / "registry/index.json"

            # Write in reverse alphabetical order to verify deterministic sorting.
            build_index.write_json_lf(
                manifests / "dex/com.stupidtree.hitax.user.json",
                make_dex_entry(
                    plugin_id="com.stupidtree.hitax.user",
                    provides=["hita.core.user"],
                ),
            )
            build_index.write_json_lf(
                manifests / "dex/com.stupidtree.hitax.eas.json",
                make_dex_entry(
                    plugin_id="com.stupidtree.hitax.eas",
                    provides=["hita.core.eas"],
                ),
            )
            build_index.write_json_lf(
                manifests / "ui/com.example.ui.demo.json",
                make_ui_entry(),
            )
            build_index.write_json_lf(
                manifests / "desktop/com.example.desktop.exporter.json",
                make_desktop_entry(),
            )
            build_index.write_json_lf(presets_path, [{"id": "preset-1", "name": "Preset 1"}])

            rc = build_index.main(
                [
                    "--manifests-dir",
                    str(manifests),
                    "--presets",
                    str(presets_path),
                    "--index",
                    str(index_path),
                ]
            )
            self.assertEqual(rc, 0)
            built = json.loads(index_path.read_text(encoding="utf-8"))
            self.assertEqual(
                [p["id"] for p in built["plugins"]],
                ["com.stupidtree.hitax.eas", "com.stupidtree.hitax.user"],
            )
            self.assertEqual(
                [p["id"] for p in built["uiPlugins"]],
                ["com.example.ui.demo"],
            )
            self.assertEqual(
                [p["id"] for p in built["desktopPlugins"]],
                ["com.example.desktop.exporter"],
            )

            # --check should succeed when in sync.
            rc_check = build_index.main(
                [
                    "--manifests-dir",
                    str(manifests),
                    "--presets",
                    str(presets_path),
                    "--index",
                    str(index_path),
                    "--check",
                ]
            )
            self.assertEqual(rc_check, 0)

            # Tampering with index.json must make --check fail.
            index_path.write_text(
                index_path.read_text(encoding="utf-8") + "\n",
                encoding="utf-8",
            )
            rc_stale = build_index.main(
                [
                    "--manifests-dir",
                    str(manifests),
                    "--presets",
                    str(presets_path),
                    "--index",
                    str(index_path),
                    "--check",
                ]
            )
            self.assertEqual(rc_stale, 1)

    def test_migrate_from_index_preserves_fields_and_versions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dex_entry = make_dex_entry(
                versions=[
                    {
                        "version": "0.9.0",
                        "url": "https://github.com/oh-my-hita/official-plugins/releases/download/v0.9.0/test.dex",
                        "sha256": "b" * 64,
                        "size": 1111,
                    }
                ]
            )
            dex_entry.pop("trustTier")
            legacy_index = {
                "plugins": [dex_entry],
                "uiPlugins": [],
                "presets": [{"id": "sample-preset"}],
            }
            index_path = root / "registry/index.json"
            policy_path = root / "policy/trusted-providers.json"
            manifests_dir = root / "manifests"
            presets_path = root / "presets/presets.json"

            build_index.write_json_lf(index_path, legacy_index)
            build_index.write_json_lf(
                policy_path,
                {
                    "schema": 1,
                    "officialRepos": ["https://github.com/oh-my-hita/"],
                    "verifiedProviders": {},
                },
            )

            rc = build_index.main(
                [
                    "--migrate-from-index",
                    "--index",
                    str(index_path),
                    "--manifests-dir",
                    str(manifests_dir),
                    "--presets",
                    str(presets_path),
                    "--policy",
                    str(policy_path),
                ]
            )
            self.assertEqual(rc, 0)
            migrated = json.loads(
                (manifests_dir / "dex/com.stupidtree.hitax.eas.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(migrated["trustTier"], "official")
            self.assertEqual(len(migrated["versions"]), 1)
            self.assertEqual(migrated["versions"][0]["version"], "0.9.0")
            self.assertTrue((manifests_dir / "desktop/.gitkeep").exists())


class TrustGovernanceTests(unittest.TestCase):
    def _validate(
        self,
        plugins: Optional[list] = None,
        ui_plugins: Optional[list] = None,
        desktop_plugins: Optional[list] = None,
        policy: Optional[verify_registry.TrustPolicy] = None,
    ) -> verify_registry.Report:
        index = {
            "plugins": plugins or [],
            "uiPlugins": ui_plugins or [],
            "desktopPlugins": desktop_plugins or [],
            "presets": [],
        }
        report = verify_registry.Report()
        verify_registry.validate_index_data(
            index,
            policy or default_policy(),
            report,
            check_expected_ui=False,
        )
        return report

    def test_official_plugin_ok(self) -> None:
        report = self._validate(
            plugins=[make_dex_entry()],
            ui_plugins=[
                make_ui_entry(
                    plugin_id="com.stupidtree.hita.ui.score",
                    trust_tier="official",
                    repo="https://github.com/oh-my-hita/ui-score",
                    provides=["hita.ui.score"],
                    capabilities=["hita.ui.score"],
                    dependencies=[{"capability": "hita.core.eas", "version": "^1.0.0"}],
                )
            ],
        )
        self.assertEqual(report.errors, [])

    def test_official_plugin_spoofed_repo_rejected(self) -> None:
        report = self._validate(
            ui_plugins=[
                make_ui_entry(
                    plugin_id="com.evil.spoof",
                    trust_tier="official",
                    repo="https://github.com/oh-my-hita-evil/ui-spoof",
                    provides=["hita.ui.spoof"],
                )
            ]
        )
        self.assertTrue(any("officialRepos" in e for e in report.errors))

    def test_community_plugin_with_custom_capability_and_core_dep_accepted(self) -> None:
        report = self._validate(
            plugins=[make_dex_entry()],
            ui_plugins=[
                make_ui_entry(
                    plugin_id="com.example.gpa.calc",
                    trust_tier="community",
                    repo="https://github.com/example/hita-gpa-calc",
                    provides=["com.example.gpa.calc"],
                    dependencies=[
                        {"capability": "hita.core.eas", "version": "^1.0.0"},
                        {"capability": "hita.host.theme"},
                    ],
                )
            ],
        )
        self.assertEqual(report.errors, [])

    def test_community_declaring_hita_core_eas_rejected(self) -> None:
        report = self._validate(
            plugins=[
                make_dex_entry(
                    plugin_id="edu.hitwh.eas",
                    trust_tier="community",
                    repo="https://github.com/hitwh/eas-plugin",
                    provides=["hita.core.eas"],
                )
            ]
        )
        self.assertTrue(
            any("community" in e and "hita.core.eas" in e for e in report.errors),
            report.errors,
        )

    def test_community_declaring_hita_ui_capability_rejected(self) -> None:
        report = self._validate(
            ui_plugins=[
                make_ui_entry(
                    plugin_id="com.example.hijack",
                    trust_tier="community",
                    repo="https://github.com/example/hijack",
                    provides=["hita.ui.score"],
                )
            ]
        )
        self.assertTrue(
            any("community" in e and "hita.ui.score" in e for e in report.errors),
            report.errors,
        )

    def test_community_missing_repo_rejected(self) -> None:
        entry = make_ui_entry()
        entry.pop("repo")
        report = self._validate(ui_plugins=[entry])
        self.assertTrue(any("repo" in e for e in report.errors), report.errors)

    def test_community_http_repo_rejected(self) -> None:
        entry = make_ui_entry(repo="http://github.com/example/insecure")
        report = self._validate(ui_plugins=[entry])
        self.assertTrue(any("repo" in e for e in report.errors), report.errors)

    def test_verified_provider_in_allowlist_declaring_hita_core_eas_accepted(self) -> None:
        policy = default_policy(
            verified_providers={
                "edu.hitwh.hita.eas": {
                    "repo": "https://github.com/hitwh-community/hita-eas-wh",
                    "allowedCapabilities": ["hita.core.eas"],
                }
            }
        )
        report = self._validate(
            plugins=[
                make_dex_entry(
                    plugin_id="edu.hitwh.hita.eas",
                    trust_tier="verified",
                    repo="https://github.com/hitwh-community/hita-eas-wh",
                    provides=["hita.core.eas", "edu.hitwh.eas.extra"],
                )
            ],
            policy=policy,
        )
        self.assertEqual(report.errors, [])

    def test_verified_provider_unapproved_capability_rejected(self) -> None:
        policy = default_policy(
            verified_providers={
                "edu.hitwh.hita.eas": {
                    "repo": "https://github.com/hitwh-community/hita-eas-wh",
                    "allowedCapabilities": ["hita.core.eas"],
                }
            }
        )
        report = self._validate(
            plugins=[
                make_dex_entry(
                    plugin_id="edu.hitwh.hita.eas",
                    trust_tier="verified",
                    repo="https://github.com/hitwh-community/hita-eas-wh",
                    provides=["hita.core.eas", "hita.core.user"],
                )
            ],
            policy=policy,
        )
        self.assertTrue(
            any("hita.core.user" in e for e in report.errors),
            report.errors,
        )

    def test_verified_provider_repo_mismatch_rejected(self) -> None:
        policy = default_policy(
            verified_providers={
                "edu.hitwh.hita.eas": {
                    "repo": "https://github.com/hitwh-community/hita-eas-wh",
                    "allowedCapabilities": ["hita.core.eas"],
                }
            }
        )
        report = self._validate(
            plugins=[
                make_dex_entry(
                    plugin_id="edu.hitwh.hita.eas",
                    trust_tier="verified",
                    repo="https://github.com/attacker/hita-eas-wh",
                    provides=["hita.core.eas"],
                )
            ],
            policy=policy,
        )
        self.assertTrue(any("不匹配" in e for e in report.errors), report.errors)

    def test_desktop_plugin_jar_accepted(self) -> None:
        report = self._validate(
            plugins=[make_dex_entry()],
            desktop_plugins=[
                make_desktop_entry(
                    dependencies=[{"capability": "hita.core.eas", "version": "^1.0.0"}]
                )
            ],
        )
        self.assertEqual(report.errors, [])

    def test_shard_filename_mismatch_and_cross_channel_duplicate_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manifests = Path(tmp) / "manifests"
            build_index.write_json_lf(
                manifests / "ui/wrong-filename.json",
                make_ui_entry(plugin_id="com.example.real"),
            )
            build_index.write_json_lf(
                manifests / "dex/com.example.dup.json",
                make_dex_entry(
                    plugin_id="com.example.dup",
                    trust_tier="community",
                    repo="https://github.com/example/dup",
                    provides=["com.example.dup.dex"],
                ),
            )
            build_index.write_json_lf(
                manifests / "ui/com.example.dup.json",
                make_ui_entry(
                    plugin_id="com.example.dup",
                    provides=["com.example.dup.ui"],
                ),
            )
            report = verify_registry.Report()
            verify_registry.validate_manifests_dir(manifests, default_policy(), report)
            self.assertTrue(any("文件名与 id 不一致" in e for e in report.errors), report.errors)
            self.assertTrue(any("重复 id com.example.dup" in e for e in report.errors), report.errors)


class RemoteVerificationTests(unittest.TestCase):
    def test_remote_verification_success_and_failures(self) -> None:
        payload = b"hello-hita-plugin-binary-bytes"
        sha = hashlib.sha256(payload).hexdigest()
        size = len(payload)

        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = Path(tmp) / "com.example.ui.demo.json"
            build_index.write_json_lf(
                manifest_path,
                make_ui_entry(sha256=sha, size=size),
            )

            # Exact match -> OK
            ok_report = verify_registry.Report()
            verify_registry.verify_remote_files(
                [manifest_path],
                ok_report,
                opener=lambda req, timeout=120: FakeHttpResponse(payload, status=200),
            )
            self.assertEqual(ok_report.errors, [])
            self.assertEqual(ok_report.remote_ok, 1)

            # SHA-256 mismatch -> ERROR
            bad_sha_report = verify_registry.Report()
            verify_registry.verify_remote_files(
                [manifest_path],
                bad_sha_report,
                opener=lambda req, timeout=120: FakeHttpResponse(b"X" * size, status=200),
            )
            self.assertTrue(
                any("sha256 不匹配" in e for e in bad_sha_report.errors),
                bad_sha_report.errors,
            )

            # Size mismatch -> ERROR
            bad_size_report = verify_registry.Report()
            verify_registry.verify_remote_files(
                [manifest_path],
                bad_size_report,
                opener=lambda req, timeout=120: FakeHttpResponse(payload + b"extra", status=200),
            )
            self.assertTrue(
                any("size 不匹配" in e for e in bad_size_report.errors),
                bad_size_report.errors,
            )

            # HTTP 404 -> ERROR
            def raise_404(req: Any, timeout: int = 120) -> Any:
                raise urllib.error.HTTPError(
                    req.full_url, 404, "Not Found", hdrs=None, fp=None
                )

            not_found_report = verify_registry.Report()
            verify_registry.verify_remote_files(
                [manifest_path],
                not_found_report,
                opener=raise_404,
            )
            self.assertTrue(
                any("下载失败" in e for e in not_found_report.errors),
                not_found_report.errors,
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
