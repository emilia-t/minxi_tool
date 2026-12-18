"""动漫番剧 BT 资源搜索：多站点聚合。

每个站点只做两件事：按关键词取回 RSS / XML，再解析成统一的 ``Release``。
目前接入了四家（都是公开 RSS，不需要登录）：

| 来源 | 搜索入口 | 资源特点 |
| --- | --- | --- |
| 动漫花园 dmhy | ``/topics/rss/rss.xml?keyword=`` | 中文动画资源最全，RSS 里给磁力；.torrent 直链要再读详情页 |
| 蜜柑计划 Mikan | ``/RSS/Search?searchstr=`` | 按番剧收录，适合追新番；enclosure 直接给种子 |
| Nyaa | ``/?page=rss&q=``（只取 Anime 分类） | 国际站，生肉/英字多，用原名或罗马音搜更准；带做种数 |
| ACG.RIP | ``/.xml?term=`` | 中文动画站，RSS 较干净，种子直链直接在 enclosure |

约定：
  * 解析与网络分离，``fetch`` 可注入——测试拿页面存档跑，不联网；
  * 每个来源独立失败，一个站挂了不影响其它站的结果，界面按来源分别报错；
  * 排序只用站点给的信息（做种数 / 相关度），不编造热度；
  * ``resolve()`` 只补缺失的种子直链，不下载种子本体；真正取种子在 ``fetch_torrent()``。
"""

from __future__ import annotations

import html
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from typing import Callable, Iterable

from . import subsearch
from .subsearch import SearchError, _decode, _plain, parse_dmhy_topic

PROVIDER_DMHY = "dmhy"
PROVIDER_MIKAN = "mikan"
PROVIDER_NYAA = "nyaa"
PROVIDER_ACGRIP = "acgrip"

DMHY_RSS = "https://share.dmhy.org/topics/rss/rss.xml?keyword={query}"
MIKAN_RSS = "https://mikanani.me/RSS/Search?searchstr={query}"
NYAA_RSS = "https://nyaa.si/?page=rss&q={query}&c=1_0&f=0&s=seeders&o=desc"
ACGRIP_RSS = "https://acg.rip/.xml?term={query}"
NYAA_BASE = "https://nyaa.si"


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    home: str
    note: str


PROVIDERS: tuple[Provider, ...] = (
    Provider(
        key=PROVIDER_DMHY,
        label="动漫花园",
        home="https://share.dmhy.org",
        note="中文动画资源最全。RSS 里给磁力链接，下载前会再读详情页取 .torrent",
    ),
    Provider(
        key=PROVIDER_MIKAN,
        label="蜜柑计划",
        home="https://mikanani.me",
        note="按番剧收录新番，种子直链在 RSS enclosure 里",
    ),
    Provider(
        key=PROVIDER_NYAA,
        label="Nyaa",
        home=NYAA_BASE,
        note="国际动画站（只搜 Anime 分类），带做种数；用原名 / 罗马音搜更准",
    ),
    Provider(
        key=PROVIDER_ACGRIP,
        label="ACG.RIP",
        home="https://acg.rip",
        note="中文动画 BT 站，RSS 直接带种子直链",
    ),
)

PROVIDER_KEYS: tuple[str, ...] = tuple(item.key for item in PROVIDERS)


def provider_of(key: str) -> Provider | None:
    return next((item for item in PROVIDERS if item.key == key), None)


def provider_label(key: str) -> str:
    spec = provider_of(key)
    return spec.label if spec else key


def provider_home(key: str) -> str:
    spec = provider_of(key)
    return spec.home if spec else ""


def _format_size(size: int) -> str:
    value = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


