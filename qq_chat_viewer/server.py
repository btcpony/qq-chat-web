"""Local browser viewer and portable-folder exporter for decrypted QQ chats."""

import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime, time, timedelta, timezone
import hashlib
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from threading import Lock
from urllib.parse import parse_qs, urlsplit
import webbrowser

from . import media, message_codec as codec


PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = PACKAGE_DIR.parent
DEFAULT_FOLDER = PROJECT_DIR.parent / "data" / "qq"
DEFAULT_PORT = 8765
BEIJING = timezone(timedelta(hours=8))
PAGE_SIZE = 100
PORTABLE_MARKER = "<!--PORTABLE_DATA-->"
TABLES = {
    "c2c_msg_table": "私聊",
    "group_msg_table": "群聊",
    "c2c_temp_msg_table": "临时会话",
    "discuss_msg_table": "讨论组",
    "dataline_msg_table": "设备传输",
    "service_assistant_msg_table": "服务助手",
}
COMPANION = {
    "group_info.db": "SELECT [60001], [60007] FROM group_list",
    "profile_info.db": "SELECT [1000], [20002] FROM profile_info_v6",
    "emoji.db": "SELECT [81211], [81212] FROM base_sys_emoji_table",
}


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def is_sqlite(path):
    try:
        with path.open("rb") as stream:
            return stream.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def snapshot(source, destination):
    with closing(readonly(source)) as original, closing(sqlite3.connect(destination)) as copy:
        original.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE").fetchone()


