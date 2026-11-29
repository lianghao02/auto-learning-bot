"""建立不使用 PyInstaller 單檔 EXE 的 Windows 可攜式發行版。

建置端會下載並封裝全部 Python 依賴；使用者端不需要安裝 Python、pip，
也不會在首次啟動時連線下載套件。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _read_version() -> str:
    version = (PROJECT_ROOT / "version.txt").read_text(encoding="utf-8-sig").strip().upper()
    if not version.startswith("V") or not version[1:].replace(".", "").isdigit():
        raise ValueError(f"version.txt 格式不正確：{version!r}")
    return version


VERSION = _read_version()
CONFIG = {
    "release_name": f"行政效能領航員_{VERSION}_Portable",
    # GitHub 會移除 Release asset 檔名中的非 ASCII 字元，導致更新器無法精確比對。
    # ZIP 內頂層資料夾仍保留中文，僅下載資產採穩定 ASCII 名稱。
    "archive_name": f"AdminEfficiencyPilot_{VERSION}_Portable",
    "python_version": "3.13",
    "python_abi": "cp313",
    "platform": "win_amd64",
    "dist_dir": "dist",
    "runtime_source": "python_embed",
    "requirements": "requirements-release.txt",
}

DIST_ROOT = (PROJECT_ROOT / CONFIG["dist_dir"]).resolve()
RELEASE_DIR = (DIST_ROOT / CONFIG["release_name"]).resolve()
CURRENT_DIR = RELEASE_DIR / "current"

APP_FILES = (
    "app.py",
    "ui.py",
    "quiz_bank.py",
    "taipei_eda_course.py",
    "usage_tracker.py",
    "config.json.example",
    "version.txt",
    "README.md",
    "CHANGELOG.md",
)
APP_DIRS = ("egov", "icons", "models", "patches", "ui_parts", "utils")
OPTIONAL_DIRS = ("drivers",)

LAUNCHER = r"""@echo off
setlocal
pushd "%~dp0" >nul 2>&1
title Admin Efficiency Pilot

if not exist "current\runtime\pythonw.exe" goto RUNTIME_ERROR
if not exist "current\ui.py" goto RUNTIME_ERROR
if not exist "data" mkdir "data" >nul 2>&1
if not exist "data" goto PERMISSION_ERROR
if not exist "data\logs" mkdir "data\logs" >nul 2>&1
if not exist "data\config.json" copy /Y "current\config.json.example" "data\config.json" >nul 2>&1

start "" /D "%CD%\current" "%CD%\current\runtime\pythonw.exe" -B -s "ui.py"
popd >nul 2>&1
exit /b 0

:RUNTIME_ERROR
echo [ERROR] Portable runtime not found. Please extract the complete ZIP again.
pause
popd >nul 2>&1
exit /b 1

:PERMISSION_ERROR
echo [ERROR] Cannot write to this folder (e.g. Program Files or read-only drive).
echo Please move the extracted folder to Desktop or D:\ drive and try again.
pause
popd >nul 2>&1
exit /b 1
"""

SHORTCUT_BAT = r"""@echo off
setlocal
set "AEP_ROOT=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$root = $env:AEP_ROOT.TrimEnd('\'); $desktop = [Environment]::GetFolderPath('Desktop'); $lnk = Join-Path $desktop ([string]::Concat([char]0x884C,[char]0x653F,[char]0x6548,[char]0x80FD,[char]0x9818,[char]0x822A,[char]0x54E1,'.lnk')); $exe = Join-Path $root ([string]::Concat([char]0x884C,[char]0x653F,[char]0x6548,[char]0x80FD,[char]0x9818,[char]0x822A,[char]0x54E1,'.exe')); $icon = Join-Path $root 'current\icons\app.ico'; $wsh = New-Object -ComObject WScript.Shell; $sc = $wsh.CreateShortcut($lnk); $sc.TargetPath = $exe; $sc.WorkingDirectory = $root; $sc.IconLocation = ($icon + ', 0'); $sc.Description = 'Admin Efficiency Pilot'; $sc.Save(); Write-Host ('Shortcut created: ' + $lnk) -ForegroundColor Green"
echo.
pause
"""

RELEASE_INFO = f"""行政效能領航員 {VERSION} 可攜式版本

