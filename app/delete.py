"""删除规则：指定群里「用户白名单 + 关键词」命中即删除，管理员可豁免。"""

from __future__ import annotations

import logging

log = logging.getLogger("delete")


class Deleter:
    def __init__(self, client, cfg, notifier=None):
        self.client = client
        self.cfg = cfg
        self.notifier = notifier

    def _group_for(self, chat_id):
        for group in self.cfg.delete_groups:
            if isinstance(group.chat, int) and int(chat_id) == group.chat:
                return group
        return None

    def watched_chats(self):
        return {g.chat for g in self.cfg.delete_groups if isinstance(g.chat, int)}

    @staticmethod
    def _user_hit(rule, sender_id, sender_username) -> bool:
        for uid in rule.user_ids:
            if isinstance(uid, int):
                if sender_id is not None and int(sender_id) == uid:
                    return True
            elif isinstance(uid, str) and sender_username:
                if "@" + sender_username.lower() == uid.lower():
                    return True
        return False

    async def handle_message(self, event, chat, sender):
        """检查并删除；返回是否删除成功。"""
        group = self._group_for(event.chat_id)
        if group is None or sender is None:
            return False

        sender_id = getattr(sender, "id", None)
        sender_username = getattr(sender, "username", None)
        text = event.message.text or ""
        if not text:
            return False

        hit_rule = None
        hit_kw = None
        for rule in group.rules:
            if not self._user_hit(rule, sender_id, sender_username):
                continue
            for keyword in rule.keywords:
                if keyword in text:
                    hit_rule, hit_kw = rule, keyword
                    break
            if hit_rule:
                break
        if not hit_rule:
            return False

        if group.exempt_admins:
            try:
                perms = await self.client.get_permissions(chat, sender)
                if perms and (perms.is_admin or perms.is_creator):
                    log.info("[删除跳过] 管理员豁免: %s(%s) 关键词=%s", sender_username or sender_id, sender_id, hit_kw)
                    return False
            except Exception as exc:  # noqa: BLE001 - 查不到权限时按不豁免处理
                log.warning("查询管理员权限失败，按不豁免处理: %s", exc)

        try:
            await event.delete()
            log.info("[删除消息] 群=%s 用户=%s(%s) 关键词=%s", event.chat_id,
                     sender_username or sender_id, sender_id, hit_kw)
            return True
        except Exception as exc:  # noqa: BLE001
            log.error("[删除失败] 群=%s 用户=%s 关键词=%s: %s", event.chat_id, sender_id, hit_kw, exc)
            if self.notifier:
                await self.notifier.send(
                    f"❌ 删除失败\n群: {event.chat_id}\n用户: {sender_username or sender_id}\n"
                    f"关键词: {hit_kw}\n错误: {exc}"
                )
            return False
