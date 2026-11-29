"""Portable 更新包安全驗證與 Release 資產解析測試。"""

import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path

from ui import parse_release_update
from utils.portable_update import stage_portable_zip


class PortableUpdateTests(unittest.TestCase):
    VERSION = "V9.9.9"

    @staticmethod
    def _digest(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def _make_valid_zip(self, root: Path, version: str | None = None) -> Path:
        version = version or self.VERSION
        files = {
            "啟動程式.bat": b"@echo off\n",
            "auto_update.ps1": b"# updater\n",
            "current/app.py": b"# app\n",
            "current/ui.py": b"# ui\n",
            "current/version.txt": version.encode(),
            "current/models/course_state.py": b"# models\n",
            "current/runtime/python.exe": b"python",
            "current/runtime/pythonw.exe": b"pythonw",
        }
        manifest = "".join(
            f"{self._digest(content)} *{name}\n" for name, content in files.items()
        ).encode()
        files["SHA256SUMS.txt"] = manifest
        archive = root / "update.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            for name, content in files.items():
                bundle.writestr(f"行政效能領航員_{version}_Portable/{name}", content)
        return archive

    def test_valid_archive_is_staged_under_install_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install"
            install.mkdir()
            archive = self._make_valid_zip(root)
            staging, current = stage_portable_zip(archive, install, self.VERSION)
            self.assertEqual(staging.parent, install)
            self.assertTrue((current / "ui.py").is_file())

    def test_rejects_zip_slip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install"
            install.mkdir()
            archive = root / "bad.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("release/../../outside.txt", b"bad")
            with self.assertRaises(ValueError):
                stage_portable_zip(archive, install, self.VERSION)
            self.assertFalse((root / "outside.txt").exists())

    def test_rejects_version_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install"
            install.mkdir()
            archive = self._make_valid_zip(root, "V1.0.0")
            with self.assertRaisesRegex(ValueError, "版本不符"):
                stage_portable_zip(archive, install, self.VERSION)

    def test_rejects_corrupted_manifest_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install"
            install.mkdir()
            archive = self._make_valid_zip(root)
            with zipfile.ZipFile(archive) as bundle:
                content = {
                    info.filename: bundle.read(info)
                    for info in bundle.infolist()
                    if not info.is_dir()
                }
            app_name = f"行政效能領航員_{self.VERSION}_Portable/current/app.py"
            content[app_name] = b"tampered\n"
            with zipfile.ZipFile(archive, "w") as bundle:
                for name, value in content.items():
                    bundle.writestr(name, value)
            with self.assertRaises(ValueError):
                stage_portable_zip(archive, install, self.VERSION)

    def test_release_asset_requires_exact_name_and_digest(self):
        digest = "sha256:" + "a" * 64
        data = {
            "tag_name": self.VERSION,
            "body": "## 更新",
            "html_url": "https://github.com/lianghao02/auto-learning-bot/releases/tag/V9.9.9",
            "assets": [
                {
                    "name": f"AdminEfficiencyPilot_{self.VERSION}_Portable.zip",
                    "browser_download_url": "https://github.com/lianghao02/auto-learning-bot/releases/download/V9.9.9/AdminEfficiencyPilot_V9.9.9_Portable.zip",
                    "size": 123,
                    "digest": digest,
                }
            ],
        }
        self.assertEqual(
            parse_release_update(data, "V1.0.0"),
            (
                self.VERSION,
                "## 更新",
                "https://github.com/lianghao02/auto-learning-bot/releases/download/V9.9.9/AdminEfficiencyPilot_V9.9.9_Portable.zip",
                123,
                digest,
            ),
        )

    def test_missing_digest_forces_manual_release_url(self):
        data = {
            "tag_name": self.VERSION,
            "html_url": "https://github.com/lianghao02/auto-learning-bot/releases/tag/V9.9.9",
            "assets": [
                {
                    "name": f"AdminEfficiencyPilot_{self.VERSION}_Portable.zip",
                    "browser_download_url": "https://github.com/lianghao02/auto-learning-bot/releases/download/V9.9.9/file.zip",
                    "size": 123,
                }
            ],
        }
        info = parse_release_update(data, "V1.0.0")
        self.assertEqual(info[2], "https://github.com/lianghao02/auto-learning-bot/releases/tag/V9.9.9")
        self.assertEqual(info[4], "")

    def test_non_hex_digest_forces_manual_release_url(self):
        data = {
            "tag_name": self.VERSION,
            "html_url": "https://github.com/lianghao02/auto-learning-bot/releases/tag/V9.9.9",
            "assets": [
                {
                    "name": f"AdminEfficiencyPilot_{self.VERSION}_Portable.zip",
                    "browser_download_url": "https://github.com/lianghao02/auto-learning-bot/releases/download/V9.9.9/file.zip",
                    "size": 123,
                    "digest": "sha256:" + "z" * 64,
                }
            ],
        }
        info = parse_release_update(data, "V1.0.0")
        self.assertEqual(info[2], "https://github.com/lianghao02/auto-learning-bot/releases/tag/V9.9.9")
        self.assertEqual(info[4], "")

    def test_rejects_unlisted_extra_file_and_bad_tag_or_domain(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install"
            install.mkdir()
            archive = self._make_valid_zip(root)
            with zipfile.ZipFile(archive, "a") as bundle:
                bundle.writestr(f"行政效能領航員_{self.VERSION}_Portable/current/runtime/sitecustomize.py", b"evil")
            with self.assertRaisesRegex(ValueError, "多餘檔案"):
                stage_portable_zip(archive, install, self.VERSION)

        self.assertIsNone(parse_release_update({"tag_name": "V9.9.9/../../evil"}, "V1.0.0"))
        bad_domain = parse_release_update(
            {
                "tag_name": self.VERSION,
                "html_url": "https://evil.example/phish",
                "assets": [
                    {
                        "name": f"AdminEfficiencyPilot_{self.VERSION}_Portable.zip",
                        "browser_download_url": "https://evil.example/evil.zip",
                        "size": 123,
                        "digest": "sha256:" + "a" * 64,
                    }
                ],
            },
            "V1.0.0",
        )
        self.assertEqual(bad_domain[2], "https://github.com/lianghao02/auto-learning-bot/releases/latest")
        self.assertEqual(bad_domain[4], "")

    def test_build_portable_release_includes_split_package_dirs_and_slim_qt(self):
        from scripts import build_portable_release

        project_root = build_portable_release.PROJECT_ROOT
        expected_dirs = {"egov", "icons", "models", "patches", "ui_parts", "utils"}
        self.assertTrue(expected_dirs.issubset(set(build_portable_release.APP_DIRS)))
        for dir_name in expected_dirs:
            self.assertTrue((project_root / dir_name).is_dir(), f"缺少發行目錄：{dir_name}")
        for pkg_name in ("egov", "models", "ui_parts", "utils"):
            self.assertTrue(
                (project_root / pkg_name / "__init__.py").is_file(),
                f"套件目錄缺少 __init__.py：{pkg_name}",
            )

        release_reqs = (project_root / "requirements-release.txt").read_text(encoding="utf-8")
        self.assertIn("PySide6-Essentials==", release_reqs)
        self.assertNotIn("PySide6_Addons", release_reqs)
        self.assertNotIn("PySide6-Addons", release_reqs)
        for line in release_reqs.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                self.assertFalse(
                    stripped.startswith("PySide6=="),
                    "發行套件清單應使用 PySide6-Essentials 而非整包 PySide6",
                )


if __name__ == "__main__":
    unittest.main()