使用方式：
1. 將整個壓縮檔解壓縮至本機可寫入的位置（建議非系統槽或桌面）。
2. 雙擊「行政效能領航員.exe」（自帶專屬圖示，無黑窗啟動）或「啟動程式.bat」。
3. 亦可雙擊「建立桌面捷徑.bat」一鍵在桌面建立專屬圖示捷徑。
4. 第一次啟動後，在「帳號與系統設定」輸入自己的帳密並儲存。

安全說明：
- 專屬啟動器「行政效能領航員.exe」僅負責環境安全引導與背景喚起，不使用 PyInstaller 單檔自解壓。
- 不需要系統管理員權限，不修改登錄檔，不安裝 Windows 服務。
- 使用者端不執行 pip，也不會下載 Python 套件。
- config.json 含有使用者自行輸入的帳密，請勿轉寄或上傳。
- SHA256SUMS.txt 可供資訊人員核對檔案完整性。
"""


def _build_launcher_exe() -> None:
    """編譯內嵌專屬圖示的輕量 WinExe 啟動器。"""
    launcher_src = PROJECT_ROOT / "scripts" / "launcher" / "Launcher.cs"
    icon_path = PROJECT_ROOT / "icons" / "app.ico"
    output_exe = RELEASE_DIR / "行政效能領航員.exe"

    csc_candidates = [
        Path(os.environ.get("WINDIR", r"C:\Windows"))
        / r"Microsoft.NET\Framework64\v4.0.30319\csc.exe",
        Path(os.environ.get("WINDIR", r"C:\Windows"))
        / r"Microsoft.NET\Framework\v4.0.30319\csc.exe",
    ]
    csc_path = next((p for p in csc_candidates if p.is_file()), shutil.which("csc.exe"))
    if not csc_path:
        # 若無法動態編譯，使用預編譯好的 binary
        cached_exe = PROJECT_ROOT / "scripts" / "launcher" / "行政效能領航員.exe"
        if cached_exe.is_file():
            shutil.copy2(cached_exe, output_exe)
            return
        raise FileNotFoundError("找不到 C# 編譯器 csc.exe 且無預編譯啟動器")

    cmd = [
        str(csc_path),
        "/target:winexe",
        f"/win32icon:{icon_path}",
        f"/out:{output_exe}",
        "/optimize+",
        "/platform:anycpu",
        "/reference:System.Windows.Forms.dll,System.dll",
        str(launcher_src),
    ]
    subprocess.run(cmd, cwd=PROJECT_ROOT, check=True, capture_output=True)
    # 同步快取一份在 scripts/launcher/ 備用
    shutil.copy2(output_exe, PROJECT_ROOT / "scripts" / "launcher" / "行政效能領航員.exe")


def _assert_safe_release_path() -> None:
    """避免清理流程超出專案 dist 目錄。"""
    if RELEASE_DIR.parent != DIST_ROOT or DIST_ROOT.parent != PROJECT_ROOT:
        raise RuntimeError(f"拒絕使用非預期輸出路徑：{RELEASE_DIR}")


def _copy_application_files() -> None:
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.log", "config.json")
    for name in APP_FILES:
        source = PROJECT_ROOT / name
        if not source.is_file():
            raise FileNotFoundError(f"缺少發行必要檔案：{name}")
        shutil.copy2(source, CURRENT_DIR / name)

    for name in APP_DIRS:
        source = PROJECT_ROOT / name
        if not source.is_dir():
            raise FileNotFoundError(f"缺少發行必要資料夾：{name}")
        shutil.copytree(source, CURRENT_DIR / name, ignore=ignore)

    for name in OPTIONAL_DIRS:
        source = PROJECT_ROOT / name
        if not source.is_dir():
            continue
        if name == "drivers":
            # 僅複製頂層 chromedriver.exe 與 driver_version.txt，排除重複解壓殘留子資料夾（如 chromedriver-win64/）
            target_drivers = CURRENT_DIR / "drivers"
            target_drivers.mkdir(parents=True, exist_ok=True)
            for fname in ("chromedriver.exe", "driver_version.txt"):
                src_file = source / fname
                if src_file.is_file():
                    shutil.copy2(src_file, target_drivers / fname)
        else:
            shutil.copytree(source, CURRENT_DIR / name, ignore=ignore)


def _create_seed_database() -> None:
    """由版本庫內的 answers.json 建立唯讀種子題庫，避免夾帶本機 questions.db。"""
    source = PROJECT_ROOT / "answers.json"
    rows = json.loads(source.read_text(encoding="utf-8")) if source.is_file() else []
    assets = CURRENT_DIR / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    target = assets / "questions_seed.db"
    conn = sqlite3.connect(target)
    try:
        conn.execute("CREATE TABLE questions (id INTEGER PRIMARY KEY AUTOINCREMENT, question TEXT UNIQUE NOT NULL, option_a TEXT, option_b TEXT, option_c TEXT, option_d TEXT, answer TEXT)")
        for row in rows:
            if isinstance(row, dict) and row.get("題目"):
                conn.execute(
                    "INSERT OR REPLACE INTO questions (question, answer) VALUES (?, ?)",
                    (str(row["題目"]), str(row.get("答案", ""))),
                )
        conn.commit()
    finally:
        conn.close()


def _prune_portable_bloat(runtime_target: Path) -> None:
    """剔除可攜版確實未使用之套件夾帶檔（解決 Windows MAX_PATH 260 爆長並大幅瘦身）。"""
    site_packages = runtime_target / "Lib" / "site-packages"
    pyside_dir = site_packages / "PySide6"

    # 先將乾淨公務機可能缺少的 VC++ Runtime DLL 複製到 runtime 根目錄（避免 onnxruntime 載入失敗）
    for dll_name in ("msvcp140.dll", "msvcp140_1.dll"):
        src_dll = pyside_dir / dll_name
        dst_dll = runtime_target / dll_name
        if src_dll.is_file() and not dst_dll.exists():
            shutil.copy2(src_dll, dst_dll)

    # 1. 移除開發端殘留與非 Windows 二進位
    rm_dirs = [
        runtime_target / "Scripts",
        site_packages / "bin",
        site_packages / "selenium" / "webdriver" / "common" / "macos",
        site_packages / "selenium" / "webdriver" / "common" / "linux",
        site_packages / "numpy" / "tests",
        site_packages / "numpy" / "f2py",
        site_packages / "numpy" / "_core" / "include",
        site_packages / "onnxruntime" / "tools",
        site_packages / "onnxruntime" / "quantization",
        site_packages / "onnxruntime" / "transformers",
        pyside_dir / "qml",
        pyside_dir / "metatypes",
        pyside_dir / "typesystems",
        pyside_dir / "include",
        pyside_dir / "glue",
        pyside_dir / "doc",
        pyside_dir / "lib",
        pyside_dir / "scripts",
    ]
    for plugin_dir in (
        "qmltooling", "qmllint", "designer", "sqldrivers", "tls",
        "networkinformation", "generic", "platforminputcontexts", "vectorimageformats",
    ):
        rm_dirs.append(pyside_dir / "plugins" / plugin_dir)

    for directory in rm_dirs:
        if directory.exists():
            safe_rmtree(directory)

    # 2. 移除無用單檔（含 ddddocr 未使用之額外模型、OpenCV 影片 ffmpeg、人臉 XML、icudtl、tcl/tk、Qt 開發工具）
    rm_files = [
        runtime_target / "get-pip.py",
        runtime_target / "tcl86t.dll",
        runtime_target / "tk86t.dll",
        pyside_dir / "resources" / "icudtl.dat",
        site_packages / "ddddocr" / "common.onnx",
        site_packages / "ddddocr" / "common_det.onnx",
    ]
    for pattern in ("opencv_videoio_ffmpeg*.dll",):
        rm_files.extend((site_packages / "cv2").glob(pattern))
    if (site_packages / "cv2" / "data").is_dir():
        rm_files.extend((site_packages / "cv2" / "data").glob("haarcascade_*.xml"))
    if pyside_dir.is_dir():
        rm_files.extend(pyside_dir.glob("*.exe"))
    trans_dir = pyside_dir / "translations"
    if trans_dir.is_dir():
        for qm in trans_dir.iterdir():
            if qm.is_file() and not (qm.name.endswith("_zh_TW.qm") or qm.name.endswith("_zh_CN.qm")):
                rm_files.append(qm)

    # 移除本專案未使用的 Qt 模組 DLL/PYD（嚴格保留 QtCore/QtGui/QtWidgets/QtSvg/opengl32sw/VC++）
    unused_qt_prefixes = (
        "QtOpenGL", "Qt6OpenGL", "QtQuick", "Qt6Quick", "QtQml", "Qt6Qml",
        "QtDesigner", "Qt6Designer", "QtLabs", "Qt6Labs", "QtNetwork", "Qt6Network",
        "QtDBus", "Qt6DBus", "QtSql", "Qt6Sql", "QtTest", "Qt6Test",
        "QtHelp", "Qt6Help", "QtPrintSupport", "Qt6PrintSupport", "QtXml", "Qt6Xml",
        "QtLottie", "Qt6Lottie", "QtUiTools", "Qt6UiTools", "QtConcurrent", "Qt6Concurrent",
        "QtStateMachine", "Qt6StateMachine", "Qt6ShaderTools",
    )
    if pyside_dir.is_dir():
        for item in pyside_dir.iterdir():
            if item.is_file() and item.suffix.lower() in {".dll", ".pyd"}:
                if item.name.startswith(unused_qt_prefixes):
                    rm_files.append(item)

    # 移除所有套件的 .pyi / .lib / .obj（執行期完全不讀取）
    for ext in ("*.pyi", "*.lib", "*.obj"):
        rm_files.extend(site_packages.rglob(ext))

    for fpath in rm_files:
        try:
            if fpath.is_file():
                fpath.unlink()
        except OSError:
            pass


def _prepare_runtime() -> None:
    runtime_source = PROJECT_ROOT / CONFIG["runtime_source"]
    runtime_target = CURRENT_DIR / "runtime"
    if not runtime_source.is_dir():
        raise FileNotFoundError("找不到官方 Python 嵌入式執行環境")
    def _ignore_site_packages(path, names):
        if Path(path) == (runtime_source / "Lib"):
            return ["site-packages"]
        return []

    shutil.copytree(runtime_source, runtime_target, ignore=_ignore_site_packages)

    # 發行版依完整鎖定清單乾淨安裝全新套件（--no-deps 確保零版本漂移）
    site_packages = runtime_target / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    requirements = PROJECT_ROOT / CONFIG["requirements"]
    command = [
        sys.executable,
        "-s",
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--no-compile",
        "--no-deps",
        "--only-binary=:all:",
        f"--platform={CONFIG['platform']}",
        f"--python-version={CONFIG['python_version']}",
        "--implementation=cp",
        f"--abi={CONFIG['python_abi']}",
        "--target",
        str(site_packages),
        "--requirement",
        str(requirements),
    ]
    print("[BUILD] 正在下載並封裝 Windows 離線依賴套件...")
    subprocess.run(command, cwd=PROJECT_ROOT, check=True)
    print("[BUILD] 正在執行可攜版瘦身與長路徑防爆清理...")
    _prune_portable_bloat(runtime_target)

    compact_version = CONFIG["python_version"].replace(".", "")
    pth_path = runtime_target / f"python{compact_version}._pth"
    pth_path.write_text(
        f"python{compact_version}.zip\n.\n..\nLib\\site-packages\nimport site\n",
        encoding="utf-8",
    )

    runtime_python = runtime_target / "python.exe"
    version_result = subprocess.run(
        [str(runtime_python), "--version"],
        cwd=CURRENT_DIR,
        check=True,
        capture_output=True,
        text=True,
    )
    runtime_version = (version_result.stdout or version_result.stderr).strip()
    if not runtime_version.startswith(f"Python {CONFIG['python_version']}."):
        raise RuntimeError(f"可攜 runtime 版本不符：{runtime_version}")

    smoke_env = os.environ.copy()
    smoke_env["QT_QPA_PLATFORM"] = "offscreen"
    smoke_code = (
        "import PySide6, selenium, requests, cv2, numpy, ddddocr, psutil; "
        "import app, egov, quiz_bank, ui, ui_parts; "
        "from PySide6.QtWidgets import QApplication; "
        "from PySide6.QtGui import QIcon; "
        "qapp = QApplication([]); "
        "ic = QIcon('icons/office/check.svg'); "
        "assert not ic.pixmap(16, 16).isNull(), 'SVG 圖示外掛載入失敗'; "
        "ocr = ddddocr.DdddOcr(show_ad=False); "
        "assert ocr is not None; "
        "print('[SMOKE] GUI + SVG + OCR + 全模組驗證通過')"
    )
    subprocess.run(
        [str(runtime_python), "-B", "-s", "-c", smoke_code],
        cwd=CURRENT_DIR,
        env=smoke_env,
        check=True,
    )

    # pip 可能仍從快取帶入其他 Python 版本的 bytecode，發行前一律移除。
    for cache_dir in sorted(runtime_target.rglob("__pycache__"), reverse=True):
        if cache_dir.is_dir():
            shutil.rmtree(cache_dir)
    for bytecode in runtime_target.rglob("*.py[co]"):
        bytecode.unlink()


def _write_manifest() -> None:
    rows = []
    for path in sorted(RELEASE_DIR.rglob("*")):
        relative = path.relative_to(RELEASE_DIR).as_posix()
        if (
            not path.is_file()
            or path.name == "SHA256SUMS.txt"
            or relative == "config.json"
            or path.suffix.lower() == ".log"
            or "__pycache__" in path.parts
            or path.suffix.lower() in {".pyc", ".pyo"}
        ):
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        rows.append(f"{digest} *{relative}")
    (RELEASE_DIR / "SHA256SUMS.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")


def _is_distributable(path: Path) -> bool:
    """排除執行後才產生的個人設定、日誌與快取。"""
    relative = path.relative_to(RELEASE_DIR).as_posix()
    return not (
        relative == "config.json"
        or path.suffix.lower() == ".log"
        or "__pycache__" in path.parts
        or path.suffix.lower() in {".pyc", ".pyo"}
    )


def _create_archive(archive_path: Path) -> None:
    """建立含頂層資料夾且不夾帶個人執行資料的 ZIP。"""
    with zipfile.ZipFile(
        archive_path,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        # Qt runtime 已含大量壓縮資源；等級 6 可大幅縮短建置時間，
        # 對最終檔案大小的影響有限。
        compresslevel=6,
    ) as archive:
        for path in sorted(RELEASE_DIR.rglob("*")):
            if not path.is_file() or not _is_distributable(path):
                continue
            relative = path.relative_to(RELEASE_DIR).as_posix()
            archive.write(path, f"{CONFIG['release_name']}/{relative}")



def _extended_win_path(path: Path) -> Path:
    resolved = path.resolve()
    text = str(resolved)
    if os.name == "nt" and not text.startswith("\\\\?\\"):
        return Path("\\\\?\\" + text)
    return resolved


def safe_rmtree(path: Path) -> None:
    if not path.exists():
        return
    import stat
    def on_error(func, p, _):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            pass
    shutil.rmtree(_extended_win_path(path), onerror=on_error)

def main() -> int:
    _assert_safe_release_path()
    DIST_ROOT.mkdir(parents=True, exist_ok=True)
    if RELEASE_DIR.exists():
        safe_rmtree(RELEASE_DIR)
    CURRENT_DIR.mkdir(parents=True, exist_ok=True)

    try:
        _copy_application_files()
        _create_seed_database()
        _prepare_runtime()
        # 使用純 ASCII 且不含 BOM，確保 Windows cmd 能正確辨識 @echo off。
        (RELEASE_DIR / "啟動程式.bat").write_text(LAUNCHER, encoding="ascii")
        # 建立專屬圖示之輕量 WinExe 啟動器
        _build_launcher_exe()
        # 建立桌面捷徑腳本（純 ASCII 內嵌 Unicode 字元，防範繁中 Windows 10 cmd 亂碼）
        (RELEASE_DIR / "建立桌面捷徑.bat").write_text(SHORTCUT_BAT, encoding="ascii")
        # Windows PowerShell 5.1 需 BOM 才能可靠辨識中文路徑與訊息。
        updater_source = (PROJECT_ROOT / "scripts" / "auto_update.ps1").read_text(
            encoding="utf-8-sig"
        )
        (RELEASE_DIR / "auto_update.ps1").write_text(
            updater_source,
            encoding="utf-8-sig",
        )
        (RELEASE_DIR / "發行說明.txt").write_text(RELEASE_INFO, encoding="utf-8-sig")
        _write_manifest()

        archive_base = DIST_ROOT / CONFIG["archive_name"]
        # 發行名稱含版本點號，不能用 with_suffix()，否則 V2.2.0 會被
        # 誤判成副檔名並截成 V2.2.zip。
        archive_path = Path(f"{archive_base}.zip")
        if archive_path.exists():
            archive_path.unlink()
        _create_archive(archive_path)
        archive_hash = hashlib.sha256(archive_path.read_bytes()).hexdigest()
        archive_path.with_suffix(".zip.sha256").write_text(
            f"{archive_hash} *{archive_path.name}\n",
            encoding="utf-8",
        )
    except Exception:
        print("[ERROR] 建置失敗，保留輸出目錄供檢查。")
        raise

    print(f"[OK] 可攜式發行資料夾：{RELEASE_DIR}")
    print(f"[OK] 可交付壓縮檔：{archive_path}")
    print(f"[OK] ZIP SHA-256：{archive_hash}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