def sqlite_tables(db):
    return {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def media_format(payload):
    if not payload or not media.looks_like_image(payload):
        return None
    if payload.startswith(b"\xff\xd8\xff"):
        return ".jpg", "image/jpeg"
    if payload.startswith(b"\x89PNG"):
        return ".png", "image/png"
    if payload.startswith(b"GIF"):
        return ".gif", "image/gif"
    if payload.startswith(b"RIFF"):
        return ".webp", "image/webp"
    return ".bmp", "image/bmp"


def safe_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def image_filename(attachment, extension):
    stem = Path(attachment["filename"]).stem
    stem = re.sub(r"[^\w.-]", "_", stem).strip(". ")[:85]
    if re.fullmatch(r"(?i)(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..+)?", stem):
        stem = "_" + stem
    return (stem or f"image_{attachment['position']}") + extension

def named_child(folder, name):
    return next((path for path in folder.iterdir() if path.name.casefold() == name.casefold()), None)


def backup_source(folder):
    if not folder.is_dir():
        raise ValueError("请选择包含 NT_MSG 和 NT_DATA 的备份目录。")
    container = named_child(folder, "NT_MSG")
    candidates = []

    def add(path, allow_other_db=False):
        key = path.name.casefold()
        if key in ("nt_msg", "nt_msg_plain", "qq_archive.sqlite3") or re.fullmatch(
            r"nt_msg(?:_plain(?:_\d+)?)?\.(?:db|sqlite|sqlite3)", key
        ) or (allow_other_db and path.suffix.lower() in (".db", ".sqlite", ".sqlite3")):
            if path.is_file():
                candidates.append(path)

    for path in folder.iterdir():
        add(path)
    if container and container.is_dir():
        for parent, dirs, files in os.walk(container, followlinks=False):
            directory = Path(parent)
            if hasattr(Path, "is_junction"):
                dirs[:] = [name for name in dirs if not (directory / name).is_junction()]
            for name in files:
                add(directory / name, allow_other_db=True)
    readable = []
    for path in candidates:
        if is_sqlite(path):
            try:
                with closing(readonly(path)) as db:
                    tables = sqlite_tables(db)
                if set(TABLES).intersection(tables) or {"message", "conversation"}.issubset(tables):
                    readable.append(path)
            except sqlite3.Error:
                continue
    if not readable:
        if candidates:
            raise ValueError("找到了 NT_MSG 数据库，但没有可读取的明文消息表。请先确认它已解密。")
        raise ValueError("备份目录中找不到 NT_MSG 文件或 NT_MSG 下的 nt_msg.db / nt_msg_plain.db。")

    def priority(path):
        name = path.name.casefold()
        if name.startswith("nt_msg_plain"):
            return 0 if not re.search(r"_\d+\.", name) else 1
        if name in ("nt_msg", "nt_msg.db", "nt_msg.sqlite", "nt_msg.sqlite3"):
            return 2
        return 3 if name == "qq_archive.sqlite3" else 4

    best = min(priority(path) for path in readable)
    matches = [path for path in readable if priority(path) == best]
    if len(matches) != 1:
        names = "、".join(str(path.relative_to(folder)) for path in matches[:4])
        raise ValueError(f"找到了多个明文消息库（{names}），请在手动选择中指定一个文件。")
    data = named_child(folder, "NT_DATA")
    return matches[0], data if data and data.is_dir() else None


def saved_folder(settings):
    try:
        value = json.loads(settings.read_text(encoding="utf-8")).get("folder")
        return value if isinstance(value, str) else None
    except (OSError, ValueError, AttributeError):
        return None


def save_folder(settings, folder):
    with tempfile.TemporaryDirectory(prefix=".qq-settings-", dir=settings.parent) as temp:
        staged = Path(temp) / settings.name
        staged.write_text(json.dumps({"folder": str(folder) if folder else None}, ensure_ascii=False), encoding="utf-8")
        staged.replace(settings)


class ChatView:
    def __init__(self, source, library, workspace, backup_root=None):
        if not is_sqlite(source):
            raise ValueError("请选择已经解密的 QQ SQLite 数据库，或本地聊天归档数据库。")
        self.source = source
        self.library = library
        self.cache = media.MediaCache(source.parent, library if library and library.is_dir() else None)
        self.media_lock = Lock()
        self.id = secrets.token_hex(12)
        self.work = tempfile.TemporaryDirectory(prefix="qq-view-", dir=workspace)
        try:
            folder = Path(self.work.name)
            self.raw = folder / "source.db"
            self.index = folder / "view.db"
            snapshot(source, self.raw)
            self.metadata_files = {}
            self.metadata = {}
            for file, query in COMPANION.items():
                directories = [source.parent]
                if backup_root:
                    directories.extend([backup_root, named_child(backup_root, "NT_MSG")])
                if library and library.is_dir():
                    directories.append(library)
                candidates = (folder / file for folder in dict.fromkeys(directories) if folder and folder.is_dir())
                candidate = next((path for path in candidates if is_sqlite(path)), None)
                if candidate:
                    target = folder / file
                    try:
                        snapshot(candidate, target)
                    except sqlite3.Error:
                        target.unlink(missing_ok=True)
                    else:
                        self.metadata_files[file] = target
                self.metadata[file] = codec.optional_metadata(folder, file, query)
            if library and library.is_file():
                with closing(readonly(library)) as db:
                    if not {"media_blob", "message_media"}.issubset(sqlite_tables(db)):
                        raise ValueError("图片库数据库需要包含本地归档的媒体表。也可以直接选择图片文件夹。")
            self.build_index()
        except BaseException:
            self.work.cleanup()
            raise

    def build_index(self):
        with closing(readonly(self.raw)) as raw, closing(sqlite3.connect(self.index)) as index, index:
            tables = sqlite_tables(raw)
            self.is_archive = {"message", "conversation"}.issubset(tables)
            self.archive_has_media = {"media_blob", "message_media"}.issubset(tables)
            if not self.is_archive and not set(TABLES).intersection(tables):
                raise ValueError("未找到可展示的 QQ 消息表。")
            index.executescript("""
                CREATE TABLE entry (
                    id INTEGER PRIMARY KEY,
                    scope TEXT NOT NULL, peer TEXT NOT NULL, label TEXT NOT NULL,
                    sent_at INTEGER NOT NULL, sequence TEXT NOT NULL, sender TEXT NOT NULL,
                    sender_id TEXT NOT NULL, source_id TEXT NOT NULL,
                    body TEXT NOT NULL, attachments TEXT NOT NULL
                );
            """)
            if self.is_archive:
                entries = self.archive_entries(raw)
            else:
                entries = (entry for table, scope in TABLES.items() if table in tables
                           for entry in self.qq_entries(raw, table, scope))
            index.executemany("""
                INSERT INTO entry (scope, peer, label, sent_at, sequence, sender, sender_id, source_id, body, attachments)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, entries)
            index.executescript("""
                CREATE INDEX idx_entry_time ON entry (sent_at DESC, id DESC);
                CREATE INDEX idx_entry_session ON entry (scope, peer, sent_at DESC, id DESC);
            """)

    def qq_entries(self, db, table, scope):
        group_names = self.metadata["group_info.db"]
        names = self.metadata["profile_info.db"]
        faces = self.metadata["emoji.db"]
        columns = [
            "40001", "40021", "40020", "40050", "40003", "40090", "40093", "40800",
        ]
        actual = {name for _, name, *_ in db.execute(f"PRAGMA table_info({table})")}
        if "40800" not in actual:
            return
        select = ",".join(f'"{field}"' if field in actual else "NULL" for field in columns)
        for source_id, peer, sender, sent_at, seq, display, nickname, blob in db.execute(f"SELECT {select} FROM {table}"):
            peer = str(peer or "未知会话")
            label = (group_names if scope == "群聊" else names).get(peer) or peer
            author = display or nickname or names.get(str(sender)) or sender or "未知发送者"
            stamp = sent_at if isinstance(sent_at, int) else 0
            attachments = [asdict(item) for item in media.attachments(blob, faces)]
            yield (scope, peer, str(label), stamp, str(seq or ""), str(author), str(sender or ""),
                   str(source_id or ""), codec.message_body(blob, faces), json.dumps(attachments, ensure_ascii=False))

    def archive_entries(self, db):
        for scope, peer, label, sent_at, seq, sender, source_id, body in db.execute("""
            SELECT m.scope, m.peer, c.label, m.sent_at, m.sequence, m.sender, m.source_id, m.body
            FROM message m JOIN conversation c USING (scope, peer)
        """):
            attachments = []
            if self.archive_has_media:
                for position, title, filename in db.execute("""
                    SELECT position, label, filename FROM message_media
                    WHERE scope=? AND peer=? AND source_id=? ORDER BY position
                """, (scope, peer, source_id)):
                    attachments.append(asdict(media.Attachment(position, title, filename)))
            yield (scope, peer, label, sent_at, str(seq or ""), sender, "", source_id, body,
                   json.dumps(attachments, ensure_ascii=False))

    def summary(self):
        with closing(readonly(self.index)) as db:
            conversations = [{"scope": scope, "peer": peer, "label": label, "count": count}
                             for scope, peer, label, count in db.execute("""
                    SELECT scope, peer, label, COUNT(*) FROM entry
                    GROUP BY scope, peer, label ORDER BY MAX(sent_at) DESC, label
                """)]
        return {"view": self.id, "name": self.source.name,
                "count": sum(item["count"] for item in conversations), "conversations": conversations}

    def records(self, scope="", peer="", query="", offset=0, packaging=False, day=""):
        conditions, params = [], []
        if scope:
            conditions.append("scope=? AND peer=?")
            params.extend((scope, peer))
        if day:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
                raise ValueError("日期格式应为 YYYY-MM-DD。")
            try:
                start = datetime.combine(date.fromisoformat(day), time.min, BEIJING)
                end = start + timedelta(days=1)
            except (ValueError, OverflowError):
                raise ValueError("请选择有效日期。") from None
            conditions.append("sent_at > 0 AND sent_at >= ? AND sent_at < ?")
            params.extend((int(start.timestamp()), int(end.timestamp())))
        for word in query.casefold().split()[:15]:
            conditions.append("instr(lower(body || char(10) || sender || char(10) || label), ?) > 0")
            params.append(word)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        limit = "" if packaging else " LIMIT ? OFFSET ?"
        if not packaging:
            params.extend((PAGE_SIZE + 1, offset))
        with closing(readonly(self.index)) as db:
            statement = ("SELECT id,scope,peer,label,sent_at,sequence,sender,sender_id,source_id,body,attachments"
                         " FROM entry" + where + " ORDER BY sent_at DESC,id DESC" + limit)
            for number, role, peer_id, label, sent_at, seq, sender, sender_id, source_id, body, raw in db.execute(statement, params):
                yield {"id": number, "scope": role, "peer": peer_id, "label": label, "sent_at": sent_at,
                       "time": codec.format_time(sent_at), "sequence": seq, "sender": sender,
                       "sender_id": sender_id, "source_id": source_id, "body": body,
                       "attachments": json.loads(raw)}

    def route_records(self, **params):
        rows = list(self.records(**params))
        for row in rows:
            row["attachments"] = [{"label": item["label"], "filename": item["filename"],
                                   "url": f"/media/{self.id}/{row['id']}/{item['position']}"}
                                  for item in row["attachments"]]
        return {"items": rows[:PAGE_SIZE], "more": len(rows) > PAGE_SIZE}

    def asset(self, record, attachment):
        paths = []
        if self.archive_has_media:
            paths.append(self.raw)
        if self.library and self.library.is_file():
            paths.append(self.library)
        for path in paths:
            with closing(readonly(path)) as db:
                item = db.execute("""
                    SELECT b.content FROM message_media m JOIN media_blob b USING (digest)
                    WHERE m.scope=? AND m.peer=? AND m.source_id=? AND m.position=?
                    AND length(b.content) <= ?
                """, (record["scope"], record["peer"], record["source_id"], attachment["position"],
                      media.MEDIA_LIMIT)).fetchone()
                if item and media_format(item[0]):
                    return item[0]
        with self.media_lock:
            return self.cache.bytes_for(media.Attachment(**attachment))

    def routed_asset(self, message_id, position):
        with closing(readonly(self.index)) as db:
            row = db.execute("SELECT scope,peer,source_id,attachments FROM entry WHERE id=?", (message_id,)).fetchone()
        if row:
            scope, peer, source, attachments = row
            item = next((item for item in json.loads(attachments) if item["position"] == position), None)
            if item:
                return self.asset({"scope": scope, "peer": peer, "source_id": source}, item)
        return None

    def package(self, destination, template):
        if not destination.is_dir():
            raise ValueError("请选择已存在的本地保存目录。")
        title = "QQ聊天包_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        summary = self.summary()
        available = missing = 0
        prefix, suffix = template.split(PORTABLE_MARKER)
        with tempfile.TemporaryDirectory(prefix=".qq-pack-", dir=destination) as temp:
            package = Path(temp) / "package"
            package.mkdir()
            data_dir = package / "data"
            data_dir.mkdir()
            asset_dir = package / "media"
            asset_dir.mkdir()
            original_name = self.source.name
            shutil.copyfile(self.raw, data_dir / "source.sqlite3")
            for name, filename in self.metadata_files.items():
                shutil.copyfile(filename, data_dir / name)

            with ((package / "index.html").open("w", encoding="utf-8") as html,
                  (package / "messages.json").open("w", encoding="utf-8") as text,
                  (package / "messages.txt").open("w", encoding="utf-8-sig") as transcript):
                html.write(prefix)
                html.write('<script id="portable-data" type="application/json">')
                header = '{"summary":' + safe_json(summary) + ',"items":[\n'
                html.write(header)
                text.write(header)
                transcript.write(f"QQ 聊天记录 · {original_name}\n时间为北京时间。\n")
                separator = ""
                for record in self.records(packaging=True):
                    packaged = []
                    for attachment in record["attachments"]:
                        payload = self.asset(record, attachment)
                        kind = media_format(payload)
                        item = {key: attachment[key] for key in ("position", "label", "filename")}
                        if kind:
                            relative = Path("media") / hashlib.sha256(payload).hexdigest() / image_filename(item, kind[0])
                            target = package / relative
                            if not target.exists():
                                target.parent.mkdir(parents=True, exist_ok=True)
                                target.write_bytes(payload)
                            item["url"] = relative.as_posix()
                            available += 1
                        else:
                            item["url"] = None
                            missing += 1
                        packaged.append(item)
                    record["attachments"] = packaged
                    line = separator + safe_json(record)
                    text.write(line)
                    html.write(line)
                    separator = ",\n"
                    transcript.write(f"\n{record['time']}  {record['scope']} · {record['label']}  {record['sender']}\n{record['body']}\n")
                    for item in packaged:
                        label = item["filename"] or item["label"]
                        transcript.write(f"  [{item['label']}] {label} · {item['url'] or '原文件缺失'}\n")
                ending = "\n]}"
                text.write(ending + "\n")
                html.write(ending + "</script>")
                html.write(suffix)
            manifest = {"source": original_name, "records": summary["count"], "available_media_references": available,
                        "missing_media_references": missing,
                        "sqlite_files": ["data/source.sqlite3", *(f"data/{name}" for name in self.metadata_files)]}
            (package / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            number = 1
            while True:
                final = destination / (title if number == 1 else f"{title}_{number}")
                try:
                    if final.exists():
                        raise FileExistsError(final)
                    package.rename(final)
                    break
                except FileExistsError:
                    number += 1
        return {"path": str(final), "records": summary["count"], "available": available, "missing": missing}

def reveal_folder(folder):
    if sys.platform == "win32":
        os.startfile(folder)
        return

    command = {"darwin": "open", "linux": "xdg-open"}.get(sys.platform)
    executable = shutil.which(command) if command else None
    if not executable:
        raise OSError("未找到系统文件管理器。可以使用网页显示的保存路径。")
    try:
        subprocess.run(
            [executable, folder],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=12,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise OSError("无法打开系统文件管理器。可以使用网页显示的保存路径。") from error


def choose_path(kind):
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
        if kind == "directory":
            return filedialog.askdirectory(parent=root, title="选择本地文件夹", mustexist=True)
        return filedialog.askopenfilename(parent=root, title="选择已解密的 SQLite 数据库",
                                          filetypes=[("SQLite 数据库", "*.db *.sqlite *.sqlite3"), ("所有文件", "*")])
    finally:
        root.destroy()


class ViewerServer(ThreadingHTTPServer):
    def __init__(self, workspace, folder=None, settings=None, port=0):
        super().__init__(("127.0.0.1", port), Handler)
        self.workspace = workspace
        self.settings = settings or PROJECT_DIR / "qq_viewer_settings.json"
        self.folder_override = str(folder) if folder else None
        self.template = (PACKAGE_DIR / "viewer.html").read_text(encoding="utf-8-sig")
        self.token = secrets.token_urlsafe(32)
        self.host = f"127.0.0.1:{self.server_port}"
        self.cookie = f"qq_chat_{self.server_port}"
        self.views = {}
        self.views_lock = Lock()
        self.packages = set()
        self.picker_lock = Lock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, payload, content_type="application/json; charset=utf-8", status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(payload)

    def json_reply(self, payload, status=200):
        self.reply(safe_json(payload).encode("utf-8"), status=status)

    def admitted(self):
        if self.headers.get("Host") != self.server.host:
            return False
        cookie = SimpleCookie()
        cookie.load(self.headers.get("Cookie", ""))
        piece = cookie.get(self.server.cookie)
        return piece is not None and secrets.compare_digest(piece.value, self.server.token)

    def route(self):
        return urlsplit(self.path)

    def do_GET(self):
        url = self.route()
        args = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/" and self.headers.get("Host") == self.server.host:
            if secrets.compare_digest(args.get("open", "").encode(), self.server.token.encode()):
                self.send_response(303)
                self.send_header("Location", "/")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Set-Cookie",
                                 f"{self.server.cookie}={self.server.token}; Path=/; HttpOnly; SameSite=Strict")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        if url.path == "/chat" and self.headers.get("Host") == self.server.host:
            self.reply(b'<!doctype html><meta charset="utf-8"><script>location.replace("/")</script>'
                       b'<a href="/">QQ Chat</a>', "text/html; charset=utf-8")
            return
        if not self.admitted():
            if url.path == "/" and self.headers.get("Host") == self.server.host:
                self.reply('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                           '<title>QQ 聊天记录</title><h1>请先启动 QQ 聊天查看器</h1>'
                           '<p>运行 qq-chat-web 中的 start.sh，并在同一浏览器打开启动时显示的地址。</p>'
                           '<p><a href="/">重新打开聊天记录</a></p></html>'.encode("utf-8"),
                           "text/html; charset=utf-8", 403)
                return
            self.json_reply({"error": "请从本地启动器打开工具。"}, 403)
            return
        try:
            if url.path == "/":
                self.reply(self.server.template.encode("utf-8"), "text/html; charset=utf-8")
            elif url.path == "/api/settings":
                folder = saved_folder(self.server.settings)
                if not folder or not Path(folder).is_dir():
                    folder = str(DEFAULT_FOLDER) if DEFAULT_FOLDER.is_dir() else None
                self.json_reply({"folder": self.server.folder_override or folder})
            elif url.path == "/api/messages":
                with self.server.views_lock:
                    view = self.server.views[args.get("view")]
                    offset = int(args.get("offset", "0"))
                    if not 0 <= offset <= 2**31:
                        raise ValueError("页码超出范围。")
                    result = view.route_records(scope=args.get("scope", ""), peer=args.get("peer", ""),
                                                query=args.get("q", ""), offset=offset, day=args.get("day", ""))
                self.json_reply(result)
            elif match := re.fullmatch(r"/media/([a-f0-9]{24})/(\d{1,16})/(\d{1,10})", url.path):
                with self.server.views_lock:
                    view = self.server.views[match[1]]
                    payload = view.routed_asset(int(match[2]), int(match[3]))
                kind = media_format(payload)
                if kind:
                    self.reply(payload, kind[1])
                else:
                    self.json_reply({"error": "本地未找到原始文件。"}, 404)
            else:
                self.json_reply({"error": "找不到该资源。"}, 404)
        except KeyError:
            self.json_reply({"error": "当前数据库已关闭，请重新打开。"}, 404)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.json_reply({"error": str(error)}, 400)

    def do_POST(self):
        if not self.admitted() or self.headers.get("Origin") != f"http://{self.server.host}":
            self.json_reply({"error": "请从本地工具页面执行。"}, 403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 32768 or self.headers.get_content_type() != "application/json":
                raise ValueError("无效的请求。")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("无效的请求数据。")
            path = self.route().path
            if path == "/api/open":
                backup_root = None
                if data.get("folder"):
                    backup_root = self.local_path(data["folder"], "备份目录")
                    source, library = backup_source(backup_root)
                else:
                    source = self.local_path(data.get("database"), "数据库")
                    library = self.local_path(data["library"], "图片库") if data.get("library") else None
                    if library and not library.is_dir() and not is_sqlite(library):
                        raise ValueError("图片库应为本地文件夹或图片归档 SQLite 文件。")
                with self.server.views_lock:
                    view = ChatView(source, library, self.server.workspace, backup_root=backup_root)
                    self.server.views[view.id] = view
                    result = view.summary()
                    if backup_root:
                        result["backup_folder"] = str(backup_root)
                        result["media_folder"] = str(library) if library else None
                        if data.get("remember") and saved_folder(self.server.settings) != str(backup_root):
                            try:
                                save_folder(self.server.settings, backup_root)
                                self.server.folder_override = None
                            except OSError:
                                result["settings_error"] = "目录已打开，但无法更新默认目录设置。"
                self.json_reply(result)
            elif path == "/api/package":
                destination = self.local_path(data.get("folder"), "保存目录")
                with self.server.views_lock:
                    result = self.server.views[data.get("view")].package(destination, self.server.template)
                self.server.packages.add(result["path"])
                self.json_reply(result)
            elif path == "/api/reveal":
                folder = data.get("folder")
                if not isinstance(folder, str) or folder not in self.server.packages:
                    raise ValueError("只能打开本次打包生成的文件夹。")
                reveal_folder(folder)
                self.json_reply({"ok": True})
            elif path == "/api/pick":
                kind = data.get("kind")
                if kind not in ("directory", "database"):
                    raise ValueError("无法识别选择类型。")
                env = dict(os.environ, PYTHONIOENCODING="utf-8")
                with self.server.picker_lock:
                    result = subprocess.run([sys.executable, "-m", "qq_chat_viewer", "--pick", kind],
                                            cwd=PROJECT_DIR, capture_output=True, text=True, encoding="utf-8",
                                            env=env, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self.json_reply({"path": json.loads(result.stdout)})
            else:
                self.json_reply({"error": "找不到该操作。"}, 404)
        except KeyError:
            self.json_reply({"error": "当前数据库已关闭，请重新打开。"}, 404)
        except subprocess.CalledProcessError:
            self.json_reply({"error": "无法打开系统选择器，可以直接粘贴路径。"}, 400)
        except (OSError, sqlite3.Error, ValueError) as error:
            self.json_reply({"error": str(error)}, 400)

    @staticmethod
    def local_path(value, name):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"请填写{name}路径。")
        path = Path(value.strip().strip('"')).expanduser()
        if not path.is_absolute():
            raise ValueError(f"请填写{name}的完整路径。")
        return path.resolve(strict=True)


def main():
    parser = argparse.ArgumentParser(description="QQ 聊天记录本地网页查看和打包")
    parser.add_argument("--pick", choices=("directory", "database"), help=argparse.SUPPRESS)
    parser.add_argument("--no-browser", action="store_true", help="只启动服务，不自动打开浏览器")
    parser.add_argument("--refresh-calendar", action="store_true", help="生成旅行日历的离线聊天索引")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="本机端口（默认 8765，0 表示自动分配）")
    parser.add_argument("--folder", type=Path, help="启动后直接打开指定的 QQ 备份目录")
    parser.add_argument("backup", nargs="?", type=Path, help="也可直接传入备份目录")
    args = parser.parse_args()
    if args.folder and args.backup:
        parser.error("只需指定一个备份目录")
    folder = args.folder or args.backup
    if args.pick:
        print(json.dumps(choose_path(args.pick), ensure_ascii=False))
        return
    if args.refresh_calendar:
        from .calendar_export import export_calendar

        backup_root = (folder or DEFAULT_FOLDER).resolve()
        try:
            output = export_calendar(backup_root)
        except (OSError, ValueError, sqlite3.Error) as error:
            parser.exit(1, f"生成聊天索引失败：{error}\n")
        print(f"已更新聊天索引：{output}")
        return
    with tempfile.TemporaryDirectory(prefix="qq-chat-web-") as temp, ViewerServer(
        Path(temp), folder=folder.resolve() if folder else None, port=args.port
    ) as server:
        address = f"http://{server.host}/?open={server.token}"
        print("QQ 聊天网页 · 关闭此窗口退出", flush=True)
        print(address, flush=True)
        if not args.no_browser:
            webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            for view in server.views.values():
                view.work.cleanup()

