# -*- coding: utf-8 -*-
import io
import logging
import os
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import requests

if sys.platform == "win32":
    import winreg

logger = logging.getLogger("LearningPilot")

_ALLOWED_DRIVER_HOSTS = {
    "storage.googleapis.com",
    "edgedl.me.gvt1.com",
}
_MAX_DRIVER_EXTRACT_BYTES = 200 * 1024 * 1024


def _is_allowed_driver_url(url: str) -> bool:
    try:
        parsed = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and host in _ALLOWED_DRIVER_HOSTS


def get_local_chrome_version() -> str | None:
    """透過 Windows 登錄檔獲取本機 Chrome 版本（僅 Windows）；找不到時回傳 None。"""
    if sys.platform != "win32":
        return None
    reg_path = r"SOFTWARE\Google\Chrome\BLBeacon"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, reg_path) as key:
                ver = str(winreg.QueryValueEx(key, "version")[0] or "").strip()
                if ver:
                    return ver
        except OSError:
            continue
    return None


def _resolve_target_folder(folder_name: str = "drivers") -> str:
    """可攜版將動態下載的 driver 改寫入 data/drivers，避免覆蓋 current/ 破壞 SHA256SUMS。"""
    try:
        from utils.app_paths import data_dir, is_portable_layout
        if folder_name == "drivers" and is_portable_layout():
            return str(data_dir(create=True) / "drivers")
    except Exception:
        pass
    if getattr(sys, "frozen", False):
        base_path = os.path.dirname(sys.executable)
    else:
        base_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_path, folder_name)


def _resolve_bundled_driver_folder(folder_name: str = "drivers") -> str:
    if getattr(sys, "frozen", False):
        base_path = os.path.dirname(sys.executable)
    else:
        base_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_path, folder_name)


