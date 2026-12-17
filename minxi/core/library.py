"""动漫管理：扫描两个根目录 → 构建索引 → 搜索 / 在线元数据。

设计要点：

* **扫描只读**：遍历番剧 / 剧场版根目录，把每个顶层文件夹当作一部作品，
  清点全部文件与空目录，不打开容器、不写任何文件。
* **构建写独立的索引 JSON**：在扫描结果上做资源分类，解析 MKV / MP4 的内嵌
  字幕与音轨、配对同名的外挂字幕 / 独立音轨，把 CD 专辑按目录归并成资源。
  构建分两种：``local`` 纯本地规则；``ai`` 在本地结果上请大模型补全标题
  （中文 / 日文 / 罗马音）并纠正拿不准的视频类型。索引不存进 config.json。
* **在线元数据**由单独的按钮触发（Bangumi），封面缓存到索引同级的 covers/。
* 索引 JSON 只依赖标准库，结构稳定，后续可视化直接读它即可。
"""

from __future__ import annotations

import copy
import difflib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable

from . import config as config_mod
from . import fs, llm, media, mkv, mp4, subcheck

LogFn = Callable[[str], None] | None

INDEX_VERSION = 1
INDEX_DIR_NAME = "library"
INDEX_FILE_NAME = "index.json"
COVERS_DIR_NAME = "covers"

CATEGORY_TV = "tv"
CATEGORY_MOVIE = "movie"
CATEGORY_LABELS = {CATEGORY_TV: "番剧", CATEGORY_MOVIE: "剧场版"}
CATEGORY_KEYS = (CATEGORY_TV, CATEGORY_MOVIE)

# ------------------------------------------------------------------ 资源类型

TYPE_EPISODE = "episode"
TYPE_MOVIE = "movie"
TYPE_OVA = "ova"
TYPE_SP = "sp"
TYPE_NC = "nc"
TYPE_PV = "pv"
TYPE_CM = "cm"
TYPE_MENU = "menu"
TYPE_MINI = "mini"
TYPE_REMIX = "remix"
TYPE_MUSIC = "music"
TYPE_IV = "iv"
TYPE_DRAMA = "drama"
TYPE_UNKNOWN = "unknown_video"
TYPE_CD = "cd"

TYPE_LABELS: dict[str, str] = {
    TYPE_EPISODE: "正片",
    TYPE_MOVIE: "剧场版",
    TYPE_OVA: "OVA/OAD",
    TYPE_SP: "SP/特典",
    TYPE_NC: "NC",
    TYPE_PV: "PV/预告",
    TYPE_CM: "CM/广告",
    TYPE_MENU: "Menu/菜单",
    TYPE_MINI: "迷你动画",
    TYPE_REMIX: "Remix",
    TYPE_MUSIC: "音乐影像",
    TYPE_IV: "IV",
    TYPE_DRAMA: "Drama",
    TYPE_UNKNOWN: "未知视频",
    TYPE_CD: "CD/音乐专辑",
}

_TYPE_TAGS: dict[str, str] = {
    TYPE_OVA: "OVA",
    TYPE_SP: "SP",
    TYPE_NC: "NC",
    TYPE_PV: "PV",
    TYPE_CM: "CM",
    TYPE_MENU: "Menu",
    TYPE_MINI: "迷你",
    TYPE_REMIX: "Remix",
    TYPE_MUSIC: "Music",
    TYPE_IV: "IV",
    TYPE_DRAMA: "Drama",
}

_KIND_TO_TYPE = {
    media.KIND_NORMAL: TYPE_EPISODE,
    media.KIND_MOVIE: TYPE_MOVIE,
    media.KIND_MINI: TYPE_MINI,
    media.KIND_OVA: TYPE_OVA,
    media.KIND_SP: TYPE_SP,
    media.KIND_NC: TYPE_NC,
    media.KIND_PV: TYPE_PV,
    media.KIND_CM: TYPE_CM,
    media.KIND_MENU: TYPE_MENU,
    media.KIND_REMIX: TYPE_REMIX,
    media.KIND_MUSIC: TYPE_MUSIC,
    media.KIND_IV: TYPE_IV,
    media.KIND_DRAMA: TYPE_DRAMA,
}

VIDEO_TYPES = tuple(TYPE_LABELS)  # 允许 AI 判定的视频类型
_AI_ALLOWED_TYPES = frozenset(VIDEO_TYPES) - {TYPE_CD}

_TYPE_ORDER = {
    TYPE_EPISODE: 0,
    TYPE_MOVIE: 1,
    TYPE_MINI: 2,
    TYPE_OVA: 3,
    TYPE_SP: 4,
    TYPE_NC: 5,
    TYPE_PV: 6,
    TYPE_CM: 7,
    TYPE_REMIX: 8,
    TYPE_MUSIC: 9,
    TYPE_IV: 10,
    TYPE_DRAMA: 11,
    TYPE_MENU: 12,
    TYPE_UNKNOWN: 13,
    TYPE_CD: 14,
}

ACCESSORY_LABELS: dict[str, str] = {
    "subtitle": "外挂字幕",
    "audio": "独立音轨",
    "font": "字体",
    "image": "图片/扫描图",
    "archive": "压缩包",
    "torrent": "种子",
    "text": "文本",
    "other": "其他",
}

VIDEO_EXTS: tuple[str, ...] = (
    ".mkv", ".mp4", ".avi", ".m2ts", ".ts", ".mov", ".webm", ".wmv", ".flv", ".rmvb", ".m4v",
)
SUBtitle_EXTS = subcheck.EXTERNAL_EXTS
AUDIO_TRACK_EXTS: tuple[str, ...] = (
    ".flac", ".mp3", ".wav", ".ape", ".m4a", ".ogg", ".opus", ".aac", ".wv", ".dsf", ".aiff", ".aif",
)
FONT_EXTS: tuple[str, ...] = (".ttf", ".otf", ".ttc", ".otc", ".woff", ".woff2")
IMAGE_EXTS: tuple[str, ...] = (
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".avif",
)
ARCHIVE_EXTS: tuple[str, ...] = (".zip", ".rar", ".7z", ".tar", ".gz", ".iso")
TEXT_EXTS: tuple[str, ...] = (
    ".txt", ".log", ".cue", ".mhtml", ".html", ".htm", ".nfo", ".sfv", ".md5",
    ".xml", ".json", ".md", ".url", ".ini", ".yaml", ".yml",
)
_SUB_DIR_NAMES = frozenset(subcheck.SUB_DIR_NAMES) | {"subtitles", "subtitle"}


class MetadataError(RuntimeError):
    """在线元数据请求失败，消息可直接展示给用户。"""


