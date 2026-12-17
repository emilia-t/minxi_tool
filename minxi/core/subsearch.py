"""字幕在线搜索与补齐：把「缺字幕」这一步从手动找种子里省下来。

两条路线，对应两种真实存在的资源形态：

* **动漫花园（dmhy）**：中文动画外挂字幕的主要集散地。搜索走站点的 RSS
  （结构稳定、字段齐全），选中资源后可以拿到种子 / 磁力链接，交给本机的
  BT 客户端下载。种子里的文件清单能直接读出「有没有 .ass」——比标题里的
  「简繁日双语外挂」可靠。
* **伪射手（assrt）**：纯粹的字幕文件站，一个条目就是一个压缩包。能直接
  下载，解压后按集号配到视频旁边，全程不用 BT。

设计取舍：
  * 只用标准库（urllib / zipfile / re）。这类站点随时改版，解析代码必须
    便宜到「坏了就改」，不能把依赖拖进来。
  * 每个来源独立失败：一个站挂了，另一个照常出结果，界面按来源分别报错。
  * 解析与网络分开：``fetch`` 可以注入，测试拿真实页面存档跑，不联网。
  * 写盘只在 ``grab()`` 里发生，且永远「先下载到缓存目录，再决定放哪」，
    不会因为半路失败把视频目录搞脏。
"""

from __future__ import annotations

import gzip
import html
import http.cookiejar
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import fs, llm, match, media, subai
from . import torrent as torrent_mod
from .subcheck import EXTERNAL_EXTS

PROVIDER_DMHY = "dmhy"
PROVIDER_ASSRT = "assrt"

# 站点只认浏览器 UA：默认的 Python-urllib 会被直接挡在门外
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

DMHY_RSS = "https://share.dmhy.org/topics/rss/rss.xml?keyword={query}"
DMHY_TOPIC = "https://share.dmhy.org/topics/view/{topic}.html"
ASSRT_SEARCH = "https://assrt.net/sub/?searchword={query}"
ASSRT_BASE = "https://assrt.net"

ARCHIVE_EXTS: tuple[str, ...] = (".zip", ".rar", ".7z")


class SearchError(RuntimeError):
    """搜索/下载失败，消息可直接展示给用户。"""


# 伪射手的下载链接会跳转到文件服务器，部分链接要求带着站内会话（cookie）
# 才给下。用进程内共享的 cookie 罐子接住这些会话，别每次请求都从零开始。
_COOKIES = http.cookiejar.CookieJar()
_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_COOKIES))


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    home: str
    note: str
    direct: bool  # 是否能直接给出字幕文件（否则只能给种子/磁力）

    @property
    def kind_text(self) -> str:
        return "字幕文件" if self.direct else "种子 / 磁力"


PROVIDERS: tuple[Provider, ...] = (
    Provider(
        key=PROVIDER_ASSRT,
        label="伪射手 assrt.net",
        home="https://assrt.net",
        note="字幕文件站，可直接下载 .zip / .rar 字幕包",
        direct=True,
    ),
    Provider(
        key=PROVIDER_DMHY,
        label="动漫花园 dmhy",
        home="https://share.dmhy.org",
        note="BT 资源站，中文动画外挂字幕多随剧集打包，交给 BT 客户端下载",
        direct=False,
    ),
)

PROVIDER_KEYS: tuple[str, ...] = tuple(item.key for item in PROVIDERS)


def provider_of(key: str) -> Provider | None:
    return next((item for item in PROVIDERS if item.key == key), None)


@dataclass
class Hit:
    """一条搜索结果。字段保持「够界面显示、够下载用」的最小集。"""

    provider: str
    title: str
    page: str = ""
    download: str = ""
    magnet: str = ""
    langs: str = ""
    fmt: str = ""
    date: str = ""
    publisher: str = ""
    note: str = ""
    downloads: int = 0
    rank: int = 0

    @property
    def provider_label(self) -> str:
        spec = provider_of(self.provider)
        return spec.label if spec else self.provider

    @property
    def detail_text(self) -> str:
        """结果表「说明」列：把语言、格式、上传者、备注拼成一行。"""
        bits: list[str] = []
        if self.langs:
            bits.append(self.langs)
        if self.fmt:
            bits.append(self.fmt.upper())
        if self.publisher:
            bits.append(self.publisher)
        if self.note:
            bits.append(self.note)
        return " · ".join(bits)

    @property
    def subtitle_hint(self) -> bool:
        """标题里有没有「外挂字幕」的线索。dmhy 上这类资源才是我们要的。"""
        return any(word in self.title for word in ("外挂", "外掛", "简繁日", "简日", "繁日"))


