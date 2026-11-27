# 全量迁移到 Rust：清单与路线（2026-11-26，待用户审阅后再开工大块迁移）

目标（用户原话）：“继续 我要整个项目用rust”。规则、结算、杯赛、竞猜、网页读写接口、经济、抽卡、市场、训练等业务全部搬进 league-core，Python 最后只留下无法避免的部分。

## 0. 现状
- 已经是 Rust 的部分：3D 回合引擎（线上 runner，close35 / coach-seven）、BO3 推进循环和杯赛推进循环的调度、事务和心跳（league-core，业务代码仍在 Python 工作进程里跑）、Major 看板和读服务的影子（6295，只读，没有接流量）、杯赛竞猜看板 `GET betting/{gid}` 的读路径（已对账，没有接流量）。
- 插件规模：Python 75 个文件，27,000 行，约 1.1 MB（代码很密，按字节更能反映工作量）；网页前端 JS 6,900 行。

## 1. 按板块的清单
“账”= 会写钱包、流水、库存、注单、奖金。“内存”= 依赖 AstrBot 进程里的状态。

| 板块 | 主要文件（行 / KB） | 账 | 依赖内存 | 迁移办法 |
|---|---|---|---|---|
| A 规则与状态转移（BO3） | matches.py 1322/93K, map_rules, equipment, duels, team_style, match_insights, reserves | 结算写账 | 卡牌目录 by_id、管理员修订 | 状态机逐函数移植；引擎调用直连 Rust runner；修订见 §3 |
| B 引擎适配与旧引擎 | emsim_adapter 732/35K, smart_coach 537, observation 459, coach/seven_map_coach, emquick 2.6k 行, match_engine v1/v3/v4, manager_engine, native_engine；emsim 包 6k 行 | 否 | 战术目录缓存（只读） | runner 已是 Rust，移植编排层（回合拼装、事件压缩、回放帧）；emquick 移植；旧引擎只为旧比赛的回放视图所需部分移植（统计/摘要），模拟部分归档 |
| C 结算与经济 | economy.py 190, league.py 中工资/资金/流水（settle_salaries, _pay_salary, _funds, _account…）, departures, manager_activity | 是 | 无 | 写路径，单独一块，回放对账 |
| D 杯赛 | tournaments.py 1626/96K, tourney_vrs, tourney3d 358, daily_fixtures, tourney_worker | 奖金、积分、工资资格 | VRS 缓存（可重建） | 赛制/配对已部分移植（竞猜看板）；开赛/发布/发奖逐函数移植 |
| E 竞猜 | betting.py 350 | 是（下注、结算） | 无 | 看板已完成；下注和结算随 D 的发布事务一起搬 |
| F 市场 | league.py 挂牌/出价/求购/还价（fill_want, manage_listings, _settle_offer…约 25K）, trade_digest | 是 | 转会日报走 ANNOUNCE | 写路径，单独一块 |
| G 抽卡与阵容 | league.py draw/tradeup/decompose/snapshot（约 20K）, gacha_web 363, dream_team 192, card_swaps 237 | 是 | 稀有抽卡播报走 ANNOUNCE；抽卡池 drawable | 写路径；播报改走发件箱 |
| H 训练/教练/青训 | player_training 356, coaches 203, academy 349 | 训练点、青训账 | 冻结的训练上限（启动时读） | 写路径；上限改为从库读 |
| I 反作弊 | anti_alt 300, vac 277 | 冻结影响交易 | main.py 的 self.lock 串行冻结与交易 | §3 锁的处理 |
| J 卡牌目录与修订 | card_overrides 504, card_versions, card_origins, mod_ratings, mod_players, bios, world_teams, teams, player_photos | 否（审批不写账） | **核心内存状态**：by_id、评级、`_refresh` | §3：目录由 Rust 从 players.json + mod 数据 + 修订表构建，版本号存库 |
| K 图片渲染 | team_card 666, tourney_card 653, radar 404, player_radar 203（PIL + 字体） | 否 | 头像缓存 | §5 单独评估 |
| L 网页读接口 | league_web.py 986/61K（board_json, match view, profile, ledger, market 视图…）, league_read_bridge, inbox, discussion | 否（me 会记设备） | 卡牌目录、限流 | 逐接口移植，逐字段影子对比 |
| M 网页写接口 | league_web/gacha_web 的 POST（比赛操作、下注、市场、抽卡、阵容、讨论、审批、冻结、报名） | 是 | 同 F/G/I/J | 随对应业务板块一起搬，一次一块 |
| N QQ 指令处理 | main.py 708/34K（10 个入口，command_group 11K 等）, league.py 的 *_text 文本输出 | 部分 | AstrBot 事件、发送 | 指令解析与回复文本移到 Rust；AstrBot 里留薄适配层（§4） |
| O 后台定时任务 | main.py 8 个任务：成员同步、比赛推进、工资、杯赛、VAC、转会日报、青训公告、发件箱 | 工资写账 | 发送依赖 AstrBot | 推进/杯赛已在 league-core；工资、VAC、日报、拆队搬进 league-core 定时器；发送统一走发件箱 |

