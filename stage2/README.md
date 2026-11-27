# 第 2 步：league-core 只读接口（影子版，只在副本上验证，未上线）

代码：`../league-core`（Rust：axum、tokio、rusqlite bundled、rustls；musl 静态二进制 6.5 MB）。
- 构建：`cargo build --release`（Windows，用于开发和 dump）；`CARGO_ZIGBUILD_ZIG_PATH=<ziglang 里的 zig.exe> cargo zigbuild --release --target x86_64-unknown-linux-musl`（CJC 用）。
- 运行：`league-core serve --live dream_team.db --cache standings-v1.db --quotes sg26-quotes/latest.json --listen 127.0.0.1:6295 --cards http://astrbot:6190/cs-league/cards --major-assets <league-major 目录> --reads-assets <league-reads 目录>`

## 覆盖的接口（URL、状态码、错误文本、JSON 字段与原服务一致）
| 原服务 | 接口 |
|---|---|
| cs-league-major 6194 | `GET /cs-league/major/{gid}`（竞猜看板，含经理视角）、`/cs-league/static/major.{js,css}`；`POST`（下注）**不做**，影子版返回 405 |
| cs-league-reads 6193 | `opponent-availability/{gid}`、`event-players/{gid}`、`event-players/{gid}/{tid}?phase=`、`assets/{name}`、`health` |

新增行为：gzip；ETag/304（看板里有每次都变的 `now`，所以只对读接口有用）；长连接只读连接池，每次请求开一个读事务；`busy_timeout` 250 ms，库被锁时返回该请求上一次的有效结果（响应头 `X-League-Core-Stale`），没有缓存时返回 503。

## 复用了什么
- 早先的 Rust 版本（`CC Mate\...\cs-manager-rs`）：引用了 `py.rs` 的 `round_n`（CPython `round` 的逐位实现）。它的 emsim/emquick/pyrand 引擎和线上一致（`emsim` 核心与 `emquick` 完全相同，`match.py`/`emsim_adapter.py` 有少量改动），留给第 4 步。
- 业务层（csm-core/csm-web）没用：那是自带库、自带机器人的独立系统，基于 11/20 的快照；线上之后 `betting.py`、`tournaments.py`、`matches.py` 已改了几百到上千行，而且 6194/6193 这两个服务那时还不存在。

## 验证
1. 函数级，固定时钟（`tools/stage2_ref.py` 跑线上 Python 代码，`league-core dump` 跑 Rust，`tools/stage2_compare.py` 严格比较：类型严格区分 int/float/bool，浮点要求完全相等）：
   - 线上副本：569 份响应、717,464 个字段，**0 差异**
   - 边界副本（`tools/stage2_edge.py` 人为造出 open/closed/live/refund 盘口、行情重名和阶段不符、invited/unavailable、无评分和历史等级行）：569 份响应、592,475 个字段，**0 差异**
2. HTTP 级（`tools/s2http_run.sh`，CJC 上一个隔离的 Docker 网络；原版 Python 6194/6193 与 Rust 读同一份副本）：361 个请求，覆盖有效/无效/缺失/超长 token、有效/无效/非成员/超长经理会话、未知赛事、非法 phase、静态资源、health；状态码、正文、关键响应头 **0 差异**。
3. 实测：Rust 中位延迟 0.7 ms，P95 2.7–8.3 ms；内存 27–29 MB；看板 gzip 后 27 KB → 2.7 KB；库被排他锁住 3 秒时，Rust 0.25 秒返回缓存结果，Python 等满 3 秒。

## 没验证的
- 没有读过线上库，也没有和线上服务并跑（这需要你批准）。
- 对照用的是 00:48 的副本；之后线上代码如果有改动，要用当时的代码重新生成参考输出。
- 6190（AstrBot 里的 `league_web`/`gacha_web`，大部分网页接口）还没做。
- 下注（POST）、开户都没做（按交接约定，开户留给机器人）。
