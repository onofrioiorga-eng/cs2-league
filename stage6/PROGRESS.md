# 全量迁移进度（只在副本上，未接线上流量）

| 块 | 代码 | 对账 | 结果 |
|---|---|---|---|
| CPython `random.Random` 兼容层 | league-core/src/pyrandom.rs，`league-core pyrandom-check` | tools/pyrandom_vectors.py 在 AstrBot 镜像（CPython 3.12.16）生成 4000 组种子 / 276,350 次调用 | 0 不一致 |
| 杯赛竞猜看板 `GET betting/{gid}` | src/tbets.rs，`league-core betting-view` | tools/t7_betview.py：今晚赛程每拍对比（单败、双败小组） | 90,582 视图 / 13,860 盘口 / 546 注单，0 差异；三天窗口（瑞士轮、预选赛）在跑：runs/t10 |
| 卡牌目录评级（build_grades + card_overrides.init + mod 星级） | src/catalog.rs，`league-core catalog-dump` | tools/catalog_ref.py（AstrBot 启动顺序）+ catalog_cmp.py（类型与浮点逐位）；catalog_fuzz.py 合成修订 | 线上副本 616 卡 / 83 条修订 0 差异；20 组合成修订（每组约 124 条，含传说、教练、未知 id、非法位置）全部 0 差异 |
| 图鉴 `GET /cs-league/cards` | catalog.rs card_list，`league-core cards-view`；中文常量由 tools/gen_catalog_consts.py 从插件模块生成（catalog_consts.rs） | tools/t11_cards.py：插件自己的 6190（start_web）返回的响应 vs Rust，json_cmp.py 逐字段（含类型） | 线上修订 + 3 组合成修订（含教练卡修订），每次约 1.2 万字段，0 差异 |
| 选手资料 `GET /cs-league/card/{pid}` | catalog.rs card_details（mod 资料、百分位、角色平均、雷达、旧版评级、修订明细），`league-core card-views` | tools/t11_card.py：616 张卡逐个请求 | 同上 4 组，每次约 4.6 万字段，0 差异 |

注意：6190 这类测试要用 `LR_OVERRIDES=0`，由 start_web 自己做唯一一次 card_overrides.init（与线上相同）；restart_common 预先 init 会让“修订前基线”变成已修订的值（第一次对比出现 49 处差异即此原因，已查明，Rust 侧与线上行为一致）。

## 下一步
- 价格历史 price/{gid}/{pid}、选手搜索 players/search|detail、个人页 profile/ledger/messages、比赛视图列表模式 match/{gid}/view、主页数据 api/{gid}。
- 已知差别：照片 ?v= 版本号 Python 在启动时固定，Rust 取当前文件；只有在不重启的情况下替换照片文件时才会不同。

## v2（单一写入者）C 部分：6190 通道（2026-11-26 20:30，只在副本上）
- league-core `web` 子命令（src/web.rs）：接收全部 6190 请求，交给 `_web` 工作进程池（league_worker.op_web）；工作进程把插件自己的 6190 应用建在内存里（start_web 不开端口，修订只 init 一次），用 make_mocked_request + app._handle 分派；会话模式，插件的 BEGIN/COMMIT 落在 league-core 的连接上。FileResponse 由工作进程按 aiohttp 规则给 ETag/Last-Modified/304；未捕获异常按 aiohttp 转 500；请求体超过 client_max_size → 413；gacha_web.ANNOUNCE 每个请求后转进 league_core_outbox；X-Forwarded-For 与 remote 透传。
- 桥接补齐：游标 `description`（Rust 返回列名）、`row_factory = sqlite3.Row`（_Row，按名/下标，非会话连接在块结束时复原）。
- 对照（tools/t13_web.py，同一副本两份：插件 6190 vs league-core web，31 个读写请求）：30 个状态码/响应头/响应体一致；1 个（gacha/state）不同，原因是 GET 里用 SystemRandom 自动选教练（需 A 的固定随机注入）。逐表比较 103 张表：只有随机选教练三张表与墙钟时间两张表不同；防小号 IP 哈希一致。
- 已知待办：插件各 store 构造函数里的启动迁移（例如青训队自动补教练首发）今天由 AstrBot 每次启动执行；新路径下要由 league-core 启动时执行一次。

