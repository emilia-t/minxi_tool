"""字幕在线搜索的测试：解析真实页面存档 + 用假 fetch 跑完整下载/补齐流程。

不联网。站点改版时，先把新页面存成 ``tests/fixtures`` 里的文件，
再照着真实标记调整解析规则——这样「解析坏了」和「站点挂了」不会混在一起。
"""

from __future__ import annotations

import io
import json
import re
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from minxi.core import llm, match, subsearch, torrent

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def benc(value: object) -> bytes:
    """测试自带的最小 bencode 编码器，用来造一个「含字幕」的种子。"""
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode("utf-8")
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(benc(item) for item in value) + b"e"
    if isinstance(value, dict):
        body = b"".join(
            benc(key) + benc(item) for key, item in sorted(value.items(), key=lambda kv: kv[0])
        )
        return b"d" + body + b"e"
    raise TypeError(type(value))


def zip_bytes(members: dict[str, str | bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, text in members.items():
            bundle.writestr(name, text)
    return buffer.getvalue()


class FakeFetch:
    """按 URL 片段返回预置内容，并记下请求顺序。"""

    def __init__(self, routes: dict[str, object]) -> None:
        self.routes = routes
        self.calls: list[str] = []

    def __call__(self, url: str, *, timeout: int = 20, referer: str = "", limit: int = 0) -> bytes:
        self.calls.append(url)
        for key, value in self.routes.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                if isinstance(value, str):
                    return value.encode("utf-8")
                return value  # type: ignore[return-value]
        raise subsearch.SearchError(f"未预期的 URL：{url}")


class TestDmhyParse(unittest.TestCase):
    def setUp(self) -> None:
        self.hits = subsearch.parse_dmhy_rss(fixture("dmhy_rss.xml"))

    def test_fields(self) -> None:
        self.assertEqual(len(self.hits), 3)
        first = self.hits[0]
        self.assertEqual(first.provider, subsearch.PROVIDER_DMHY)
        self.assertTrue(first.title.startswith("[DBD-Raws]"))
        self.assertIn("share.dmhy.org/topics/view/698944", first.page)
        self.assertTrue(first.magnet.startswith("magnet:?xt=urn:btih:"))
        self.assertEqual(first.date, "2025-07-11")
        self.assertEqual(first.publisher, "黑暗路基艾尔")
        self.assertEqual(first.note, "季度全集")
        self.assertEqual(first.langs, "简繁日")

    def test_rank_puts_external_subs_first(self) -> None:
        # 标题写了「简繁日双语外挂」的排在最前，「MP4 内嵌」的被压后
        self.assertGreater(self.hits[0].rank, self.hits[1].rank)

    def test_detail_text(self) -> None:
        first = self.hits[0]
        self.assertIn("简繁日", first.detail_text)
        self.assertIn("季度全集", first.detail_text)
        self.assertTrue(first.subtitle_hint)

    def test_langs_and_rank_helpers(self) -> None:
        self.assertEqual(subsearch.dmhy_langs("[组] 番名 [简繁日双语外挂]"), "简繁日")
        self.assertEqual(subsearch.dmhy_langs("[组] 番名 [1080P]"), "")
        self.assertGreater(
            subsearch.dmhy_rank("[组] 番名 [简繁日双语外挂]"),
            subsearch.dmhy_rank("[组] 番名 [1080P]"),
        )
        # 内嵌字幕的版本对「补外挂」没用，要压下去
        self.assertLess(
            subsearch.dmhy_rank("[组] 番名 [MP4 内嵌]"),
            subsearch.dmhy_rank("[组] 番名 [1080P]"),
        )

    def test_topic_page(self) -> None:
        torrent_url, magnet = subsearch.parse_dmhy_topic(
            fixture("dmhy_topic.html").decode("utf-8")
        )
        self.assertEqual(
            torrent_url,
            "https://dl.dmhy.org/2025/07/11/5ef4bf2d0005f10e1a689a9625a64b148fbb0811.torrent",
        )
        self.assertTrue(magnet.startswith("magnet:?xt=urn:btih:"))
        self.assertIn("L32L6LIAAXYQ4GTITKLCLJSLCSH3WCAR", magnet)

    def test_bad_rss(self) -> None:
        with self.assertRaises(subsearch.SearchError):
            subsearch.parse_dmhy_rss(b"<html>not rss</html>")


class TestAssrtParse(unittest.TestCase):
    def setUp(self) -> None:
        self.hits = subsearch.parse_assrt_html(
            fixture("assrt_search.html").decode("utf-8")
        )

    def test_fields(self) -> None:
        self.assertEqual(len(self.hits), 2)
        first = self.hits[0]
        self.assertEqual(first.provider, subsearch.PROVIDER_ASSRT)
        self.assertIn("異世界舅舅", first.title)
        self.assertEqual(first.langs, "简 繁")
        self.assertEqual(first.fmt, "SSA")
        self.assertEqual(first.date, "2023-12-09")
        self.assertEqual(first.downloads, 1926)
        self.assertEqual(first.note, "剧集打包")
        self.assertTrue(first.download.startswith("https://assrt.net/download/664352/"))
        self.assertTrue(first.page.startswith("https://assrt.net/xml/sub/664/"))

    def test_sorted_by_downloads(self) -> None:
        self.assertGreaterEqual(self.hits[0].downloads, self.hits[1].downloads)
        self.assertEqual(self.hits[1].downloads, 290)

    def test_skips_banner(self) -> None:
        # 顶部广告条也是 div.subitem，但没有标题，必须被跳过
        self.assertTrue(all(hit.title for hit in self.hits))

    def test_detail_link(self) -> None:
        url = subsearch.parse_assrt_detail(
            fixture("assrt_detail.html").decode("utf-8")
        )
        self.assertTrue(url.startswith("https://assrt.net/download/664352/"))
        self.assertTrue(url.endswith(".rar"))
        self.assertEqual(subsearch.parse_assrt_detail("<html></html>"), "")

    def test_bad_page_gives_no_hits(self) -> None:
        self.assertEqual(subsearch.parse_assrt_html("<html>维护中</html>"), [])


class TestSearch(unittest.TestCase):
    def test_collects_both_sources(self) -> None:
        fetch = FakeFetch(
            {
                "assrt.net/sub/": fixture("assrt_search.html"),
                "rss.xml": fixture("dmhy_rss.xml"),
            }
        )
        reports = subsearch.search("异世界舅舅", fetch=fetch)
        by_provider = {report.provider: report for report in reports}
        self.assertEqual(len(by_provider[subsearch.PROVIDER_ASSRT].hits), 2)
        self.assertEqual(len(by_provider[subsearch.PROVIDER_DMHY].hits), 3)
        self.assertTrue(all(report.ok for report in reports))
        # 关键词要真的出现在请求里（中文会被 URL 编码）
        joined = " ".join(fetch.calls)
        self.assertIn("%E5%BC%82%E4%B8%96%E7%95%8C", joined)

    def test_one_source_failing_does_not_hide_the_other(self) -> None:
        fetch = FakeFetch(
            {
                "assrt.net/sub/": subsearch.SearchError("HTTP 502"),
                "rss.xml": fixture("dmhy_rss.xml"),
            }
        )
        reports = subsearch.search("异世界舅舅", fetch=fetch)
        by_provider = {report.provider: report for report in reports}
        self.assertIn("502", by_provider[subsearch.PROVIDER_ASSRT].error)
        self.assertEqual(len(by_provider[subsearch.PROVIDER_DMHY].hits), 3)

    def test_empty_query(self) -> None:
        reports = subsearch.search("  ", fetch=FakeFetch({}))
        self.assertTrue(all(report.error for report in reports))

    def test_source_filter(self) -> None:
        fetch = FakeFetch({"rss.xml": fixture("dmhy_rss.xml")})
        reports = subsearch.search("x", sources=(subsearch.PROVIDER_DMHY,), fetch=fetch)
        self.assertEqual([report.provider for report in reports], [subsearch.PROVIDER_DMHY])

    def test_unknown_source(self) -> None:
        reports = subsearch.search("x", sources=("nope",), fetch=FakeFetch({}))
        self.assertEqual(reports[0].error, "未知来源")


class TestResolveAndDownload(unittest.TestCase):
    def test_resolve_dmhy(self) -> None:
        hit = subsearch.parse_dmhy_rss(fixture("dmhy_rss.xml"))[0]
        fetch = FakeFetch({"share.dmhy.org/topics/view/": fixture("dmhy_topic.html")})
        resolved = subsearch.resolve(hit, fetch=fetch)
        self.assertTrue(resolved.download.endswith(".torrent"))

    def test_resolve_assrt_when_link_missing(self) -> None:
        hit = subsearch.parse_assrt_html(fixture("assrt_search.html").decode())[0]
        hit.download = ""
        fetch = FakeFetch({"assrt.net/xml/sub/": fixture("assrt_detail.html")})
        resolved = subsearch.resolve(hit, fetch=fetch)
        self.assertTrue(resolved.download.startswith("https://assrt.net/download/664352/"))

    def test_download_uses_cache(self) -> None:
        hit = subsearch.parse_assrt_html(fixture("assrt_search.html").decode())[1]
        fetch = FakeFetch({"/download/663018/": b"fake-zip-bytes"})
        with tempfile.TemporaryDirectory() as temp:
            first = subsearch.download(hit, temp, fetch=fetch)
            self.assertEqual(first.read_bytes(), b"fake-zip-bytes")
            self.assertEqual(first.suffix, ".zip")
            counted = len(fetch.calls)
            second = subsearch.download(hit, temp, fetch=fetch)
            self.assertEqual(first, second)
            self.assertEqual(len(fetch.calls), counted)  # 命中缓存，不再请求

    def test_download_rejects_html(self) -> None:
        hit = subsearch.parse_assrt_html(fixture("assrt_search.html").decode())[1]
        fetch = FakeFetch({"/download/": b"<!DOCTYPE html><html>\xe9\x9c\x80\xe8\xa6\x81\xe7\x99\xbb\xe5\xbd\x95</html>"})
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(subsearch.SearchError):
                subsearch.download(hit, temp, fetch=fetch)

    def test_download_empty_body(self) -> None:
        hit = subsearch.parse_assrt_html(fixture("assrt_search.html").decode())[1]
        fetch = FakeFetch({"/download/": b""})
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(subsearch.SearchError):
                subsearch.download(hit, temp, fetch=fetch)


class TestGuessLang(unittest.TestCase):
    def test_from_chinese_marks(self) -> None:
        self.assertEqual(subsearch.guess_lang(Path("[组][番][01][简].ass")), "sc")
        self.assertEqual(subsearch.guess_lang(Path("[组][番][01][繁日].ass")), "tc")
        self.assertEqual(subsearch.guess_lang(Path("[组][番][01][简繁].ass")), "zh")

    def test_from_dotted_tokens(self) -> None:
        self.assertEqual(subsearch.guess_lang(Path("ep01.chs.ass")), "sc")
        self.assertEqual(subsearch.guess_lang(Path("ep01.cht.ass")), "tc")
        self.assertEqual(subsearch.guess_lang(Path("ep01.jpn.ass")), "jpn")

    def test_unknown(self) -> None:
        self.assertIsNone(subsearch.guess_lang(Path("[组][番][01].ass")))


class TestGrab(unittest.TestCase):
    def make_videos(self, folder: Path, count: int = 2) -> list[Path]:
        videos = []
        for number in range(1, count + 1):
            path = folder / f"[Group] Show - {number:02d} [1080p].mkv"
            path.write_bytes(b"fake video")
            videos.append(path)
        return videos

    def hit_for(self, url: str) -> subsearch.Hit:
        return subsearch.Hit(
            provider=subsearch.PROVIDER_ASSRT, title="[Group][Show] 字幕包", download=url
        )

    def test_zip_places_subtitles(self) -> None:
        archive = zip_bytes(
            {
                "[Group][Show][01][简].ass": "[Script Info]\n",
                "[Group][Show][02][繁].ass": "[Script Info]\n",
                "Fonts/readme.txt": "not a subtitle",
            }
        )
        fetch = FakeFetch({"/download/": archive})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            videos = self.make_videos(folder)
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/1/pack.zip"),
                dest_dir=folder / "cache",
                videos=videos,
                fetch=fetch,
            )
            self.assertEqual(len(result.placed), 2)
            names = sorted(target.name for _src, target in result.placed)
            self.assertEqual(
                names,
                ["[Group] Show - 01 [1080p].sc.ass", "[Group] Show - 02 [1080p].tc.ass"],
            )
            for _source, target in result.placed:
                self.assertTrue(target.exists())
                self.assertEqual(target.read_text(encoding="utf-8"), "[Script Info]\n")

    def test_existing_target_is_skipped_then_overwritten(self) -> None:
        archive = zip_bytes({"[Group][Show][01][简].ass": "new"})
        fetch = FakeFetch({"/download/": archive})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            videos = self.make_videos(folder, count=1)
            existing = folder / "[Group] Show - 01 [1080p].sc.ass"
            existing.write_text("old", encoding="utf-8")

            skipped = subsearch.grab(
                self.hit_for("https://assrt.net/download/1/pack.zip"),
                dest_dir=folder / "cache",
                videos=videos,
                fetch=fetch,
            )
            self.assertEqual(skipped.placed, [])
            self.assertTrue(any("已存在" in reason for _path, reason in skipped.skipped))
            self.assertEqual(existing.read_text(encoding="utf-8"), "old")

            replaced = subsearch.grab(
                self.hit_for("https://assrt.net/download/2/pack2.zip"),
                dest_dir=folder / "cache",
                videos=videos,
                overwrite=True,
                fetch=fetch,
            )
            self.assertEqual(len(replaced.placed), 1)
            self.assertEqual(existing.read_text(encoding="utf-8"), "new")

    def test_zip_slip_member_is_flattened(self) -> None:
        archive = zip_bytes({"../../evil.ass": "x", "sub/real.ass": "y"})
        fetch = FakeFetch({"/download/": archive})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/1/pack.zip"),
                dest_dir=folder / "cache",
                fetch=fetch,
            )
            self.assertEqual({path.name for path in result.files}, {"evil.ass", "real.ass"})
            self.assertFalse((folder.parent / "evil.ass").exists())
            # 没给视频目录：字幕留在缓存目录，不动视频目录
            self.assertTrue(all((folder / "cache" / path.name).exists() for path in result.files))

    def test_unmatched_episode_is_reported(self) -> None:
        archive = zip_bytes({"[Group][Show][09][简].ass": "x"})
        fetch = FakeFetch({"/download/": archive})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            videos = self.make_videos(folder, count=2)
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/1/pack.zip"),
                dest_dir=folder / "cache",
                videos=videos,
                fetch=fetch,
            )
            self.assertEqual(result.placed, [])
            self.assertTrue(any("第 09 集" in reason for _path, reason in result.skipped))

    def test_zip_places_movie_subtitle_beside_single_movie(self) -> None:
        archive = zip_bytes({"[Group][Movie][简].ass": "[Script Info]\n"})
        fetch = FakeFetch({"/download/": archive})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            video = folder / "[Group][Movie][1080P].mp4"
            video.write_bytes(b"fake movie")
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/9/pack.zip"),
                dest_dir=folder / "cache",
                videos=[video],
                fetch=fetch,
            )
            self.assertEqual(len(result.placed), 1, result.skipped)
            target = result.placed[0][1]
            self.assertEqual(target, video.with_name("[Group][Movie][1080P].sc.ass"))
            self.assertTrue(target.exists())

    def test_torrent_reports_subtitle_count(self) -> None:
        info = {
            b"name": b"Show",
            b"files": [
                {b"length": 10, b"path": [b"Show", b"01.ass"]},
                {b"length": 20, b"path": [b"Show", b"01.mkv"]},
            ],
        }
        fetch = FakeFetch({"abc.torrent": benc({b"info": info})})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            result = subsearch.grab(
                self.hit_for("https://dl.dmhy.org/2025/07/11/abc.torrent"),
                dest_dir=folder,
                fetch=fetch,
            )
            self.assertIsNotNone(result.meta)
            self.assertEqual(len(result.meta.subtitle_files()), 1)
            self.assertIn("含 1 个字幕文件", result.note)
            self.assertEqual(result.placed, [])
            self.assertTrue(result.saved.exists())

    def test_archive_without_subtitles(self) -> None:
        archive = zip_bytes({"readme.txt": "hi"})
        fetch = FakeFetch({"/download/": archive})
        with tempfile.TemporaryDirectory() as temp:
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/1/pack.zip"),
                dest_dir=Path(temp),
                fetch=fetch,
            )
            self.assertEqual(result.files, [])
            self.assertIn("没有字幕文件", result.note)

    def test_single_subtitle_file(self) -> None:
        fetch = FakeFetch({"/download/": b"[Script Info]\n"})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/1/one.ass"),
                dest_dir=folder,
                fetch=fetch,
            )
            self.assertEqual(len(result.files), 1)
            self.assertTrue((folder / "one.ass").exists())

    # ------------------------------------------------------------------ AI 补齐

    def fake_llm(self, pair_data: dict, verify_data: dict | None = None):
        """返回 (假 _post, 调用记录)。系统提示含「复核员」的是第二轮复核。"""
        calls: list[tuple[str, str]] = []

        def post(_cfg, payload):
            system = payload["messages"][0]["content"]
            user = payload["messages"][1]["content"]
            calls.append((system, user))
            data = (
                verify_data if "复核员" in system else pair_data
            ) or {"results": []}
            return {"choices": [{"message": {"content": json.dumps(data, ensure_ascii=False)}}]}

        return post, calls

    def test_ai_grab_pairs_by_ai_without_episode_rules(self) -> None:
        # 字幕名里没有可解析集号：规则匹配会全部放弃，AI 靠理解完成配对
        archive = zip_bytes({"神秘A.ass": "a", "神秘B.ass": "b"})
        fetch = FakeFetch({"/download/": archive})
        post, calls = self.fake_llm(
            {
                "pairs": [
                    {"sub": 1, "video": 1, "confidence": "high", "reason": "同作品第1集"},
                    {"sub": 2, "video": 2, "confidence": "high", "reason": "同作品第2集"},
                ]
            },
            {
                "results": [
                    {"id": 1, "verdict": "keep", "reason": "一致"},
                    {"id": 2, "verdict": "keep", "reason": "一致"},
                ]
            },
        )
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(
            llm, "_post", side_effect=post
        ), mock.patch.object(llm, "_cache_dir", return_value=Path(temp) / "llm"):
            folder = Path(temp)
            videos = self.make_videos(folder)
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/20/pack.zip"),
                dest_dir=folder / "cache",
                videos=videos,
                fetch=fetch,
                ai_cfg=llm.LlmConfig(api_key="k"),
                work_title="某番",
            )
            self.assertTrue(result.ai)
            self.assertEqual(result.error, "")
            self.assertEqual(len(result.placed), 2)
            self.assertEqual(
                {target.name for _src, target in result.placed},
                {"[Group] Show - 01 [1080p].ass", "[Group] Show - 02 [1080p].ass"},
            )
            self.assertEqual(len(calls), 2)  # 配对 + 复核
            pair_user = next(user for system, user in calls if "复核员" not in system)
            self.assertIn("本次目标作品：某番", pair_user)
            self.assertIn("神秘A.ass", pair_user)
            self.assertIn("AI 高置信配对 2 条", result.note)

    def test_ai_grab_rejects_cross_work_and_never_falls_back_to_rules(self) -> None:
        # 规则匹配只看集号会把 Steins;Gate(2011) 第 1 集配到 Steins;Gate 0 第 1 集
        archive = zip_bytes({"Steins;Gate 2011 EP01.ass": "wrong"})
        fetch = FakeFetch({"/download/": archive})
        post, _calls = self.fake_llm(
            {"pairs": [{"sub": 1, "video": 1, "confidence": "high", "reason": "都是第1集"}]},
            {
                "results": [
                    {"id": 1, "verdict": "reject", "reason": "Steins;Gate 0 不是 Steins;Gate"}
                ]
            },
        )
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(
            llm, "_post", side_effect=post
        ), mock.patch.object(llm, "_cache_dir", return_value=Path(temp) / "llm"):
            folder = Path(temp)
            video = folder / "[Seed-Raws] Steins;Gate 0 [01][BD 1280x720 AVC AAC].mp4"
            video.write_bytes(b"fake")
            # 先确认规则匹配确实会错配，证明后面的「不写入」不是规则本来就配不上
            self.assertEqual(
                len(match.match([Path("Steins;Gate 2011 EP01.ass")], [video]).pairs), 1
            )
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/21/pack.zip"),
                dest_dir=folder / "cache",
                videos=[video],
                fetch=fetch,
                ai_cfg=llm.LlmConfig(api_key="k"),
                work_title="命运石之门",
            )
            self.assertTrue(result.ai)
            self.assertEqual(result.placed, [])
            self.assertTrue(any("复核未通过" in reason for _p, reason in result.skipped))
            self.assertFalse(any(path.suffix == ".ass" for path in folder.iterdir()))
            self.assertFalse(any(folder.glob("*.sc.ass")))

    def test_ai_grab_fails_closed_when_llm_errors(self) -> None:
        archive = zip_bytes({"[Group][Show][01][简].ass": "x"})
        fetch = FakeFetch({"/download/": archive})
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(
            llm, "_post", side_effect=llm.LlmError("网络不可达")
        ), mock.patch.object(llm, "_cache_dir", return_value=Path(temp) / "llm"):
            folder = Path(temp)
            videos = self.make_videos(folder)
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/22/pack.zip"),
                dest_dir=folder / "cache",
                videos=videos,
                fetch=fetch,
                ai_cfg=llm.LlmConfig(api_key="k"),
            )
            self.assertTrue(result.ai)
            self.assertIn("AI 配对失败：网络不可达", result.error)
            self.assertEqual(result.placed, [])
            self.assertFalse(result.ok)
            self.assertFalse(any(path.suffix == ".ass" for path in folder.iterdir()))

    def test_ai_grab_requires_configured_service(self) -> None:
        fetch = FakeFetch({})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            videos = self.make_videos(folder)
            with self.assertRaises(subsearch.SearchError) as ctx:
                subsearch.grab(
                    self.hit_for("https://assrt.net/download/23/pack.zip"),
                    dest_dir=folder / "cache",
                    videos=videos,
                    fetch=fetch,
                    ai_cfg=llm.LlmConfig(api_key=""),
                )
            self.assertIn("尚未配置 AI 服务", str(ctx.exception))
            self.assertEqual(fetch.calls, [])  # 没配置时连下载都不做


