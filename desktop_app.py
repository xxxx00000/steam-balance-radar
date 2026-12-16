"""Standalone Windows Desktop GUI Launcher with System Tray & Auto-Start Support."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

# Redirect None stdout/stderr BEFORE importing uvicorn/fastapi in --windowed / pythonw mode
_RUNTIME_BASE = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
_LOG_DIR = _RUNTIME_BASE / "data"
_LOG_DIR.mkdir(parents=True, exist_ok=True)
_LOG_PATH = _LOG_DIR / "launcher.log"
_LOG_FILE = open(_LOG_PATH, "a", encoding="utf-8", buffering=1)

if sys.stdout is None:
    sys.stdout = _LOG_FILE
if sys.stderr is None:
    sys.stderr = _LOG_FILE


def _log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _LOG_FILE.write(f"[{ts}] {msg}\n")
        _LOG_FILE.flush()
    except Exception:
        pass


import httpx
import uvicorn

from app import db
from app.config import DATA_DIR, HOST, PORT, STATIC_DIR
from app.main import app
from app.services import autostart

URL = f"http://{HOST}:{PORT}"


def _is_server_alive() -> bool:
    try:
        r = httpx.get(f"{URL}/api/health", timeout=1.2)
        return r.status_code == 200
    except Exception:
        return False


def _find_edge_or_chrome() -> str | None:
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    return None


def _open_edge_app_window() -> None:
    browser_exe = _find_edge_or_chrome()
    if browser_exe:
        profile_dir = DATA_DIR / "edge_app_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [
                browser_exe,
                f"--app={URL}",
                "--window-size=1380,880",
                f"--user-data-dir={profile_dir}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        webbrowser.open(URL)


def _create_tray_image():
    from PIL import Image, ImageDraw

    icon_png = STATIC_DIR / "assets" / "app_icon.png"
    if icon_png.exists():
        try:
            return Image.open(icon_png).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
        except Exception:
            pass

    img = Image.new("RGBA", (64, 64), (20, 22, 28, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, 60, 60], radius=14, fill=(37, 99, 235, 255))
    draw.line([(16, 40), (26, 32), (35, 36), (48, 20)], fill=(244, 244, 245, 255), width=4)
    return img


class ServerThread(threading.Thread):
    """Background Uvicorn server thread configured safely without console tty logging."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.error: Exception | None = None
        config = uvicorn.Config(
            app,
            host=HOST,
            port=PORT,
            log_config=None,
            access_log=False,
        )
        self.server = uvicorn.Server(config)

    def run(self) -> None:
        try:
            self.server.run()
        except Exception as exc:
            self.error = exc
            _log(f"Uvicorn server error: {exc!r}\n{traceback.format_exc()}")

    def stop(self) -> None:
        try:
            self.server.should_exit = True
        except Exception:
            pass


def _run_fallback_control_panel(server_thread: ServerThread | None, start_minimized: bool) -> None:
    import tkinter as tk

    root = tk.Tk()
    root.title("Steam 倒余额助手 · 后台控制台")
    root.geometry("360x240")
    root.resizable(False, False)
    root.configure(bg="#0d0d0f")

    if start_minimized:
        root.iconify()

    tk.Label(
        root,
        text="Steam 倒余额助手正在后台运行",
        font=("Microsoft YaHei UI", 12, "bold"),
        fg="#f4f4f5",
        bg="#0d0d0f",
    ).pack(pady=(16, 4))

    status_var = tk.StringVar(value=f"本地服务: {URL}")
    tk.Label(
        root,
        textvariable=status_var,
        font=("Microsoft YaHei UI", 9),
        fg="#22c55e",
        bg="#0d0d0f",
    ).pack(pady=(0, 12))

    btn_style = {
        "font": ("Microsoft YaHei UI", 10, "bold"),
        "width": 26,
        "bd": 0,
        "pady": 6,
        "cursor": "hand2",
    }

    tk.Button(
        root,
        text="打开主界面窗口",
        bg="#3b82f6",
        fg="#ffffff",
        command=_open_edge_app_window,
        **btn_style,
    ).pack(pady=4)

    def _trigger_refresh() -> None:
        status_var.set("正在后台刷新最新价格...")
        root.update_idletasks()

        def _worker() -> None:
            try:
                r = httpx.post(f"{URL}/api/settings/sync", timeout=45.0)
                msg = r.json().get("message", "刷新完成") if r.status_code == 200 else f"状态码 {r.status_code}"
            except Exception as exc:
                msg = f"刷新失败: {exc}"
            root.after(0, lambda: status_var.set(msg[:38]))

        threading.Thread(target=_worker, daemon=True).start()

    tk.Button(
        root,
        text="立即刷新行情并结算测试",
        bg="#152033",
        fg="#e6edf7",
        command=_trigger_refresh,
        **btn_style,
    ).pack(pady=4)

    def _quit_app() -> None:
        if server_thread is not None:
            server_thread.stop()
        root.destroy()

    tk.Button(
        root,
        text="彻底退出软件",
        bg="#7f1d1d",
        fg="#fecaca",
        command=_quit_app,
        **btn_style,
    ).pack(pady=(6, 10))

    root.protocol("WM_DELETE_WINDOW", _quit_app)
    root.mainloop()