## 2. 顺序与理由
1. **防护（马上可做，见 §6）**：避免今天掉登录这类“多份代码各自加载”的问题在过渡期再出现。
2. **基础纯函数**：CPython 兼容层（`random.Random` 的 MT19937 与 choice/sample/shuffle/randrange 逐位复刻、`round`、json 浮点格式、display_text）、卡牌目录构建（J 的只读部分）、赛制与配对（D 的纯函数部分）。理由：后面所有板块都依赖它们，而且不写账、可以穷举对账。
3. **读接口（L）**：按访问量排序（先加 6190 访问统计，需批准）。比赛视图、主页数据、个人页、市场视图。理由：不写账，切流量可灰度，出错只影响显示。
4. **推进路径的业务代码（A、B、D、E 的结算）**：从 Python 工作进程搬进 Rust。理由：调度和事务已经在 Rust，只剩业务函数；对账框架（stage3 的 7 组、t5/t6 固定种子彩排）现成。
5. **写路径，一次一块，按风险从低到高**：讨论/已读/报名 → 竞猜下注 → 训练 → 青训 → 卡牌修订审批（J 的写部分）→ 市场（F）→ 抽卡（G）→ 工资与经济（C）→ 反作弊冻结（I）。
6. **QQ 指令与后台任务（N、O）**：文本回复逐字对账。
7. **图片渲染（K）**：最后做，见 §5。

## 3. 之前“写接口留在 Python”的理由，现在的解决办法
- **评级刷新（管理员修订审批后 `_refresh` 改 AstrBot 内存）**：以数据库为唯一来源。修订表加一个版本号（审批时同一事务里递增）；Rust 的卡牌目录每次读前检查版本号，变了就重建。过渡期 AstrBot 和 league-core 都按这个版本号刷新，两边看到的目录始终一致。全部迁完后只剩 Rust 一份目录。
- **抽卡等群播报（`gacha_web.ANNOUNCE` 内存队列）**：全部改写入 `league_core_outbox`（杯赛已经在用），由适配层按 id 顺序发送、标记已投递；和写账在同一事务里写入，不会丢、不会重复。
- **`main.py` 的 `self.lock`（交易、梦之队、冻结互斥）**：跨进程用数据库写锁（`BEGIN IMMEDIATE`）代替。先逐一核对被锁保护的代码段是否都在一个事务内，不在的先改成单事务，并在 Python 侧上线、对账；之后再搬。Rust 内部再按群加互斥。
- **限流计数**：全部在 Rust 一个进程里；过渡期两边各算各的，阈值减半。
- **抽卡/市场的随机数（`secrets.SystemRandom`）**：线上仍用系统随机；对账时两边注入同一个固定种子的 `random.Random`（函数已有 `rng` 参数），Rust 侧逐位复刻 CPython 的随机算法。

