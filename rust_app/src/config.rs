use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

pub const HOST: &str = "127.0.0.1";
pub const DEFAULT_PORT: u16 = 8765;
pub const DEFAULT_POLL_MINUTES: i64 = 15;

static DB_PATH_CACHE: OnceLock<PathBuf> = OnceLock::new();
static DATA_DIR_CACHE: OnceLock<PathBuf> = OnceLock::new();

pub fn get_port() -> u16 {
    std::env::var("RADAR_PORT")
        .ok()
        .and_then(|s| s.trim().parse::<u16>().ok())
        .filter(|&p| p > 0)
        .unwrap_or(DEFAULT_PORT)
}

pub fn get_base_dir() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .or_else(|| std::env::current_dir().ok())
        .unwrap_or_else(|| PathBuf::from("."))
}

pub fn get_data_dir() -> PathBuf {
    DATA_DIR_CACHE
        .get_or_init(|| {
            if let Ok(env_db) = std::env::var("RADAR_DB_PATH") {
                let p = PathBuf::from(env_db.trim());
                if let Some(parent) = p.parent() {
                    if !parent.as_os_str().is_empty() {
                        let _ = fs::create_dir_all(parent);
                        return parent.to_path_buf();
                    }
                }
            }
            let exe_data = get_base_dir().join("data");
            let exe_db = exe_data.join("radar.db");
            if !exe_db.exists() {
                if let Ok(cwd) = std::env::current_dir() {
                    let cwd_data = cwd.join("data");
                    if cwd_data.join("radar.db").exists() {
                        let _ = fs::create_dir_all(&cwd_data);
                        return cwd_data;
                    }
                }
            }
            let _ = fs::create_dir_all(&exe_data);
            exe_data
        })
        .clone()
}

pub fn get_db_path() -> PathBuf {
    DB_PATH_CACHE
        .get_or_init(|| {
            if let Ok(env_db) = std::env::var("RADAR_DB_PATH") {
                let trimmed = env_db.trim();
                if !trimmed.is_empty() {
                    let p = PathBuf::from(trimmed);
                    if let Some(parent) = p.parent() {
                        if !parent.as_os_str().is_empty() {
                            let _ = fs::create_dir_all(parent);
                        }
                    }
                    return p;
                }
            }
            get_data_dir().join("radar.db")
        })
        .clone()
}

pub fn log_line(msg: &str) {
    let path = get_data_dir().join("launcher.log");
    let ts = chrono::Local::now().format("%Y-%m-%d %H:%M:%S");
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(f, "[{ts}] {msg}");
    }
}

#[allow(dead_code)]
pub fn ensure_parent(path: &Path) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
}

#[cfg(windows)]
pub fn trim_working_set() {
    use windows_sys::Win32::System::ProcessStatus::K32EmptyWorkingSet;
    use windows_sys::Win32::System::Threading::GetCurrentProcess;
    unsafe {
        let _ = K32EmptyWorkingSet(GetCurrentProcess());
    }
}

#[cfg(not(windows))]
pub fn trim_working_set() {}

pub fn utc_now_iso() -> String {
    chrono::Utc::now()
        .format("%Y-%m-%dT%H:%M:%S+00:00")
        .to_string()
}

pub fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

pub fn round1(v: f64) -> f64 {
    (v * 10.0).round() / 10.0
}

pub fn round4(v: f64) -> f64 {
    (v * 10000.0).round() / 10000.0
}