@dataclass
class Report:
    """一个来源的搜索结论。失败也有结论，界面才好逐条显示。"""

    provider: str
    hits: list[Hit] = field(default_factory=list)
    error: str = ""

    @property
    def label(self) -> str:
        spec = provider_of(self.provider)
        return spec.label if spec else self.provider

    @property
    def ok(self) -> bool:
        return not self.error

    def summary(self) -> str:
        if self.error:
            return f"{self.label}：{self.error}"
        if not self.hits:
            return f"{self.label}：没有结果"
        return f"{self.label}：{len(self.hits)} 条"


# ------------------------------------------------------------------ 网络

def _retryable(message: str) -> bool:
    """哪些失败值得再试一次：代理抽风、站点 5xx、超时。

    4xx（尤其 403/404）是「这个地址就不对」，重试只是多等两秒。
    """
    if "网络不可达" in message or "超时" in message:
        return True
    return any(f"HTTP {code}" in message for code in (500, 502, 503, 504))


def _fetch_once(url: str, *, timeout: int, referer: str, limit: int) -> bytes:
    headers = {
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept-Encoding": "gzip",
    }
    if referer:
        headers["Referer"] = referer
    request = urllib.request.Request(url, headers=headers)
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw = response.read(limit + 1)
            encoding = (response.headers.get("Content-Encoding") or "").lower()
    except urllib.error.HTTPError as exc:
        raise SearchError(f"HTTP {exc.code}：{url}") from exc
    except urllib.error.URLError as exc:
        raise SearchError(f"网络不可达：{exc.reason}") from exc
    except TimeoutError as exc:
        raise SearchError(f"请求超时（{timeout}s）：{url}") from exc

    if len(raw) > limit:
        raise SearchError(f"下载内容超过 {limit // (1024 * 1024)} MB，已中止")
    if encoding == "gzip":
        try:
            raw = gzip.decompress(raw)
        except OSError as exc:
            raise SearchError(f"内容解压失败：{exc}") from exc
    return raw


def _http_get(
    url: str,
    *,
    timeout: int = 20,
    referer: str = "",
    limit: int = 32 * 1024 * 1024,
    retries: int = 2,
) -> bytes:
    """取一个 URL。返回原始字节（压缩过的会先解开）。

    ``limit`` 是硬上限：字幕包通常几 MB，撞到上百 MB 的多半是抓错
    （例如把详情页当成了下载直链），提前掐掉比下完再发现更好。

    这几个站在国内网络下时不时掐一下连接，失败一次就放弃太脆，所以
    对超时 / 5xx / 连接中断自动再试，每次间隔递增。
    """
    last: SearchError | None = None
    for attempt in range(retries + 1):
        try:
            return _fetch_once(url, timeout=timeout, referer=referer, limit=limit)
        except SearchError as exc:
            last = exc
            if attempt >= retries or not _retryable(str(exc)):
                raise
            time.sleep(0.6 * (attempt + 1))
    raise last or SearchError("请求失败")


# ------------------------------------------------------------------ 解析

_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"[\s\u00a0]+")


def _plain(fragment: str) -> str:
    """去标签、解实体、压空白。列表里的标题常被搜索高亮切成几段。"""
    return _SPACE.sub(" ", html.unescape(_TAG.sub("", fragment))).strip()


def _attr(tag: str, name: str) -> str:
    found = re.search(rf'{name}\s*=\s*"([^"]*)"', tag, re.I)
    return html.unescape(found.group(1)) if found else ""


def _dmhy_date(raw: str) -> str:
    """``Fri, 11 Jul 2025 19:28:32 +0800`` → ``2025-07-11``。"""
    from email.utils import parsedate_to_datetime

    try:
        return parsedate_to_datetime(raw.strip()).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return raw.strip()[:10]


_DMHY_LANG_WORDS = (
    "简繁日", "简日繁", "简繁", "简日", "繁日", "简中", "繁中", "简体", "繁体",
    "中日双语", "中日", "双语",
)


def dmhy_langs(title: str) -> str:
    """从资源标题里读字幕语言。读不到就留空，不猜。"""
    for word in _DMHY_LANG_WORDS:
        if word in title:
            return word
    return ""


def dmhy_rank(title: str) -> int:
    """排序权重：明确写「外挂」的最值得先看，其次是规格像合集的。"""
    score = 0
    lowered = title.lower()
    if "外挂" in title or "外掛" in title:
        score += 6
    if "字幕" in title:
        score += 2
    if dmhy_langs(title):
        score += 1
    if "bdrip" in lowered or "blu-ray" in lowered:
        score += 1
    if any(word in title for word in ("全集", "合集", "季度全集")):
        score += 1
    if any(word in lowered for word in ("mp4", "内嵌", "hard sub", "hardsub")):
        score -= 3  # 内嵌字幕的版本对「补外挂」没用
    return score


