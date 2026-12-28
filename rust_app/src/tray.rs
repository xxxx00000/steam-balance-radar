#[cfg(windows)]
pub mod imp {
    use crate::autostart;
    use crate::config::{log_line, trim_working_set};
    use crate::db;
    use crate::scheduler::AppScheduler;
    use crate::ui_host::UiLauncher;
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use std::sync::{Arc, OnceLock};
    use windows_sys::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM};
    use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows_sys::Win32::UI::Shell::{
        Shell_NotifyIconW, NIF_ICON, NIF_MESSAGE, NIF_TIP, NIM_ADD, NIM_DELETE, NOTIFYICONDATAW,
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        AppendMenuW, CreatePopupMenu, CreateWindowExW, DefWindowProcW, DestroyMenu,
        DestroyWindow, DispatchMessageW, GetCursorPos, GetMessageW, LoadIconW,
        PostQuitMessage, RegisterClassW, SetForegroundWindow, SetMenuDefaultItem,
        TrackPopupMenu, TranslateMessage, IMAGE_ICON, LoadImageW, LR_DEFAULTSIZE,
        MF_CHECKED, MF_SEPARATOR, MF_STRING, MF_UNCHECKED, MSG, TPM_BOTTOMALIGN, TPM_LEFTALIGN,
        TPM_NONOTIFY, TPM_RETURNCMD, WM_COMMAND, WM_DESTROY, WM_LBUTTONDBLCLK, WM_LBUTTONUP,
        WM_RBUTTONUP, WM_USER, WNDCLASSW,
    };

    const WM_TRAYICON: u32 = WM_USER + 101;
    const CMD_SHOW: usize = 1001;
    const CMD_SYNC: usize = 1002;
    const CMD_AUTOSTART: usize = 1003;
    const CMD_QUIT: usize = 1004;

    struct TrayCtx {
        sched: Arc<AppScheduler>,
        ui: Arc<UiLauncher>,
        rt_handle: tokio::runtime::Handle,
    }

    static TRAY_CTX: OnceLock<TrayCtx> = OnceLock::new();

    fn to_wide(s: &str) -> Vec<u16> {
        OsStr::new(s).encode_wide().chain(Some(0)).collect()
    }

    unsafe extern "system" fn wnd_proc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        match msg {
            WM_TRAYICON => {
                let ev = (lparam as u32) & 0xFFFF;
                if ev == WM_LBUTTONUP || ev == WM_LBUTTONDBLCLK {
                    if let Some(ctx) = TRAY_CTX.get() {
                        ctx.ui.open_or_focus();
                    }
                } else if ev == WM_RBUTTONUP {
                    let menu = CreatePopupMenu();
                    if !menu.is_null() {
                        let s_open = to_wide("打开主界面");
                        let s_sync = to_wide("立即刷新行情并结算测试");
                        let s_auto = to_wide("开机自动启动");
                        let s_quit = to_wide("彻底退出软件");
                        let checked = if autostart::is_autostart_enabled() { MF_CHECKED } else { MF_UNCHECKED };
                        AppendMenuW(menu, MF_STRING, CMD_SHOW, s_open.as_ptr());
                        AppendMenuW(menu, MF_STRING, CMD_SYNC, s_sync.as_ptr());
                        AppendMenuW(menu, MF_STRING | checked, CMD_AUTOSTART, s_auto.as_ptr());
                        AppendMenuW(menu, MF_SEPARATOR, 0, std::ptr::null());
                        AppendMenuW(menu, MF_STRING, CMD_QUIT, s_quit.as_ptr());
                        SetMenuDefaultItem(menu, CMD_SHOW as u32, 0);

                        let mut pt = POINT { x: 0, y: 0 };
                        GetCursorPos(&mut pt);
                        SetForegroundWindow(hwnd);
                        let cmd = TrackPopupMenu(
                            menu,
                            TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RETURNCMD | TPM_NONOTIFY,
                            pt.x,
                            pt.y,
                            0,
                            hwnd,
                            std::ptr::null(),
                        ) as usize;
                        DestroyMenu(menu);
                        if cmd != 0 {
                            handle_cmd(hwnd, cmd);
                        }
                    }
                }
                0
            }
            WM_COMMAND => {
                let cmd = wparam & 0xFFFF;
                handle_cmd(hwnd, cmd);
                0
            }
            WM_DESTROY => {
                PostQuitMessage(0);
                0
            }
            _ => DefWindowProcW(hwnd, msg, wparam, lparam),
        }
    }

    unsafe fn handle_cmd(hwnd: HWND, cmd: usize) {
        let Some(ctx) = TRAY_CTX.get() else { return };
        match cmd {
            CMD_SHOW => ctx.ui.open_or_focus(),
            CMD_SYNC => {
                let s = Arc::clone(&ctx.sched);
                ctx.rt_handle.spawn(async move {
                    let mode = db::get_setting("provider_mode", "demo");
                    let _ = s.run_sync_now(mode == "demo", 6, false).await;
                });
            }
            CMD_AUTOSTART => {
                let new_state = !autostart::is_autostart_enabled();
                let (_ok, enabled, _msg) = autostart::set_autostart(new_state);
                let _ = db::update_settings(&[("auto_start", if enabled { "true" } else { "false" })]);
                log_line(&format!("Tray toggled autostart={enabled}"));
            }
            CMD_QUIT => {
                ctx.sched.force_quit.store(true, std::sync::atomic::Ordering::Relaxed);
                ctx.ui.close_child();
                ctx.sched.quit_notify.notify_one();
                DestroyWindow(hwnd);
            }
            _ => {}
        }
    }

    pub fn spawn_tray_thread(
        sched: Arc<AppScheduler>,
        ui: Arc<UiLauncher>,
        rt_handle: tokio::runtime::Handle,
    ) {
        let _ = TRAY_CTX.set(TrayCtx { sched, ui, rt_handle });
        std::thread::spawn(|| unsafe {
            let hinst = GetModuleHandleW(std::ptr::null());
            let class_name = to_wide("SteamBalanceRadarTrayWnd");
            let wc = WNDCLASSW {
                style: 0,
                lpfnWndProc: Some(wnd_proc),
                cbClsExtra: 0,
                cbWndExtra: 0,
                hInstance: hinst,
                hIcon: std::ptr::null_mut(),
                hCursor: std::ptr::null_mut(),
                hbrBackground: std::ptr::null_mut(),
                lpszMenuName: std::ptr::null(),
                lpszClassName: class_name.as_ptr(),
            };
            RegisterClassW(&wc);
            let hwnd = CreateWindowExW(
                0,
                class_name.as_ptr(),
                class_name.as_ptr(),
                0,
                0,
                0,
                0,
                0,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                hinst,
                std::ptr::null(),
            );
            if hwnd.is_null() {
                log_line("Failed to create tray message window");
                return;
            }

            let hicon = {
                let icon = LoadImageW(hinst, 1 as *const u16, IMAGE_ICON, 32, 32, LR_DEFAULTSIZE);
                if !icon.is_null() {
                    icon as _
                } else {
                    LoadIconW(std::ptr::null_mut(), 32512 as *const u16)
                }
            };

            let mut nid: NOTIFYICONDATAW = std::mem::zeroed();
            nid.cbSize = std::mem::size_of::<NOTIFYICONDATAW>() as u32;
            nid.hWnd = hwnd;
            nid.uID = 1;
            nid.uFlags = NIF_ICON | NIF_MESSAGE | NIF_TIP;
            nid.uCallbackMessage = WM_TRAYICON;
            nid.hIcon = hicon;
            let tip = to_wide("Steam 倒余额助手");
            for (i, &ch) in tip.iter().take(nid.szTip.len() - 1).enumerate() {
                nid.szTip[i] = ch;
            }
            Shell_NotifyIconW(NIM_ADD, &nid);
            trim_working_set();

            let mut msg: MSG = std::mem::zeroed();
            while GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0) > 0 {
                TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
            Shell_NotifyIconW(NIM_DELETE, &nid);
        });
    }
}

#[cfg(not(windows))]
pub mod imp {
    use crate::scheduler::AppScheduler;
    use crate::ui_host::UiLauncher;
    use std::sync::Arc;
    pub fn spawn_tray_thread(_s: Arc<AppScheduler>, _u: Arc<UiLauncher>, _h: tokio::runtime::Handle) {}
}
