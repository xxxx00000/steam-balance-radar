#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod api;
mod autostart;
mod backtest;
mod catalog;
mod config;
mod db;
mod domain;
mod storage;
mod notifier;
mod providers;
mod scheduler;
mod scoring;
mod static_assets;
mod steam_fee;
mod tray;
mod ui_host;

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::sync::Arc;
use std::time::Duration;

fn check_existing_instance(port: u16, show_window: bool) -> bool {
    let addr: SocketAddr = format!("{}:{port}", config::HOST).parse().unwrap();
    let Ok(mut s) = TcpStream::connect_timeout(&addr, Duration::from_millis(350)) else {
        return false;
    };
    let _ = s.set_read_timeout(Some(Duration::from_millis(500)));
    let req = format!("GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    if s.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = String::new();
    let _ = s.read_to_string(&mut buf);
    if !buf.contains("200 OK") {
        return false;
    }
    if show_window {
        if let Ok(mut ws) = TcpStream::connect_timeout(&addr, Duration::from_millis(500)) {
            let wreq = format!("POST /api/internal/show-window HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
            let _ = ws.write_all(wreq.as_bytes());
        }
    }
    true
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let start_minimized = args.iter().any(|a| a == "--minimized");
    let headless = args.iter().any(|a| a == "--headless");
    let port = config::get_port();
    let url = format!("http://{}:{port}", config::HOST);

    if !headless && check_existing_instance(port, !start_minimized) {
        config::log_line("Existing instance detected; forwarded show-window and exited.");
        return;
    }

    config::log_line(&format!(
        "=== Rust V3 Launcher starting (port={port}, minimized={start_minimized}, headless={headless}) ==="
    ));

    if let Err(e) = db::init_db() {
        config::log_line(&format!("DB init error: {e}"));
    }
    providers::ensure_seeded_demo();

    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .thread_stack_size(2 * 1024 * 1024)
        .enable_all()
        .build()
        .expect("Failed to create tokio runtime");

    let rt_handle = rt.handle().clone();
    let sched = scheduler::AppScheduler::new();
    let ui = Arc::new(ui_host::UiLauncher::new(url.clone()));

    rt.block_on(async {
        let addr: SocketAddr = format!("{}:{port}", config::HOST).parse().unwrap();
        let listener = match tokio::net::TcpListener::bind(addr).await {
            Ok(l) => l,
            Err(e) => {
                config::log_line(&format!("Bind failed on {addr}: {e}"));
                return;
            }
        };

        sched.start_background_tasks();
        if !headless {
            tray::imp::spawn_tray_thread(Arc::clone(&sched), Arc::clone(&ui), rt_handle);
            if !start_minimized {
                ui.open_or_focus();
            }
        }
        config::trim_working_set();

        let state = api::AppState {
            sched: Arc::clone(&sched),
            ui: Arc::clone(&ui),
        };
        let app = api::build_router(state);
        let q_sched = Arc::clone(&sched);
        let _ = axum::serve(listener, app)
            .with_graceful_shutdown(async move {
                q_sched.quit_notify.notified().await;
            })
            .await;
    });

    ui.close_child();
    config::log_line("=== Rust V3 Launcher exited ===");
}