def parse_dmhy_rss(data: bytes, limit: int = 30) -> list[Hit]:
    """解析动漫花园的 RSS 搜索结果。"""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise SearchError(f"动漫花园返回的内容不是有效 RSS：{exc}") from exc

    channel = root.find("channel")
    if channel is None:
        raise SearchError("动漫花园返回的 RSS 缺少 channel")

    hits: list[Hit] = []
    for item in channel.findall("item")[:limit]:
        title = _plain(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        if not title:
            continue
        magnet = ""
        enclosure = item.find("enclosure")
        if enclosure is not None:
            magnet = enclosure.get("url") or enclosure.get("href") or ""
        hits.append(
            Hit(
                provider=PROVIDER_DMHY,
                title=title,
                page=link,
                magnet=magnet,
                langs=dmhy_langs(title),
                date=_dmhy_date(item.findtext("pubDate") or ""),
                publisher=_plain(item.findtext("author") or ""),
                note=_plain(item.findtext("category") or ""),
                rank=dmhy_rank(title),
            )
        )
    hits.sort(key=lambda hit: -hit.rank)  # 稳定排序：同分保持发布时间倒序
    return hits


_DMHY_TORRENT = re.compile(r'href="(//dl\.dmhy\.org/[^"]+\.torrent)"', re.I)
_DMHY_MAGNET = re.compile(r'href="(magnet:\?xt=urn:btih:[^"]+)"', re.I)


def parse_dmhy_topic(page: str) -> tuple[str, str]:
    """从详情页里取 (.torrent 直链, 磁力链接)。"""
    torrent_url = ""
    found = _DMHY_TORRENT.search(page)
    if found:
        torrent_url = "https:" + found.group(1) if found.group(1).startswith("//") else found.group(1)

    magnet = ""
    found = _DMHY_MAGNET.search(page)
    if found:
        magnet = found.group(1)
    if not found:
        short = re.search(r'(magnet:\?xt=urn:btih:[0-9A-Za-z]{32,40})', page)
        if short:
            magnet = short.group(1)
    return torrent_url, magnet


_ASSRT_BLOCK = re.compile(
    r'<div[^>]*class="subitem"[^>]*>(.*?)(?=<div[^>]*class="subitem"|<gcse:|</body>|\Z)',
    re.S,
)
_ASSRT_INTRO = re.compile(r'<a[^>]*class="introtitle"[^>]*>', re.S)
_ASSRT_DOWNLOAD = re.compile(r"location\.href\s*=\s*'([^']+)'")


def _assrt_between(block: str, keyword: str) -> str:
    found = re.search(rf"{keyword}[：:]\s*([^<]*)", block)
    return _plain(found.group(1)) if found else ""


def parse_assrt_html(page: str, limit: int = 30) -> list[Hit]:
    """解析伪射手的搜索结果页。

    每条结果是一个 ``div.subitem``；标题在 ``a.introtitle`` 的 title 里
    （正文被搜索高亮切成了很多 span，不能用正文），下载地址藏在按钮的
    ``onclick`` 里。
    """
    hits: list[Hit] = []
    for block in _ASSRT_BLOCK.findall(page):
        intro = _ASSRT_INTRO.search(block)
        if intro is None:
            continue  # 顶部广告条也是 .subitem
        title = _attr(intro.group(0), "title")
        if not title:
            # 没有 title 属性时退回「<a> 到 </a> 之间的正文」，搜索高亮的
            # 一堆 span 会被 _plain 拼回去
            end = block.find("</a>", intro.end())
            title = _plain(block[intro.end() : end if end > 0 else None])
        if not title:
            continue

        href = _attr(intro.group(0), "href")
        page_url = urllib.parse.urljoin(ASSRT_BASE, href) if href else ""

        download = ""
        found = _ASSRT_DOWNLOAD.search(block)
        if found:
            download = urllib.parse.urljoin(ASSRT_BASE, found.group(1))

        downloads = _assrt_between(block, "下载次数")
        count = int(re.sub(r"\D", "", downloads) or 0)

        hits.append(
            Hit(
                provider=PROVIDER_ASSRT,
                title=title,
                page=page_url,
                download=download,
                langs=_assrt_between(block, "语言"),
                fmt=_assrt_between(block, "格式"),
                date=_assrt_between(block, "日期")[:10],
                publisher=_assrt_between(block, "上传"),
                note="剧集打包" if "pack_tag" in block else "",
                downloads=count,
                rank=6 if "打包" in block else 0,
            )
        )

    hits.sort(key=lambda hit: (-hit.rank, -hit.downloads))
    return hits[:limit]


_ASSRT_DETAIL_LINK = re.compile(r'href="(/download/[^"]+)"', re.I)


def parse_assrt_detail(page: str) -> str:
    """详情页里第一条 ``/download/`` 链接就是字幕包。"""
    found = _ASSRT_DETAIL_LINK.search(page)
    return urllib.parse.urljoin(ASSRT_BASE, found.group(1)) if found else ""


def _decode(raw: bytes) -> str:
    """按页面声明解码。两个站都是 UTF-8，但坏字节不能让整页读不出来。"""
    head = raw[:2048].decode("ascii", "replace").lower()
    if "gb2312" in head or "gbk" in head:
        return raw.decode("gb18030", "replace")
    return raw.decode("utf-8", "replace")


# ------------------------------------------------------------------ 搜索

def search(
    query: str,
    *,
    sources: tuple[str, ...] | list[str] = PROVIDER_KEYS,
    limit: int = 30,
    fetch=_http_get,
) -> list[Report]:
    """按来源分别搜索。任何一家失败都不影响其它家。"""
    query = query.strip()
    reports: list[Report] = []
    if not query:
        return [Report(provider=key, error="关键词为空") for key in sources]

    for key in sources:
        if key == PROVIDER_DMHY:
            url = DMHY_RSS.format(query=urllib.parse.quote(query))
            try:
                data = fetch(url, timeout=20)
                reports.append(Report(PROVIDER_DMHY, parse_dmhy_rss(data, limit)))
            except SearchError as exc:
                reports.append(Report(PROVIDER_DMHY, error=str(exc)))
            except OSError as exc:
                reports.append(Report(PROVIDER_DMHY, error=f"网络错误：{exc}"))
        elif key == PROVIDER_ASSRT:
            url = ASSRT_SEARCH.format(query=urllib.parse.quote(query))
            try:
                data = fetch(url, timeout=20, referer=ASSRT_BASE + "/")
                reports.append(Report(PROVIDER_ASSRT, parse_assrt_html(_decode(data), limit)))
            except SearchError as exc:
                reports.append(Report(PROVIDER_ASSRT, error=str(exc)))
            except OSError as exc:
                reports.append(Report(PROVIDER_ASSRT, error=f"网络错误：{exc}"))
        else:
            reports.append(Report(provider=key, error="未知来源"))
    return reports


def resolve(hit: Hit, *, fetch=_http_get) -> Hit:
    """补全下载地址。dmhy 要读详情页，assrt 已经带了直链。"""
    if hit.provider == PROVIDER_DMHY and not hit.download:
        if not hit.page:
            raise SearchError("这条结果没有详情页地址，打不开资源")
        page = _decode(fetch(hit.page, timeout=20))
        torrent_url, magnet = parse_dmhy_topic(page)
        if not magnet:
            magnet = hit.magnet
        if not torrent_url and not magnet:
            raise SearchError("详情页里没有找到种子或磁力链接")
        return replace(hit, download=torrent_url, magnet=magnet)
    if hit.provider == PROVIDER_ASSRT and not hit.download and hit.page:
        page = _decode(fetch(hit.page, timeout=20, referer=ASSRT_BASE + "/"))
        download = parse_assrt_detail(page)
        if not download:
            raise SearchError("详情页里没有找到下载链接（可能需要登录）")
        return replace(hit, download=download)
    return hit


def _filename_of(url: str, fallback: str) -> str:
    name = urllib.parse.unquote(Path(urllib.parse.urlparse(url).path).name)
    if not name or "." not in name:
        name = fallback
    return fs.sanitize(name)


def download(
    hit: Hit,
    dest_dir: str | Path,
    *,
    fetch=_http_get,
    timeout: int = 90,
) -> Path:
    """把结果下载到缓存目录，返回落盘路径。已存在则直接复用。"""
    hit = resolve(hit, fetch=fetch)
    if not hit.download:
        raise SearchError("这条结果没有可下载的地址")

    folder = Path(dest_dir).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    suffix = Path(urllib.parse.urlparse(hit.download).path).suffix or ".bin"
    target = folder / _filename_of(hit.download, fs.sanitize(hit.title) + suffix)
    if target.exists() and target.stat().st_size:
        return target

    try:
        raw = fetch(hit.download, timeout=timeout, referer=hit.page or ASSRT_BASE + "/")
    except SearchError as exc:
        hint = "；也可以点「打开网页」在浏览器里手动下载" if hit.provider == PROVIDER_ASSRT else ""
        raise SearchError(f"{exc}{hint}") from exc
    if not raw:
        raise SearchError("下载到的内容为空")
    if raw[:4] == b"<htm" or raw[:14] == b"<!DOCTYPE html":
        raise SearchError("下载到的是网页而不是字幕文件（可能需要登录或验证）")

    part = target.with_suffix(target.suffix + ".part")
    part.write_bytes(raw)
    part.replace(target)
    return target


# ------------------------------------------------------------------ 解压

# 套娃字幕包最多再往里解几层。见过两层：外层一整包，里面每个字幕组一个
# 子包（「动漫国.rar」「雪飘.rar」…）。再深多半是自解压壳，不值得追。
MAX_NEST = 3

# 控制台别被上百行明细刷屏：特典、预告常常一集都配不上
SHOW_PLACED = 8
SHOW_SKIPPED = 8


@dataclass
class SubSet:
    """压缩包里的一套字幕：一个字幕组的子包，或根目录下的散装字幕。"""

    name: str
    files: list[Path]
    # 这套字幕的解压根目录：给 AI 看相对路径时用，目录名常带季/集信息
    base: Path | None = None

    @property
    def label(self) -> str:
        return self.name or "根目录"

    def __len__(self) -> int:
        return len(self.files)

    def text(self) -> str:
        return f"{self.label}（{len(self.files)} 个）"


def _zip_all(archive: Path, dest: Path) -> list[Path]:
    """解出 zip 里的所有文件，保留目录结构。带路径穿越的条目直接丢弃。

    以前只留字幕、还把目录压平；要支持套娃包就得先把内层压缩包也落盘，
    目录结构也顺手留着——「一套字幕」正是靠顶层目录区分的。
    """
    written: list[Path] = []
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            if name.startswith("__MACOSX") or Path(name).name.startswith("."):
                continue
            relative = Path(*[part for part in name.split("/") if part not in ("", ".", "..")])
            if not relative.name:
                continue
            target = dest / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info) as source, target.open("wb") as handle:
                shutil.copyfileobj(source, handle)
            written.append(target)
    return written