@dataclass
class Release:
    """一条搜索结果。字段够界面展示、够下载用，不塞原始 HTML。"""

    provider: str
    title: str
    page: str = ""
    torrent: str = ""
    magnet: str = ""
    size: str = ""
    size_bytes: int = 0
    date: str = ""
    category: str = ""
    publisher: str = ""
    seeders: int = -1
    leechers: int = -1
    downloads: int = -1
    rank: float = 0.0
    note: str = ""
    resolved: bool = False

    @property
    def provider_name(self) -> str:
        return provider_label(self.provider)

    @property
    def size_text(self) -> str:
        if self.size:
            return self.size
        return _format_size(self.size_bytes) if self.size_bytes else "—"

    @property
    def has_torrent(self) -> bool:
        return bool(self.torrent)

    @property
    def has_magnet(self) -> bool:
        return bool(self.magnet)

    @property
    def source_text(self) -> str:
        """下载方式：内置下载器需要 .torrent；只有磁力的条目只能交给比特彗星。"""
        if self.torrent:
            return "种子"
        if self.magnet:
            return "仅磁力"
        return "待解析"

    @property
    def detail_text(self) -> str:
        bits: list[str] = []
        if self.category:
            bits.append(self.category)
        if self.publisher:
            bits.append(self.publisher)
        if self.note and self.note not in bits:
            bits.append(self.note)
        return " · ".join(bits)

    @property
    def info_hash(self) -> str:
        return magnet_hash(self.magnet) or magnet_hash(self.torrent)


@dataclass
class SearchReport:
    provider: str
    releases: list[Release] = field(default_factory=list)
    error: str = ""

    @property
    def label(self) -> str:
        return provider_label(self.provider)

    @property
    def ok(self) -> bool:
        return not self.error

    def summary(self) -> str:
        if self.error:
            return f"{self.label}：{self.error}"
        if not self.releases:
            return f"{self.label}：没有结果"
        return f"{self.label}：{len(self.releases)} 条"


# ------------------------------------------------------------------ 解析辅助

_TAG = re.compile(r"<[^>]+>")
_BTIH = re.compile(r"xt=urn:btih:([0-9A-Za-z]{32,40})", re.I)
_NYAA_VIEW = re.compile(r"/view/(\d+)", re.I)
_SIZE_RE = re.compile(r"([\d.]+)\s*([KMGT]?i?B)", re.I)
_SIZE_UNITS = {
    "b": 1,
    "kb": 1024,
    "kib": 1024,
    "mb": 1024**2,
    "mib": 1024**2,
    "gb": 1024**3,
    "gib": 1024**3,
    "tb": 1024**4,
    "tib": 1024**4,
}


def magnet_hash(text: str) -> str:
    """从磁力链接里取 info_hash（大写）；不是磁力就返回空串。"""
    found = _BTIH.search(text or "")
    return found.group(1).upper() if found else ""