class TestHelpers(unittest.TestCase):
    def test_query_for_uses_title(self) -> None:
        self.assertEqual(
            subsearch.query_for(Path("[DBD-Raws][异世界舅舅][01][1080P].mkv")),
            "异世界舅舅",
        )

    def test_query_for_strips_trailing_episode(self) -> None:
        self.assertEqual(
            subsearch.query_for(Path("[DBD-Raws] 某番 - 01 [1080P].mkv")), "某番"
        )
        self.assertEqual(subsearch.clean_query("某番 #03"), "某番")
        self.assertEqual(subsearch.clean_query("86 - 01"), "86")
        # 清理后为空时保留原文，免得把关键词清没了
        self.assertEqual(subsearch.clean_query("01"), "01")

    def test_query_for_falls_back_to_folder(self) -> None:
        # 文件名里没有作品名时，退回目录名并去掉 [组][规格] 这些块
        self.assertEqual(
            subsearch.query_for(Path("E:/anime/[DBD-Raws] 某番 [BDRip][1080P]/01.mkv")),
            "某番",
        )

    def test_provider_lookup(self) -> None:
        self.assertEqual(subsearch.provider_of("assrt").label, "伪射手 assrt.net")
        self.assertIsNone(subsearch.provider_of("nope"))
        self.assertTrue(subsearch.provider_of("assrt").direct)
        self.assertFalse(subsearch.provider_of("dmhy").direct)

    def test_cache_dir(self) -> None:
        self.assertEqual(subsearch.cache_dir("C:/x").name, "subsearch")