def _archive_tool() -> tuple[str, str] | None:
    """找一个能解压 rar/7z 的本机工具，返回 (路径, 类型)。"""
    candidates = [
        (os.path.expandvars(r"%ProgramFiles%\WinRAR\UnRAR.exe"), "unrar"),
        (os.path.expandvars(r"%ProgramFiles(x86)%\WinRAR\UnRAR.exe"), "unrar"),
        (os.path.expandvars(r"%ProgramFiles%\7-Zip\7z.exe"), "7z"),
        (os.path.expandvars(r"%ProgramFiles(x86)%\7-Zip\7z.exe"), "7z"),
    ]
    for path, kind in candidates:
        if path and Path(path).is_file():
            return path, kind
    for name, kind in (("unrar", "unrar"), ("7z", "7z"), ("7za", "7z")):
        found = shutil.which(name)
        if found:
            return found, kind
    return None


def _external_extract(archive: Path, dest: Path) -> str:
    """用本机的 WinRAR / 7-Zip 解压。返回工具名，找不到就抛错。"""
    tool = _archive_tool()
    if tool is None:
        raise SearchError(
            "系统里没有能解压 RAR/7z 的工具（装个 WinRAR 或 7-Zip 即可，"
            "也可以手动解压下载好的压缩包）"
        )
    path, kind = tool
    if kind == "unrar":
        argv = [path, "x", "-y", str(archive), str(dest) + os.sep]
    else:
        argv = [path, "x", "-y", f"-o{dest}", str(archive)]
    try:
        done = subprocess.run(argv, capture_output=True, timeout=180)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SearchError(f"解压失败：{exc}") from exc
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise SearchError(f"解压失败：{detail[-1] if detail else done.returncode}")
    return Path(path).name


