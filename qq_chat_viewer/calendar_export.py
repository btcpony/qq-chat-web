"""Build the travel calendar's read-only browser index from a local QQ backup."""

import base64
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import quote

from . import media
from .server import BEIJING, ChatView, backup_source, media_format, safe_json

INDEX_NAME = "travel-chat-data.js"


def export_calendar(backup_root, output=None):
    source, library = backup_source(backup_root)
    output = output or backup_root / INDEX_NAME
    with TemporaryDirectory(prefix="qq-calendar-") as workspace:
        view = ChatView(source, library, Path(workspace), backup_root)
        try:
            write_index(view, backup_root, output)
        finally:
            view.work.cleanup()
    return output


def write_index(view, backup_root, output):
    @lru_cache(maxsize=8192)
    def media_url(filename, hint, emoji):
        for path in view.cache.candidate_paths(filename, hint, emoji):
            try:
                relative = path.resolve().relative_to(backup_root)
            except (OSError, ValueError):
                continue
            if media.read_image(path):
                return quote(relative.as_posix())
        return None

    def attachments(record):
        for item in record["attachments"]:
            url = media_url(item["filename"], item["hint"], item["emoji"])
            if not url and view.archive_has_media:
                payload = view.asset(record, item)
                if kind := media_format(payload):
                    url = "data:" + kind[1] + ";base64," + base64.b64encode(payload).decode("ascii")
            yield (item["label"], item["filename"], url)

    summary = view.summary()
    sessions = {(row["scope"], row["peer"]): i for i, row in enumerate(summary["conversations"])}
    generated_at = datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
    with TemporaryDirectory(prefix=".qq-calendar-", dir=output.parent) as temp:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=temp, delete=False) as stream:
            stream.write("window.qqChatData={")
            stream.write('"summary":' + safe_json(summary) + ",")
            stream.write('"generatedAt":' + safe_json(generated_at) + ",")
            stream.write('"items":[\n')
            separator = ""
            for record in view.records(packaging=True):
                session = sessions[record["scope"], record["peer"]]
                row = (record["sent_at"], session, record["sender"], record["body"], list(attachments(record)))
                stream.write(separator + safe_json(row))
                separator = ",\n"
            stream.write("\n]};\n")
        Path(stream.name).replace(output)
