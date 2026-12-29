"""Telethon 客户端构造与启动。"""

from __future__ import annotations

import logging

from telethon import TelegramClient

log = logging.getLogger("client")


def build(cfg) -> TelegramClient:
    session_path = cfg.session_path
    log.info("使用会话文件: %s.session", session_path)
    return TelegramClient(session_path, cfg.api_id, cfg.api_hash)
