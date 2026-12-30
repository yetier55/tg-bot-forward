"""转发引擎：文本规则（正则）与文件规则（文件名）分开匹配，各自发送。

支持两种消息形态：
  1. 普通消息：文件在 message.document / message.file，文字在 message.text。
  2. 富文本消息（rich_message）：文件在 rich_message.documents，文字拆成标题/段落/列表块。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass

from telethon.tl.types import DocumentAttributeFilename
from telethon.utils import get_peer_id

from .config import Config, FileRule
from .ratelimit import GiveUp, call
from .state import State

log = logging.getLogger("forward")

DEDUPE_WINDOW = 500
CAPTION_LIMIT = 1024          # 文件说明文字上限，copy 模式超过时自动改用 forward
TEXT_LIMIT = 4096             # 纯文本消息上限，超过就不转
SKIP_BLOCKS = {"PageBlockButtonRow", "PageBlockFooter"}   # 按钮行和页脚标签不要


def chat_matches(source, chat_id, username) -> bool:
    """源可以是 -100 开头的 ID，也可以是 @username。"""
    if isinstance(source, int):
        return int(chat_id) == source
    if isinstance(source, str) and source.startswith("@") and username:
        return "@" + username.lower() == source.lower()
    return False


def _group_matches(match, filename: str) -> bool:
    """单组条件：包含词全部命中 + 后缀命中 + 排除词不命中（全部不区分大小写）。"""
    low = filename.lower()
    if match.filename_exclude and any(x.lower() in low for x in match.filename_exclude):
        return False
    if match.filename_suffix:
        suffixes = [s.lower().lstrip(".") for s in match.filename_suffix]
        if not any(low.endswith("." + s) for s in suffixes):
            return False
    if match.filename_include and not all(x.lower() in low for x in match.filename_include):
        return False
    return True


def filename_matches(rule: FileRule, filename: str | None) -> bool:
    """文件名规则：命中任意一个条件组即算命中。"""
    if not filename:
        return False
    return any(_group_matches(m, filename) for m in rule.matches)


def sender_matches(rule: FileRule, sender_id, sender_username) -> bool:
    """发送者锁定：规则没配 senders 就不限；配了就必须命中其中一个（ID 或 @username）。"""
    if not rule.senders:
        return True
    for s in rule.senders:
        if isinstance(s, int):
            if sender_id is not None and int(sender_id) == s:
                return True
        elif isinstance(s, str) and sender_username:
            if "@" + sender_username.lower() == s.lower():
                return True
    return False


# ---------- 富文本消息 ----------
def _rich_text(node) -> str:
    """把 Telegram 的 RichText 结构（TextPlain/TextConcat/TextBold…）渲染成纯文本。"""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    texts = getattr(node, "texts", None)
    if texts is not None:
        return "".join(_rich_text(x) for x in texts)
    inner = getattr(node, "text", None)
    if isinstance(inner, str):
        return inner
    if inner is not None:
        return _rich_text(inner)
    return ""


def _block_lines(block, prefix: str = "") -> list[str]:
    """把一个块渲染成若干行；按钮行和页脚跳过。"""
    name = type(block).__name__
    if name in SKIP_BLOCKS:
        return []
    lines: list[str] = []
    if name == "PageBlockDocument":
        caption = getattr(block, "caption", None)
        text = _rich_text(getattr(caption, "text", None)) if caption is not None else ""
        if text:
            lines.append(prefix + text)
    else:
        text = _rich_text(getattr(block, "text", None))
        if text:
            lines.append(prefix + text)
    title = _rich_text(getattr(block, "title", None))
    if title:
        lines.append(prefix + title)
    for item in getattr(block, "items", None) or []:
        sub: list[str] = []
        for sub_block in getattr(item, "blocks", None) or []:
            sub.extend(_block_lines(sub_block))
        if sub:
            sub[0] = "• " + sub[0]
            lines.extend(sub)
    for sub_block in getattr(block, "blocks", None) or []:
        lines.extend(_block_lines(sub_block, prefix))
    return lines


def _iter_blocks(blocks):
    """深度遍历所有块（用于找 PageBlockDocument）。"""
    for block in blocks or []:
        yield block
        yield from _iter_blocks(getattr(block, "blocks", None))
        for item in getattr(block, "items", None) or []:
            yield from _iter_blocks(getattr(item, "blocks", None))


def render_rich(rich) -> str:
    """渲染富文本消息的文字：文件说明 + 各小节更新日志，按原顺序。"""
    lines: list[str] = []
    for block in getattr(rich, "blocks", None) or []:
        lines.extend(_block_lines(block))
    return "\n".join(line for line in lines if line.strip())


@dataclass
class Attachment:
    """一条消息里可转发的一个文件。"""
    name: str
    size: int
    media: object      # 传给 download_media 的对象（Message 或 Document）
    text: str          # 随文件一起发的文字
    message: object    # 原始消息（forward 模式用）


def attachments(message) -> list[Attachment]:
    """取出消息里的所有可转发文件；普通消息和富文本消息都覆盖。"""
    out: list[Attachment] = []
    if message.document and message.file:
        out.append(Attachment(
            name=message.file.name or f"file_{message.id}",
            size=message.file.size or 0,
            media=message,
            text=message.text or "",
            message=message,
        ))
        return out

    rich = getattr(message, "rich_message", None)
    if rich is None:
        return out
    docs = {d.id: d for d in (getattr(rich, "documents", None) or [])}
    text = render_rich(rich)
    for block in _iter_blocks(getattr(rich, "blocks", None)):
        if type(block).__name__ != "PageBlockDocument":
            continue
        doc = docs.get(getattr(block, "document_id", None))
        if doc is None:
            continue
        name = next((a.file_name for a in doc.attributes
                     if isinstance(a, DocumentAttributeFilename)), None) or f"file_{message.id}"
        out.append(Attachment(name=name, size=doc.size or 0, media=doc, text=text, message=message))
    return out


def dedupe_key(rule, att: Attachment) -> str:
    """去重键：规则名 + 文件名 + 字节数。同一文件重发时三者不变，版本更新会变文件名。"""
    return f"{rule.name}|{att.name}|{att.size}"


class Forwarder:
    def __init__(self, client, cfg: Config, state: State, notifier=None):
        self.client = client
        self.cfg = cfg
        self.state = state
        self.notifier = notifier
        self._text_res = [(r, [re.compile(p, re.I | re.S) for p in r.regex]) for r in cfg.text_rules]
        # 全局发送限速：所有发送排队串行，相邻两次至少间隔 cfg.send_interval 秒
        self._send_lock = asyncio.Lock()
        self._last_send_end = 0.0

    # ---------- 匹配 ----------
    def match_file_rules(self, chat_id, username, filename, sender_id=None, sender_username=None):
        return [r for r in self.cfg.file_rules
                if chat_matches(r.source, chat_id, username)
                and filename_matches(r, filename)
                and sender_matches(r, sender_id, sender_username)]

    def match_text_rules(self, chat_id, username, text, is_out=False):
        hits = []
        stripped = text.strip()
        for rule, patterns in self._text_res:
            if not chat_matches(rule.source, chat_id, username):
                continue
            if rule.incoming_only and is_out:
                continue
            if any(p.search(text) for p in patterns) or stripped in rule.exact:
                hits.append(rule)
        return hits

    # ---------- 发送 ----------
    async def _send_to(self, rule, att: Attachment, target):
        """串行发送：拿到全局锁 → 等满最小间隔 → 发送 → 记录结束时间。"""
        async with self._send_lock:
            interval = getattr(self.cfg, "send_interval", 0.0) or 0.0
            if interval > 0:
                wait = self._last_send_end + interval - time.monotonic()
                if wait > 0:
                    log.info("[发送限速] 排队等待 %.1fs", wait)
                    await asyncio.sleep(wait)
            try:
                await self._send_now(rule, att, target)
            finally:
                self._last_send_end = time.monotonic()

    async def _send_now(self, rule, att: Attachment, target):
        what = f"转发[{rule.name}] -> {target}"
        if rule.mode == "forward":
            await call(lambda: self.client.forward_messages(target, att.message), what=what,
                       retry_max=self.cfg.retry_max, floodwait_cap=self.cfg.floodwait_cap)
            return
        if not att.name:
            # 纯文本消息：直接发文字，不走文件下载
            await call(lambda: self.client.send_message(target, att.text), what=what,
                       retry_max=self.cfg.retry_max, floodwait_cap=self.cfg.floodwait_cap)
            return
        # 文字超过 caption 上限时改用原生转发（forward），保留完整文字和来源
        if len(att.text) > CAPTION_LIMIT:
            log.info("[超长转forward] %s | %s | 文字 %d 字符，改用 forward 转发",
                     rule.name, att.name, len(att.text))
            await call(lambda: self.client.forward_messages(target, att.message), what=what,
                       retry_max=self.cfg.retry_max, floodwait_cap=self.cfg.floodwait_cap)
            return
        tmp_dir = self.cfg.data_dir / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        path = tmp_dir / att.name
        try:
            await call(lambda: self.client.download_media(att.media, file=str(path)),
                       what=f"下载 {att.name}", retry_max=self.cfg.retry_max,
                       floodwait_cap=self.cfg.floodwait_cap)
            await call(lambda: self.client.send_file(target, str(path), caption=att.text,
                                                     force_document=True),
                       what=what, retry_max=self.cfg.retry_max,
                       floodwait_cap=self.cfg.floodwait_cap)
        finally:
            path.unlink(missing_ok=True)

    async def _deliver(self, rule, att: Attachment, key: str | None):
        for target in rule.targets:
            try:
                await self._send_to(rule, att, target)
                log.info("[转发成功] %s | %s -> %s", rule.name, att.name or att.text[:30], target)
            except GiveUp as exc:
                log.error("[转发失败] %s", exc)
                self.state.push_retry(f"{rule.name}|{att.message.id}|{target}")
                if self.notifier:
                    await self.notifier.send(f"❌ 转发失败 {rule.name} msg={att.message.id}: {exc}")
                return False
        if key:
            self.state.mark(key, DEDUPE_WINDOW)
        return True

    async def _handle_attachment(self, rule, att: Attachment) -> str:
        """处理「规则 + 文件」这一对，返回 sent / skipped / failed。

        copy 模式把文字塞进文件说明，超过 caption 上限时自动改用 forward 原生转发，并发通知。
        forward 模式是原生转发，文字原样保留，没有这个限制。
        """
        key = dedupe_key(rule, att)
        if self.state.seen(key):
            log.info("[去重跳过] %s | %s", rule.name, att.name)
            return "skipped"
        if rule.mode == "copy" and len(att.text) > CAPTION_LIMIT:
            log.warning("[文字超长] %s | %s | 文字 %d 字符，自动改用 forward 转发",
                        rule.name, att.name, len(att.text))
            if self.notifier:
                await self.notifier.send(
                    f"ℹ️ 文字超长（{len(att.text)} > {CAPTION_LIMIT}），已自动改用 forward 转发（保留完整文字，带来源）\n"
                    f"规则: {rule.name}\n文件: {att.name}"
                )
        return "sent" if await self._deliver(rule, att, key) else "failed"

    # ---------- 实时处理 ----------
    async def handle_message(self, message, chat_id, username, sender=None):
        """处理一条新消息；返回是否全部成功（用于推进游标）。"""
        ok = True
        sender_id = getattr(sender, "id", None)
        sender_username = getattr(sender, "username", None)

        atts = attachments(message)
        for att in atts:
            for rule in self.match_file_rules(chat_id, username, att.name, sender_id, sender_username):
                if await self._handle_attachment(rule, att) == "failed":
                    ok = False

        if message.text:
            for rule in self.match_text_rules(chat_id, username, message.text, bool(message.out)):
                if len(message.text) > TEXT_LIMIT:
                    log.warning("[文字超长] %s | 文字 %d 字符，超过 %d，不转发",
                                rule.name, len(message.text), TEXT_LIMIT)
                    if self.notifier:
                        await self.notifier.send(
                            f"⚠️ 文字超长（{len(message.text)} > {TEXT_LIMIT}），未转发\n规则: {rule.name}"
                        )
                    continue
                att = Attachment(name="", size=0, media=message, text=message.text, message=message)
                if not await self._deliver(rule, att, None):
                    ok = False
        return ok

    # ---------- 一次性扫描（测试用） ----------
    async def _sender_ok(self, rule, message) -> bool:
        if not rule.senders:
            return True
        sender = await message.get_sender()
        return sender_matches(rule, getattr(sender, "id", None), getattr(sender, "username", None))

    async def once_forward(self, rule: FileRule, limit: int = 200) -> int:
        """对指定规则做一次性转发。

        从新到旧找第一条命中规则（文件名 + 发送者）的文件；若它属于媒体组（一次发多个文件），
        就把同组里所有命中规则的文件按原顺序一起转发。已去重的文件跳过，不回溯更旧的组。
        """
        entity = await self.client.get_entity(rule.source)
        chat_id = get_peer_id(entity)
        username = getattr(entity, "username", None)

        newest = None
        async for m in self.client.iter_messages(entity, limit=limit):
            if not any(filename_matches(rule, a.name) for a in attachments(m)):
                continue
            if not await self._sender_ok(rule, m):
                continue
            newest = m
            break
        if newest is None:
            log.info("[一次性转发] 最近 %d 条里没有命中规则 %s 的文件", limit, rule.name)
            return 0

        if newest.grouped_id is not None:
            # 媒体组成员的消息 ID 连续，往前取一小段再按 grouped_id 过滤
            ids = list(range(max(newest.id - 15, 1), newest.id + 1))
            fetched = await self.client.get_messages(entity, ids=ids)
            group = [m for m in fetched
                     if m and m.grouped_id == newest.grouped_id and attachments(m)]
            group.sort(key=lambda m: m.id)
        else:
            group = [newest]

        sent = 0
        for message in group:
            if not await self._sender_ok(rule, message):
                continue
            for att in attachments(message):
                if not filename_matches(rule, att.name):
                    continue
                log.info("[一次性转发] 命中 %s | msg=%s | %s", rule.name, message.id, att.name)
                if await self._handle_attachment(rule, att) == "sent":
                    sent += 1
        return sent