# ------------------------------------------------------------------ 通用小工具


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _log(log: LogFn, message: str) -> None:
    if log is not None:
        log(message)


def human_size(size: float) -> str:
    """把字节数写成 1.2 GB 这样的短文本。"""
    value = float(size or 0)
    units = ("B", "KB", "MB", "GB", "TB")
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def _norm_title(text: str) -> str:
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


def _ext(name: str) -> str:
    return PurePosixPath(name).suffix.lower()


def _first_bracket(name: str) -> str:
    match = re.match(r"^\[([^\[\]]+)\]", name)
    return match.group(1).strip() if match else ""


_RESOLUTION_RE = re.compile(
    r"(?<![0-9A-Za-z])(2160[pP]|1080[pP]|720[pP]|480[pP]|4[kK]|8[kK])(?![0-9A-Za-z])"
)


def _resolution_of(name: str) -> str:
    match = _RESOLUTION_RE.search(name)
    if match:
        token = match.group(1).upper()
        if token == "4K":
            return "2160P"
        if token == "8K":
            return "4320P"
        return token
    match = re.search(r"\d{3,4}\s*[xX]\s*(\d{3,4})", name)
    if match:
        return f"{match.group(1)}P"
    if re.search(r"(?<![0-9A-Za-z])4[Kk](?![0-9A-Za-z])", name):
        return "2160P"
    return ""


def _channels_of(name: str) -> str:
    match = re.search(r"(?<!\d)(\d\.\d)\s*ch\b", name, re.IGNORECASE)
    return f"{match.group(1)}ch" if match else ""


def _label_for(vtype: str, episode: int | None, season: int | None) -> str:
    if vtype == TYPE_EPISODE:
        if episode is not None:
            if season is not None:
                return f"S{season:02d}E{episode:02d}"
            return f"{episode:02d}"
        return "正片"
    if vtype == TYPE_MOVIE:
        return "剧场版"
    tag = _TYPE_TAGS.get(vtype, "")
    if tag and episode is not None:
        return f"{tag}{episode:02d}"
    return TYPE_LABELS.get(vtype, vtype)


# ------------------------------------------------------------------ 索引文件位置


def default_index_path() -> Path:
    return config_mod.app_dir() / INDEX_DIR_NAME / INDEX_FILE_NAME


def resolve_index_path(raw: str | os.PathLike[str] | None = None) -> Path:
    """配置里记的索引路径（留空用默认位置）。"""
    text = str(raw or "").strip().strip('"').strip("'")
    if not text:
        return default_index_path()
    return Path(os.path.expandvars(os.path.expanduser(text)))


def normalize_index_setting(raw: str) -> tuple[str, str]:
    """校对设置页填的索引路径，返回 (存进配置的值, 错误说明)。空值表示默认位置。"""
    text = (raw or "").strip().strip('"').strip("'")
    if not text:
        return "", ""
    path = Path(os.path.expandvars(os.path.expanduser(text)))
    if not path.is_absolute():
        return "", "索引文件要填绝对路径，例如 D:\\minxi\\index.json，或留空使用默认位置。"
    if text.endswith(("\\", "/")) or path.is_dir():
        path = path / INDEX_FILE_NAME
    elif path.suffix == "":
        path = path.with_name(path.name + ".json")
    if path.suffix.lower() != ".json":
        return "", "索引文件要以 .json 结尾。"
    return str(path), ""


def covers_dir_for(index_file: str | os.PathLike[str] | None = None) -> Path:
    return resolve_index_path(index_file).parent / COVERS_DIR_NAME


def cover_path(index_file: str | os.PathLike[str] | None, metadata: dict | None) -> Path | None:
    """元数据封面在本地缓存的路径（没有就返回 None）。"""
    if not metadata:
        return None
    rel = metadata.get("cover_file") or ""
    if not rel:
        return None
    path = resolve_index_path(index_file).parent / rel
    return path if path.is_file() else None


def load_index(raw: str | os.PathLike[str] | None = None) -> dict | None:
    """读取索引；不存在、损坏或结构不对时返回 None，不抛异常。"""
    path = resolve_index_path(raw)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("works"), list):
        return None
    return data