## 合并 B（QQ 指令通道，2026-11-26 21:00）
- 工作进程：B 的 patches/worker-qq.on-a2bb374e.diff 原样打上（结果与 B 的 league-core-rebased/worker 逐字节相同，md5 87d6a7be…；新增 qq_fake.py、lr_det.py，后者只在 LR_DET=1 时加载）。
- league-core：`web` 模式增加 `POST /qq/command`（src/web.rs QqPool：独立的 `_qq` 工作进程、按顺序执行、BEGIN IMMEDIATE → qq_command(tx=outer) → COMMIT，出错 ROLLBACK 并返回 503），每秒写 league-core-qq-alive。
- 对账（runs/q14：B 的 105 条语料，原路径 orig_driver vs 真实 /qq/command）：回复 105/105 一致（13 张图片 sha256 一致），数据库 104/104 张表一致（本次写到 31 张表），完整性 ok，日志 0 报错；每条指令耗时 p50 27 ms、p95 556 ms、最大 5.1 s（启动后第一条 #战绩）。
- B 指出的管理员名单问题已核实并修复：工作进程读 LEAGUE_CORE_CMD_CONFIG（部署时挂一份只含 admins_id 的副本，不挂含密钥的 cmd_config.json 原件）。runs/q15：不设时 /me admin=False、小号面板 403；设了 admin=True、200。之前的 t13 对照两边插件都挂在 /plugins，同样读不到名单，所以没发现。
- 决定：QQ 指令用 outer 模式（去重认领与指令写入同一事务、出错整体回滚）；渲染在事务里，一般 30 ms、画图 0.2–0.35 s，可接受；启动后的 5 s 首条在部署时用预热避开（待做）。
- 打补丁后的工作进程重跑（runs/s10-*，stage10/lc）：stage3 七组（rust、serve、outage、workerkill、serve-kill 实杀 2 次、both、handover）全部与 Python 基线 225f0498f7cf 一致；t5 杯赛同步组 `t5_compare --exact` 与 Python 原版连时间戳完全一致，rust.log 0 警告。

## AstrBot 侧转发层（2026-11-26 21:20）
- stage9/plugin/league_proxy.py + league_web.py 一处改动（中间件顺序：web_stats → league_proxy → headers）：league-core-web-alive 5 秒内更新过就经 unix socket（状态目录 league-core-web.sock）原样转发，带 X-League-Core-Remote；心跳过期或连不上就本地处理。league-core 侧 `--listen unix:PATH`，同时写 league-core-web-alive 和 league-core-qq-alive（B 的适配层读后者）。
- 工作进程设置 LEAGUE_CORE_IN_WORKER=1：插件代码在 league-core 里运行时不再转发（否则会转发给自己），也不重复计访问统计。
- 端到端（runs/t16：插件原 6190 vs 打补丁的 6190→league-core，31 个读写请求）：30 个一致；唯一差异仍是 gacha/state 的 SystemRandom 选教练。