def _unpack(archive: Path, dest: Path) -> tuple[list[Path], str]:
    """把压缩包里的东西全解出来，返回 (解出的文件, 用的工具名)。"""
    dest.mkdir(parents=True, exist_ok=True)
    if archive.suffix.lower() == ".zip":
        return _zip_all(archive, dest), "zipfile"
    tool = _external_extract(archive, dest)
    files = [item for item in dest.rglob("*") if item.is_file()]
    return files, tool


def _extract_into(
    source: Path,
    folder: Path,
    *,
    depth: int,
    tools: list[str],
    problems: list[str],
) -> list[SubSet]:
    """解一层，遇到内层压缩包就递归下去。返回这一层及以下的所有套。"""
    files, tool = _unpack(source, folder)
    if tool not in tools:
        tools.append(tool)

    sets: list[SubSet] = []
    subs = [path for path in files if path.suffix.lower() in EXTERNAL_EXTS]
    if subs:
        sets.append(SubSet("", subs, folder))
    if depth >= MAX_NEST:
        return sets

    for index, inner in enumerate(
        path for path in files if path.suffix.lower() in ARCHIVE_EXTS
    ):
        name = fs.sanitize(inner.stem) or f"子包{index + 1}"
        try:
            children = _extract_into(
                inner,
                folder / name,
                depth=depth + 1,
                tools=tools,
                problems=problems,
            )
        except SearchError as exc:
            # 内层坏了不代表整包没救：别的子包可能好好的
            problems.append(f"{name} 解不开（{exc}）")
            continue
        for child in children:
            sets.append(SubSet(child.name or name, child.files, child.base or folder / name))
    return sets


def extract_sets(archive: str | Path, dest: str | Path) -> tuple[list[SubSet], str]:
    """解压字幕包，按「套」分组返回，(套, 说明)。

    字幕包常常是套娃的：外层一个 rar，里面每个字幕组再一个 rar。只解一层
    就只能拿到一堆 .rar，看起来就像「压缩包里没有字幕」——所以递归解到
    ``MAX_NEST`` 层，并把每个子包当成一套字幕，交给上层挑。
    """
    tools: list[str] = []
    problems: list[str] = []
    sets = _extract_into(
        Path(archive),
        Path(dest),
        depth=0,
        tools=tools,
        problems=problems,
    )
    note = "用 " + "、".join(tools) + " 解压" if tools else ""
    if problems:
        note = "；".join(part for part in (note, *problems) if part)
    return sets, note