class TestNestedAndSets(unittest.TestCase):
    """套娃压缩包：外层一包，里面每个字幕组一个子包。

    线上真实情况就是「[中文字幕全版本]…（动漫国+雪飘+…）.rar」——只解一层
    只能拿到 6 个 .rar，看上去像「压缩包里没有字幕」。
    """

    def make_videos(self, folder: Path, count: int = 2) -> list[Path]:
        videos = []
        for number in range(1, count + 1):
            path = folder / f"[Group] Show - {number:02d} [1080p].mkv"
            path.write_bytes(b"fake video")
            videos.append(path)
        return videos

    def hit_for(self, url: str) -> subsearch.Hit:
        return subsearch.Hit(
            provider=subsearch.PROVIDER_ASSRT, title="[Group][Show] 字幕包", download=url
        )

    def nested_pack(self) -> bytes:
        """外层 zip 里塞两个子 zip：一套简繁齐全，一套只有简。"""
        both = zip_bytes(
            {
                "[Group][Show][01][简].ass": "sc-01",
                "[Group][Show][01][繁].ass": "tc-01",
                "[Group][Show][02][简].ass": "sc-02",
                "[Group][Show][02][繁].ass": "tc-02",
            }
        )
        simp = zip_bytes({"[Group][Show][01][简].ass": "sc-only-01"})
        return zip_bytes({"简繁齐全.zip": both, "只有简.zip": simp})

    def test_nested_archive_is_unpacked(self) -> None:
        fetch = FakeFetch({"/download/": self.nested_pack()})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/1/pack.zip"),
                dest_dir=folder / "cache",
                videos=self.make_videos(folder),
                fetch=fetch,
            )
            self.assertEqual([subset.label for subset in result.sets], ["简繁齐全", "只有简"])
            self.assertEqual(result.chosen, "简繁齐全")
            self.assertEqual({path.name for path in result.files}, {
                "[Group][Show][01][简].ass",
                "[Group][Show][01][繁].ass",
                "[Group][Show][02][简].ass",
                "[Group][Show][02][繁].ass",
            })
            # 两集各挂简繁两条
            self.assertEqual(len(result.placed), 4)
            self.assertIn("2 套字幕", result.note)

    def test_prefer_set_overrides_auto_pick(self) -> None:
        fetch = FakeFetch({"/download/": self.nested_pack()})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/1/pack.zip"),
                dest_dir=folder / "cache",
                videos=self.make_videos(folder),
                prefer_set="只有简",
                fetch=fetch,
            )
            self.assertEqual(result.chosen, "只有简")
            self.assertEqual(len(result.files), 1)
            self.assertEqual(len(result.placed), 1)

    def test_unknown_set_falls_back_to_auto(self) -> None:
        fetch = FakeFetch({"/download/": self.nested_pack()})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/1/pack.zip"),
                dest_dir=folder / "cache",
                videos=self.make_videos(folder),
                prefer_set="不存在的组",
                fetch=fetch,
            )
            self.assertEqual(result.chosen, "简繁齐全")

    def test_sets_without_videos_go_to_separate_folders(self) -> None:
        fetch = FakeFetch({"/download/": self.nested_pack()})
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/1/pack.zip"),
                dest_dir=folder / "cache",
                fetch=fetch,
            )
            self.assertTrue((folder / "cache" / "简繁齐全" / "[Group][Show][01][简].ass").exists())
            self.assertFalse((folder / "cache" / "只有简").exists())

    def test_describe_caps_long_lists(self) -> None:
        result = subsearch.GrabResult(
            placed=[(Path(f"a{i}.ass"), Path(f"b{i}.ass")) for i in range(20)],
            skipped=[(Path(f"s{i}.ass"), "集号对不上") for i in range(20)],
        )
        lines = result.describe().splitlines()
        self.assertLessEqual(len(lines), 1 + subsearch.SHOW_PLACED + 1 + subsearch.SHOW_SKIPPED + 1)
        self.assertTrue(any("另有 12 集" in line for line in lines))
        self.assertTrue(any("另有 12 个跳过" in line for line in lines))

    def test_ai_set_choice_uses_ai_score_not_episode_rules(self) -> None:
        # 「规则匹配」这套按集号规则能配上 2 集；「AI确认」这套文件名没有集号，
        # 规则配不上。AI 同时理解两套后应选「AI确认」。
        rule_pack = zip_bytes(
            {
                "[Group][Show][01][简].ass": "a",
                "[Group][Show][02][简].ass": "b",
            }
        )
        ai_pack = zip_bytes(
            {
                "神秘一[简].ass": "a",
                "神秘一[繁].ass": "b",
                "神秘二[简].ass": "c",
                "神秘二[繁].ass": "d",
            }
        )
        archive = zip_bytes({"规则匹配.zip": rule_pack, "AI确认.zip": ai_pack})
        fetch = FakeFetch({"/download/": archive})

        def post(_cfg, payload):
            system = payload["messages"][0]["content"]
            user = payload["messages"][1]["content"]
            if "复核员" in system:
                count = sum(
                    1 for line in user.splitlines() if re.match(r"^\d+\. 字幕：", line)
                )
                data = {"results": [{"id": i, "verdict": "keep"} for i in range(1, count + 1)]}
            elif "神秘" in user:
                data = {
                    "pairs": [
                        {"sub": 1, "video": 1, "confidence": "high", "reason": "第1集简"},
                        {"sub": 2, "video": 1, "confidence": "high", "reason": "第1集繁"},
                        {"sub": 3, "video": 2, "confidence": "high", "reason": "第2集简"},
                        {"sub": 4, "video": 2, "confidence": "high", "reason": "第2集繁"},
                    ]
                }
            else:
                data = {
                    "pairs": [],
                    "unmatched": [
                        {"sub": 1, "reason": "不确定"},
                        {"sub": 2, "reason": "不确定"},
                    ],
                }
            return {"choices": [{"message": {"content": json.dumps(data, ensure_ascii=False)}}]}

        with tempfile.TemporaryDirectory() as temp, mock.patch.object(
            llm, "_post", side_effect=post
        ), mock.patch.object(llm, "_cache_dir", return_value=Path(temp) / "llm"):
            folder = Path(temp)
            videos = self.make_videos(folder)
            result = subsearch.grab(
                self.hit_for("https://assrt.net/download/24/pack.zip"),
                dest_dir=folder / "cache",
                videos=videos,
                fetch=fetch,
                ai_cfg=llm.LlmConfig(api_key="k"),
                work_title="神秘番",
            )
            self.assertEqual(result.chosen, "AI确认")
            self.assertEqual(len(result.placed), 4)
            self.assertEqual(
                {target.name for _src, target in result.placed},
                {
                    "[Group] Show - 01 [1080p].sc.ass",
                    "[Group] Show - 01 [1080p].tc.ass",
                    "[Group] Show - 02 [1080p].sc.ass",
                    "[Group] Show - 02 [1080p].tc.ass",
                },
            )


if __name__ == "__main__":
    unittest.main()
