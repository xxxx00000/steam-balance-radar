pub const RUN_KEY_PATH: &str = "Software\\Microsoft\\Windows\\CurrentVersion\\Run";
pub const APP_REG_NAME: &str = "SteamBalanceRadar";

pub fn get_autostart_command() -> String {
    let exe = std::env::current_exe().unwrap_or_else(|_| std::path::PathBuf::from("Steam倒余额助手.exe"));
    format!("\"{}\" --minimized", exe.display())
}

#[cfg(windows)]
pub fn is_autostart_enabled() -> bool {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::System::Registry::{
        RegCloseKey, RegOpenKeyExW, RegQueryValueExW, HKEY, HKEY_CURRENT_USER, KEY_READ,
    };

    let subkey: Vec<u16> = OsStr::new(RUN_KEY_PATH).encode_wide().chain(Some(0)).collect();
    let name: Vec<u16> = OsStr::new(APP_REG_NAME).encode_wide().chain(Some(0)).collect();
    unsafe {
        let mut hkey: HKEY = std::ptr::null_mut();
        if RegOpenKeyExW(HKEY_CURRENT_USER, subkey.as_ptr(), 0, KEY_READ, &mut hkey) != 0 {
            return false;
        }
        let mut buf = [0u16; 1024];
        let mut size = (buf.len() * 2) as u32;
        let status = RegQueryValueExW(
            hkey,
            name.as_ptr(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            buf.as_mut_ptr() as *mut u8,
            &mut size,
        );
        RegCloseKey(hkey);
        if status != 0 || size == 0 {
            return false;
        }
        let len = (size as usize / 2).min(buf.len());
        let s = String::from_utf16_lossy(&buf[..len]);
        !s.trim_matches('\0').trim().is_empty()
    }
}

#[cfg(not(windows))]
pub fn is_autostart_enabled() -> bool {
    false
}

#[cfg(windows)]
pub fn set_autostart(enabled: bool) -> (bool, bool, String) {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::System::Registry::{
        RegCloseKey, RegDeleteValueW, RegOpenKeyExW, RegSetValueExW, HKEY, HKEY_CURRENT_USER,
        KEY_SET_VALUE, REG_SZ,
    };

    let subkey: Vec<u16> = OsStr::new(RUN_KEY_PATH).encode_wide().chain(Some(0)).collect();
    let name: Vec<u16> = OsStr::new(APP_REG_NAME).encode_wide().chain(Some(0)).collect();
    unsafe {
        let mut hkey: HKEY = std::ptr::null_mut();
        let status = RegOpenKeyExW(
            HKEY_CURRENT_USER,
            subkey.as_ptr(),
            0,
            KEY_SET_VALUE,
            &mut hkey,
        );
        if status != 0 {
            return (false, is_autostart_enabled(), format!("打开注册表失败: {status}"));
        }
        let res = if enabled {
            let cmd = get_autostart_command();
            let wide: Vec<u16> = OsStr::new(&cmd).encode_wide().chain(Some(0)).collect();
            let st = RegSetValueExW(
                hkey,
                name.as_ptr(),
                0,
                REG_SZ,
                wide.as_ptr() as *const u8,
                (wide.len() * 2) as u32,
            );
            if st == 0 {
                (true, true, cmd)
            } else {
                (false, is_autostart_enabled(), format!("写入注册表失败: {st}"))
            }
        } else {
            let _ = RegDeleteValueW(hkey, name.as_ptr());
            (true, false, String::new())
        };
        RegCloseKey(hkey);
        res
    }
}

#[cfg(not(windows))]
pub fn set_autostart(_enabled: bool) -> (bool, bool, String) {
    (false, false, "仅支持 Windows".to_string())
}
