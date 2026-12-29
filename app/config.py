"""配置加载与校验：读取 config.toml，字段缺失或类型错误时指出具体路径。"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("TG_CONFIG", "config.toml"))


class ConfigError(Exception):
    """配置写错时抛出，消息里必须带具体字段路径。"""


def _get(d: dict, key: str, typ, path: str, default=None, required: bool = True):
    if key not in d:
        if required:
            raise ConfigError(f"配置缺失: {path}.{key}")
        return default
    value = d[key]
    if typ is float and isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, typ) or (typ is int and isinstance(value, bool)):
        want = "整数" if typ is int else "字符串" if typ is str else "布尔" if typ is bool else "数组"
        raise ConfigError(f"配置类型错误: {path}.{key} 应为{want}，实际是 {value!r}")
    return value


def _parse_hhmm(text: str, path: str) -> tuple[int, int]:
    parts = str(text).split(":")
    if len(parts) != 2:
        raise ConfigError(f"配置格式错误: {path} 应为 HH:MM，实际是 {text!r}")
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        raise ConfigError(f"配置格式错误: {path} 应为 HH:MM，实际是 {text!r}") from None
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ConfigError(f"配置格式错误: {path} 时间越界: {text!r}")
    return hour, minute


def _norm_chat(value, path: str):
    """源/目标统一成 int（-100…）或 str（@username）。"""
    if isinstance(value, bool):
        raise ConfigError(f"配置类型错误: {path} 不能是布尔值")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return value if value.startswith("@") else int(value) if value.lstrip("-").isdigit() else value
    raise ConfigError(f"配置类型错误: {path} 应为 -100 开头的整数或 @username")


@dataclass
class FileMatch:
    """一组文件名条件：包含词全中 + 后缀命中 + 排除词不中。"""
    filename_include: list[str] = field(default_factory=list)
    filename_suffix: list[str] = field(default_factory=list)
    filename_exclude: list[str] = field(default_factory=list)


@dataclass
class FileRule:
    name: str
    source: object
    targets: list
    matches: list[FileMatch]
    senders: list = field(default_factory=list)   # 空 = 不限发送者
    mode: str = "copy"


@dataclass
class TextRule:
    name: str
    source: object
    targets: list
    regex: list[str]
    exact: list[str] = field(default_factory=list)   # 完全匹配（去掉首尾空白后整条相等）
    incoming_only: bool = False                       # 只转发别人发来的消息
    mode: str = "copy"


@dataclass
class DeleteRule:
    user_ids: list          # int ID 或 "@username"
    keywords: list[str]


@dataclass
class DeleteGroup:
    chat: object
    exempt_admins: bool
    rules: list[DeleteRule]


@dataclass
class CheckinTarget:
    bot: object
    command: str


@dataclass
class Config:
    # run
    log_level: str
    retry_max: int
    floodwait_cap: int
    send_interval: float
    data_dir: Path
    # telegram
    api_id: int
    api_hash: str
    session_path: str
    # notify
    notify_enabled: bool
    notify_bot_token: str
    notify_chat_id: object
    notify_quiet: tuple | None
    notify_on_start: bool
    # checkin
    checkin_enabled: bool
    checkin_window: tuple[tuple[int, int], tuple[int, int]]
    checkin_targets: list[CheckinTarget]
    # forward
    file_rules: list[FileRule]
    text_rules: list[TextRule]
    # delete
    delete_groups: list[DeleteGroup]


def load(path: Path = CONFIG_PATH) -> Config:
    if not path.exists():
        raise ConfigError(f"配置文件不存在: {path}")
    with path.open("rb") as fh:
        raw = tomllib.load(fh)

    run = raw.get("run", {})
    log_level = _get(run, "log_level", str, "run", default="INFO", required=False).upper()
    retry_max = _get(run, "retry_max", int, "run", default=3, required=False)
    floodwait_cap = _get(run, "floodwait_cap", int, "run", default=300, required=False)
    send_interval = _get(run, "send_interval", float, "run", default=0.0, required=False)
    data_dir = Path(_get(run, "data_dir", str, "run", default="data", required=False))

    tg = raw.get("telegram", {})
    session_path = _get(tg, "session", str, "telegram", default="data/session", required=False)
    api_id = os.environ.get("TG_API_ID") or _get(tg, "api_id", int, "telegram")
    api_hash = os.environ.get("TG_API_HASH") or _get(tg, "api_hash", str, "telegram")
    if not os.environ.get("TG_API_ID"):
        raise ConfigError("环境变量 TG_API_ID 未设置（应写在 .env 里）")
    if not os.environ.get("TG_API_HASH"):
        raise ConfigError("环境变量 TG_API_HASH 未设置（应写在 .env 里）")

    nt = raw.get("notify", {})
    notify_enabled = _get(nt, "enabled", bool, "notify", default=False, required=False)
    notify_bot_token = os.environ.get("TG_NOTIFY_BOT_TOKEN", "")
    notify_chat_id = _get(nt, "chat_id", int, "notify", default=0, required=False)
    quiet = _get(nt, "quiet_hours", list, "notify", default=[], required=False)
    notify_quiet = None
    if quiet:
        if len(quiet) != 2:
            raise ConfigError("配置格式错误: notify.quiet_hours 应为 [\"开始\", \"结束\"] 两项")
        notify_quiet = (_parse_hhmm(quiet[0], "notify.quiet_hours[0]"), _parse_hhmm(quiet[1], "notify.quiet_hours[1]"))
    notify_on_start = _get(nt, "on_start", bool, "notify", default=True, required=False)
    if notify_enabled and (not notify_bot_token or not notify_chat_id):
        raise ConfigError("notify.enabled=true 时必须提供 TG_NOTIFY_BOT_TOKEN 和 notify.chat_id")

    ck = raw.get("checkin", {})
    checkin_enabled = _get(ck, "enabled", bool, "checkin", default=True, required=False)
    start = _parse_hhmm(_get(ck, "window_start", str, "checkin"), "checkin.window_start")
    end = _parse_hhmm(_get(ck, "window_end", str, "checkin"), "checkin.window_end")
    checkin_targets = []
    for i, item in enumerate(_get(ck, "targets", list, "checkin", default=[], required=False)):
        p = f"checkin.targets[{i}]"
        checkin_targets.append(
            CheckinTarget(bot=_norm_chat(_get(item, "bot", (int, str), p), f"{p}.bot"),
                          command=_get(item, "command", str, p))
        )

    fw = raw.get("forward", {})
    file_rules = []
    for i, item in enumerate(fw.get("file_rules", [])):
        p = f"forward.file_rules[{i}]"
        mode = _get(item, "mode", str, p, default="copy", required=False)
        if mode not in ("copy", "forward"):
            raise ConfigError(f"配置取值错误: {p}.mode 只能是 copy 或 forward，实际是 {mode!r}")
        # 条件组：优先用 [[...match]]；没写就退化成顶层单组
        raw_matches = item.get("match")
        if raw_matches is None:
            raw_matches = [{
                "filename_include": item.get("filename_include", []),
                "filename_suffix": item.get("filename_suffix", []),
                "filename_exclude": item.get("filename_exclude", []),
            }]
        if not isinstance(raw_matches, list) or not raw_matches:
            raise ConfigError(f"配置格式错误: {p}.match 应为非空数组")
        matches = []
        for j, m in enumerate(raw_matches):
            mp = f"{p}.match[{j}]"
            matches.append(FileMatch(
                filename_include=[str(x) for x in _get(m, "filename_include", list, mp, default=[], required=False)],
                filename_suffix=[str(x) for x in _get(m, "filename_suffix", list, mp, default=[], required=False)],
                filename_exclude=[str(x) for x in _get(m, "filename_exclude", list, mp, default=[], required=False)],
            ))
        file_rules.append(
            FileRule(
                name=_get(item, "name", str, p, default=f"file_rule_{i}", required=False),
                source=_norm_chat(_get(item, "source", (int, str), p), f"{p}.source"),
                targets=[_norm_chat(t, f"{p}.targets") for t in _get(item, "targets", list, p)],
                matches=matches,
                senders=[_norm_chat(s, f"{p}.senders") for s in
                         _get(item, "senders", list, p, default=[], required=False)],
                mode=mode,
            )
        )

    text_rules = []
    for i, item in enumerate(fw.get("text_rules", [])):
        p = f"forward.text_rules[{i}]"
        mode = _get(item, "mode", str, p, default="copy", required=False)
        if mode not in ("copy", "forward"):
            raise ConfigError(f"配置取值错误: {p}.mode 只能是 copy 或 forward，实际是 {mode!r}")
        text_rules.append(
            TextRule(
                name=_get(item, "name", str, p, default=f"text_rule_{i}", required=False),
                source=_norm_chat(_get(item, "source", (int, str), p), f"{p}.source"),
                targets=[_norm_chat(t, f"{p}.targets") for t in _get(item, "targets", list, p)],
                regex=[str(x) for x in _get(item, "regex", list, p, default=[], required=False)],
                exact=[str(x) for x in _get(item, "exact", list, p, default=[], required=False)],
                incoming_only=_get(item, "incoming_only", bool, p, default=False, required=False),
                mode=mode,
            )
        )

    dl = raw.get("delete", {})
    delete_groups = []
    for i, item in enumerate(dl.get("groups", [])):
        p = f"delete.groups[{i}]"
        rules = []
        for j, r in enumerate(item.get("rules", [])):
            rp = f"{p}.rules[{j}]"
            rules.append(
                DeleteRule(
                    user_ids=[_norm_chat(x, f"{rp}.user_ids") for x in _get(r, "user_ids", list, rp)],
                    keywords=[str(x) for x in _get(r, "keywords", list, rp)],
                )
            )
        delete_groups.append(
            DeleteGroup(
                chat=_norm_chat(_get(item, "chat", (int, str), p), f"{p}.chat"),
                exempt_admins=_get(item, "exempt_admins", bool, p, default=True, required=False),
                rules=rules,
            )
        )

    return Config(
        log_level=log_level, retry_max=retry_max, floodwait_cap=floodwait_cap,
        send_interval=send_interval, data_dir=data_dir,
        api_id=api_id, api_hash=api_hash, session_path=session_path,
        notify_enabled=notify_enabled, notify_bot_token=notify_bot_token,
        notify_chat_id=notify_chat_id, notify_quiet=notify_quiet, notify_on_start=notify_on_start,
        checkin_enabled=checkin_enabled, checkin_window=(start, end), checkin_targets=checkin_targets,
        file_rules=file_rules, text_rules=text_rules, delete_groups=delete_groups,
    )
