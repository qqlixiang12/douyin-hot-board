# 抖音热点与投放看板

一个单文件 HTML 看板 + 一个零依赖的本地 Python 服务：抓抖音网页版实时热榜、按赛道给选题与钩子、生成可直接出片的短视频脚本，并把脚本送进本地「聚光灯短剧制片台」自动出片，成片自动回到看板。

## 在线预览

- 线上地址：<https://qqlixiang12.github.io/douyin-hot-board/>
- 仓库：Gitee <https://gitee.com/testPeople_admin/douyin-hot-board> ｜ GitHub <https://github.com/qqlixiang12/douyin-hot-board>

Gitee Pages 已于 2024 年下线，Gitee 侧只做代码托管；线上站点由 GitHub 仓库的 Pages 自动构建，推送到 `master` 即自动更新。

- 想在本机看：双击 `index.html`（纯静态），或按下一节启动完整服务。
- 想换更快的国内线路：把 GitHub 仓库导入 Cloudflare Pages 或腾讯云 EdgeOne Pages，入口 `index.html`、无需构建命令。

静态版能看：热榜快照、10 个赛道的关键词与选题、投放方案生成、评论钩子生成、脚本分镜、视频成果演示片。
静态版不能用：实时热榜刷新、提交出片、提示词优化、删除视频、发送抖音 —— 这些依赖本机的 Python 服务与聚光灯平台。

## 本地运行（完整功能）

```bash
python douyin_board.py        # Windows 双击 启动看板.cmd
```

然后访问 <http://127.0.0.1:8765/>。服务会：

- 每 60 秒拉一次抖音网页版热榜，页面自动刷新
- 托管本页与 `/media` 下的成片
- 转发聚光灯平台的提交 / 优化 / 删除请求，并每 15 秒轮询收片

### 开机自启与日志

- 启动文件夹里有 `启动抖音看板.vbs`，登录 Windows 后自动隐藏启动服务（`pythonw`，无黑框）。
- 也可以随时双击 `启动看板.cmd` 手动起；**已有实例在跑时不会再起第二个**，直接打开页面。
- 服务日志写在 `logs/board.log`（追加，超过 2MB 自动只留最近 2000 行）。
- 想停掉：任务管理器结束 `pythonw.exe`，或关闭对应进程。

### 依赖

- Python 3.9+（只用标准库，无需 pip 安装）
- 可选：聚光灯短剧制片台跑在 `http://127.0.0.1:5175`，用于自动出片

### 配置聚光灯

复制 `platform.example.json` 为 `platform.json`，填平台地址与会话文件路径：

```json
{
  "home": "http://127.0.0.1:5175",
  "session_file": "C:\\path\\to\\platform_session.json",
  "style": "healing",
  "shots": 4,
  "seconds": 5
}
```

`session_file` 里只存登录后的 cookie（`{"cookie": "..."}`），口令不落盘。`platform.json` 已在 `.gitignore` 中，不会进仓库。

## 数据存储（SQLite）

成片、出片提交、发布队列都存进本地单文件数据库 `board.db`，不再写 JSON。只用标准库 `sqlite3`，无需安装任何依赖。

```
videos          成片记录：id / title / track / status / file / duration / platform_job / publish / script / tags / error / attempts / created_at / updated_at
submissions     出片提交：id / platform_job / title / track / script / brief / tags / style / shots / seconds / status / stage / file / error / created_at / finished_at
publish_queue   发布队列：video_id / status / queued_at
```

- 首次启动时 `db.init_db()` 建表，并把旧的 `videos.json` / `submissions.json` 迁移进来（只在表为空时执行，可重复启动）。
- 每次读写都是短连接 + WAL + 15 秒超时，HTTP 线程和后台收片线程并发安全。
- `tags` 在库里存 JSON 文本，接口返回时还原成数组，前端字段结构与之前完全一致。
- 换库位置：设环境变量 `DOUYIN_BOARD_DB` 指向任意 `.db` 文件。
- `board.db` 含本地数据，已在 `.gitignore` 中；要备份就复制这个文件（连同 `-wal`）。
- 服务自带每日备份：启动时和每小时检查一次，当天没备份就用 SQLite 在线备份 API 生成 `backups/board_YYYYMMDD_HHMMSS.db`，只保留最近 14 份，不影响读写。

自检脚本（临时库跑全流程 + 真实库字段校验）：

```bash
python check_db.py
```

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/hot` | 实时热榜 |
| GET | `/api/health` | 服务健康与数据时间 |
| GET | `/api/account` | 抖音登录态（读本地浏览器配置目录） |
| GET | `/api/videos` | 成片列表 |
| GET | `/api/submissions` | 出片提交队列与进度 |
| GET | `/api/platform/status` | 聚光灯连接状态、风格、镜数、队列长度 |
| POST | `/api/optimize` | 提示词优化（转平台文本模型） |
| POST | `/api/platform/submit` | 脚本提交出片 |
| POST | `/api/videos/delete` | 删除成片，同步删平台任务 |
| POST | `/api/publish` | 批量入队发送抖音 |

## 页面结构

热点排行 → 赛道热点关键词 → 短视频投放方案生成（含风格、提示词优化、提交出片）→ 视频成果（勾选/全选/删除选中/一键清除/批量发送）→ 评论钩子生成 → 接入说明。

## 目录

```
index.html            页面（静态入口）
抖音数据看板.html      同一份页面，本地服务按此文件名读取
douyin_board.py       本地服务
db.py                 SQLite 数据层（建表 / 读写 / 旧 JSON 迁移）
check_db.py           数据库自检脚本
启动看板.cmd           Windows 一键启动
platform.example.json 聚光灯配置模板
videos.demo.json      静态演示用的成片清单
media/demo.mp4        演示成片
board.db              本地数据库（运行时生成，不入库）
```

## 已知限制

- 热榜来自抖音网页版公开接口，接口变动时需调整 `fetch_hot()`。
- 聚光灯免费档有额度限制：`503 video_queue_full`（队列满）、`429 rate_limit_exceeded`（每 30 分钟 1 次），服务会自动重试，出片时间可能到 30–70 分钟。
- 单镜秒数只接受 4–12，超出会被平台拒绝，服务侧已做 clamp。
- 抖音发布需本机有扫码登录态（`.browser_profile`），该目录不入库。
