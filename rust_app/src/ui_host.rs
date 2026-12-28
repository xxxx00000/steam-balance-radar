use crate::config::{get_data_dir, log_line, trim_working_set};
use std::fs;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;

#[cfg(feature = "embed_ui")]
const UI_HOST_EXE: &[u8] = include_bytes!("../embedded_ui/radar_webview_host.exe");
#[cfg(feature = "embed_ui")]
const WEBVIEW2_LOADER_DLL: &[u8] = include_bytes!("../embedded_ui/WebView2Loader.dll");

pub struct UiLauncher {
    child: Mutex<Option<Child>>,
    url: String,
}

impl UiLauncher {
    pub fn new(url: String) -> Self {
        Self {
            child: Mutex::new(None),
            url,
        }
    }

    fn extract_ui_host() -> Option<PathBuf> {
        #[cfg(feature = "embed_ui")]
        {
            let base = std::env::var("LOCALAPPDATA")
                .map(PathBuf::from)
                .unwrap_or_else(|_| get_data_dir());
            let dir = base.join("SteamBalanceRadar").join("ui_v5");
            let _ = fs::create_dir_all(&dir);
            let exe_path = dir.join("radar_webview_host.exe");
            let dll_path = dir.join("WebView2Loader.dll");

            let write_if_changed = |path: &PathBuf, bytes: &[u8]| -> bool {
                if let Ok(meta) = fs::metadata(path) {
                    if meta.len() == bytes.len() as u64 {
                        return true;
                    }
                }
                fs::write(path, bytes).is_ok()
            };
            if write_if_changed(&exe_path, UI_HOST_EXE)
                && write_if_changed(&dll_path, WEBVIEW2_LOADER_DLL)
            {
                return Some(exe_path);
            }
            return None;
        }
        #[cfg(not(feature = "embed_ui"))]
        {
            let local = crate::config::get_base_dir().join("radar_webview_host.exe");
            if local.exists() {
                return Some(local);
            }
            None
        }
    }

    #[cfg(windows)]
    fn focus_existing_window() -> bool {
        use std::ffi::OsStr;
        use std::os::windows::ffi::OsStrExt;
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            FindWindowW, SetForegroundWindow, ShowWindow, SW_RESTORE,
        };
        let title: Vec<u16> = OsStr::new("Steam 倒余额助手")
            .encode_wide()
            .chain(Some(0))
            .collect();
        unsafe {
            let hwnd = FindWindowW(std::ptr::null(), title.as_ptr());
            if !hwnd.is_null() {
                ShowWindow(hwnd, SW_RESTORE);
                SetForegroundWindow(hwnd);
                return true;
            }
        }
        false
    }

    #[cfg(not(windows))]
    fn focus_existing_window() -> bool {
        false
    }

    fn find_edge_or_chrome() -> Option<PathBuf> {
        let pf86 = std::env::var("ProgramFiles(x86)").unwrap_or_else(|_| r"C:\Program Files (x86)".to_string());
        let pf = std::env::var("ProgramFiles").unwrap_or_else(|_| r"C:\Program Files".to_string());
        let candidates = [
            PathBuf::from(&pf86).join(r"Microsoft\Edge\Application\msedge.exe"),
            PathBuf::from(&pf).join(r"Microsoft\Edge\Application\msedge.exe"),
            PathBuf::from(&pf).join(r"Google\Chrome\Application\chrome.exe"),
            PathBuf::from(&pf86).join(r"Google\Chrome\Application\chrome.exe"),
        ];
        candidates.into_iter().find(|p| p.exists())
    }

    pub fn open_or_focus(&self) {
        let mut guard = match self.child.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        if let Some(ref mut ch) = *guard {
            if let Ok(None) = ch.try_wait() {
                if Self::focus_existing_window() {
                    return;
                }
            } else {
                *guard = None;
            }
        }

        if let Some(host_exe) = Self::extract_ui_host() {
            match Command::new(&host_exe)
                .args(["--url", &self.url])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
            {
                Ok(child) => {
                    log_line(&format!("Spawned native WebView2 UI host: {}", host_exe.display()));
                    *guard = Some(child);
                    return;
                }
                Err(e) => {
                    log_line(&format!("Failed to spawn UI host, falling back to Edge --app: {e}"));
                }
            }
        }

        if let Some(browser) = Self::find_edge_or_chrome() {
            let prof = get_data_dir().join("edge_app_profile");
            let _ = fs::create_dir_all(&prof);
            let _ = Command::new(browser)
                .args([
                    format!("--app={}", self.url),
                    "--window-size=1380,880".to_string(),
                    format!("--user-data-dir={}", prof.display()),
                ])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn();
        }
    }

    pub fn close_child(&self) {
        if let Ok(mut guard) = self.child.lock() {
            if let Some(ref mut ch) = *guard {
                let _ = ch.kill();
                let _ = ch.wait();
            }
            *guard = None;
        }
        trim_working_set();
    }
}
