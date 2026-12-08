"""Resolve and render images already available in local QQ storage."""

from collections import defaultdict
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re

from . import message_codec as codec


IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
CACHE_SUBFOLDERS = ("Pic", "Image", "Images", "Emoji", "Media", "MsgAttach")
MEDIA_LIMIT = 20 * 1024 * 1024


@dataclass(frozen=True)
class Attachment:
    position: int
    label: str
    filename: str
    hint: str = ""
    emoji: int | None = None


def attachments(blob, emoji_names):
    result = []
    if not blob:
        return result
    try:
        for position, (field, element) in enumerate(codec.wire_fields(blob)):
            if field != 40800 or not isinstance(element, bytes):
                continue
            try:
                pairs = list(codec.wire_fields(element))
            except ValueError:
                continue
            data = dict(pairs)
            kind = data.get(45002)
            if kind == 2:
                name = codec.field_text(data.get(45402)).replace("\\", "/").rsplit("/", 1)[-1]
                hint = codec.field_text(data.get(45812))
                label = next((codec.field_text(value).strip("[]") for key, value in pairs
                              if key == 45815 and codec.field_text(value)), "图片")
                result.append(Attachment(position, label, name, hint))
            elif kind == 6 and isinstance(data.get(47601), int):
                emoji_id = data[47601]
                name = codec.field_text(data.get(47602)) or emoji_names.get(str(emoji_id), "")
                label = name.strip("/[]") if name else f"QQ 表情 {emoji_id}"
                result.append(Attachment(position, label, f"{emoji_id}.png", emoji=emoji_id))
    except (TypeError, ValueError):
        pass
    return result


def looks_like_image(payload):
    return (payload.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a", b"BM"))
            or payload[:4] == b"RIFF" and payload[8:12] == b"WEBP")


def read_image(path):
    try:
        with path.open("rb") as stream:
            data = stream.read(MEDIA_LIMIT + 1)
    except (OSError, ValueError):
        return None
    return data if 0 < len(data) <= MEDIA_LIMIT and looks_like_image(data) else None


def cache_stem(path):
    stem = path.stem.lower()
    match = re.fullmatch(r"([0-9a-f]{32})(?:[_-].+)?", stem)
    return match[1] if match else stem


class MediaCache:
    def __init__(self, folder, library=None):
        self.folder = folder.resolve()
        self.library = library.resolve() if library else None
        self.qq_root = (Path.home() / "Documents" / "Tencent Files").resolve()
        nt_roots = [self.folder / "nt_data", self.folder / "nt_qq" / "nt_data"]
        if self.library:
            nt_roots.extend([self.library, self.library / "nt_data", self.library / "nt_qq" / "nt_data"])
            if self.library.name.lower() == "emoji":
                nt_roots.append(self.library.parent)
        if self.folder.name.lower() == "nt_db":
            nt_roots.append(self.folder.parent / "nt_data")
            if self.folder.parent.name.lower() == "nt_qq":
                nt_roots.append(self.qq_root / self.folder.parent.parent.name / "nt_qq" / "nt_data")
        if self.folder.name.isdecimal():
            nt_roots.append(self.qq_root / self.folder.name / "nt_qq" / "nt_data")
        self.roots = list(dict.fromkeys(path.resolve() for path in nt_roots if path.is_dir()))
        self.index = None

    def hinted_path(self, attachment):
        hint = attachment.hint
        if not hint or not attachment.filename:
            return None
        try:
            path = Path(hint).resolve(strict=True)
        except (ValueError, OSError):
            return None
        if path.name.casefold() != attachment.filename.casefold():
            return None
        if any(path.is_relative_to(root) for root in self.roots):
            return path
        if path.is_relative_to(self.qq_root):
            relative = [part.casefold() for part in path.relative_to(self.qq_root).parts]
            if len(relative) >= 4 and relative[1:3] == ["nt_qq", "nt_data"]:
                root = self.qq_root / path.relative_to(self.qq_root).parts[0] / "nt_qq" / "nt_data"
                if root not in self.roots:
                    self.roots.append(root)
                    self.index = None
                return path
        return None

    def build_index(self):
        indexed = defaultdict(list)
        search_roots = [root / directory for root in [*self.roots, self.folder]
                        for directory in CACHE_SUBFOLDERS if (root / directory).is_dir()]
        if self.library:
            search_roots.insert(0, self.library)
        for directory in dict.fromkeys(search_roots):
            for parent, subdirs, files in os.walk(directory, followlinks=False):
                subdirs[:] = [name for name in subdirs if name.lower() != "baseemojisyastems"]
                for filename in files:
                    path = Path(parent) / filename
                    if path.suffix.lower() in IMAGE_SUFFIXES and not path.is_symlink():
                        indexed[cache_stem(path)].append(path)
        self.index = indexed

    def bytes_for(self, attachment):
        return self._bytes_for(attachment.filename, attachment.hint, attachment.emoji)

    @lru_cache(maxsize=4)
    def _bytes_for(self, filename, hint, emoji):
        if emoji is not None:
            for root in [*self.roots, self.folder]:
                base = root / "Emoji" / "BaseEmojiSyastems" / "EmojiSystermResource" / str(emoji)
                for variant in ("apng", "png"):
                    data = read_image(base / variant / filename)
                    if data:
                        return data
            if not self.library:
                return None
        if not filename or Path(filename).suffix.lower() not in IMAGE_SUFFIXES:
            return None
        hinted = self.hinted_path(Attachment(0, "", filename, hint))
        if hinted:
            data = read_image(hinted)
            if data:
                return data
        direct = self.folder / filename
        with suppress(OSError, ValueError):
            if direct.resolve().is_relative_to(self.folder):
                data = read_image(direct)
                if data:
                    return data
        if self.index is None:
            self.build_index()
        candidates = self.index.get(cache_stem(Path(filename)), [])
        for path in sorted(candidates, key=lambda p: (
            p.name.lower() != filename.lower(), "ori" not in {part.casefold() for part in p.parts}
        )):
            data = read_image(path)
            if data:
                return data
        return None