## 用 A 的回放工具做全量对比（2026-11-26 21:30–22:13，~/league-rework-test/parA）
- 接入：league-core `web --replay`（测试开关：写连接装步骤标记触发器、/__lc/tick 用 league-core 自己的推进循环/杯赛循环跑一次）＋ tools/parA/newpath_ctl.py（A 的控制协议；QQ 用 AstrBot 自己的注册表和 RegexFilter 选处理函数，每个处理函数一次 /qq/command）。
- 第一轮发现并修复：模拟请求丢了请求体（can_read_body 恒为 False，写请求走了错误分支：多分解 4 份）；修订变化后重建 store 用了已应用修订的 mod 缓存（基线与分档线错，部分卡等级变化）——**这一处已上线的 league-core-loop / tourney 工作进程也有（ensure_store），目前没触发（最近修订 11-23，早于容器启动），下一次审批会触发**；静态文件 Last-Modified 取整与 Accept-Ranges。
- 第二轮：网页写请求改成整请求一个事务（outer，插件事务用 savepoint 复刻）。
- 结果：新路径 nA vs 旧路径 oA：响应 384/384 一致；全库只差 league_core_outbox（1 行，即旧路径 ANNOUNCE 那条播报，announce 步骤响应一致）、sqlite_sequence、cs_match_replays 6 行 rowid 错开 1（内容相同）；不变量通过。强杀 kn1（3 次）、kn3/kn4（处理中各 8 次）全库与 nA 0 差异、部分提交 0 次（旧路径 k3 的 S0141 多连抽问题在新路径消失）；响应除 Date 头外 0 差异。并发 nC（8 线程 90 秒 2.28 万请求）不变量通过、无重复。
- 生产形态：打补丁的插件在 A 的旧路径服务（真实 AstrBot 注册表与分派）下：开关全关 pOff vs oA 全库/响应 0 差异；开关全开 pOn（经 unix socket 转给 league-core）响应 383/384（S0379 announce：播报改走发件箱）、全库只差发件箱 1 行、新表 league_core_qq_requests；不变量通过。
- 最新工作进程重跑：stage3 rust / serve-kill / workerkill 与基线一致；t5 同步组与 Python 原版连时间戳一致。
- 上线方案：deploy6/PLAN.md。

## 2026-11-27 05:20 起：用户要求停止测试、继续开发（以下全部**没有测试过**）
- 测试已停：CJC 上没有在跑的测试容器；测试目录数据库副本已清理（42 GB → 2.2 GB，保留 base、base10）。
- 后台任务收敛（worker `job` 请求 + league-core 调度线程，开关 league-core-jobs-enable，心跳 league-core-jobs-alive）：payroll（5 分钟）、trade_digest（1 分钟，播报进发件箱）、academy_notices（15 秒，转进发件箱）、member_sync（15 分钟/失败 30 秒，成员列表经适配层）、vac（启动 3 分钟后、每 6 小时，独立工作进程，大模型经适配层）、outbox_render（3 秒，带图播报由 league-core 预渲染成 PNG，发件箱新增 image 列）。AstrBot 对应的 5 个循环在 league-core 心跳 75 秒内更新过时让位。
- 适配层能力接口 astrbot_capabilities.py：AstrBot 在状态目录开 astrbot-adapter.sock，提供 /llm、/groups、/members；不连库。
- 启动迁移：worker `startup`（按 AstrBot 的顺序构造各 store，TeamStore.connect 改走 league-core），`league-core web` 启动时先执行一次。
- 进程合并：`league-core all` = BO3 推进线程 + 杯赛线程 + web（6190、QQ、后台任务）主线程，一个进程、一份代码；SIGTERM 后各自完成当前一拍再退出。
- 发件箱接口（给薄适配层）：GET /outbox/pending、POST /outbox/done。
- **安全修复**：转发层原先在路由之前转发任何路径，外网可经 6190 调到 league-core 的内部接口（/qq/command、/outbox/*）。现在转发层只转 /cs-league/，league-core 的内部接口拒绝带 X-League-Core-Remote 头（经转发的请求一律带）的请求。
- **更正**：B 的适配层连 league-core-qq.sock，league-core 实际监听 league-core-web.sock；之前“生产形态开关全开”（pOn）里 QQ 指令其实是连接失败后在本地回退执行的，那组只验证了 6190 转发和 QQ 本地回退，没有验证 QQ 经真实 AstrBot 转到 league-core。socket 名已改正，未重测。
- 薄适配层草稿：stage10/thin/（main.py 145 行 + league_qq_bridge.py + astrbot_capabilities.py），不构造 store、不连库、没有回退；最终形态，等各批稳定后再替换。
- 未开始：Major（6194）与读服务（6193）并入 league-core（需与负责它的会话协调）。
