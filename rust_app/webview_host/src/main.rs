#![windows_subsystem = "windows"]

use std::io::{Read, Write};
use std::net::TcpStream;
use std::time::Duration;
use tao::{
    event::{Event, WindowEvent},
    event_loop::{ControlFlow, EventLoop},
    window::WindowBuilder,
};
use wry::WebViewBuilder;

#[cfg(windows)]
fn open_external_url(url: &str) {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::UI::Shell::ShellExecuteW;
    use windows_sys::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

    let op: Vec<u16> = OsStr::new("open").encode_wide().chain(Some(0)).collect();
    let target: Vec<u16> = OsStr::new(url).encode_wide().chain(Some(0)).collect();
    unsafe {
        ShellExecuteW(
            std::ptr::null_mut(),
            op.as_ptr(),
            target.as_ptr(),
            std::ptr::null(),
            std::ptr::null(),
            SW_SHOWNORMAL,
        );
    }
}

#[cfg(not(windows))]
fn open_external_url(_url: &str) {}

fn extract_host_port(url: &str) -> String {
    let trimmed = url
        .trim_start_matches("http://")
        .trim_start_matches("https://");
    let host_port = trimmed.split('/').next().unwrap_or("127.0.0.1:8765");
    if host_port.contains(':') {
        host_port.to_string()
    } else {
        format!("{host_port}:80")
    }
}

fn is_local_url(url: &str) -> bool {
    let lower = url.to_ascii_lowercase();
    lower.starts_with("http://127.0.0.1")
        || lower.starts_with("http://localhost")
        || lower.starts_with("about:")
        || lower.starts_with("data:")
        || lower.starts_with("blob:")
}

fn notify_close_action(host_port: &str) {
    let Ok(addr) = host_port.parse() else {
        return;
    };
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(800)) else {
        return;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(800)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(800)));
    let req = format!(
        "GET /api/internal/close-action HTTP/1.1\r\nHost: {host_port}\r\nConnection: close\r\n\r\n"
    );
    let _ = stream.write_all(req.as_bytes());
    let mut resp = String::new();
    let _ = stream.read_to_string(&mut resp);
    if resp.contains("\"quit\"") {
        if let Ok(mut qstream) = TcpStream::connect_timeout(&addr, Duration::from_millis(800)) {
            let qreq = format!(
                "POST /api/internal/quit HTTP/1.1\r\nHost: {host_port}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            );
            let _ = qstream.write_all(qreq.as_bytes());
        }
    }
}

#[cfg(windows)]
fn apply_window_icon(window: &tao::window::Window) {
    use tao::platform::windows::WindowExtWindows;
    use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        LoadImageW, SendMessageW, ICON_BIG, ICON_SMALL, IMAGE_ICON, WM_SETICON,
    };

    unsafe {
        let hwnd = window.hwnd() as _;
        let hinst = GetModuleHandleW(std::ptr::null());
        let big = LoadImageW(hinst, 1 as *const u16, IMAGE_ICON, 32, 32, 0);
        if !big.is_null() {
            SendMessageW(hwnd, WM_SETICON, ICON_BIG as usize, big as isize);
        }
        let small = LoadImageW(hinst, 1 as *const u16, IMAGE_ICON, 16, 16, 0);
        if !small.is_null() {
            SendMessageW(hwnd, WM_SETICON, ICON_SMALL as usize, small as isize);
        }
    }
}

#[cfg(not(windows))]
fn apply_window_icon(_window: &tao::window::Window) {}

fn main() {
    let mut url = "http://127.0.0.1:8765".to_string();
    let args: Vec<String> = std::env::args().collect();
    let mut i = 1;
    while i < args.len() {
        if args[i] == "--url" && i + 1 < args.len() {
            url = args[i + 1].clone();
            i += 2;
        } else {
            i += 1;
        }
    }
    let host_port = extract_host_port(&url);

    let event_loop = EventLoop::new();
    let window = WindowBuilder::new()
        .with_title("Steam 倒余额助手")
        .with_inner_size(tao::dpi::LogicalSize::new(1360.0, 860.0))
        .with_min_inner_size(tao::dpi::LogicalSize::new(960.0, 640.0))
        .build(&event_loop)
        .expect("Failed to create WebView2 host window");
    apply_window_icon(&window);

    let _webview = WebViewBuilder::new()
        .with_url(&url)
        .with_background_color((13, 13, 15, 255))
        .with_new_window_req_handler(|target_url| {
            if !is_local_url(&target_url)
                && (target_url.starts_with("http://") || target_url.starts_with("https://"))
            {
                open_external_url(&target_url);
                return false;
            }
            true
        })
        .with_navigation_handler(|target_url| {
            if !is_local_url(&target_url)
                && (target_url.starts_with("http://") || target_url.starts_with("https://"))
            {
                open_external_url(&target_url);
                return false;
            }
            true
        })
        .build(&window)
        .expect("Failed to initialize WebView2");

    event_loop.run(move |event, _, control_flow| {
        *control_flow = ControlFlow::Wait;
        if let Event::WindowEvent {
            event: WindowEvent::CloseRequested,
            ..
        } = event
        {
            notify_close_action(&host_port);
            *control_flow = ControlFlow::Exit;
        }
    });
}
