use std::env;
use std::fs;
use std::path::PathBuf;
use std::process::Command;

fn main() {
    #[cfg(windows)]
    {
        let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
        let ico = manifest_dir.join("../app/static/assets/app_icon.ico");
        let ico_canon = fs::canonicalize(&ico).unwrap_or_else(|_| ico.clone());
        if ico_canon.exists() {
            let out_dir = PathBuf::from(env::var("OUT_DIR").unwrap());
            let rc_path = out_dir.join("app_icon.rc");
            let obj_path = out_dir.join("app_icon.res.o");
            // Strip Windows extended-length prefix \\?\ for windres compatibility.
            let mut ico_str = ico_canon.to_string_lossy().replace('\\', "/");
            if let Some(stripped) = ico_str.strip_prefix("//?/") {
                ico_str = stripped.to_string();
            }
            let rc_content = format!(
                "1 ICON \"{ico_str}\"\n\
1 VERSIONINFO\n\
FILEVERSION 4,0,0,0\n\
PRODUCTVERSION 4,0,0,0\n\
FILEOS 0x40004\n\
FILETYPE 0x1\n\
BEGIN\n\
  BLOCK \"StringFileInfo\"\n\
  BEGIN\n\
    BLOCK \"080404B0\"\n\
    BEGIN\n\
      VALUE \"FileDescription\", \"Steam Balance Radar V4 (Native Rust)\\0\"\n\
      VALUE \"ProductName\", \"Steam Balance Radar\\0\"\n\
      VALUE \"FileVersion\", \"4.0.0\\0\"\n\
      VALUE \"ProductVersion\", \"4.0.0\\0\"\n\
    END\n\
  END\n\
  BLOCK \"VarFileInfo\"\n\
  BEGIN\n\
    VALUE \"Translation\", 0x0804, 1200\n\
  END\n\
END\n"
            );
            fs::write(&rc_path, rc_content).expect("Failed to write app_icon.rc");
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
    println!("cargo:rerun-if-changed=../app/static/index.html");
    println!("cargo:rerun-if-changed=../app/static/styles.css");
    println!("cargo:rerun-if-changed=../app/static/app.js");
    println!("cargo:rerun-if-changed=../app/static/assets/app_icon.ico");
    println!("cargo:rerun-if-changed=../app/static/assets/app_icon.png");
    println!("cargo:rerun-if-changed=embedded_ui/radar_webview_host.exe");
    println!("cargo:rerun-if-changed=embedded_ui/WebView2Loader.dll");
}