def _show_error_dialog(message: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox

        r = tk.Tk()
        r.withdraw()
        messagebox.showerror("Steam 倒余额助手启动失败", message)
        r.destroy()
    except Exception:
        pass


def main() -> None:
    start_minimized = "--minimized" in sys.argv
    _log(f"=== Launcher starting (minimized={start_minimized}) ===")
    server_thread: ServerThread | None = None
    tray_icon = None

    try:
        if not _is_server_alive():
            server_thread = ServerThread()
            server_thread.start()
            for _ in range(60):
                if server_thread.error is not None:
                    raise RuntimeError(f"本地服务启动异常: {server_thread.error}")
                if _is_server_alive():
                    break
                time.sleep(0.25)
            else:
                raise RuntimeError("本地服务在 15 秒内未就绪，请检查端口 8765 是否被占用。")

        _log("Backend server ready at " + URL)

        # Primary mode: native single desktop window via pywebview + pystray background tray
        try:
            import pystray
            import webview

            force_quit = False

            window = webview.create_window(
                "Steam 倒余额助手",
                URL,
                width=1360,
                height=860,
                min_size=(960, 640),
                background_color="#0d0d0f",
                hidden=start_minimized,
            )

            def _show_main(_icon=None, _item=None) -> None:
                try:
                    window.show()
                    window.restore()
                except Exception as exc:
                    _log(f"window.show error: {exc!r}")

            def _sync_now(_icon=None, _item=None) -> None:
                def _worker() -> None:
                    try:
                        r = httpx.post(f"{URL}/api/settings/sync", timeout=60.0)
                        _log(f"Tray sync result: {r.status_code}")
                    except Exception as exc:
                        _log(f"Tray sync failed: {exc!r}")

                threading.Thread(target=_worker, daemon=True).start()

            def _toggle_autostart(_icon=None, _item=None) -> None:
                new_state = not autostart.is_autostart_enabled()
                res = autostart.set_autostart(new_state)
                db.update_settings({"auto_start": "true" if res.get("enabled") else "false"})
                _log(f"Tray toggled autostart={res.get('enabled')}")

            def _quit_completely(_icon=None, _item=None) -> None:
                nonlocal force_quit
                force_quit = True
                _log("Tray quit requested")
                try:
                    if tray_icon is not None:
                        tray_icon.stop()
                except Exception:
                    pass
                try:
                    window.destroy()
                except Exception:
                    pass

            def _on_closing() -> bool:
                if force_quit:
                    return True
                if db.get_setting("minimize_to_tray", "true") == "true":
                    try:
                        window.hide()
                        _log("Window hidden to system tray")
                        return False
                    except Exception:
                        return True
                return True

            window.events.closing += _on_closing

            menu = pystray.Menu(
                pystray.MenuItem("打开主界面", _show_main, default=True),
                pystray.MenuItem("立即刷新行情并结算测试", _sync_now),
                pystray.MenuItem(
                    "开机自动启动",
                    _toggle_autostart,
                    checked=lambda _item: autostart.is_autostart_enabled(),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("彻底退出软件", _quit_completely),
            )
            tray_icon = pystray.Icon("SteamBalanceRadar", _create_tray_image(), "Steam 倒余额助手", menu)
            tray_icon.run_detached()
            _log(f"System tray started (hidden={start_minimized})")

            webview.start(gui="edgechromium")
            _log("Native window loop exited")
        except Exception as wv_exc:
            _log(f"pywebview/tray fallback triggered: {wv_exc!r}\n{traceback.format_exc()}")
            if not start_minimized:
                _open_edge_app_window()
            _run_fallback_control_panel(server_thread, start_minimized=start_minimized)
    except Exception as exc:
        err_detail = f"{exc}\n\n详细日志已保存至: {_LOG_PATH}"
        _log(f"FATAL LAUNCHER ERROR: {exc!r}\n{traceback.format_exc()}")
        _show_error_dialog(err_detail)
    finally:
        try:
            if tray_icon is not None:
                tray_icon.stop()
        except Exception:
            pass
        if server_thread is not None:
            server_thread.stop()
        _log("=== Launcher exited ===")


if __name__ == "__main__":
    main()
    sys.exit(0)
