"""动漫番剧资源搜索的测试：解析真实格式存档 + 假 fetch 跑聚合、解析、取种子。"""

from __future__ import annotations

import threading
import time
import unittest
from pathlib import Path

from minxi.core import btsearch

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class FakeFetch:
    def __init__(self, routes: dict[str, object]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url: str, *, timeout: int = 20, referer: str = "", limit: int = 0) -> bytes:
        self.calls.append((url, referer))
        for key, value in self.routes.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                if isinstance(value, str):
                    return value.encode("utf-8")
                return value  # type: ignore[return-value]
        raise btsearch.SearchError(f"未预期的 URL：{url}")


class TestProviderParsing(unittest.TestCase):
    def test_dmhy(self) -> None:
        hits = btsearch.parse_dmhy(fixture("dmhy_rss.xml"))
        self.assertEqual(len(hits), 3)
        first = hits[0]
        self.assertEqual(first.provider, btsearch.PROVIDER_DMHY)
        self.assertTrue(first.title.startswith("[DBD-Raws]"))
        self.assertTrue(first.magnet.startswith("magnet:?xt=urn:btih:"))
        self.assertEqual(first.torrent, "")
        self.assertEqual(first.source_text, "仅磁力")
        self.assertEqual(first.date, "2025-07-11")
        self.assertIn("share.dmhy.org/topics/view/698944", first.page)
        self.assertTrue(first.info_hash)

    def test_mikan_both_forms(self) -> None:
        hits = btsearch.parse_mikan(fixture("mikan_rss.xml"))
        self.assertEqual(len(hits), 2)
        first = hits[0]
        self.assertEqual(first.provider, btsearch.PROVIDER_MIKAN)
        self.assertEqual(first.title, "[ANi] 葬送的芙莉莲 - 01 [1080P][Baha][WEB-DL][AAC AVC][CHT]")
        self.assertTrue(first.torrent.endswith(".torrent"))
        self.assertEqual(first.size_bytes, 35678901)
        self.assertEqual(first.date, "2023-09-29")
        self.assertEqual(first.source_text, "种子")

        second = hits[1]
        self.assertIn("喵萌奶茶屋&LoliHouse", second.title)
        self.assertTrue(second.torrent.startswith("https://mikanani.me/Download/20231006/"))
        self.assertEqual(second.size_bytes, 42100000)
        self.assertEqual(second.date, "2023-10-06")

    def test_nyaa_filters_non_anime_and_sorts_by_seeders(self) -> None:
        hits = btsearch.parse_nyaa(fixture("nyaa_rss.xml"))
        self.assertEqual(len(hits), 2)  # OST 属于 Audio 分类，被过滤掉
        self.assertEqual(hits[0].seeders, 480)  # 做种多的排前面
        first = hits[0]
        self.assertEqual(first.provider, btsearch.PROVIDER_NYAA)
        self.assertEqual(first.torrent, "https://nyaa.si/download/1700002.torrent")
        self.assertEqual(first.size_bytes, int(1.4 * 1024**3))
        self.assertEqual(first.category, "Anime - English-translated")
        self.assertEqual(first.leechers, 40)
        self.assertEqual(first.downloads, 9000)
        self.assertEqual(first.date, "2023-09-30")
        second = hits[1]
        self.assertEqual(second.torrent, "https://nyaa.si/download/1700001.torrent")
        self.assertTrue(second.title.startswith("[LoliHouse]"))

    def test_acgrip(self) -> None:
        hits = btsearch.parse_acgrip(fixture("acgrip_rss.xml"))
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0].torrent, "https://acg.rip/t/241234.torrent")
        self.assertEqual(hits[0].publisher, "LoliHouse")
        self.assertEqual(hits[0].category, "动画")
        self.assertEqual(hits[1].torrent, "https://acg.rip/t/241235.torrent")
        self.assertEqual(hits[1].date, "2023-09-30")
        self.assertEqual(hits[0].provider, btsearch.PROVIDER_ACGRIP)

    def test_size_parse(self) -> None:
        self.assertEqual(btsearch.parse_size("321.2 MiB"), (int(321.2 * 1024**2), "321.2 MB"))
        self.assertEqual(btsearch.parse_size("1.4 GiB")[0], int(1.4 * 1024**3))
        self.assertEqual(btsearch.parse_size("unknown"), (0, "unknown"))
        self.assertEqual(btsearch.parse_size(""), (0, ""))

    def test_bad_xml_raises_search_error(self) -> None:
        with self.assertRaises(btsearch.SearchError):
            btsearch.parse_nyaa(b"<rss><channel><item>")


class TestSearchAggregation(unittest.TestCase):
    def test_one_source_failure_does_not_block_others(self) -> None:
        fetch = FakeFetch(
            {
                "share.dmhy.org": fixture("dmhy_rss.xml"),
                "nyaa.si": btsearch.SearchError("HTTP 502"),
                "mikanani.me": fixture("mikan_rss.xml"),
                ".xml?term=": fixture("acgrip_rss.xml"),
            }
        )
        reports = btsearch.search("芙莉莲", limit=10, fetch=fetch)
        self.assertEqual([r.provider for r in reports], list(btsearch.PROVIDER_KEYS))
        by_key = {r.provider: r for r in reports}
        self.assertTrue(by_key["dmhy"].ok)
        self.assertEqual(len(by_key["dmhy"].releases), 3)
        self.assertFalse(by_key["nyaa"].ok)
        self.assertIn("HTTP 502", by_key["nyaa"].error)
        self.assertTrue(by_key["mikan"].ok)
        self.assertTrue(by_key["acgrip"].ok)
        self.assertEqual(len(by_key["acgrip"].releases), 2)
        # 关键词做了 URL 编码
        self.assertTrue(any("%E8%8A%99%E8%8E%89%E8%8E%B2" in url for url, _ref in fetch.calls))

    def test_sources_and_limit(self) -> None:
        fetch = FakeFetch(
            {
                "share.dmhy.org": fixture("dmhy_rss.xml"),
                ".xml?term=": fixture("acgrip_rss.xml"),
            }
        )
        reports = btsearch.search("frieren", sources=["dmhy", "acgrip"], limit=1, fetch=fetch)
        self.assertEqual(len(reports), 2)
        self.assertEqual(len(reports[0].releases), 1)
        self.assertEqual(len(reports[1].releases), 1)

    def test_empty_query(self) -> None:
        reports = btsearch.search("  ", fetch=FakeFetch({}))
        self.assertTrue(all(r.error for r in reports))


