"""限流与重试：FloodWait 等待（带上限）、普通失败指数退避。"""

from __future__ import annotations

import asyncio
import logging

from telethon.errors import FloodWaitError

log = logging.getLogger("ratelimit")


class GiveUp(Exception):
    """重试用尽或等待超限，交给上层决定是否进重试队列。"""


async def call(factory, *, what: str, retry_max: int = 3, floodwait_cap: int = 300):
    """执行 factory()（无参协程工厂），自动处理 FloodWait 和普通异常重试。"""
    attempt = 0
    while True:
        try:
            return await factory()
        except FloodWaitError as exc:
            wait = int(getattr(exc, "seconds", 0)) + 1
            if wait > floodwait_cap:
                log.error("%s 被限流 %ds，超过上限 %ds，放弃", what, wait, floodwait_cap)
                raise GiveUp(f"{what}: FloodWait {wait}s 超过上限") from exc
            log.warning("%s 被限流，等待 %ds", what, wait)
            await asyncio.sleep(wait)
        except Exception as exc:  # noqa: BLE001 - 需要兜住所有 RPC 异常
            attempt += 1
            if attempt > retry_max:
                log.error("%s 重试 %d 次后仍失败: %s", what, retry_max, exc)
                raise GiveUp(f"{what}: {exc}") from exc
            backoff = 2 ** attempt
            log.warning("%s 失败(%s)，%ds 后第 %d 次重试", what, exc, backoff, attempt)
            await asyncio.sleep(backoff)
