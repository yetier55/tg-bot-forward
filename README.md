# tg-bot-forward

基于 Telethon **用户账号** 的 Telegram 转发机器人：按规则把源频道/群里的文件或文本转发到指定目标，定时签到，按规则删除群消息。

> ⚠️ 使用用户账号（非 Bot API）意味着自动化操作的是你自己的 Telegram 账号，存在被限制的风险，请自行评估并控制频率。

## 功能

| 功能 | 说明 |
|---|---|
| 文件转发 | 按**文件名**匹配（包含词 / 后缀 / 排除词，可多组条件），命中才转 |
| 文本转发 | 按**正则**（部分匹配）或 **exact**（整条完全匹配）转发 |
| 两种发送方式 | `copy` 下载再上传（不显示来源，文字超 1024 字自动改用 `forward`）；`forward` 原生转发（带「转发自」，文字原样保留） |
| 富文本消息 | 支持 Telegram 的 `rich_message` 形态（文件不在常规字段里的那种） |
| 发送者锁定 | 群里的源可以只认指定发送者，避免别人发同名文件被误转 |
| 去重 | 按「规则名 + 文件名 + 字节数」记最近 500 条，重发不重复转 |
| 媒体组 | 逐条独立匹配，命中哪条转哪条 |
| 删除规则 | 指定群里「用户 + 关键词」命中即删，管理员可豁免 |
| 签到 | 每天在时间窗内随机时刻向若干 bot 发命令 |
| 稳定性 | FloodWait 等待（带上限）、失败重试、运行锁、异常通知（Bot API）、发送限速（全局串行，相邻两次至少间隔 `send_interval` 秒） |

## 快速开始

需要：一台能访问 Telegram 的 Linux 机器、Docker、已登录过的 Telethon 会话。

```bash
git clone https://github.com/yetier55/tg-bot-forward.git
cd tg-bot-forward

cp .env.example .env                  # 填 TG_API_ID / TG_API_HASH（my.telegram.org 申请）
cp config.example.toml config.toml    # 按注释填源、目标、规则

mkdir -p data                         # 会话文件放这里：data/session.session
docker compose up -d --build
docker logs -f tg-forward
```

首次使用需要登录账号：`docker compose run --rm tg-forward python main.py --dialogs` 会提示输入手机号和验证码，登录后 `data/session.session` 保存登录态。

## 配置

全部配置在 `config.toml`（结构见 `config.example.toml`），分五段：

| 段 | 作用 |
|---|---|
| `[run]` | 日志级别、重试次数、限流等待上限、数据目录 |
| `[telegram]` | 会话文件路径（凭据从 `.env` 读） |
| `[notify]` | 异常通知：接收 chat、是否发启动通知、静音时段 |
| `[checkin]` | 签到目标与时间窗 |
| `[[forward.file_rules]]` / `[[forward.text_rules]]` | 转发规则 |
| `[[delete.groups]]` | 删除规则 |

改完配置 `docker restart tg-forward` 生效；改代码要 `docker compose up -d --build`。

## 常用命令

```bash
docker compose up -d                                          # 起常驻
docker restart tg-forward                                     # 只改配置时用
docker compose up -d --build                                  # 改代码后用
docker logs tg-forward --tail 50                              # 看日志

# 一次性命令要先停常驻容器（同一时间只允许一个实例用会话文件）
docker compose stop
docker compose run --rm tg-forward python main.py --dialogs                              # 列出可见会话
docker compose run --rm tg-forward python main.py --once-checkin                        # 立即签到一轮
docker compose run --rm tg-forward python main.py --once-forward --rule <规则名> --limit 300   # 转发最新一条命中
docker compose up -d
```

## 目录结构

```
main.py              入口：读配置 → 加运行锁 → 建客户端 → 注册统一 handler → 启动
config.toml          配置（挂载进容器，只读）
.env                 凭据（不进版本库）
app/config.py        配置加载与校验（写错时报出具体字段路径）
app/client.py        Telethon 客户端
app/pipeline.py      统一事件入口：一次取 chat/sender，分发给转发和删除
app/forward.py       转发引擎（文件规则 / 文本规则 / 富文本消息）
app/delete.py        删除规则
app/checkin.py       签到调度
app/state.py         SQLite：游标、去重、重试队列
app/ratelimit.py     FloodWait 等待 + 指数退避重试
app/notify.py        异常通知（Bot API）
```

## 几个容易踩的坑

1. **账号必须在场**：转发、删除、读源都用同一个用户账号。目标群它不在里面就发不出去，报 `Could not find the input entity`。
2. **群 ID 的前缀别搞错**：超级群和频道是 `-100…`；普通群是 `-1234567890` 这种（负数，没有 `-100` 前缀）；**频道私信收件箱（monoforum）是 `-2073…`**。拿不准就用 `--dialogs` 核对。
3. **频道私信不在频道本体里**：Telegram 的频道私信是独立的 monoforum 会话，要监听那个会话的 ID。
4. **文件可能藏在富文本消息里**：频道用 `rich_message` 发文件时，`message.document` / `message.file` / `message.text` 全是空的。本项目已处理。
5. **copy 模式有 1024 字上限**：文字作为文件说明发送，超过 1024 字会自动改用 `forward` 原生转发（保留完整文字、带「转发自」来源）并发通知。想完全不显示来源需自行控制文字长度。
6. **去重键含规则名**：改规则名会让旧文件重新发一次；同一文件改名重发识别不出来。

## 排查思路

转发没反应时按顺序查：日志有没有记录 → 事件是否到达（临时在 `docker-compose.yml` 里加 `environment: [TG_DEBUG_EVENTS=1]`，会打印每条事件的 `chat_id` 和文本，排查完记得删）→ 源 ID 对不对 → 规则命中没 → 目标有没有发送权限 → 是不是被去重挡了。
