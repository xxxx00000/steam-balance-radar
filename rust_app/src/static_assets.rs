use axum::{
    http::header,
    response::{IntoResponse, Response},
    routing::get,
    Router,
};

fn asset_resp(content_type: &'static str, body: &'static [u8]) -> Response {
    (
        [
            (header::CONTENT_TYPE, content_type),
            (header::CACHE_CONTROL, "no-store"),
        ],
        body,
    )
        .into_response()
}

pub fn static_router<S: Clone + Send + Sync + 'static>() -> Router<S> {
    Router::new()
        .route("/", get(|| async { asset_resp("text/html; charset=utf-8", include_bytes!("../../app/static/index.html")) }))
        .route("/static/assets/app_icon.ico", get(|| async { asset_resp("image/x-icon", include_bytes!("../../app/static/assets/app_icon.ico")) }))
        .route("/static/assets/app_icon.png", get(|| async { asset_resp("image/png", include_bytes!("../../app/static/assets/app_icon.png")) }))
        // CSS
        .route("/static/css/tokens.css", get(|| async { asset_resp("text/css; charset=utf-8", include_bytes!("../../app/static/css/tokens.css")) }))
        .route("/static/css/base.css", get(|| async { asset_resp("text/css; charset=utf-8", include_bytes!("../../app/static/css/base.css")) }))
        .route("/static/css/layout.css", get(|| async { asset_resp("text/css; charset=utf-8", include_bytes!("../../app/static/css/layout.css")) }))
        .route("/static/css/components.css", get(|| async { asset_resp("text/css; charset=utf-8", include_bytes!("../../app/static/css/components.css")) }))
        // JS core
        .route("/static/js/main.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/main.js")) }))
        .route("/static/js/core/store.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/core/store.js")) }))
        .route("/static/js/core/api.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/core/api.js")) }))
        .route("/static/js/core/router.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/core/router.js")) }))
        .route("/static/js/core/theme.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/core/theme.js")) }))
        .route("/static/js/core/format.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/core/format.js")) }))
        // JS components
        .route("/static/js/components/icons.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/components/icons.js")) }))
        .route("/static/js/components/toast.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/components/toast.js")) }))
        .route("/static/js/components/modal.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/components/modal.js")) }))
        .route("/static/js/components/chart.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/components/chart.js")) }))
        // JS views
        .route("/static/js/views/smart.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/views/smart.js")) }))
        .route("/static/js/views/market.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/views/market.js")) }))
        .route("/static/js/views/alerts.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/views/alerts.js")) }))
        .route("/static/js/views/holdings.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/views/holdings.js")) }))
        .route("/static/js/views/backtest.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/views/backtest.js")) }))
        .route("/static/js/views/settings.js", get(|| async { asset_resp("application/javascript; charset=utf-8", include_bytes!("../../app/static/js/views/settings.js")) }))
}