class TestSearchJob(unittest.TestCase):
    def test_reports_arrive_as_each_source_finishes(self) -> None:
        release = threading.Event()
        fast_done = threading.Event()
        reports: list[btsearch.SearchReport] = []

        def fetch(url: str, **kwargs: object) -> bytes:
            if "share.dmhy.org" in url:
                release.wait(3)
                return fixture("dmhy_rss.xml")
            fast_done.set()
            return fixture("nyaa_rss.xml")

        def on_report(report: btsearch.SearchReport) -> None:
            reports.append(report)

        job = btsearch.SearchJob(
            "frieren",
            sources=["dmhy", "nyaa"],
            limit=5,
            fetch=fetch,
            on_report=on_report,
        )
        job.start()
        try:
            self.assertTrue(fast_done.wait(2))
            deadline = time.time() + 2
            while not reports and time.time() < deadline:
                time.sleep(0.01)
            # 慢的 dmhy 还卡着，快的 nyaa 已经先回调了
            self.assertEqual([item.provider for item in reports], ["nyaa"])
            release.set()
            deadline = time.time() + 2
            while len(reports) < 2 and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual({item.provider for item in reports}, {"dmhy", "nyaa"})
        finally:
            release.set()
            job.join(2)

    def test_cancel_drops_late_results(self) -> None:
        started = threading.Event()
        release = threading.Event()
        reports: list[btsearch.SearchReport] = []

        def fetch(url: str, **kwargs: object) -> bytes:
            started.set()
            release.wait(3)
            return fixture("dmhy_rss.xml")

        job = btsearch.SearchJob(
            "frieren",
            sources=["dmhy"],
            fetch=fetch,
            on_report=reports.append,
        )
        job.start()
        try:
            self.assertTrue(started.wait(2))
            job.cancel()
            self.assertTrue(job.cancelled)
            release.set()
            job.join(2)
            self.assertEqual(reports, [])
        finally:
            release.set()
            job.join(2)


class TestResolveAndFetchTorrent(unittest.TestCase):
    def test_dmhy_detail_page_gives_torrent(self) -> None:
        release = btsearch.parse_dmhy(fixture("dmhy_rss.xml"))[0]
        fetch = FakeFetch({"share.dmhy.org/topics/view": fixture("dmhy_topic.html")})
        resolved = btsearch.resolve(release, fetch=fetch)
        self.assertTrue(resolved.torrent.startswith("https://dl.dmhy.org/"))
        self.assertTrue(resolved.torrent.endswith(".torrent"))
        self.assertTrue(resolved.magnet.startswith("magnet:"))
        self.assertTrue(resolved.resolved)

    def test_fetch_torrent_for_magnet_only_release_reads_detail(self) -> None:
        release = btsearch.parse_dmhy(fixture("dmhy_rss.xml"))[0]
        torrent_bytes = b"d8:announce20:http://t.example/ann4:infod4:name1:x6:lengthi1e12:piece lengthi16384e6:pieces20:" + b"\x00" * 20 + b"ee"
        fetch = FakeFetch(
            {
                "share.dmhy.org/topics/view": fixture("dmhy_topic.html"),
                "dl.dmhy.org": torrent_bytes,
            }
        )
        resolved, data = btsearch.fetch_torrent(release, fetch=fetch)
        self.assertEqual(data, torrent_bytes)
        self.assertTrue(resolved.torrent.endswith(".torrent"))
        # 下种子时带上了详情页作 Referer
        torrent_call = [ref for url, ref in fetch.calls if "dl.dmhy.org" in url]
        self.assertTrue(torrent_call and "share.dmhy.org" in torrent_call[0])

    def test_magnet_only_release_without_torrent_gives_actionable_error(self) -> None:
        release = btsearch.Release(provider="dmhy", title="x", magnet="magnet:?xt=urn:btih:ABCD")
        with self.assertRaises(btsearch.SearchError) as ctx:
            btsearch.fetch_torrent(release, fetch=FakeFetch({}))
        self.assertIn("比特彗星", str(ctx.exception))

    def test_torrent_url_returning_html_is_rejected(self) -> None:
        release = btsearch.Release(provider="nyaa", title="x", torrent="https://nyaa.si/download/1.torrent")
        fetch = FakeFetch({"nyaa.si": "<html>blocked</html>"})
        with self.assertRaises(btsearch.SearchError) as ctx:
            btsearch.fetch_torrent(release, fetch=fetch)
        self.assertIn("不是种子文件", str(ctx.exception))

    def test_nyaa_link_resolves_torrent(self) -> None:
        release = btsearch.Release(
            provider="nyaa", title="x", page="https://nyaa.si/view/1700001"
        )
        resolved = btsearch.resolve(release, fetch=FakeFetch({}))
        self.assertEqual(resolved.torrent, "https://nyaa.si/download/1700001.torrent")


if __name__ == "__main__":
    unittest.main()
