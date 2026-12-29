"""签到：每天在时间窗内随机时刻，向清单里的每个 bot 发一条命令。"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .config import Config
from .ratelimit import call

log = logging.getLogger("checkin")


async def run_once(client, cfg: Config, notifier=None):
    """立即执行一轮签到（用于测试和手动触发）。"""
    ok = 0
    for item in cfg.checkin_targets:
        what = f"签到 {item.bot}"
        try:
            await call(
                lambda: client.send_message(item.bot, item.command),
                what=what, retry_max=cfg.retry_max, floodwait_cap=cfg.floodwait_cap,
            )
            ok += 1
            log.info("%s 发送成功: %s", what, item.command)
        except Exception as exc:  # noqa: BLE001
            log.error("%s 失败: %s", what, exc)
            if notifier:
                await notifier.send(f"❌ 签到失败 {item.bot}: {exc}")
    log.info("签到完成: %d/%d 成功", ok, len(cfg.checkin_targets))
    return ok


def _next_run_time(window) -> datetime:
    (sh, sm), (eh, em) = window
    now = datetime.now()
    start = now.replace(hour=sh, minute=sm, second=0, microsecond=0)
    end = now.replace(hour=eh, minute=em, second=0, microsecond=0)
    if end <= start:
        end += timedelta(days=1)
    span = int((end - start).total_seconds())
    run_time = start + timedelta(seconds=random.randint(0, max(span, 0)))
    if run_time < now:
        run_time += timedelta(days=1)
    return run_time


async def loop(client, cfg: Config, notifier=None):
    """常驻：每天重新随机一个时刻。"""
    scheduler = AsyncIOScheduler()
    scheduler.start()
    while True:
        run_time = _next_run_time(cfg.checkin_window)
        log.info("下一次签到时间: %s", run_time.strftime("%Y-%m-%d %H:%M:%S"))
        scheduler.add_job(run_once, "date", run_date=run_time, args=[client, cfg, notifier])
        await asyncio_sleep_a_day()


async def asyncio_sleep_a_day():
    import asyncio

    await asyncio.sleep(86400)