def extract_archive(archive: str | Path, dest: str | Path) -> tuple[list[Path], str]:
    """解压字幕包，返回 (解出来的字幕文件, 说明)。"""
    sets, note = extract_sets(archive, dest)
    return [path for subset in sets for path in subset.files], note


def _set_score(
    subset: SubSet,
    videos: list[Path],
    *,
    ai_cfg: llm.LlmConfig | None = None,
    work_title: str = "",
    pack_title: str = "",
) -> tuple[int, int, int]:
    """一套字幕在这个视频目录里合不合用。

    先看能配上几集（最要紧），再看简繁齐不齐，最后偏向文件少的那套——
    同样 12 集，24 个文件的通常没夹带一堆预告和特典。

    ``ai_cfg`` 给了就整套交给 AI 判断，规则匹配不参与选套。
    """
    if not videos:
        return (0, 0, len(subset.files))
    if ai_cfg is not None:
        result, _cached = subai.match_subtitles(
            list(subset.files),
            list(videos),
            ai_cfg,
            work_title=work_title,
            pack_title=pack_title,
            set_label=subset.label,
            sub_base=subset.base,
        )
    else:
        result = match.match(list(subset.files), list(videos), policy="auto")
    pairs = result.pairs
    covered = {str(pair.video.path).lower() for pair in pairs}
    langs = {guess_lang(pair.sub.path) for pair in pairs}
    both = 1 if {"sc", "tc"} <= langs else 0
    return (len(covered), both, -len(subset.files))


def pick_set(
    sets: list[SubSet],
    videos: list[Path] | tuple[Path, ...] = (),
    prefer: str | None = None,
    *,
    ai_cfg: llm.LlmConfig | None = None,
    work_title: str = "",
    pack_title: str = "",
) -> SubSet:
    """从几套字幕里挑一套。``prefer`` 给了就用它，认不出才退回自动挑。"""
    if prefer:
        for subset in sets:
            if prefer in (subset.name, subset.label):
                return subset
    if len(sets) == 1:
        return sets[0]
    return max(
        sets,
        key=lambda subset: _set_score(
            subset,
            list(videos),
            ai_cfg=ai_cfg,
            work_title=work_title,
            pack_title=pack_title,
        ),
    )


# ------------------------------------------------------------------ 补齐

@dataclass
class GrabResult:
    """一次「下载并补齐 / AI 补齐」的结果。"""

    saved: Path | None = None
    files: list[Path] = field(default_factory=list)
    placed: list[tuple[Path, Path]] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)
    note: str = ""
    meta: torrent_mod.TorrentMeta | None = None
    # 压缩包里可能有好几套字幕（每个字幕组一套），下面记下全部和这次用的那套
    sets: list[SubSet] = field(default_factory=list)
    chosen: str = ""
    # AI 配对模式：是否走了 AI、是否命中本地缓存、整体失败原因（失败时一个字幕都不写）
    ai: bool = False
    ai_cached: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool((self.placed or self.saved) and not self.error)

    def summary(self) -> str:
        bits: list[str] = []
        if self.saved is not None:
            bits.append(f"已下载 {self.saved.name}")
        if self.files:
            label = "这套解出" if len(self.sets) > 1 else "解出"
            bits.append(f"{label} {len(self.files)} 个字幕")
        if self.placed:
            bits.append(f"补齐 {len(self.placed)} 集")
        if self.skipped:
            bits.append(f"跳过 {len(self.skipped)} 个")
        if self.note:
            bits.append(self.note)
        return " · ".join(bits) or "没有可用的结果"

    def describe(self) -> str:
        lines = [self.summary()]
        for source, target in self.placed[:SHOW_PLACED]:
            lines.append(f"  {source.name} → {target.name}")
        if len(self.placed) > SHOW_PLACED:
            lines.append(f"  …另有 {len(self.placed) - SHOW_PLACED} 集同样补齐")
        for path, reason in self.skipped[:SHOW_SKIPPED]:
            lines.append(f"  跳过 {path.name}：{reason}")
        if len(self.skipped) > SHOW_SKIPPED:
            lines.append(f"  …另有 {len(self.skipped) - SHOW_SKIPPED} 个跳过")
        return "\n".join(lines)