def _kill_scoped_chromedrivers(target_folder: str) -> None:
    """僅終止執行路徑位於本專案 driver 目錄內的 chromedriver，避免誤殺其他程式進程。"""
    import time
    import psutil

    scoped_dir = Path(target_folder).resolve()
    for proc in psutil.process_iter(["name", "exe"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if "chromedriver" not in name:
                continue
            exe = proc.info.get("exe") or ""
            if exe and Path(exe).resolve().is_relative_to(scoped_dir):
                proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError, ValueError):
            continue
    time.sleep(0.5)


def _extract_driver_zip(zip_url: str, target_folder: str, local_version: str) -> str:
    """安全下載至暫存區驗證通過後，再原子替換 chromedriver.exe（防止下載失敗先自毀舊檔）。"""
    if not _is_allowed_driver_url(zip_url):
        raise ValueError(f"ChromeDriver 下載網址非官方白名單來源：{zip_url}")
    resp = requests.get(zip_url, timeout=30)
    resp.raise_for_status()
    target_root = Path(target_folder).resolve()
    target_root.mkdir(parents=True, exist_ok=True)
    final_path = target_root / "chromedriver.exe"

    with tempfile.TemporaryDirectory(prefix=".driver_dl_", dir=target_root) as tmp_dir:
        tmp_root = Path(tmp_dir).resolve()
        total_written = 0
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            for member in zf.infolist():
                mode = (member.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode):
                    raise ValueError(f"ChromeDriver ZIP 不允許符號連結：{member.filename}")
                member_path = (tmp_root / member.filename).resolve()
                if tmp_root not in member_path.parents and member_path != tmp_root:
                    raise ValueError(f"ChromeDriver ZIP 含有不安全路徑：{member.filename}")
                if member.is_dir():
                    member_path.mkdir(parents=True, exist_ok=True)
                    continue
                member_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, member_path.open("wb") as dst:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        total_written += len(chunk)
                        if total_written > _MAX_DRIVER_EXTRACT_BYTES:
                            raise ValueError("ChromeDriver ZIP 解壓大小超過安全上限")
                        dst.write(chunk)

        extracted_driver = next(tmp_root.rglob("chromedriver.exe"), None)
        if not extracted_driver:
            raise RuntimeError("解壓縮後找不到 chromedriver.exe")

        try:
            os.replace(extracted_driver, final_path)
        except PermissionError:
            _kill_scoped_chromedrivers(str(target_root))
            os.replace(extracted_driver, final_path)

    try:
        version_file = target_root / "driver_version.txt"
        version_file.write_text(local_version, encoding="utf-8")
    except OSError:
        pass

    logger.info(f"驅動配置完成: {final_path}")
    return str(final_path)


def _driver_matches_major(driver_dir: str, chrome_major: str) -> str | None:
    driver_file = os.path.join(driver_dir, "chromedriver.exe")
    version_file = os.path.join(driver_dir, "driver_version.txt")
    if not os.path.exists(driver_file) or not os.path.exists(version_file):
        return None
    try:
        cached_major = Path(version_file).read_text(encoding="utf-8").strip().split(".")[0]
    except Exception:
        return None
    return driver_file if cached_major == chrome_major else None


def download_best_chromedriver(folder_name="drivers"):
    """自動下載並匹配 Windows 版 ChromeDriver；下載成功前絕不先刪除既有可用驅動。"""
    target_folder = _resolve_target_folder(folder_name)
    driver_file = os.path.join(target_folder, "chromedriver.exe")
    candidate_dirs = [target_folder]
    try:
        from utils.app_paths import is_portable_layout
        if folder_name == "drivers" and is_portable_layout():
            bundled_folder = _resolve_bundled_driver_folder(folder_name)
            if os.path.normcase(os.path.abspath(bundled_folder)) != os.path.normcase(os.path.abspath(target_folder)):
                candidate_dirs.append(bundled_folder)
    except Exception:
        pass

    local_version = get_local_chrome_version()
    if not local_version:
        for d in candidate_dirs:
            candidate = os.path.join(d, "chromedriver.exe")
            if os.path.exists(candidate):
                logger.warning("⚠️ 無法偵測本機 Chrome 版本，沿用既有的本機 chromedriver")
                return candidate
        raise RuntimeError("無法從系統登錄檔偵測 Chrome 版本，且找不到本機 chromedriver.exe")

    parts = local_version.split(".")
    chrome_major = parts[0]

    for candidate_dir in candidate_dirs:
        matched = _driver_matches_major(candidate_dir, chrome_major)
        if matched:
            logger.info(f"✅ 已確認背景 Driver 進程狀態（版本相符 {chrome_major}.x）: {matched}")
            return matched

    os.makedirs(target_folder, exist_ok=True)
    prefix3 = ".".join(parts[:3])
    logger.info(f"偵測到本機 Chrome 版本: {local_version}，準備背景更新驅動（保留舊版備援）...")

    # 策略一：known-good-versions，優先找完全相同版本
    try:
        known_url = "https://googlechromelabs.github.io/chrome-for-testing/known-good-versions-with-downloads.json"
        logger.info(f"正在尋找與 {local_version} 完全匹配的驅動...")
        resp = requests.get(known_url, timeout=15)
        resp.raise_for_status()
        versions = resp.json().get("versions", [])

        exact = next((v for v in versions if v["version"] == local_version), None)
        if not exact:
            same_build = [v for v in versions if v["version"].startswith(prefix3 + ".")]
            if same_build:
                local_patch = int(parts[3]) if len(parts) > 3 else 0
                exact = min(
                    same_build,
                    key=lambda v: abs(int(v["version"].split(".")[3]) - local_patch),
                )
                logger.info(f"找不到完全匹配，改用最接近版本: {exact['version']}")

        if exact:
            url = next(
                (
                    d["url"]
                    for d in exact["downloads"].get("chromedriver", [])
                    if d["platform"] == "win64"
                ),
                None,
            )
            if url:
                logger.info(f"正在下載驅動程式: {url}")
                return _extract_driver_zip(url, target_folder, local_version)
    except Exception as e:
        logger.warning(f"精確版本查詢失敗，改用 patch API: {e}")

    # 策略二：patch API fallback
    try:
        json_url = "https://raw.githubusercontent.com/GoogleChromeLabs/chrome-for-testing/refs/heads/gh-pages/latest-patch-versions-per-build-with-downloads.json"
        logger.info(f"正在從 GitHub 獲取匹配 {prefix3} 的驅動資訊...")
        resp = requests.get(json_url, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        entry = data["builds"][prefix3]
        url = next(
            d["url"]
            for d in entry["downloads"]["chromedriver"]
            if d["platform"] == "win64"
        )
        logger.info(f"正在下載驅動程式: {url}")
        return _extract_driver_zip(url, target_folder, local_version)
    except Exception as e:
        logger.error(f"Driver 下載或配置故障（可能是無網路或防火牆阻擋）: {e}")
        for d in candidate_dirs:
            fallback = os.path.join(d, "chromedriver.exe")
            if os.path.exists(fallback):
                logger.warning(f"⚠️ 改為保留並沿用既有本機 chromedriver: {fallback}")
                return fallback
        raise e


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    path = download_best_chromedriver()
    print(f"Result: {path}")
