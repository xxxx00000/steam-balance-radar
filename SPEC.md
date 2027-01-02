# Steam 倒余额助手 (Steam Balance Radar) — 业务规格与架构基线

本文档固化项目全部业务域、HTTP 接口契约、数据库结构、配置项、DAHC-V1 领域不变量与跨语言测试接缝，作为后续架构重构与界面重写的零回退基线。

## 1. 六大业务模块与 28 条 HTTP 接口

| 模块 | 页面 Tab | 接口 |
| :--- | :--- | :--- |
| 智能推荐 | `smart` | `GET /api/market/smart-picks` |
| 全部行情与核验 | `recommendations` + `detailModal` | `GET /api/market/recommendations`, `GET /api/market/items/{market_hash_name}`, `POST /api/market/items/{market_hash_name}/verify-steam` |
| 价格预警 | `alerts` | `GET /api/alerts/rules`, `POST /api/alerts/rules`, `PATCH /api/alerts/rules/{id}`, `DELETE /api/alerts/rules/{id}`, `GET /api/alerts/events`, `POST /api/alerts/events/read-all`, `POST /api/alerts/evaluate` |
| 冷却账本 | `holdings` + `sellModal` + `editHoldingModal` | `GET /api/holdings`, `POST /api/holdings`, `PATCH /api/holdings/{id}`, `POST /api/holdings/{id}/sell`, `DELETE /api/holdings/{id}` |
| 算法验证 | `backtest` | `GET /api/backtest/cases`, `POST /api/backtest/cases`, `POST /api/backtest/cases/capture-top`, `POST /api/backtest/cases/settle-due`, `POST /api/backtest/cases/{id}/settle`, `DELETE /api/backtest/cases/{id}`, `POST /api/backtest/historical`, `POST /api/backtest/enrich-history` |
| 偏好设置与桌面宿主 | `settings` + 系统托盘 | `GET /api/settings`, `PUT /api/settings`, `POST /api/settings/test-provider`, `POST /api/settings/bind-csqaq-ip`, `POST /api/settings/sync`, `GET /api/health`, `GET /api/internal/close-action`, `POST /api/internal/show-window`, `POST /api/internal/quit` |

## 2. 数据库表结构（9 张表，严格幂等向前兼容）

1. `items` — 饰品元数据、多平台 ID 与 `history_90d_fetched_at`
2. `price_snapshots` — 实时挂单/求购、深度、24h 真实成交量 `steam_turnover_24h`、7 日均价 `*_avg_7d` 与分源时间戳
3. `history_candles` — 多平台每日 OHLC 历史 K 线（`steam_price`, `steam_high`, `steam_low`, `uuyp_price`, `eco_price`, `buff_price`, `c5_price`）
4. `alert_rules` — 价格/折数预警规则
5. `alert_events` — 预警触发历史与已读状态
6. `holdings` — T+7 冷却持仓账本与结单实得记录
7. `settings` — 22 项系统与游标配置键值表
8. `csqaq_id_cache` — CSQAQ `good_id` ↔ `market_hash_name` 本地映射缓存
9. `test_cases` — 7 日跟踪实盘验证案例

## 3. 配置项（22 项，全量保留）

- 数据源与密钥：`provider_mode`（`demo`/`csqaq`/`steamdt`/`hybrid`）、`csqaq_token`（接口脱敏）、`steamdt_api_key`（接口脱敏）、`steam_verify_enabled`、`webhook_url`
- 同步与补库：`poll_interval_minutes`、`catalog_target_items`、`sync_batch_size`、`csqaq_page_cursor`、`steamdt_batch_cursor`、`last_synced_page`、`total_sync_pages`、`history_auto_enrich`、`history_target_items`
- 桌面与运行态：`auto_start`、`minimize_to_tray`、`last_sync_at`、`last_sync_status`、`last_sync_message`、`last_history_enrich_at`、`last_history_enrich_msg`、`macro_market_json`、`csqaq_ip_status`

## 4. DAHC-V1 领域不变量

1. **Steam 精确分币手续费**：`calc_steam_net_proceeds` 与 `calc_knife_ratio` 保持 Python / Rust 100% 字节级一致。
2. **结构毒瘤硬拦截**：纪念品、战痕/破损、印花/涂鸦/布章/非胶囊胸章、暗金音乐盒、印花/签名胶囊、涂鸦箱、高价慢周转武器箱（买入 `>¥80` 或 Steam `>¥120`）、低价分币税损耗（非容器 `<¥8`）。
3. **混合源时间戳窗口**：SteamDT 覆盖保护窗口 `<= 0.25d`（6h）；有时间戳的 C5 报价有效窗口 `<= 36h`（`c5_sell_num` 仅在无时间戳的纯 CSQAQ 行清零）；同包 CSQAQ 求购价直接认可。
4. **双锚分离定价**：当同时拥有真实 `steam_avg_7d` 与独立 14 日 OHLC `steam_low` 时，`exec_sell_price` 不被低价求购单 `raw_clearing` 砸穿；`ratio_buy`（求购秒出折）保持独立计算。
5. **来源感知连续性**：SteamDT 近期 K 线严格要求 `13/14` 天连续且近 3 日无断档；旧 CSQAQ 稀疏 K 线对深盘饰品（`tp_depth >= 180` 且 `steam_sell_num >= 40`）容错放宽至 `8/14`。
6. **波动率聚焦近 14 日**：`cv_30d > 0.085` 仅在 `cv_14d > 0.05` 时触发 `高波动风险`；14 日锯齿振幅 `>15%` 需同时满足单日跳变 `>=11%` 或 `cv_14d > 0.055`。
7. **安全轨道区分**：`safe`（`S/A`）、`fast`（`S` 或 `DOI <= 6` 的 `A`）、`cheap`（`S/A/B`）、`instant`（按 `ratio_buy` 筛选且 `tp_depth >= 100`）；`near_miss_picks` 永不混入高风险标的。
8. **安全边界**：绝不暴露明文 API Token/Key/Webhook；绝不向 Git 提交 `data/`、`*.db*`、`*.log`、`*.exe`、`target/`。

## 5. 五大测试接缝（Seams）

1. **跨语言定价与风控契约接缝**：`tests/fixtures/dahc_contract_cases.json`（Python `pytest` + Rust `cargo test` 双端共享执行）
2. **时点回测引擎接缝**：纯内存 `backtest_engine`（零 SQLite 依赖，防止前视泄漏与盈亏统计偏差）
3. **存储仓储接缝**：`storage/*` 对临时 SQLite 文件（幂等迁移、6h 窗口、CRUD）
4. **编排与外部适配器接缝**：`orchestrator/*` 注入模拟适配器（`401` 重绑、频控降级、滚页防死循环）
5. **HTTP API 与双主题浏览器接缝**：FastAPI `TestClient` + Rust 无头冒烟 + 本地浏览器 6 视图浅/深双主题核验