def grab(
    hit: Hit,
    *,
    dest_dir: str | Path,
    videos: list[Path] | tuple[Path, ...] = (),
    overwrite: bool = False,
    prefer_set: str | None = None,
    fetch=_http_get,
    ai_cfg: llm.LlmConfig | None = None,
    work_title: str = "",
) -> GrabResult:
    """下载一条结果，并把字幕放到视频旁边。

    ``videos`` 为空时只把字幕下载到 ``dest_dir``，不做配对——命令行可以
    先看看下到了什么，再决定往哪儿放。

    ``prefer_set`` 用来在「一个包里好几套字幕」时指定用哪一套；不给就按
    「能配上最多集、简繁齐全、文件更少」自动挑。

    ``ai_cfg`` 给了就进入 **AI 补齐模式**：解压后每个字幕文件与本地视频的
    对应关系完全交给大模型判断（两轮：配对 + 挑刺复核 + 本地安全否决），
    规则匹配不参与配对。AI 未配置或调用失败时直接报错、不写盘，绝不回退
    到规则配对，避免把别的作品/续作的字幕按集号硬挂上去。
    """
    if videos and ai_cfg is not None and not ai_cfg.ready:
        raise SearchError(
            "尚未配置 AI 服务，请先到「设置 → 在线 AI 服务」填写接口地址、模型与 API Key。"
        )
    result = GrabResult(ai=ai_cfg is not None)
    saved = download(hit, dest_dir, fetch=fetch)
    result.saved = saved
    suffix = saved.suffix.lower()

    if suffix == ".torrent":
        try:
            result.meta = torrent_mod.read(saved)
        except torrent_mod.TorrentError as exc:
            result.note = f"种子解析失败：{exc}"
            return result
        result.note = result.meta.subtitle_summary()
        return result

    def ai_failed(message: str) -> GrabResult:
        result.error = message
        result.note = message
        return result

    with tempfile.TemporaryDirectory(prefix="minxi-sub-") as temp:
        work = Path(temp)
        chosen: SubSet | None = None
        if suffix in ARCHIVE_EXTS:
            try:
                sets, note = extract_sets(saved, work)
            except SearchError as exc:
                result.note = str(exc)
                return result
            result.sets = sets
            if not sets:
                result.note = "压缩包里没有字幕文件" + (f"（{note}）" if note else "")
                return result
            try:
                chosen = pick_set(
                    sets,
                    videos,
                    prefer_set,
                    ai_cfg=ai_cfg,
                    work_title=work_title,
                    pack_title=hit.title,
                )
            except llm.LlmError as exc:
                return ai_failed(f"AI 配对失败：{exc}")
            result.chosen = chosen.label
            result.files = list(chosen.files)
            result.note = note
            if len(sets) > 1:
                listing = "、".join(subset.text() for subset in sets)
                result.note += f" · 包里 {len(sets)} 套字幕（{listing}），用「{chosen.label}」"
        elif suffix in EXTERNAL_EXTS:
            result.files = [saved]
        else:
            result.note = f"下载到的是 {suffix or '未知类型'}，不是字幕文件"
            return result

        if not result.files:
            result.note = "压缩包里没有字幕文件"
            return result

        if not videos:
            folder = Path(dest_dir).expanduser()
            folder.mkdir(parents=True, exist_ok=True)
            # 好几套都在时按套分目录，免得同名文件互相盖
            base = folder
            if chosen is not None and chosen.name and len(result.sets) > 1:
                base = folder / chosen.name
                base.mkdir(parents=True, exist_ok=True)
            for item in result.files:
                target = base / item.name
                if target.exists() and not overwrite:
                    result.skipped.append((item, "同名文件已存在"))
                    continue
                _copy_into(item, target)
            return result

        if ai_cfg is not None:
            try:
                paired, cached = subai.match_subtitles(
                    result.files,
                    list(videos),
                    ai_cfg,
                    work_title=work_title,
                    pack_title=hit.title,
                    set_label=chosen.label if chosen is not None else "",
                    sub_base=chosen.base if chosen is not None else None,
                )
            except llm.LlmError as exc:
                return ai_failed(f"AI 配对失败：{exc}")
            result.ai = True
            result.ai_cached = cached
            ai_bit = f"AI 高置信配对 {len(paired.pairs)} 条" + ("（缓存）" if cached else "")
            result.note = " · ".join(part for part in (result.note, ai_bit) if part)
        else:
            paired = match.match(result.files, list(videos), policy="auto")
        # 目标名在这里重算：字幕组常写「[简]」「[繁日]」这种中文标记，
        # media.detect_lang 只认点分隔的英文缩写，直接用会丢掉语言后缀。
        used: set[str] = set()
        for pair in _one_per_language(paired.pairs, result):
            lang = pair.sub.lang or guess_lang(pair.sub.path)
            target = match.target_name(pair.video.path, pair.sub.path, lang, used)
            if target.exists() and not overwrite:
                result.skipped.append((pair.sub.path, "目标文件已存在"))
                continue
            try:
                _copy_into(pair.sub.path, target)
            except OSError as exc:
                result.skipped.append((pair.sub.path, f"写入失败：{exc}"))
                continue
            result.placed.append((pair.sub.path, target))

        for path, reason in paired.unmatched:
            result.skipped.append((path, reason))
    return result


