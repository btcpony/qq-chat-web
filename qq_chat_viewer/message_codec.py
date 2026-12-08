"""Decode QQ's message components without changing the source database."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3


def wire_varint(data, pos):
    value = 0
    for shift in range(0, 70, 7):
        if pos == len(data):
            break
        byte = data[pos]
        pos += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, pos
    raise ValueError("无效的 Protobuf 整数")


def wire_fields(data):
    pos = 0
    while pos < len(data):
        tag, pos = wire_varint(data, pos)
        field, wire_type = divmod(tag, 8)
        if not field:
            raise ValueError("无效的 Protobuf 字段")
        if wire_type == 0:
            value, pos = wire_varint(data, pos)
        elif wire_type in (1, 2, 5):
            if wire_type == 2:
                size, pos = wire_varint(data, pos)
            else:
                size = 8 if wire_type == 1 else 4
            end = pos + size
            if end > len(data):
                raise ValueError("Protobuf 字段被截断")
            value = data[pos:end]
            pos = end
        else:
            raise ValueError("不支持的 Protobuf 字段类型")
        yield field, value


def field_text(value):
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else ""


def message_element(raw, emoji_names, depth=0):
    if depth >= 8:
        return "[引用层数过多]"
    pairs = list(wire_fields(raw))
    data = dict(pairs)
    kind = data.get(45002)
    if kind == 1:
        return field_text(data.get(45101)) or "[空文本]"
    if kind == 2:
        name = field_text(data.get(45402))
        label = next((field_text(item) for field, item in pairs
                      if field == 45815 and field_text(item)), "[图片]")
        details = []
        if name:
            details.append(name)
        if data.get(45411) and data.get(45412):
            details.append(f"{data[45411]}×{data[45412]}")
        return f"{label}（{'，'.join(details)}）" if details else label
    if kind == 6:
        emoji_id = data.get(47601)
        name = field_text(data.get(47602)) or emoji_names.get(str(emoji_id), "")
        return f"[表情：{name.strip('/[]')}]" if name else f"[表情编号 {emoji_id}]"
    if kind == 7:
        preview = "".join(message_element(item, emoji_names, depth + 1)
                          for field, item in pairs if field == 47423)
        sequence = data.get(47402, "?")
        return f"[引用 · 消息序号 {sequence}：{preview or '无文本预览'}]\n"
    if kind == 10:
        try:
            card = json.loads(field_text(data.get(47901)))
        except ValueError:
            return "[卡片，无法读取标题]"
        prompt = card.get("prompt") if isinstance(card, dict) else None
        return f"[{prompt or '卡片'}]"
    return f"[未解析的消息组件，类型 {kind if kind is not None else '未知'}]"


def message_body(raw, emoji_names):
    if not raw:
        return "[该条记录未保留消息正文]"
    parts = []
    try:
        for field, item in wire_fields(raw):
            if field != 40800:
                continue
            try:
                parts.append(message_element(item, emoji_names))
            except (TypeError, ValueError):
                parts.append("[一个消息组件无法解析]")
    except (TypeError, ValueError):
        parts.append("[消息正文存在无法解析的字段]")
    return "".join(parts) or "[没有可识别的正文]"


def optional_metadata(folder, filename, statement):
    path = folder / filename
    if not path.is_file():
        return {}
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return {str(key): value for key, value in db.execute(statement) if value}
    except sqlite3.Error:
        return {}


def format_time(value):
    try:
        if value and value > 0:
            local_time = datetime.fromtimestamp(value, timezone(timedelta(hours=8)))
            return local_time.strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, TypeError, ValueError):
        pass
    return "时间未保留"