## 4. 必须留在 Python 的部分，以及连它也不要的方案
- **AstrBot 不能去掉**：它上面还有 7 个别的插件（hltv、生图、表情包、seedance 等）和大模型聊天，联赛只是其中一个。所以最少要留一个**薄适配层插件**（预计 100–200 行）：把群消息里的联赛指令转给 league-core（本机 HTTP），把回复和发件箱里的播报发回群里；不含任何业务逻辑、不连库。
- **连这层也不要**：Rust 直接连 QQ 协议端（snowluma，OneBot v11），自己收发消息。代价：
  - 要确认 snowluma 能否同时连两个客户端（AstrBot 和 league-core），不能的话就要把 AstrBot 的其他插件也处理掉；
  - 要自己实现指令路由、管理员名单、图片/@/引用等消息段和重连；
  - 两个客户端都会收到所有消息，要避免重复回复；
  - 预计 1,500–2,500 行 Rust，外加一轮完整的指令回归。收益是联赛不再受 AstrBot 重启影响。建议等其余部分迁完再定。
- **网页前端 JS** 运行在浏览器里，不属于“Python 代码”，保持原样（改成 WASM 没有收益）。

## 5. 图片渲染单独评估
- 现状：PIL 画战报图、阵容卡、雷达图（约 1,900 行，加两套字体）。
- Rust 方案：`tiny-skia` 画图 + `cosmic-text`/`fontdue` 排版，或用 SVG 模板 + `resvg`。
- **无法做到逐像素一致**（字体光栅化、抗锯齿算法不同），对账标准只能改为：布局模型（每个元素的位置、尺寸、文字、颜色）逐字段一致，再加上像素感知差异低于阈值，最后人工看图验收。
- 工作量约等于其余任意一个大板块；风险只在外观，不涉及账目。也可以选择：图片渲染作为“无法避免的 Python”暂时留在适配层，等其余部分完成再做。

## 6. 掉登录暴露的问题：多份代码各自加载
- 现状：加载插件 Python 代码的进程有 AstrBot、cs-league-major（6194）、league-core 的两个循环（工作进程）。插件更新后，只有重启或 `league-core-reload` 才会换代码；cs-league-major 11-24 起没重启，于是用旧的登录校验踢掉了所有人。
- **过渡期防护**（建议，需批准）：
  1. 只读巡检：在现有的 5 分钟对比定时器里加一项，比较每个依赖插件代码的服务的启动时间和插件 .py 的最新修改时间，服务更早就在日志里告警（league-core 的工作进程同理，用 `league-core-reload` 时间）。不改任何服务。
  2. 发布流程：插件代码更新后，必须一起重启 cs-league-major、`touch league-core-reload`、重启 league-core-tourney（转给负责发布脚本的会话）。
- **全部迁完后**：只有 league-core 一个进程持有业务代码；AstrBot 里的适配层不含业务；Major 和读服务并入 league-core（影子已经具备），不再存在多份代码。

## 7. 对账标准（每块都一样）
- 固定种子：杯赛种子（tools/detseed）、`rng` 参数注入的随机数。
- 读接口：逐字段影子对比，**经过真实的登录校验**（今天的教训：之前的经理视角对比绕过了 `_auth`）。
- 写路径：在副本上回放同一组请求（Python 原版 vs Rust），所有表逐行比较、金额逐位一致；包含中途强杀、两个写者并发、AstrBot 停机。
- 每块单独上线、单独可回滚；上线前汇报，等用户本人在本会话批准。

## 8. 已经可以先做的小块（纯函数，不碰线上）
- CPython `random.Random` 兼容层（MT19937、`random()`、`randrange/randint`、`choice`、`shuffle`、`sample`、`choices`、`uniform`、`getrandbits`），对 CPython 做百万级向量对比。
- 卡牌目录构建（players.json + mod 评级 + 修订表），与 AstrBot 启动后的 by_id 逐字段对比。
- 剩余赛制函数（瑞士轮、每日瑞士轮、预选赛）的固定种子对账（竞猜看板目前只覆盖了单败和双败小组）。
