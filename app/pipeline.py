"""统一事件入口：一次取 chat/sender，分发给转发引擎和删除规则，避免重复 RPC。"""

from __future__ import annotations

import logging
import os

from telethon import events

log = logging.getLogger("pipeline")

DEBUG_EVENTS = os.environ.get("TG_DEBUG_EVENTS") == "1"   # 排查用：打印每条收到的事件


def register(client, forwarder, deleter, cfg, state):
    watched_forward = {r.source for r in cfg.file_rules} | {r.source for r in cfg.text_rules}
    need_sender = any(r.senders for r in cfg.file_rules)
    watched_delete = deleter.watched_chats() if deleter else set()
    if not watched_forward and not watched_delete:
        log.info("没有配置任何转发或删除规则，仅运行签到")
        return

    def _same(source, chat_id, username) -> bool:
        if isinstance(source, int):
            return int(chat_id) == source
        return isinstance(source, str) and bool(username) and "@" + username.lower() == source.lower()

    @client.on(events.NewMessage())
    async def handler(event):
        try:
            chat_id = event.chat_id
            if DEBUG_EVENTS:
                log.info("[DEBUG事件] chat_id=%s peer=%s out=%s text=%r", chat_id,
                         event.message.peer_id, event.message.out, (event.message.text or "")[:60])
            if not watched_forward and chat_id not in watched_delete:
                return

            chat = await event.get_chat()
            username = getattr(chat, "username", None)
            sender = None

            if chat_id in watched_delete and deleter:
                sender = await event.get_sender()
                await deleter.handle_message(event, chat, sender)

            if any(_same(s, chat_id, username) for s in watched_forward):
                if need_sender and sender is None:
                    sender = await event.get_sender()
                ok = await forwarder.handle_message(event.message, chat_id, username, sender)
                if ok:
                    state.set_cursor(chat_id, event.message.id)
        except Exception as exc:  # noqa: BLE001 - handler 里不能抛异常打断事件循环
            log.exception("处理消息出错: %s", exc)
