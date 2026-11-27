# cs2-league

通过 QQ 机器人游玩的 CS 联赛经理游戏：抽卡组队、BO3 对战（3D 逐回合模拟或快速结算）、杯赛、竞猜、转会市场和网页端。

## 目录

| 路径 | 内容 |
|---|---|
| `plugin/` | AstrBot 插件：全部游戏规则、经济、杯赛、竞猜、网页前端，以及运行所需的字体、地图数据和引擎程序 |
| `league-core/` | Rust 服务：数据库的唯一写入者。负责比赛和杯赛推进、网页请求、QQ 指令、后台任务。`worker/` 是它启动的 Python 工作进程，用来加载并执行插件代码 |
| `engine/` | Rust 回合模拟引擎和智能教练的源码 |
| `major/` | Major 竞猜页面和下注、结算逻辑，由 league-core 加载 |
| `reads/` | 只读榜单接口，由 league-core 加载 |
| `config/` | 配置模板 |

## 需要自己填写的内容

仓库里不含任何真实账号、群号和地址，下面几处需要按自己的环境填写。

| 文件 | 做法 |
|---|---|
| `plugin/native_connection.json` | 一般不需要。只有要查看用旧的外部对战服务打的历史比赛时才用：复制 `plugin/native_connection.example.json`，填入该服务的地址和令牌。新比赛都用内置的模拟引擎，不读这个文件 |
| `config/league-core-sync-groups` | 复制同名 `.example`，每行一个 QQ 群号：这些群即使还没开联赛也会同步成员。放到状态目录下，文件名保持 `league-core-sync-groups`；也可以改用环境变量 `LEAGUE_CORE_SYNC_GROUPS="群号,群号"` |
| `config/admins.json` | 复制 `config/admins.example.json`，`admins_id` 填管理员 QQ 号。挂载给 league-core 并用环境变量 `LEAGUE_CORE_CMD_CONFIG` 指向它 |
| `plugin/main.py` | 搜索 `100000001`、`100000002`，换成自己的主群和测试群群号 |
| `plugin/league.py` | `PUBLIC_URL` 换成自己网页端的公开地址 |

## 图片

选手照片等图片打包在 `plugin/_images/`，使用前解压到 `plugin/` 目录下：

```
cd plugin
unzip _images/images-assets.zip
unzip _images/images-other.zip
```

## 编译

```
cd league-core && cargo build --release
cd engine && cargo build --release -p coach-seven --features mimalloc
```

- league-core 用 glibc 目标编译。musl 的内存分配器在这个负载下慢很多。
- 引擎编出的 `coach-seven` 就是常驻模式用的程序（下文的 `coach-seven-serve`）。`plugin/seven_map/` 里已经带了编好的 Linux x86-64 程序，不改引擎可以不编。

## 运行

依赖：Python 3.12（`aiohttp`、`Pillow`、`numpy`）、AstrBot、一个 OneBot 协议端。

1. 把 `plugin/` 放到 AstrBot 的 `data/plugins/astrbot_plugin_daily_player/`，启动 AstrBot。插件第一次启动会在 `data/plugin_data/daily_player/` 建库，这个目录下面称为“状态目录”。
2. 启动 league-core 的各个进程。它们和 AstrBot 共用状态目录，并需要能读到插件目录（放在 `--plugin-root` 指定的目录下，目录名保持 `astrbot_plugin_daily_player`）。

```
# 比赛推进
league-core loop --db STATE/dream_team.db --state STATE --plugin-root PLUGINS \
  --worker league-core/worker/league_worker.py --python python \
  --sim-workers 8 --timeout 120 --astrbot-grace 3 \
  --runner coach-seven-serve --runner-equiv engine/runner-equivalence.json

# 杯赛推进
league-core tourney-loop --db STATE/dream_team.db --state STATE --plugin-root PLUGINS \
  --worker league-core/worker/league_worker.py --python python --timeout 120 --astrbot-grace 3

# 网页请求、QQ 指令、后台任务
league-core web --db STATE/dream_team.db --state STATE --plugin-root PLUGINS \
  --worker league-core/worker/league_worker.py --python python \
  --listen unix:STATE/league-core-web.sock --workers 4

# Major 竞猜（6194）和读接口（6193）
league-core major --db STATE/dream_team.db --state STATE --plugin-root PLUGINS \
  --worker league-core/worker/league_worker.py --python python \
  --major-src major --major-listen 0.0.0.0:6194 --major-workers 2 \
  --reads-src reads --reads-assets reads --reads-listen 0.0.0.0:6193 \
  --reads-cache STATE/league-core-reads/standings-v1.db \
  --cards http://ASTRBOT_HOST:6190/cs-league/cards
```

3. 在状态目录下建空文件来打开各条通道，删掉即关闭，立即生效。关闭后由 AstrBot 里的插件自己处理。

| 文件 | 作用 |
|---|---|
| `league-core-web-writes` | 网页写请求交给 league-core |
| `league-core-qq-enable` | QQ 指令交给 league-core |
| `league-core-jobs-enable` | 工资、成员同步等后台任务交给 league-core |
| `league-core-reload` | 建一次：比赛推进在两次推进之间换掉工作进程，用来加载新的规则代码 |
| `maintenance-drain` | 存在时不再开新比赛，进行中的照常打完 |

league-core 没启动时，AstrBot 里的插件会自己推进比赛和杯赛，所以可以先只跑 AstrBot。

## 致谢

本项目的代码主要在 AI 编程助手的协助下完成：插件和引擎的大部分由 [OpenAI Codex](https://github.com/codex) 编写，league-core 及迁移工作由 Claude 完成。

## 许可

本仓库的代码以 MIT 许可发布，见 `LICENSE`。`plugin/` 里的字体和第三方库各自带有许可文件，按其各自的许可使用。
