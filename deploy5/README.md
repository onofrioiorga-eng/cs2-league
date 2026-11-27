# 第 5 步上线记录：杯赛推进 → league-core（2026-11-26 12:46，用户批准“1.批准上线”）

## 上线前
- 线上插件 74 个 .py 与 A 版本逐个 md5 一致；没有进行中的杯赛，下一场 18:30。
- 固定种子彩排（今晚真实赛程 44 场：青训杯、公开杯、挑战赛、精英杯，546 张注单）：Python 原版 vs Rust，103 张表中 98 张完全一致，另外 5 张只有墙钟时间列不同（cs_bets/league_ledger.created 各 546 行即注单，cs_matches.updated，league_messages.created，sqlite_sequence 多一行发件箱）；92 条播报完全一致；完整性 ok；rust.log 0 警告。
  - 第一轮彩排没固定种子（tournaments.py:884 secrets.token_hex(16)），两组打的不是同一批比赛，结论作废。测试用 tools/detseed/sitecustomize.py 固定种子（只在测试里）。

## 线上改动
- 备份：/opt/qq-bot/backups-claude/20261126-124633-league-core-stage5/{main.py,maintenance.py}
- 插件：main.py、maintenance.py 换成 stage5 版本，新增 league_outbox.py；AstrBot 重启 1 次（12:46:59）。
- 新文件：/opt/league-core/s5/league-core（md5 0d9bdec7…，即彩排所用版本，不含 worker.rs 写法修复）、/opt/league-core/s5/worker/league_worker.py（md5 deadf897…）。league-core-loop / league-core-shadow 的文件未动。
- 新容器 league-core-tourney（deploy5/start-tourney.sh）：--init --restart unless-stopped --read-only --network none --cpus 16。
- 上线后：AstrBot 首次检查（12:47:21）即“赛事推进由 league-core 负责”，没有两个推进者同时运行的窗口；BO3 循环随 AstrBot 重启暂停 4.7 秒后恢复（当时 0 场进行中）。

## 回滚
1. 只停杯赛推进：`docker stop league-core-tourney`，AstrBot 75 秒内自动接手，发件箱里没发完的行仍由 AstrBot 发送。
2. 完全回滚：再 `docker rm league-core-tourney`，把备份目录里的 main.py、maintenance.py 放回插件目录，删掉 league_outbox.py，`docker restart -t 25 qq-bot-astrbot-1`。发件箱表留着无影响。

## 待做
- 今晚第一场杯赛结束后：只读核对竞猜结算（t5_bets 的 6 项，按 tid），并确认发件箱每行都已投递。

# worker.rs 写法修复 → league-core-loop（2026-11-26 13:22，用户在本会话确认“确认上线”）
- 补丁：另一个会话的 worker-send-line.diff（先序列化再一次写出）；副本上 stage3 的 7 组 + serve 3 组 + 线上工作进程 2 组对账全部与 Python 基线一致。
- 新二进制单独放在 /opt/league-core/bin/league-core-loop（md5 fbbfe0eb…，含未启用的竞猜看板代码）；/opt/league-core/bin/league-core（eb66fa2a…，影子服务在用）没动。
- 脚本 /opt/league-core/loopswap.sh：等到没有 20 秒内到期的操作倒计时（等了 1 秒），停旧容器、改名为 league-core-loop-old（保留，restart=no），按原参数新建 league-core-loop，只换二进制挂载。停机 1.3 秒，0 场需要顺延，AstrBot 没有接手。
- 验证：0 警告；上线后结束的 4 场（2 排位、2 训练）live_settle_check 全部 OK；影子对比 0 差异。
- 没拿到：线上每次推进耗时前后对比（league-core 没有这项指标，线上也没有可用的修复前数据）。
- 回滚：sudo bash /opt/league-core/loopswap-rollback.sh（删新容器，把 league-core-loop-old 改回原名并启动，停机约 1–2 秒）。确认稳定后可以删掉 league-core-loop-old（需批准）。

# 18:55 调整：league-core-tourney 进程数上限 512 → 8192（用户在本会话批准）
- 原因：18:30 五场青训杯同时开赛，几十个 tourney_worker 子进程同时导入 numpy（OpenBLAS 按 32 核建线程），撞上我部署时照搬的 --pids-limit 512（pids.events max 51），6 个系列赛进程启动失败（worker exit -2），插件自带重试后成功，结果和发布时间未受影响。AstrBot 容器本身没有这个限制。
- 做法：docker update --pids-limit 8192 league-core-tourney（不重启，不改线程数，以免影响浮点结果）。start-tourney.sh 已同步改为 8192。
- 回滚：docker update --pids-limit 512 league-core-tourney。

# 18:46 推进耗时日志（用户批准）
- league-core-loop 换成 /opt/league-core/bin/league-core-loop-t（md5 ab5eafc8…，每分钟一行“推进耗时”日志，只记录不改逻辑）；stage3 7 组对账与 Python 基线一致。停机 1.4 秒。
- 回滚：sudo bash /opt/league-core/loopswap2-rollback.sh（回到 13:22 的 league-core-loop-prev）。

# 18:27 代码新鲜度巡检（用户批准）：league-core-code-freshness.timer 每 5 分钟，日志 /opt/league-core/log/code-freshness.log；回滚 systemctl disable --now league-core-code-freshness.timer。
