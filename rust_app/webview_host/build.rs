use std::env;
use std::fs;
use std::path::PathBuf;
use std::process::Command;

fn main() {
    #[cfg(windows)]
    {
        let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
        let ico = manifest_dir.join("../../app/static/assets/app_icon.ico");
        let ico_canon = fs::canonicalize(&ico).unwrap_or_else(|_| ico.clone());
        if ico_canon.exists() {
            let out_dir = PathBuf::from(env::var("OUT_DIR").unwrap());
            let rc_path = out_dir.join("app_icon.rc");
            let obj_path = out_dir.join("app_icon.res.o");
            let mut ico_str = ico_canon.to_string_lossy().replace('\\', "/");
            if let Some(stripped) = ico_str.strip_prefix("//?/") {
                ico_str = stripped.to_string();
            }
            let rc_content = format!("1 ICON \"{ico_str}\"\n");
            fs::write(&rc_path, rc_content).expect("Failed to write webview host app_icon.rc");
            let status = Command::new("windres.exe")
                .args(["-O", "coff", "-i"])
                .arg(&rc_path)
                .arg("-o")
                .arg(&obj_path)
                .status()
                .expect("Failed to execute windres.exe (ensure w64devkit/bin is on PATH)");
            if !status.success() {
                panic!("windres.exe failed with status: {status}");
            }
            println!("cargo:rustc-link-arg={}", obj_path.display());
        } else {
            panic!("Missing application icon at {}", ico.display());
        }
    }
    println!("cargo:rerun-if-changed=../../app/static/assets/app_icon.ico");
}