def _lname(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def _child(node: ET.Element, name: str) -> ET.Element | None:
    target = name.lower()
    for item in list(node):
        if _lname(item.tag) == target:
            return item
    return None


def _child_text(node: ET.Element, name: str) -> str:
    item = _child(node, name)
    if item is None:
        return ""
    return (item.text or "").strip()


def _rss_items(data: bytes, site: str) -> list[ET.Element]:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise SearchError(f"{site} 返回的内容不是有效 RSS：{exc}") from exc
    channel = root.find("channel")
    if channel is not None:
        return [item for item in list(channel) if _lname(item.tag) == "item"]
    items = [item for item in root.iter() if _lname(item.tag) == "item"]
    if not items and root is not None:
        raise SearchError(f"{site} 返回的 RSS 缺少 channel")
    return items


def _pub_date(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if re.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}", text):
        return text[:10].replace("/", "-")
    try:
        return subsearch._dmhy_date(text)
    except Exception:  # noqa: BLE001
        return text[:10]


def _to_int(raw: object, default: int = -1) -> int:
    if isinstance(raw, int):
        return raw
    text = re.sub(r"[^\d-]", "", str(raw or ""))
    try:
        return int(text) if text not in ("", "-") else default
    except ValueError:
        return default


def parse_size(raw: str | int) -> tuple[int, str]:
    """``"1.2 GiB"`` / ``350 MB`` → (字节数, 规范文本)。认不出返回 (0, 原文)。"""
    if isinstance(raw, int):
        return max(0, raw), _format_size(raw)
    text = (raw or "").strip()
    found = _SIZE_RE.search(text)
    if not found:
        return 0, text
    try:
        number = float(found.group(1))
    except ValueError:
        return 0, text
    unit = found.group(2).lower()
    size = int(number * _SIZE_UNITS.get(unit, 1))
    return size, _format_size(size) if size else text


def _strip_cdata(text: str) -> str:
    cleaned = text.replace("<![CDATA[", "").replace("]]>", "")
    return html.unescape(cleaned).strip()


# ------------------------------------------------------------------ 各站解析


def parse_dmhy(data: bytes, limit: int = 20) -> list[Release]:
    """动漫花园 RSS。标题里的「外挂 / 简日」等权重沿用字幕搜索那一套。"""
    hits: list[Release] = []
    for item in _rss_items(data, "动漫花园"):
        title = _plain(_strip_cdata(_child_text(item, "title")))
        if not title:
            continue
        page = _strip_cdata(_child_text(item, "link"))
        enclosure = _child(item, "enclosure")
        target = ""
        if enclosure is not None:
            target = (enclosure.get("url") or enclosure.get("href") or "").strip()
        magnet = target if target.lower().startswith("magnet:") else ""
        torrent = "" if (not target or magnet) else target
        category = _plain(_child_text(item, "category"))
        hits.append(
            Release(
                provider=PROVIDER_DMHY,
                title=title,
                page=page,
                torrent=torrent,
                magnet=magnet,
                date=_pub_date(_child_text(item, "pubdate")),
                category=category,
                publisher=_plain(_child_text(item, "author")),
                note=category,
                rank=float(subsearch.dmhy_rank(title)),
            )
        )
    hits.sort(key=lambda item: -item.rank)
    return hits[:limit]


def parse_mikan(data: bytes, limit: int = 20) -> list[Release]:
    """蜜柑计划搜索 RSS。兼容 enclosure 直链与旧版 ``<torrent>`` 块。"""
    hits: list[Release] = []
    for item in _rss_items(data, "蜜柑计划"):
        title = _plain(_strip_cdata(_child_text(item, "title")))
        if not title:
            continue
        page = _strip_cdata(_child_text(item, "link"))
        torrent = ""
        size_bytes = 0
        date_raw = _child_text(item, "pubdate")
        enclosure = _child(item, "enclosure")
        if enclosure is not None:
            url = (enclosure.get("url") or "").strip()
            if url.lower().startswith("magnet:"):
                magnet = url
            else:
                magnet = ""
                torrent = url
            size_bytes = _to_int(enclosure.get("length"), 0)
        else:
            magnet = ""
        block = _child(item, "torrent")
        if block is not None:
            link_el = _child(block, "link")
            if link_el is not None and link_el.text and not torrent:
                value = link_el.text.strip()
                if value.lower().startswith("magnet:"):
                    magnet = value
                else:
                    torrent = value
            content_length = _to_int(_child_text(block, "contentlength"), 0)
            if content_length and not size_bytes:
                size_bytes = content_length
            published = _child_text(block, "pubdate")
            if published:
                date_raw = published
        size = _format_size(size_bytes) if size_bytes else ""
        hits.append(
            Release(
                provider=PROVIDER_MIKAN,
                title=title,
                page=page,
                torrent=torrent,
                magnet=magnet,
                size=size,
                size_bytes=size_bytes,
                date=_pub_date(date_raw),
                note="蜜柑计划",
            )
        )
    return hits[:limit]


def parse_nyaa(data: bytes, limit: int = 20) -> list[Release]:
    """Nyaa 搜索 RSS。带 ``nyaa:*`` 命名空间字段（做种、大小时长等）。"""
    hits: list[Release] = []
    for item in _rss_items(data, "Nyaa"):
        title = _plain(_strip_cdata(_child_text(item, "title")))
        if not title:
            continue
        category_id = _child_text(item, "categoryid")
        category = _plain(_child_text(item, "category"))
        if category_id and not category_id.startswith("1_"):
            continue  # 只留 Anime 分类
        page = _strip_cdata(_child_text(item, "link") or _child_text(item, "guid"))
        if page and not page.startswith("http"):
            page = urllib.parse.urljoin(NYAA_BASE + "/", page)
        torrent = ""
        enclosure = _child(item, "enclosure")
        if enclosure is not None:
            url = (enclosure.get("url") or "").strip()
            if url.lower().endswith(".torrent") or "/download/" in url.lower():
                torrent = urllib.parse.urljoin(NYAA_BASE + "/", url)
        found = _NYAA_VIEW.search(page)
        if not torrent and found:
            torrent = f"{NYAA_BASE}/download/{found.group(1)}.torrent"
        info_hash = _child_text(item, "infohash").upper()
        magnet = f"magnet:?xt=urn:btih:{info_hash}" if info_hash and not torrent else ""
        size_bytes, size_text = parse_size(_child_text(item, "size"))
        seeders = _to_int(_child_text(item, "seeders"), -1)
        hits.append(
            Release(
                provider=PROVIDER_NYAA,
                title=title,
                page=page,
                torrent=torrent,
                magnet=magnet,
                size=size_text,
                size_bytes=size_bytes,
                date=_pub_date(_child_text(item, "pubdate")),
                category=category,
                seeders=seeders,
                leechers=_to_int(_child_text(item, "leechers"), -1),
                downloads=_to_int(_child_text(item, "downloads"), -1),
                rank=float(seeders if seeders >= 0 else 0),
            )
        )
    hits.sort(key=lambda item: (-item.rank, -item.downloads))
    return hits[:limit]


def parse_acgrip(data: bytes, limit: int = 20) -> list[Release]:
    """ACG.RIP 搜索 RSS：enclosure 给 .torrent 直链，缺省时从详情链接后缀推。"""
    hits: list[Release] = []
    for item in _rss_items(data, "ACG.RIP"):
        title = _plain(_strip_cdata(_child_text(item, "title")))
        if not title:
            continue
        page = _strip_cdata(_child_text(item, "link"))
        torrent = ""
        size_bytes = 0
        magnet = ""
        enclosure = _child(item, "enclosure")
        if enclosure is not None:
            url = (enclosure.get("url") or "").strip()
            if url.lower().startswith("magnet:"):
                magnet = url
            elif url:
                torrent = url
            size_bytes = _to_int(enclosure.get("length"), 0)
        if not torrent and not magnet and page:
            if page.lower().endswith(".torrent"):
                torrent = page
            else:
                torrent = page.rstrip("/") + ".torrent"
        size_text = _format_size(size_bytes) if size_bytes else ""
        category = _plain(_child_text(item, "category"))
        hits.append(
            Release(
                provider=PROVIDER_ACGRIP,
                title=title,
                page=page,
                torrent=torrent,
                magnet=magnet,
                size=size_text,
                size_bytes=size_bytes,
                date=_pub_date(_child_text(item, "pubdate")),
                category=category,
                publisher=_plain(_child_text(item, "author")),
                note=category,
            )
        )
    return hits[:limit]


_PARSERS: dict[str, Callable[[bytes, int], list[Release]]] = {
    PROVIDER_DMHY: parse_dmhy,
    PROVIDER_MIKAN: parse_mikan,
    PROVIDER_NYAA: parse_nyaa,
    PROVIDER_ACGRIP: parse_acgrip,
}

_URLS: dict[str, str] = {
    PROVIDER_DMHY: DMHY_RSS,
    PROVIDER_MIKAN: MIKAN_RSS,
    PROVIDER_NYAA: NYAA_RSS,
    PROVIDER_ACGRIP: ACGRIP_RSS,
}


# ------------------------------------------------------------------ 搜索


def _search_one(
    query: str,
    key: str,
    *,
    limit: int = 20,
    fetch=subsearch._http_get,
) -> SearchReport:
    """搜索单个来源。失败折成 ``SearchReport.error``，不抛给调用方。"""
    url_template = _URLS.get(key)
    parser = _PARSERS.get(key)
    if url_template is None or parser is None:
        return SearchReport(key, error="未知来源")
    url = url_template.format(query=urllib.parse.quote(query))
    try:
        data = fetch(url, timeout=20)
        return SearchReport(key, parser(data, max(1, limit)))
    except SearchError as exc:
        return SearchReport(key, error=str(exc))
    except OSError as exc:
        return SearchReport(key, error=f"网络错误：{exc}")
    except Exception as exc:  # noqa: BLE001 - 单个站点的解析异常不拖垮整次搜索
        return SearchReport(key, error=f"{type(exc).__name__}: {exc}")


def search(
    query: str,
    *,
    sources: tuple[str, ...] | list[str] | None = None,
    limit: int = 20,
    fetch=subsearch._http_get,
) -> list[SearchReport]:
    """按来源分别搜索；任何一家失败只影响它自己的报告。"""
    text = (query or "").strip()
    chosen = tuple(sources) if sources else PROVIDER_KEYS
    if not text:
        return [SearchReport(key, error="关键词为空") for key in chosen]
    return [_search_one(text, key, limit=limit, fetch=fetch) for key in chosen]


class SearchJob:
    """可取消的并发多站搜索任务（界面搜索用）。

    每个来源各占一个后台线程，谁先返回谁先回调 ``on_report``（即按搜到的时间
    先后到达），不用等最慢的一家；``cancel()`` 只是置取消标志，之后未返回的
    来源结果会被丢弃，界面可以立刻开始下一次搜索。
    """

    def __init__(
        self,
        query: str,
        *,
        sources: Iterable[str] | None = None,
        limit: int = 20,
        fetch=subsearch._http_get,
        on_report: Callable[[SearchReport], None] | None = None,
    ) -> None:
        self.query = (query or "").strip()
        self.sources: tuple[str, ...] = tuple(sources) if sources else PROVIDER_KEYS
        self.limit = max(1, int(limit))
        self.fetch = fetch
        self.on_report = on_report
        self._cancel = threading.Event()
        self._threads: list[threading.Thread] = []

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def start(self) -> None:
        for key in self.sources:
            thread = threading.Thread(
                target=self._run_one,
                args=(key,),
                name=f"mx-search-{key}",
                daemon=True,
            )
            self._threads.append(thread)
            thread.start()

    def cancel(self) -> None:
        self._cancel.set()

    def join(self, timeout: float | None = None) -> None:
        """等所有来源线程结束（测试 / 收尾用；不等待也可以，线程是 daemon）。"""
        if timeout is None:
            for thread in self._threads:
                thread.join()
            return
        deadline = time.monotonic() + max(0.0, timeout)
        for thread in self._threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            thread.join(remaining)

    def _run_one(self, key: str) -> None:
        if self._cancel.is_set():
            return
        report = _search_one(self.query, key, limit=self.limit, fetch=self.fetch)
        if self._cancel.is_set():
            return
        callback = self.on_report
        if callback is not None:
            try:
                callback(report)
            except Exception:  # noqa: BLE001 - 回调异常不影响其他来源
                pass


def resolve(release: Release, *, fetch=subsearch._http_get) -> Release:
    """补全缺失的种子直链。dmhy 的 RSS 只给磁力，要读一次详情页。"""
    if release.torrent:
        return release
    if release.provider == PROVIDER_DMHY and release.page:
        page = _decode(fetch(release.page, timeout=20))
        torrent_url, magnet = parse_dmhy_topic(page)
        if torrent_url or magnet:
            return replace(
                release,
                torrent=torrent_url,
                magnet=release.magnet or magnet,
                resolved=True,
            )
        raise SearchError("详情页里没有找到种子或磁力链接")
    if release.provider == PROVIDER_NYAA and release.page:
        found = _NYAA_VIEW.search(release.page)
        if found:
            return replace(
                release,
                torrent=f"{NYAA_BASE}/download/{found.group(1)}.torrent",
                resolved=True,
            )
    if release.magnet:
        return release
    raise SearchError("这条结果没有可用的种子或磁力链接")


def fetch_torrent(
    release: Release,
    *,
    fetch=subsearch._http_get,
    timeout: int = 30,
) -> tuple[Release, bytes]:
    """取回 .torrent 字节。返回 (补全后的 release, 种子内容)。

    只有磁力的结果：先尝试走详情页找 .torrent（dmhy 常见）；仍找不到就明确
    告诉用户——内置下载器不实现磁力元数据交换，改用比特彗星即可。
    """
    current = release
    if not current.torrent and current.provider == PROVIDER_DMHY and current.page:
        try:
            page = _decode(fetch(current.page, timeout=20))
            torrent_url, magnet = parse_dmhy_topic(page)
            if torrent_url:
                current = replace(
                    current,
                    torrent=torrent_url,
                    magnet=current.magnet or magnet,
                    resolved=True,
                )
        except SearchError:
            pass
    if not current.torrent:
        if current.magnet:
            raise SearchError(
                "这条结果只有磁力链接：内置下载器需要 .torrent 种子。"
                "可以在设置里把下载方式改成比特彗星，或换一条带种子的结果"
            )
        current = resolve(current, fetch=fetch)
        if not current.torrent:
            raise SearchError("这条结果没有可下载的种子链接")
    data = fetch(
        current.torrent,
        timeout=timeout,
        referer=current.page or provider_home(current.provider) + "/",
    )
    if not data:
        raise SearchError("下载到的种子内容为空")
    if data[:1] != b"d":
        raise SearchError("下载到的不是种子文件（站点可能返回了验证网页或已删档）")
    return current, data
