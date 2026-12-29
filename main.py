"""tg-bot-forward 入口。

用法：
  python main.py                 常驻运行（转发 + 删除 + 签到调度）
  python main.py --once-checkin  立即执行一轮签到后退出
  python main.py --once-forward  扫描规则源里最新一条命中文件并转发后退出
  python main.py --dialogs       列出账号可见的会话（排查源/目标 ID 用）
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import logging
import sys

from app import checkin as checkin_mod
from app import client as client_mod
from app import config as config_mod
from app import pipeline
from app.delete import Deleter
from app.forward import Forwarder
from app.notify import Notifier
from app.state import State


def setup_logging(level: str):
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stdout,
    )
    logging.getLogger("telethon").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


def acquire_lock(path):
    """同一时间只允许一个实例用会话文件，避免 SQLite database is locked。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = path.open("w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


async def main_async(args):
    try:
        cfg = config_mod.load()
    except config_mod.ConfigError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2

    setup_logging(cfg.log_level)
    log = logging.getLogger("main")

    lock = acquire_lock(cfg.data_dir / "run.lock")
    if lock is None:
        print(f"已有实例在运行（锁文件 {cfg.data_dir / 'run.lock'} 被占用），本次退出", file=sys.stderr)
        return 3

    state = State(cfg.data_dir / "state.db")
    notifier = Notifier(cfg.notify_enabled, cfg.notify_bot_token, cfg.notify_chat_id, cfg.notify_quiet)
    client = client_mod.build(cfg)
    await client.start()
    me = await client.get_me()
    log.info("已登录: %s (id=%s)", me.username or me.first_name, me.id)

    forwarder = Forwarder(client, cfg, state, notifier)
    deleter = Deleter(client, cfg, notifier)

    if args.dialogs:
        async for dialog in client.iter_dialogs():
            entity = dialog.entity
            print(f"{dialog.id}\t{type(entity).__name__}\t{getattr(entity, 'username', None) or '-'}\t{dialog.name}")
        await client.disconnect()
        return 0

    if args.once_checkin:
        await checkin_mod.run_once(client, cfg, notifier)
        await client.disconnect()
        return 0

    if args.once_forward:
        rule = None
        if args.rule:
            rule = next((r for r in cfg.file_rules if r.name == args.rule), None)
            if rule is None:
                print(f"没有名为 {args.rule} 的文件规则", file=sys.stderr)
                return 2
        elif cfg.file_rules:
            rule = cfg.file_rules[0]
        if rule is None:
            print("没有配置文件规则", file=sys.stderr)
            return 2
        sent = await forwarder.once_forward(rule, limit=args.limit)
        log.info("一次性转发完成，发送 %d 条", sent)
        await client.disconnect()
        return 0

    pipeline.register(client, forwarder, deleter, cfg, state)
    if cfg.notify_on_start:
        await notifier.send(
            f"✅ tg-bot-forward 已启动\n账号: {me.id}\n"
            f"文件规则 {len(cfg.file_rules)} 条 / 文本规则 {len(cfg.text_rules)} 条 / "
            f"删除群 {len(cfg.delete_groups)} 个 / 签到 {len(cfg.checkin_targets)} 个",
            force=True,
        )
    if cfg.checkin_enabled and cfg.checkin_targets:
        asyncio.create_task(checkin_mod.loop(client, cfg, notifier))
    await client.run_until_disconnected()
    return 0


def main():
    parser = argparse.ArgumentParser(description="tg-bot-forward")
    parser.add_argument("--once-checkin", action="store_true", help="立即执行一轮签到后退出")
    parser.add_argument("--once-forward", action="store_true", help="扫描并转发最新一条命中文件后退出")
    parser.add_argument("--rule", help="配合 --once-forward 指定规则名（默认第一条文件规则）")
    parser.add_argument("--limit", type=int, default=200, help="配合 --once-forward 扫描条数")
    parser.add_argument("--dialogs", action="store_true", help="列出可见会话")
    args = parser.parse_args()
    try:
        code = asyncio.run(main_async(args))
    except KeyboardInterrupt:
        code = 130
    sys.exit(code)


if __name__ == "__main__":
    main()
