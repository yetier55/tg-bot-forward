"""故障通知：通过 Bot API 给指定 chat 发消息（只在异常和启动时发）。"""

from __future__ import annotations

import json
import logging
import urllib.request
from datetime import datetime

log = logging.getLogger("notify")


class Notifier:
    def __init__(self, enabled: bool, bot_token: str, chat_id, quiet=None):
        self.enabled = enabled and bool(bot_token) and bool(chat_id)
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.quiet = quiet  # ((h, m), (h, m)) 或 None

    def _in_quiet(self) -> bool:
        if not self.quiet:
            return False
        now = datetime.now()
        cur = now.hour * 60 + now.minute
        (sh, sm), (eh, em) = self.quiet
        start, end = sh * 60 + sm, eh * 60 + em
        if start <= end:
            return start <= cur < end
        return cur >= start or cur < end  # 跨零点

    def _send(self, text: str):
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        data = json.dumps({"chat_id": self.chat_id, "text": text, "disable_web_page_preview": True}).encode()
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()

    async def send(self, text: str, *, force: bool = False):
        if not self.enabled:
            return
        if self._in_quiet() and not force:
            log.info("静音时段，跳过通知: %s", text[:60])
            return
        import asyncio

        try:
            await asyncio.to_thread(self._send, text)
        except Exception as exc:  # noqa: BLE001
            log.warning("通知发送失败: %s", exc)
