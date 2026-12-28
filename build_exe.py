"""PyInstaller build helper to package Steam倒余额助手.exe cleanly."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXE_NAME = "Steam倒余额助手"


def _resolve_python() -> str:
    """Prefer the project .venv interpreter so PyInstaller never bundles without project dependencies."""
    venv_py = ROOT / ".venv" / "Scripts" / "python.exe"
    if venv_py.exists():
        return str(venv_py)
    return sys.executable


def _preflight_imports(py_exec: str) -> None:
    check_code = (
        "import httpx, fastapi, uvicorn, pydantic, apscheduler, pystray, PIL, webview, PyInstaller"
    )
    res = subprocess.run([py_exec, "-c", check_code], cwd=str(ROOT), capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(
            f"打包前依赖自检失败 ({py_exec}): {res.stderr.strip() or res.stdout.strip()}"
        )


def _try_rust_build() -> int | None:
    if "--python" in sys.argv:
        return None
    ps_script = ROOT / "build_rust_exe.ps1"
    cargo_bin = Path.home() / ".cargo" / "bin" / "cargo.exe"
    if not ps_script.exists() or (not shutil.which("cargo") and not cargo_bin.exists()):
        return None
    print("Detected Rust toolchain; building native single-file Rust executable via build_rust_exe.ps1...")
    res = subprocess.run(
        ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(ps_script)],
        cwd=str(ROOT),
    )
    return res.returncode


def main() -> int:
    rust_rc = _try_rust_build()
    if rust_rc is not None:
        return rust_rc

    py_exec = _resolve_python()
    _preflight_imports(py_exec)
    icon_path = ROOT / "app" / "static" / "assets" / "app_icon.ico"
    cmd = [
        py_exec,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        EXE_NAME,
        "--icon",
        str(icon_path),
        "--add-data",
        f"{ROOT / 'app' / 'static'};app\\static",
        "--collect-all",
        "webview",
        "--collect-all",
        "clr_loader",
        "--collect-all",
        "pythonnet",
        "--collect-all",
        "pystray",
        "--hidden-import",
        "pystray._win32",
        "--hidden-import",
        "PIL.Image",
        "--hidden-import",
        "PIL.ImageDraw",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.loops.asyncio",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.protocols.http.h11_impl",
        "--hidden-import",
        "uvicorn.protocols.http.httptools_impl",
        "--hidden-import",
        "uvicorn.protocols.websockets.auto",
        "--hidden-import",
        "uvicorn.lifespan.on",
        "--hidden-import",
        "uvicorn.lifespan.off",
        "--hidden-import",
        "apscheduler.triggers.interval",
        "--hidden-import",
        "apscheduler.executors.pool",
        "--hidden-import",
        "apscheduler.jobstores.memory",
        str(ROOT / "desktop_app.py"),
    ]
    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=str(ROOT))
    if res.returncode != 0:
        return res.returncode

    built_exe = ROOT / "dist" / f"{EXE_NAME}.exe"
    target_exe = ROOT / f"{EXE_NAME}.exe"
    if not built_exe.exists():
        print("Expected output missing:", built_exe)
        return 1

    shutil.copy2(built_exe, target_exe)
    size_mb = target_exe.stat().st_size / (1024 * 1024)
    print(f"Built successfully: {target_exe} ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