def _copy_into(source: Path, target: Path) -> None:
    """把字幕写到目标位置，目标已存在时先解除只读再试。

    Windows 上刚写下的 .ass 常被杀毒软件捏住几百毫秒，第一次写会撞上
    「拒绝访问」；去掉只读、隔一下重试一次基本就过了，比让用户重来划算。
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        try:
            target.chmod(0o666)
        except OSError:
            pass
    last: OSError | None = None
    for _attempt in range(2):
        try:
            shutil.copy2(source, target)
            return
        except OSError as exc:
            last = exc
            time.sleep(0.2)
    if last is not None:
        raise last


def _one_per_language(
    pairs: list[match.Pair], result: GrabResult
) -> list[match.Pair]:
    """每集每种语言只留一条字幕。

    一套完整字幕里往往还有预告、NCOP、特典，它们的集号跟正片撞车，会被
    配到同一集上；全留下就是「12 集视频挂 120 个字幕」。这里按「同类型优先、
    带语言标记优先」挑，其余记进跳过清单，控制台能看明白去了哪。
    """
    best: dict[tuple[str, str], match.Pair] = {}
    for pair in pairs:
        lang = pair.sub.lang or guess_lang(pair.sub.path) or ""
        key = (str(pair.video.path).lower(), lang)
        kept = best.get(key)
        if kept is None:
            best[key] = pair
        elif pair.score > kept.score:
            result.skipped.append((kept.sub.path, "同一集同一语言已有更合适的一条"))
            best[key] = pair
        else:
            result.skipped.append((pair.sub.path, "同一集同一语言已有更合适的一条"))

    # 已经拿到带语言标记的字幕时，同集那条「没标语言」的就多余了
    tagged = {str(pair.video.path).lower() for (_video, lang), pair in best.items() if lang}
    chosen: list[match.Pair] = []
    for (video, lang), pair in best.items():
        if not lang and video in tagged:
            result.skipped.append((pair.sub.path, "同一集已有带语言标记的字幕"))
            continue
        chosen.append(pair)
    return chosen


# ------------------------------------------------------------------ 辅助

_SC_WORDS = ("简", "簡", "chs", "sc", "gb")
_TC_WORDS = ("繁", "cht", "big5", "tc")


def guess_lang(path: str | Path) -> str | None:
    """猜字幕语言，用来拼输出文件名里的 ``.sc`` / ``.tc``。

    先按常规的 ISO / 点分标记判断（``.zh-hans``、``[CHS]``），再看中文字幕圈
    更常见的写法：文件名里带「简」就是简体、「繁」就是繁体。两头都带就标 ``zh``，
    免得把双语文件硬说成某一种。
    """
    target = Path(path)
    found = media.detect_lang(target)
    if found:
        return found

    text = target.stem
    lowered = text.lower()
    simplified = any(word in text for word in ("简", "簡")) or any(
        word in lowered for word in _SC_WORDS[2:]
    )
    traditional = "繁" in text or any(word in lowered for word in _TC_WORDS[1:])
    if simplified and traditional:
        return "zh"
    if simplified:
        return "sc"
    if traditional:
        return "tc"
    return None


# 标题尾巴上的集号：`异世界舅舅 - 01`、`番名 #03`、`番名 01 [1080P]`
_TAIL_EPISODE = re.compile(r"(?:[\s\-–—_]*#?\d{1,4}(?:\s*[\[(].*[\])])?)\s*$")


def clean_query(text: str) -> str:
    """把标题修成能直接丢进搜索框的样子。

    ``media.guess_title`` 偶尔会把集号留在标题里（``番名 - 01``）。带着它去搜，
    两个站都只能匹配到那一集，搜不到整部作品。
    """
    cleaned = _TAIL_EPISODE.sub("", text.strip())
    return cleaned.strip(" -_·.") or text.strip()


def query_for(video: str | Path) -> str:
    """从视频文件猜搜索关键词：优先用解析出的作品名，退回目录名。"""
    path = Path(video)
    title = media.parse(path).title.strip()
    if title:
        return clean_query(title)
    parent = path.parent.name
    # 目录名常带 [组][规格]，取第一个方括号外的片段；实在没有就用原名
    cleaned = re.sub(r"[\[【][^\]】]*[\]】]", " ", parent).strip(" -_.")
    return clean_query(cleaned) if cleaned else parent


def launch(target: str | Path) -> bool:
    """把种子/磁力交给系统的 BT 客户端（Windows 上就是默认关联程序）。"""
    text = str(target)
    try:
        if os.name == "nt":
            os.startfile(text)  # noqa: S606 - 交给系统关联程序是这里的目的
        else:
            subprocess.Popen(["xdg-open", text])  # noqa: S603
    except OSError:
        return False
    return True


def cache_dir(root: str | Path) -> Path:
    """下载缓存：和视频目录分开，免得失败的字幕包留在番剧目录里。"""
    return Path(root).expanduser() / "subsearch"