def save_index(library: dict, raw: str | os.PathLike[str] | None = None) -> Path:
    """原子写入索引（先写临时文件再替换），返回实际路径。"""
    path = resolve_index_path(raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(
        json.dumps(library, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    os.replace(temp, path)
    return path


# ------------------------------------------------------------------ 扫描（只读）


def _scan_work(work_dir: Path, category: str) -> dict:
    work_id = f"{category}:{work_dir.name}"
    files: list[dict] = []
    empty_dirs: list[str] = []
    try:
        for dirpath, dirnames, filenames in os.walk(work_dir):
            dirnames.sort(key=lambda name: fs.natural_key(name.casefold()))
            filenames.sort(key=lambda name: fs.natural_key(name.casefold()))
            current = Path(dirpath)
            rel_dir = current.relative_to(work_dir).as_posix()
            if not dirnames and not filenames and rel_dir != ".":
                empty_dirs.append(rel_dir)
                continue
            for name in filenames:
                full = current / name
                try:
                    stat = full.stat()
                except OSError:
                    continue
                rel = name if rel_dir == "." else f"{rel_dir}/{name}"
                files.append(
                    {
                        "rel": rel,
                        "name": name,
                        "ext": _ext(name),
                        "size": int(stat.st_size),
                        "mtime": float(stat.st_mtime),
                    }
                )
    except OSError:
        pass
    files.sort(key=lambda item: fs.natural_key(item["rel"].casefold()))
    empty_dirs.sort(key=lambda rel: fs.natural_key(rel.casefold()))
    return {
        "id": work_id,
        "category": category,
        "title": work_dir.name,
        "folder": work_dir.name,
        "path": str(work_dir),
        "files": files,
        "empty_dirs": empty_dirs,
    }


def scan(tv_root: str, movie_root: str, *, log: LogFn = None) -> dict:
    """只读扫描两个根目录，清点所有文件资产与空目录。"""
    roots = {"tv": (tv_root or "").strip(), "movie": (movie_root or "").strip()}
    result: dict = {
        "scanned_at": _iso_now(),
        "roots": roots,
        "works": [],
        "problems": [],
    }
    for category in CATEGORY_KEYS:
        label = CATEGORY_LABELS[category]
        raw = roots[category]
        if not raw:
            result["problems"].append(f"还没有在设置里填写{label}根目录。")
            continue
        root = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not root.is_dir():
            result["problems"].append(f"{label}根目录不存在：{root}")
            continue
        _log(log, f"扫描{label}根目录：{root}")
        try:
            children = sorted(
                (item for item in root.iterdir() if item.is_dir()),
                key=lambda item: fs.natural_key(item.name.casefold()),
            )
        except OSError as exc:
            result["problems"].append(f"读取{label}根目录失败：{exc}")
            continue
        for work_dir in children:
            result["works"].append(_scan_work(work_dir, category))
    result["summary"] = _scan_stats(result)
    return result


def _scan_stats(scan_result: dict) -> dict:
    by_category = {
        cat: {"works": 0, "files": 0, "size": 0} for cat in CATEGORY_KEYS
    }
    ext_counts: dict[str, int] = {}
    total_files = 0
    total_size = 0
    for work in scan_result.get("works", []):
        cat = work.get("category", CATEGORY_TV)
        bucket = by_category.setdefault(cat, {"works": 0, "files": 0, "size": 0})
        bucket["works"] += 1
        for item in work.get("files", []):
            size = int(item.get("size") or 0)
            bucket["files"] += 1
            bucket["size"] += size
            total_files += 1
            total_size += size
            ext = item.get("ext") or "(无后缀)"
            ext_counts[ext] = ext_counts.get(ext, 0) + 1
    return {
        "works": len(scan_result.get("works", [])),
        "files": total_files,
        "size": total_size,
        "by_category": by_category,
        "ext_counts": dict(sorted(ext_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
    }


def scan_summary(scan_result: dict) -> str:
    stats = scan_result.get("summary") or _scan_stats(scan_result)
    cats = stats.get("by_category", {})
    tv = cats.get(CATEGORY_TV, {"works": 0})
    movie = cats.get(CATEGORY_MOVIE, {"works": 0})
    text = (
        f"{stats.get('works', 0)} 部作品（番剧 {tv.get('works', 0)} / 剧场版 {movie.get('works', 0)}）"
        f" · {stats.get('files', 0)} 个文件 · {human_size(stats.get('size', 0))}"
    )
    problems = scan_result.get("problems") or []
    if problems:
        text += f" · {len(problems)} 个提示"
    return text


# ------------------------------------------------------------------ 工作区构建


class _StemIndex:
    """按文件名主干匹配同名外挂字幕 / 独立音轨（与 subcheck 里的做法一致）。"""

    def __init__(self, rels: list[str]) -> None:
        pairs = sorted((PurePosixPath(rel).stem.casefold(), rel) for rel in rels)
        self._keys = [key for key, _ in pairs]
        self._rels = [rel for _, rel in pairs]

    def match(self, video_stem: str) -> list[str]:
        stem = video_stem.casefold()
        found: list[str] = []
        for key, rel in zip(self._keys, self._rels):
            if key == stem or key.startswith(stem + ".") or key.startswith(stem + " "):
                found.append(rel)
        return found


def _apply_container(base: dict, info: mkv.MkvInfo) -> dict:
    """把 mkv / mp4 解析出的轨道信息填进资源字段（两种容器接口一致）。"""
    base["container_parsed"] = True
    if info.error:
        base["container_error"] = info.error
        return base
    base["embedded_subtitles"] = [
        {
            "codec": track.codec_label,
            "lang": track.lang_label,
            "lang_code": track.lang_code,
            "name": track.name,
            "forced": track.forced,
            "default": track.default,
        }
        for track in info.subtitles
    ]
    base["audio_tracks"] = [
        {
            "codec": track.codec_label,
            "lang": track.lang_label,
            "name": track.name,
        }
        for track in info.audios
    ]
    base["video_track_count"] = len(info.videos)
    return base


def _container_info(abs_path: Path, ext: str) -> dict:
    base = {
        "container": ext.lstrip("."),
        "container_parsed": False,
        "container_error": "",
        "container_note": "",
        "embedded_subtitles": [],
        "audio_tracks": [],
        "video_track_count": 0,
    }
    if ext in (".mkv", ".webm"):
        return _apply_container(base, mkv.read_info(abs_path))
    if ext in (".mp4", ".m4v", ".mov"):
        return _apply_container(base, mp4.read_info(abs_path))
    return base


def _subtitle_entry(item: dict, sub: subcheck.ExternalSub) -> dict:
    return {
        "rel": item["rel"],
        "name": item["name"],
        "ext": item["ext"],
        "size": item["size"],
        "labels": list(sub.labels),
        "flags": list(sub.flags),
    }


_SEASON_EP_DOT = re.compile(
    r"第\s*([0-9一二三四五六七八九十两]+)\s*[季期部][\s._\-]*(\d{1,3})(?=\D|$)"
)
_DASH_EP_RES = re.compile(
    r"[-–—]\s*(\d{1,3})(?=\s+\d{3,4}(?:[pP]|[xX]\d{2,4}))"
)
_SPECIAL_WORD = re.compile(r"特别篇|特別篇|特别编|特別編|番外篇")


def _supplement_video(
    name: str,
    vtype: str,
    episode: int | None,
    season: int | None,
    category: str,
) -> tuple[str, int | None, int | None]:
    """media.py 没覆盖到的常见写法（只影响动漫管理，不改动其它工具）。"""
    stem = PurePosixPath(name).stem
    if category == CATEGORY_TV and vtype in (TYPE_EPISODE, TYPE_UNKNOWN):
        if episode is None:
            match = _SEASON_EP_DOT.search(stem)
            if match:
                season_no = media.cn_to_int(match.group(1))
                episode_no = int(match.group(2))
                if season_no and episode_no:
                    return TYPE_EPISODE, episode_no, season_no
            match = _DASH_EP_RES.search(stem)
            if match:
                return TYPE_EPISODE, int(match.group(1)), season
        if vtype == TYPE_UNKNOWN and _SPECIAL_WORD.search(stem):
            return TYPE_SP, episode, season
    return vtype, episode, season


def _video_resource(
    item: dict,
    *,
    category: str,
    work_id: str,
    work_path: str,
) -> dict:
    abs_path = Path(work_path) / item["rel"]
    parsed = media.parse(abs_path)
    kind = parsed.kind
    episode = parsed.episode
    season = parsed.season
    vtype = _KIND_TO_TYPE.get(kind, TYPE_EPISODE)
    if kind == media.KIND_NORMAL:
        if category == CATEGORY_MOVIE:
            vtype = TYPE_MOVIE
            episode, season = None, None
        elif episode is not None:
            vtype = TYPE_EPISODE
        else:
            vtype = TYPE_UNKNOWN
    elif vtype == TYPE_MOVIE:
        episode, season = None, None
    vtype, episode, season = _supplement_video(
        item["name"], vtype, episode, season, category
    )
    container = _container_info(abs_path, item["ext"])
    resource = {
        "id": f"{work_id}|{item['rel']}",
        "kind": "video",
        "type": vtype,
        "type_label": TYPE_LABELS.get(vtype, vtype),
        "type_source": "rule",
        "rel": item["rel"],
        "name": item["name"],
        "ext": item["ext"],
        "size": item["size"],
        "mtime": item["mtime"],
        "episode": episode,
        "season": season,
        "label": _label_for(vtype, episode, season),
        "group": _first_bracket(item["name"]),
        "resolution": _resolution_of(item["name"]),
        "external_subtitles": [],
        "audio_sidecars": [],
    }
    resource.update(container)
    return resource


def _accessory_type(rel: str, ext: str) -> str:
    name = PurePosixPath(rel).name.casefold()
    parents = [part.casefold() for part in PurePosixPath(rel).parts[:-1]]
    if ext in FONT_EXTS:
        return "font"
    if any(part in {"fonts", "font"} for part in parents):
        return "font"
    if ext in IMAGE_EXTS:
        return "image"
    if ext == ".torrent":
        return "torrent"
    if ext in ARCHIVE_EXTS:
        if "font" in name:
            return "font"
        return "archive"
    if ext in TEXT_EXTS:
        return "text"
    return "other"


def _resource_sort_key(resource: dict) -> tuple:
    return (
        _TYPE_ORDER.get(resource.get("type", ""), 50),
        resource.get("season") if resource.get("season") is not None else 0,
        resource.get("episode") if resource.get("episode") is not None else 9999,
        fs.natural_key(str(resource.get("name", "")).casefold()),
        fs.natural_key(str(resource.get("rel", "")).casefold()),
    )


def _work_stats(
    resources: list[dict],
    accessories: list[dict],
    *,
    total_size: int,
    video_size: int,
    file_count: int,
) -> dict:
    videos = [r for r in resources if r.get("kind") == "video"]
    return {
        "resource_count": len(resources),
        "video_count": len(videos),
        "episode_count": sum(1 for r in videos if r["type"] == TYPE_EPISODE),
        "movie_count": sum(1 for r in videos if r["type"] == TYPE_MOVIE),
        "extra_video_count": sum(
            1 for r in videos if r["type"] not in (TYPE_EPISODE, TYPE_MOVIE)
        ),
        "unknown_count": sum(1 for r in videos if r["type"] == TYPE_UNKNOWN),
        "cd_album_count": sum(1 for r in resources if r.get("kind") == "cd"),
        "accessory_count": len(accessories),
        "subtitle_video_count": sum(
            1
            for r in videos
            if r.get("embedded_subtitles") or r.get("external_subtitles")
        ),
        "total_size": total_size,
        "video_size": video_size,
        "file_count": file_count,
    }


def _refresh_work_stats(work: dict) -> None:
    old = work.get("stats") or {}
    work["stats"] = _work_stats(
        work.get("resources", []),
        work.get("accessories", []),
        total_size=int(old.get("total_size", 0)),
        video_size=int(old.get("video_size", 0)),
        file_count=int(old.get("file_count", 0)),
    )


def _chapter_hints(empty_dirs: Iterable[str]) -> list[dict]:
    hints: list[dict] = []
    for rel in empty_dirs:
        name = PurePosixPath(rel).name
        match = re.match(r"^(\d{1,3})[\s._\-、:：]*(.+)$", name)
        if not match:
            continue
        hints.append(
            {
                "episode": int(match.group(1)),
                "name": match.group(2).strip(),
                "rel": rel,
            }
        )
    hints.sort(key=lambda item: (item["episode"], item["name"]))
    return hints


def _build_work(scan_work: dict, old_work: dict | None) -> dict:
    category = scan_work.get("category", CATEGORY_TV)
    work_id = scan_work["id"]
    work_path = scan_work["path"]
    files: list[dict] = scan_work.get("files", [])
    title = scan_work["title"]

    video_files: list[dict] = []
    subtitle_files: list[dict] = []
    mka_files: list[dict] = []
    audio_files: list[dict] = []
    other_files: list[dict] = []
    for item in files:
        ext = item.get("ext", "")
        if ext == ".mka":
            mka_files.append(item)
        elif ext in VIDEO_EXTS:
            video_files.append(item)
        elif ext in SUBtitle_EXTS:
            subtitle_files.append(item)
        elif ext in AUDIO_TRACK_EXTS:
            audio_files.append(item)
        else:
            other_files.append(item)

    sub_index = _StemIndex([item["rel"] for item in subtitle_files])
    mka_index = _StemIndex([item["rel"] for item in mka_files])
    sub_by_rel = {item["rel"]: item for item in subtitle_files}
    mka_by_rel = {item["rel"]: item for item in mka_files}
    taken_subs: set[str] = set()
    taken_mka: set[str] = set()

    resources: list[dict] = []
    for item in video_files:
        resource = _video_resource(
            item, category=category, work_id=work_id, work_path=work_path
        )
        stem = PurePosixPath(item["rel"]).stem
        for rel in sub_index.match(stem):
            if rel in taken_subs:
                continue
            taken_subs.add(rel)
            sub = subcheck.external_sub(Path(rel))
            resource["external_subtitles"].append(_subtitle_entry(sub_by_rel[rel], sub))
        for rel in mka_index.match(stem):
            if rel in taken_mka:
                continue
            taken_mka.add(rel)
            sidecar = mka_by_rel[rel]
            resource["audio_sidecars"].append(
                {
                    "rel": rel,
                    "name": sidecar["name"],
                    "ext": sidecar["ext"],
                    "size": sidecar["size"],
                    "channels": _channels_of(sidecar["name"]),
                }
            )
        resources.append(resource)

    # CD 专辑：同一个目录下的音轨文件归为一张专辑
    albums: dict[str, list[dict]] = {}
    for item in audio_files:
        parent = PurePosixPath(item["rel"]).parent.as_posix()
        albums.setdefault(parent, []).append(item)
    album_by_dir: dict[str, str] = {}
    for parent, tracks in albums.items():
        tracks.sort(key=lambda track: fs.natural_key(track["name"].casefold()))
        album_name = title if parent == "." else PurePosixPath(parent).name
        album_id = f"{work_id}|cd:{parent}"
        album_by_dir[parent] = album_id
        resources.append(
            {
                "id": album_id,
                "kind": "cd",
                "type": TYPE_CD,
                "type_label": TYPE_LABELS[TYPE_CD],
                "type_source": "folder",
                "rel": parent,
                "name": album_name,
                "size": sum(int(track["size"]) for track in tracks),
                "mtime": max(float(track["mtime"]) for track in tracks),
                "track_count": len(tracks),
                "tracks": [
                    {
                        "rel": track["rel"],
                        "name": track["name"],
                        "ext": track["ext"],
                        "size": track["size"],
                    }
                    for track in tracks
                ],
            }
        )

    resources.sort(key=_resource_sort_key)

    # 附属文件：没配到视频的外挂字幕 / 独立音轨，以及字体、图片、种子等
    accessories: list[dict] = []

    def _add_accessory(item: dict, atype: str, attached_to: str | None = None) -> None:
        rel = item["rel"]
        parent_parts = PurePosixPath(rel).parents
        album_id = None
        for parent in parent_parts:
            key = parent.as_posix()
            if key in album_by_dir:
                album_id = album_by_dir[key]
                break
        accessories.append(
            {
                "id": f"{work_id}|{rel}",
                "kind": "accessory",
                "type": atype,
                "type_label": ACCESSORY_LABELS.get(atype, atype),
                "rel": rel,
                "name": item["name"],
                "ext": item["ext"],
                "size": item["size"],
                "mtime": item["mtime"],
                "attached_to": attached_to or album_id,
            }
        )

    for item in subtitle_files:
        if item["rel"] not in taken_subs:
            _add_accessory(item, "subtitle", attached_to=None)
    for item in mka_files:
        if item["rel"] not in taken_mka:
            _add_accessory(item, "audio", attached_to=None)
            accessories[-1]["channels"] = _channels_of(item["name"])
    for item in other_files:
        _add_accessory(item, _accessory_type(item["rel"], item["ext"]), attached_to=None)
    accessories.sort(key=lambda acc: fs.natural_key(acc["rel"].casefold()))

    total_size = sum(int(item["size"]) for item in files)
    video_size = sum(int(item["size"]) for item in video_files)

    metadata = None
    if old_work and isinstance(old_work.get("metadata"), dict):
        metadata = copy.deepcopy(old_work["metadata"])

    work = {
        "id": work_id,
        "category": category,
        "category_label": CATEGORY_LABELS.get(category, category),
        "title": title,
        "folder": scan_work.get("folder", title),
        "path": work_path,
        "metadata": metadata,
        "ai": None,
        "chapter_hints": _chapter_hints(scan_work.get("empty_dirs", [])),
        "resources": resources,
        "accessories": accessories,
    }
    work["stats"] = _work_stats(
        resources,
        accessories,
        total_size=total_size,
        video_size=video_size,
        file_count=len(files),
    )
    return work


def build(
    scan_result: dict,
    *,
    mode: str = "local",
    existing: dict | None = None,
    llm_cfg: llm.LlmConfig | None = None,
    log: LogFn = None,
) -> dict:
    """在扫描结果上构建索引字典（调用方决定是否落盘）。"""
    if mode not in ("local", "ai"):
        raise ValueError(f"不支持的构建方式：{mode}")
    if mode == "ai":
        if llm_cfg is None or not llm_cfg.ready:
            raise llm.LlmError("尚未配置 AI 服务，请先到「设置 → 在线 AI 服务」填写接口、模型与 API Key。")

    old_works = {}
    if isinstance(existing, dict):
        for item in existing.get("works", []):
            if isinstance(item, dict) and item.get("id"):
                old_works[item["id"]] = item

    works: list[dict] = []
    scan_works = scan_result.get("works", [])
    total = len(scan_works)
    for index, scan_work in enumerate(scan_works, 1):
        _log(log, f"[{index}/{total}] 构建 {scan_work.get('title', '')}")
        works.append(_build_work(scan_work, old_works.get(scan_work.get("id"))))

    cat_order = {CATEGORY_TV: 0, CATEGORY_MOVIE: 1}
    works.sort(
        key=lambda work: (
            cat_order.get(work.get("category"), 9),
            fs.natural_key(str(work.get("title", "")).casefold()),
        )
    )

    warnings = list(scan_result.get("problems", []))
    if mode == "ai":
        _ai_enrich(works, llm_cfg, log=log, warnings=warnings)

    library = {
        "version": INDEX_VERSION,
        "built_at": _iso_now(),
        "build_mode": mode,
        "roots": dict(scan_result.get("roots", {})),
        "warnings": warnings,
        "works": works,
    }
    library["stats"] = _index_stats(library)
    return library


# ------------------------------------------------------------------ AI 构建

_AI_SYSTEM_PROMPT = """你是动漫媒体库整理助手。下面是一批作品（每个顶层文件夹算一部），请完成两件事：
1. 根据作品文件夹名、分类和样例文件名，推断作品的规范标题并给出中文标题、日文原名、罗马音、英文名（不知道的字段留空字符串，不要编造）。
2. 只对列在 unknown_videos 里的视频资源判断它实际属于哪种资源类型；判不准就保持 unknown_video。

资源类型只能取：episode（正片）、movie（剧场版）、ova（OVA/OAD）、sp（SP/特典）、nc（NCOP/NCED 无字幕片头片尾）、pv（预告/PV）、cm（广告/CM）、menu（菜单）、mini（迷你动画）、remix（Remix）、music（音乐影像/主题歌）、iv（采访）、drama（广播剧）、unknown_video（未知）。
建议：空目录的 chapter_hints 常是集号对应篇章名；menu/PV/SP 等特典不要判成正片。

只输出 JSON，不要 markdown 代码块，格式：
{"works":[{"index":1,"title_zh":"","title_ja":"","title_romaji":"","title_en":"","overrides":[{"rel":"原样照抄给出的相对路径","type":"episode"}],"notes":""}]}
index 对应下面列表的序号；overrides 只在有把握时给出，rel 必须与输入完全一致。"""

_AI_BATCH_SIZE = 10


def _ai_batch_payload(batch: list[dict]) -> list[dict]:
    items = []
    for index, work in enumerate(batch, 1):
        videos = [r for r in work.get("resources", []) if r.get("kind") == "video"]
        unknown = [
            {"rel": r["rel"], "name": r["name"], "current_type": r["type"]}
            for r in videos
            if r.get("type") == TYPE_UNKNOWN
        ]
        item = {
            "index": index,
            "title": work.get("title", ""),
            "category": work.get("category_label", ""),
            "unknown_videos": unknown,
            "sample_names": [r["name"] for r in videos[:3]],
        }
        hints = work.get("chapter_hints") or []
        if hints:
            item["chapter_hints"] = [h.get("name", "") for h in hints[:12]]
        items.append(item)
    return items


def _apply_ai_item(work: dict, item: dict) -> bool:
    changed = False
    titles = {}
    for key in ("title_zh", "title_ja", "title_romaji", "title_en"):
        value = item.get(key)
        titles[key] = value.strip() if isinstance(value, str) else ""
    notes = item.get("notes")
    notes = notes.strip() if isinstance(notes, str) else ""

    resources = {r.get("rel"): r for r in work.get("resources", []) if r.get("kind") == "video"}
    applied = 0
    for override in item.get("overrides") or []:
        if not isinstance(override, dict):
            continue
        rel = override.get("rel")
        vtype = override.get("type")
        if not isinstance(rel, str) or vtype not in _AI_ALLOWED_TYPES:
            continue
        resource = resources.get(rel)
        if resource is None:
            continue
        resource["type"] = vtype
        resource["type_label"] = TYPE_LABELS.get(vtype, vtype)
        resource["type_source"] = "ai"
        resource["label"] = _label_for(vtype, resource.get("episode"), resource.get("season"))
        applied += 1
        changed = True
    if any(titles.values()) or notes or applied:
        work["ai"] = {
            **titles,
            "notes": notes,
            "model": item.get("_model", ""),
        }
        changed = True
    return changed


def _ai_enrich(
    works: list[dict],
    cfg: llm.LlmConfig,
    *,
    log: LogFn = None,
    warnings: list[str] | None = None,
) -> None:
    if not works:
        return
    for start in range(0, len(works), _AI_BATCH_SIZE):
        batch = works[start : start + _AI_BATCH_SIZE]
        _log(log, f"AI 整理作品 {start + 1}-{start + len(batch)}/{len(works)} …")
        payload_items = _ai_batch_payload(batch)
        user_prompt = json.dumps({"works": payload_items}, ensure_ascii=False, indent=1)
        try:
            data, cached = llm.request_json(
                cfg,
                _AI_SYSTEM_PROMPT,
                user_prompt,
                namespace="library-ai-v1",
                use_cache=True,
            )
        except llm.LlmError as exc:
            message = f"AI 批次 {start // _AI_BATCH_SIZE + 1} 失败：{exc}"
            if warnings is not None:
                warnings.append(message)
            _log(log, message)
            continue
        items = data.get("works") if isinstance(data, dict) else None
        if not isinstance(items, list):
            message = f"AI 批次 {start // _AI_BATCH_SIZE + 1} 返回结构不对（缺少 works 列表）"
            if warnings is not None:
                warnings.append(message)
            _log(log, message)
            continue
        touched: set[int] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                index = int(item.get("index")) - 1
            except (TypeError, ValueError):
                continue
            if not (0 <= index < len(batch)) or index in touched:
                continue
            item = dict(item)
            item["_model"] = cfg.model
            if _apply_ai_item(batch[index], item):
                touched.add(index)
        for work in batch:
            _refresh_work_stats(work)


# ------------------------------------------------------------------ 统计与搜索


def _index_stats(library: dict) -> dict:
    works = library.get("works", [])
    by_category = {
        cat: {"works": 0, "episodes": 0, "movies": 0, "resources": 0, "size": 0}
        for cat in CATEGORY_KEYS
    }
    resources = episodes = movies = cds = accessories = 0
    total_size = 0
    metadata_matched = metadata_manual = 0
    for work in works:
        cat = work.get("category", CATEGORY_TV)
        stats = work.get("stats") or {}
        bucket = by_category.setdefault(
            cat, {"works": 0, "episodes": 0, "movies": 0, "resources": 0, "size": 0}
        )
        bucket["works"] += 1
        bucket["episodes"] += int(stats.get("episode_count", 0))
        bucket["movies"] += int(stats.get("movie_count", 0))
        bucket["resources"] += int(stats.get("resource_count", 0))
        bucket["size"] += int(stats.get("total_size", 0))
        resources += int(stats.get("resource_count", 0))
        episodes += int(stats.get("episode_count", 0))
        movies += int(stats.get("movie_count", 0))
        cds += int(stats.get("cd_album_count", 0))
        accessories += int(stats.get("accessory_count", 0))
        total_size += int(stats.get("total_size", 0))
        meta = work.get("metadata")
        if isinstance(meta, dict):
            metadata_matched += 1
            if meta.get("manual"):
                metadata_manual += 1
    return {
        "works": len(works),
        "resources": resources,
        "episodes": episodes,
        "movies": movies,
        "cd_albums": cds,
        "accessories": accessories,
        "total_size": total_size,
        "metadata_matched": metadata_matched,
        "metadata_manual": metadata_manual,
        "by_category": by_category,
    }


def library_stats(library: dict | None) -> dict:
    if not isinstance(library, dict):
        return _index_stats({"works": []})
    if isinstance(library.get("stats"), dict):
        return library["stats"]
    return _index_stats(library)


def work_haystack(work: dict) -> str:
    """把作品里可被搜索的文字拼成一串（全部小写）。"""
    chunks: list[str] = [
        str(work.get("title", "")),
        str(work.get("folder", "")),
        str(work.get("category_label", "")),
    ]
    ai = work.get("ai") or {}
    if isinstance(ai, dict):
        for key in ("title_zh", "title_ja", "title_romaji", "title_en", "notes"):
            if ai.get(key):
                chunks.append(str(ai[key]))
    meta = work.get("metadata")
    if isinstance(meta, dict):
        for key in ("name", "name_cn", "summary", "date"):
            if meta.get(key):
                chunks.append(str(meta[key]))
        for tag in meta.get("tags") or []:
            if isinstance(tag, str):
                chunks.append(tag)
            elif isinstance(tag, dict) and tag.get("name"):
                chunks.append(str(tag["name"]))
        for alias in meta.get("aliases") or []:
            chunks.append(str(alias))
    for hint in work.get("chapter_hints") or []:
        chunks.append(str(hint.get("name", "")))
    for resource in work.get("resources") or []:
        chunks.append(str(resource.get("rel", "")))
        chunks.append(str(resource.get("type_label", "")))
        chunks.append(str(resource.get("label", "")))
        chunks.append(str(resource.get("group", "")))
        for sub in resource.get("external_subtitles") or []:
            chunks.append(str(sub.get("name", "")))
        for track in resource.get("tracks") or []:
            chunks.append(str(track.get("name", "")))
    for accessory in work.get("accessories") or []:
        chunks.append(str(accessory.get("rel", "")))
        chunks.append(str(accessory.get("type_label", "")))
    return "\n".join(chunks).casefold()


def _search_rank(work: dict, query: str) -> int:
    tokens = [token for token in query.casefold().split() if token]
    if not tokens:
        return 0
    title = str(work.get("title", "")).casefold()
    if all(token in title for token in tokens):
        return 0 if title == query.strip().casefold() else 1
    meta = work.get("metadata") or {}
    names = []
    if isinstance(meta, dict):
        names = [str(meta.get("name_cn") or ""), str(meta.get("name") or "")]
        names += [str(alias) for alias in meta.get("aliases") or []]
    ai = work.get("ai") or {}
    if isinstance(ai, dict):
        names += [str(ai.get(k) or "") for k in ("title_zh", "title_ja", "title_romaji", "title_en")]
    for name in names:
        if name and all(token in name.casefold() for token in tokens):
            return 2
    return 3


def search_works(
    library: dict | None,
    query: str = "",
    *,
    category: str = "all",
) -> list[dict]:
    """在索引里搜作品：空格分隔的多个词要同时命中（标题 / 元数据 / 文件名 / 字幕组等）。"""
    if not isinstance(library, dict):
        return []
    query = (query or "").strip()
    tokens = [token for token in query.casefold().split() if token]
    works = library.get("works", [])
    selected: list[tuple[int, int, dict]] = []
    for order, work in enumerate(works):
        if category in CATEGORY_KEYS and work.get("category") != category:
            continue
        if tokens:
            haystack = work_haystack(work)
            if not all(token in haystack for token in tokens):
                continue
            rank = _search_rank(work, query)
        else:
            rank = 0
        selected.append((rank, order, work))
    selected.sort(key=lambda item: (item[0], item[1]))
    return [work for _, _, work in selected]


# ------------------------------------------------------------------ 在线元数据（Bangumi）

BANGUMI_API = "https://api.bgm.tv"
_USER_AGENT = "mx_anime_tool/0.7.1 (personal anime library manager)"
_METADATA_MIN_SCORE = 0.55
_METADATA_STRONG_SCORE = 0.78


def _http_json(url: str, *, data: dict | None = None, timeout: int = 20) -> dict | list:
    body = None
    headers = {
        "User-Agent": _USER_AGENT,
        "Accept": "application/json",
    }
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=headers, method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            payload = json.loads(exc.read().decode("utf-8", "replace"))
            detail = payload.get("description") or payload.get("title") or ""
        except Exception:  # noqa: BLE001 - 错误体解析失败不掩盖原始错误
            pass
        hint = {404: "条目不存在", 429: "请求过于频繁"}.get(exc.code, f"HTTP {exc.code}")
        raise MetadataError(f"{hint}：{detail or exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise MetadataError(f"网络不可达：{exc.reason}") from exc
    except TimeoutError as exc:
        raise MetadataError(f"请求超时（{timeout}s）") from exc
    except ValueError as exc:
        raise MetadataError(f"返回内容不是合法 JSON：{exc}") from exc


def bangumi_search(keyword: str, *, limit: int = 6, timeout: int = 20) -> list[dict]:
    """按关键词搜索 Bangumi 动画条目，返回原始结果列表。"""
    keyword = (keyword or "").strip()
    if not keyword:
        return []
    url = f"{BANGUMI_API}/v0/search/subjects?limit={max(1, min(20, limit))}"
    payload = {"keyword": keyword, "filter": {"type": [2]}}
    data = _http_json(url, data=payload, timeout=timeout)
    items = data.get("data") if isinstance(data, dict) else None
    return [item for item in items or [] if isinstance(item, dict)]


def bangumi_subject(subject_id: int, *, timeout: int = 20) -> dict:
    """读取 Bangumi 条目详情。"""
    data = _http_json(f"{BANGUMI_API}/v0/subjects/{int(subject_id)}", timeout=timeout)
    if not isinstance(data, dict) or not data.get("id"):
        raise MetadataError("条目详情为空")
    return data


def _aliases_from_infobox(infobox: object) -> list[str]:
    aliases: list[str] = []
    if not isinstance(infobox, list):
        return aliases
    wanted = ("别名", "中文名", "日文名", "英文名", "罗马字", "罗马音", "简称")
    for entry in infobox:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("key", ""))
        if not any(word in key for word in wanted):
            continue
        value = entry.get("value")
        if isinstance(value, str):
            candidates = re.split(r"[/／、,，;；\n]", value)
        elif isinstance(value, list):
            candidates = []
            for piece in value:
                if isinstance(piece, dict):
                    candidates.append(str(piece.get("v", "")))
                elif isinstance(piece, str):
                    candidates.append(piece)
        else:
            continue
        for candidate in candidates:
            text = candidate.strip()
            if text and text not in aliases:
                aliases.append(text)
    return aliases


def _metadata_from_subject(subject: dict) -> dict:
    images = subject.get("images") or {}
    cover = ""
    if isinstance(images, dict):
        cover = images.get("large") or images.get("common") or images.get("medium") or images.get("small") or ""
    rating = subject.get("rating") or {}
    score = rating.get("score") if isinstance(rating, dict) else None
    rank = rating.get("rank") if isinstance(rating, dict) else None
    tags: list[str] = []
    for tag in subject.get("tags") or []:
        if isinstance(tag, dict) and tag.get("name"):
            tags.append(str(tag["name"]))
        elif isinstance(tag, str):
            tags.append(tag)
        if len(tags) >= 12:
            break
    aliases = _aliases_from_infobox(subject.get("infobox"))
    name_cn = str(subject.get("name_cn") or "").strip()
    name = str(subject.get("name") or "").strip()
    for candidate in (name_cn, name):
        if candidate and candidate not in aliases:
            aliases.append(candidate)
    try:
        subject_id = int(subject.get("id"))
    except (TypeError, ValueError):
        subject_id = 0
    return {
        "source": "bangumi",
        "id": subject_id,
        "name": name,
        "name_cn": name_cn,
        "aliases": aliases,
        "summary": str(subject.get("summary") or "").strip(),
        "date": str(subject.get("date") or "").strip(),
        "eps": subject.get("eps") or subject.get("total_episodes") or None,
        "score": score,
        "rank": rank,
        "tags": tags,
        "cover": cover,
        "cover_file": "",
        "url": f"https://bgm.tv/subject/{subject_id}" if subject_id else "",
        "fetched_at": _iso_now(),
        "manual": False,
    }


def _title_score(query: str, subject: dict) -> float:
    q = _norm_title(query)
    if not q:
        return 0.0
    names = [subject.get("name"), subject.get("name_cn")]
    infobox = subject.get("infobox")
    if isinstance(infobox, list):
        names.extend(_aliases_from_infobox(infobox))
    best = 0.0
    for name in names:
        r = _norm_title(str(name or ""))
        if not r:
            continue
        if q == r:
            score = 1.0
        elif q.startswith(r) or r.startswith(q):
            score = 0.86 + 0.08 * (min(len(q), len(r)) / max(len(q), len(r)))
        elif r in q or q in r:
            score = 0.78 + 0.06 * (min(len(q), len(r)) / max(len(q), len(r)))
        else:
            score = difflib.SequenceMatcher(None, q, r).ratio() * 0.9
        best = max(best, score)
    return best


def _download_cover(url: str, covers_dir: Path, subject_id: int, *, timeout: int = 20) -> str:
    """下载封面到 covers/，返回相对索引文件的路径；失败返回空字符串。"""
    if not url:
        return ""
    suffix = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
        suffix = ".jpg"
    name = f"{subject_id}{suffix}"
    covers_dir.mkdir(parents=True, exist_ok=True)
    target = covers_dir / name
    if target.is_file() and target.stat().st_size > 0:
        return f"{COVERS_DIR_NAME}/{name}"
    headers = {"User-Agent": _USER_AGENT, "Referer": "https://bgm.tv/"}
    blob = b""
    for attempt in range(2):
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                blob = response.read()
        except (OSError, urllib.error.URLError, TimeoutError):
            blob = b""
        if blob:
            break
        if attempt == 0:
            time.sleep(0.5)
    if not blob:
        return ""
    try:
        temp = target.with_name(name + ".tmp")
        temp.write_bytes(blob)
        os.replace(temp, target)
    except OSError:
        return ""
    return f"{COVERS_DIR_NAME}/{name}"


def _metadata_queries(work: dict) -> list[str]:
    ai = work.get("ai") or {}
    candidates: list[str] = []
    if isinstance(ai, dict):
        for key in ("title_zh", "title_ja", "title_romaji", "title_en"):
            value = str(ai.get(key) or "").strip()
            if value:
                candidates.append(value)
    candidates.append(str(work.get("title") or "").strip())
    result: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        if not item:
            continue
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result[:3]


def _match_metadata(work: dict, *, timeout: int = 20) -> dict | None:
    """用作品标题（含 AI 给出的别名）去 Bangumi 找最匹配的条目。"""
    best: tuple[float, dict] | None = None
    for query in _metadata_queries(work):
        results = bangumi_search(query, limit=5, timeout=timeout)
        for item in results:
            score = _title_score(query, item)
            if best is None or score > best[0]:
                best = (score, item)
        if best is not None and best[0] >= _METADATA_STRONG_SCORE:
            break
    if best is None or best[0] < _METADATA_MIN_SCORE:
        return None
    return best[1]


def _fetch_and_store(
    work: dict,
    subject: dict,
    *,
    index_file: str | os.PathLike[str] | None,
    timeout: int = 20,
    fetch_detail: bool = True,
) -> dict:
    subject_id = subject.get("id")
    detail = subject
    if fetch_detail:
        try:
            detail = bangumi_subject(int(subject_id), timeout=timeout)
        except (MetadataError, TypeError, ValueError):
            detail = subject
    metadata = _metadata_from_subject(detail)
    if not metadata.get("id") and subject_id:
        metadata["id"] = int(subject_id)
        metadata["url"] = f"https://bgm.tv/subject/{int(subject_id)}"
    covers = covers_dir_for(index_file)
    relative = _download_cover(metadata.get("cover", ""), covers, metadata["id"], timeout=timeout)
    metadata["cover_file"] = relative
    work["metadata"] = metadata
    return metadata


def fetch_metadata(
    library: dict,
    *,
    index_file: str | os.PathLike[str] | None = None,
    only_missing: bool = True,
    timeout: int = 20,
    log: LogFn = None,
) -> dict:
    """逐个作品拉取 Bangumi 元数据（写回 library["works"] 的 metadata 字段）。"""
    works = library.get("works", []) if isinstance(library, dict) else []
    summary = {
        "matched": 0,
        "unmatched": [],
        "skipped": 0,
        "failed": [],
    }
    total = len(works)
    for position, work in enumerate(works, 1):
        if not isinstance(work, dict):
            continue
        existing = work.get("metadata")
        if isinstance(existing, dict) and existing.get("id"):
            # 手动绑定永远不被自动拉取覆盖；只补缺时已有元数据的也跳过
            if existing.get("manual") or only_missing:
                summary["skipped"] += 1
                continue
        title = str(work.get("title", ""))
        _log(log, f"[{position}/{total}] 查询元数据 {title}")
        try:
            subject = _match_metadata(work, timeout=timeout)
            if subject is None:
                summary["unmatched"].append(title)
                continue
            _fetch_and_store(work, subject, index_file=index_file, timeout=timeout)
            summary["matched"] += 1
        except MetadataError as exc:
            summary["failed"].append({"title": title, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - 单个作品失败不该中断整批
            summary["failed"].append({"title": title, "error": f"{type(exc).__name__}: {exc}"})
    if isinstance(library, dict):
        library["stats"] = _index_stats(library)
    return summary


def search_subjects(keyword: str, *, limit: int = 8, timeout: int = 20) -> list[dict]:
    """给管理页的「手动匹配元数据」用：搜索候选条目。"""
    items = bangumi_search(keyword, limit=limit, timeout=timeout)
    out: list[dict] = []
    for item in items:
        images = item.get("images") or {}
        cover = ""
        if isinstance(images, dict):
            cover = images.get("large") or images.get("medium") or images.get("small") or ""
        out.append(
            {
                "id": item.get("id"),
                "name": str(item.get("name") or ""),
                "name_cn": str(item.get("name_cn") or ""),
                "date": str(item.get("date") or ""),
                "summary": str(item.get("summary") or ""),
                "cover": cover,
            }
        )
    return out


def bind_metadata(
    library: dict,
    work_id: str,
    subject_id: int,
    *,
    index_file: str | os.PathLike[str] | None = None,
    timeout: int = 20,
) -> dict:
    """手动把某部作品绑定到指定的 Bangumi 条目。"""
    work = None
    for item in library.get("works", []) if isinstance(library, dict) else []:
        if item.get("id") == work_id:
            work = item
            break
    if work is None:
        raise MetadataError(f"找不到作品：{work_id}")
    detail = bangumi_subject(int(subject_id), timeout=timeout)
    metadata = _fetch_and_store(
        work, detail, index_file=index_file, timeout=timeout, fetch_detail=False
    )
    metadata["manual"] = True
    library["stats"] = _index_stats(library)
    return metadata


def unbind_metadata(library: dict, work_id: str) -> bool:
    for item in library.get("works", []) if isinstance(library, dict) else []:
        if item.get("id") == work_id:
            item["metadata"] = None
            library["stats"] = _index_stats(library)
            return True
    return False
