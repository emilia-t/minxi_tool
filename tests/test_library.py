"""动漫管理：只读扫描、本地 / AI 构建、索引读写、搜索、Bangumi 元数据。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from minxi.cli.main import run as cli_run
from minxi.core import config as config_mod
from minxi.core import library, llm
from tests.fixture_mkv import write_mkv
from tests.fixture_mp4 import track, write_mp4


def _touch(path: Path, content: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


class LibraryTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.tv = self.tmp / "B番剧"
        self.movie = self.tmp / "A剧场版"
        self.tv.mkdir()
        self.movie.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def build_local(self) -> tuple[dict, dict]:
        scan_result = library.scan(str(self.tv), str(self.movie))
        return scan_result, library.build(scan_result, mode="local")


class TestScan(LibraryTestBase):
    def test_inventory_is_read_only_and_collects_empty_dirs(self) -> None:
        work = self.tv / "异世界舅舅"
        _touch(work / "01.mkv", b"abc")
        _touch(work / "Subs" / "01.ass", b"ab")
        (work / "01杀人考察").mkdir()  # 空目录只作为章节名提示
        (work / "PV").mkdir()
        _touch(work / "PV" / "pv.mkv", b"12345")
        _touch(self.movie / "你的名字" / "movie.mp4", b"1234")
        (self.tv / "空作品").mkdir()

        before = sorted(p.as_posix() for p in self.tmp.rglob("*"))
        result = library.scan(str(self.tv), str(self.movie))
        after = sorted(p.as_posix() for p in self.tmp.rglob("*"))
        self.assertEqual(before, after)  # 扫描完全不写盘

        self.assertEqual(result["problems"], [])
        self.assertEqual(result["summary"]["works"], 3)
        self.assertEqual(result["summary"]["files"], 4)
        self.assertEqual(result["summary"]["size"], 3 + 2 + 5 + 4)
        self.assertEqual(result["summary"]["by_category"]["tv"]["works"], 2)
        self.assertEqual(result["summary"]["by_category"]["movie"]["works"], 1)
        self.assertEqual(result["summary"]["ext_counts"][".mkv"], 2)

        first = next(w for w in result["works"] if w["title"] == "异世界舅舅")
        self.assertEqual(first["id"], "tv:异世界舅舅")
        self.assertIn("01杀人考察", first["empty_dirs"])
        self.assertEqual({f["rel"] for f in first["files"]}, {"01.mkv", "PV/pv.mkv", "Subs/01.ass"})
        self.assertIn("3 部作品", library.scan_summary(result))

    def test_missing_or_empty_roots_are_reported(self) -> None:
        result = library.scan("", str(self.tmp / "不存在"))
        self.assertEqual(result["works"], [])
        joined = "\n".join(result["problems"])
        self.assertIn("还没有在设置里填写番剧根目录", joined)
        self.assertIn("剧场版根目录不存在", joined)


class TestLocalBuild(LibraryTestBase):
    def _make_tv_work(self) -> Path:
        work = self.tv / "测试番"
        work.mkdir()
        stem = "[Group] Test Anime [01][1080P][BDRip][FLAC]"
        write_mkv(
            work / f"{stem}.mkv",
            subtitles=(("chi", "简体", False), ("jpn", "日语", False)),
            audio=2,
        )
        _touch(work / f"{stem}.sc.ass", b"s")
        _touch(work / f"{stem}.tc.ass", b"t")
        _touch(work / f"{stem}.5.1ch.mka", b"m")
        write_mkv(work / "PV" / "[Group] Test Anime [PV01][1080P].mkv")
        write_mkv(work / "menu" / "[Group] Test Anime [menu][01][1080P].mkv")
        write_mkv(work / "NCOP&NCED" / "[Group] Test Anime [NCOP][1080p].mkv")
        write_mkv(work / "[Group] Test Anime [特别篇][720P].mkv")
        write_mkv(work / "[Group] Test Anime [总集篇][720P].mkv")
        write_mkv(work / "[Group] Test Anime [02][720P].mkv")
        album = work / "CDs" / "[210101] Album (flac)"
        _touch(album / "01. Song.flac", b"a")
        _touch(album / "02. Song.flac", b"bb")
        _touch(album / "Scans" / "cover.jpg", b"jpg")
        _touch(album / "PACK.log", b"log")
        _touch(work / "Fonts" / "Fonts.rar", b"rar")
        _touch(work / "x.torrent", b"t")
        _touch(work / "orphan.ass", b"o")
        _touch(work / "stray 5.1ch.mka", b"mka")
        (work / "01杀人考察").mkdir()
        return work

    def test_resources_attachments_cd_and_extras(self) -> None:
        self._make_tv_work()
        write_mp4(
            self.movie / "电影B" / "[Group] Movie [1080P].mp4",
            [track(1, "vide", "avc1"), track(2, "soun", "mp4a", language="jpn")],
        )
        scan_result, idx = self.build_local()
        self.assertEqual(idx["build_mode"], "local")
        self.assertEqual(idx["version"], library.INDEX_VERSION)
        self.assertNotIn("config", idx)

        work = next(w for w in idx["works"] if w["title"] == "测试番")
        resources = work["resources"]
        video = next(r for r in resources if r["rel"].startswith("[Group] Test Anime [01]"))
        self.assertEqual(video["type"], library.TYPE_EPISODE)
        self.assertEqual(video["label"], "01")
        self.assertEqual(video["resolution"], "1080P")
        self.assertTrue(video["container_parsed"])
        self.assertEqual(video["container_error"], "")
        self.assertEqual(len(video["embedded_subtitles"]), 2)
        self.assertEqual([t["lang"] for t in video["embedded_subtitles"]], ["中", "日"])
        self.assertEqual(len(video["audio_tracks"]), 2)
        self.assertEqual(video["video_track_count"], 1)

        self.assertEqual(len(video["external_subtitles"]), 2)
        labels = [tuple(s["labels"]) for s in video["external_subtitles"]]
        self.assertIn(("简",), labels)
        self.assertIn(("繁",), labels)
        self.assertEqual(len(video["audio_sidecars"]), 1)
        self.assertEqual(video["audio_sidecars"][0]["channels"], "5.1ch")

        by_name = {r["name"]: r for r in resources}
        self.assertEqual(by_name["[Group] Test Anime [PV01][1080P].mkv"]["type"], library.TYPE_PV)
        self.assertEqual(by_name["[Group] Test Anime [PV01][1080P].mkv"]["label"], "PV01")
        self.assertEqual(by_name["[Group] Test Anime [menu][01][1080P].mkv"]["type"], library.TYPE_MENU)
        self.assertEqual(by_name["[Group] Test Anime [NCOP][1080p].mkv"]["type"], library.TYPE_NC)
        self.assertEqual(by_name["[Group] Test Anime [特别篇][720P].mkv"]["type"], library.TYPE_SP)
        self.assertEqual(by_name["[Group] Test Anime [总集篇][720P].mkv"]["type"], library.TYPE_UNKNOWN)

        album = next(r for r in resources if r["kind"] == "cd")
        self.assertEqual(album["type"], library.TYPE_CD)
        self.assertEqual(album["track_count"], 2)
        self.assertEqual(album["name"], "[210101] Album (flac)")
        self.assertEqual([t["name"] for t in album["tracks"]], ["01. Song.flac", "02. Song.flac"])
        self.assertEqual(album["size"], 3)

        accessories = {a["rel"]: a for a in work["accessories"]}
        self.assertEqual(accessories["CDs/[210101] Album (flac)/Scans/cover.jpg"]["type"], "image")
        self.assertEqual(accessories["CDs/[210101] Album (flac)/Scans/cover.jpg"]["attached_to"], album["id"])
        self.assertEqual(accessories["CDs/[210101] Album (flac)/PACK.log"]["attached_to"], album["id"])
        self.assertEqual(accessories["Fonts/Fonts.rar"]["type"], "font")
        self.assertEqual(accessories["x.torrent"]["type"], "torrent")
        self.assertEqual(accessories["orphan.ass"]["type"], "subtitle")
        self.assertIsNone(accessories["orphan.ass"]["attached_to"])
        self.assertEqual(accessories["stray 5.1ch.mka"]["type"], "audio")
        self.assertEqual(accessories["stray 5.1ch.mka"]["channels"], "5.1ch")

        self.assertEqual(work["chapter_hints"], [{"episode": 1, "name": "杀人考察", "rel": "01杀人考察"}])
        stats = work["stats"]
        self.assertEqual(stats["episode_count"], 2)
        self.assertEqual(stats["unknown_count"], 1)
        self.assertEqual(stats["extra_video_count"], 5)  # PV / menu / NC / SP / 未知
        self.assertEqual(stats["cd_album_count"], 1)
        self.assertEqual(stats["subtitle_video_count"], 1)

        movie_work = next(w for w in idx["works"] if w["title"] == "电影B")
        movie_res = movie_work["resources"][0]
        self.assertEqual(movie_res["type"], library.TYPE_MOVIE)
        self.assertEqual(movie_res["label"], "剧场版")
        self.assertTrue(movie_res["container_parsed"])
        self.assertEqual(movie_res["container_error"], "")
        self.assertEqual(movie_res["container_note"], "")
        self.assertEqual(movie_res["embedded_subtitles"], [])
        self.assertEqual(len(movie_res["audio_tracks"]), 1)
        self.assertEqual(movie_res["audio_tracks"][0]["codec"], "AAC")
        self.assertEqual(movie_res["video_track_count"], 1)
        self.assertEqual(movie_work["stats"]["movie_count"], 1)

    def test_mp4_embedded_subtitles_in_build(self) -> None:
        work = self.tv / "MP4番"
        write_mp4(
            work / "[Group] MP4 Anime [01][1080P].mp4",
            [
                track(1, "vide", "avc1"),
                track(2, "soun", "mp4a", language="jpn"),
                track(3, "sbtl", "tx3g", language="chi", title="简体中文"),
                track(4, "sbtl", "tx3g", language="jpn", title="日本語 Forced"),
            ],
        )
        _touch(work / "[Group] MP4 Anime [01][1080P].sc.ass", b"s")
        _touch(work / "[Group] MP4 Anime [01][1080P].5.1ch.mka", b"m")
        # 章节轨被 tref/chap 引用：不能算成内嵌字幕
        write_mp4(
            work / "[Group] MP4 Anime [02][1080P].mp4",
            [
                track(1, "vide", "avc1", refs=(3,)),
                track(3, "text", "text", language="eng"),
                track(4, "soun", "mp4a", language="jpn"),
            ],
        )
        # 损坏的 MP4：只记 container_error，不抛异常
        _touch(work / "[Group] MP4 Anime [03][1080P].mp4", b"not a real mp4 file")

        scan_result = library.scan(str(self.tv), str(self.movie))
        idx = library.build(scan_result, mode="local")
        mp4_work = next(w for w in idx["works"] if w["title"] == "MP4番")
        by_name = {r["name"]: r for r in mp4_work["resources"]}

        first = by_name["[Group] MP4 Anime [01][1080P].mp4"]
        self.assertEqual(first["type"], library.TYPE_EPISODE)
        self.assertEqual(first["container"], "mp4")
        self.assertTrue(first["container_parsed"])
        self.assertEqual(first["container_error"], "")
        self.assertEqual(first["video_track_count"], 1)
        subs = first["embedded_subtitles"]
        self.assertEqual([t["codec"] for t in subs], ["mov_text", "mov_text"])
        self.assertEqual([t["lang_code"] for t in subs], ["zh", "ja"])
        self.assertEqual([t["lang"] for t in subs], ["中", "日"])
        self.assertEqual([t["name"] for t in subs], ["简体中文", "日本語 Forced"])
        self.assertEqual([t["forced"] for t in subs], [False, True])
        self.assertEqual([t["default"] for t in subs], [True, False])
        self.assertEqual(len(first["audio_tracks"]), 1)
        self.assertEqual(first["audio_tracks"][0]["codec"], "AAC")
        self.assertEqual(first["audio_tracks"][0]["lang"], "日")
        self.assertEqual(len(first["external_subtitles"]), 1)
        self.assertEqual([s["labels"] for s in first["external_subtitles"]], [["简"]])
        self.assertEqual(first["audio_sidecars"][0]["channels"], "5.1ch")

        second = by_name["[Group] MP4 Anime [02][1080P].mp4"]
        self.assertTrue(second["container_parsed"])
        self.assertEqual(second["container_error"], "")
        self.assertEqual(second["embedded_subtitles"], [])  # 章节轨已排除
        self.assertEqual(len(second["audio_tracks"]), 1)
        self.assertEqual(second["video_track_count"], 1)

        third = by_name["[Group] MP4 Anime [03][1080P].mp4"]
        self.assertTrue(third["container_parsed"])
        self.assertIn("MP4", third["container_error"])
        self.assertEqual(third["embedded_subtitles"], [])

        self.assertEqual(mp4_work["stats"]["subtitle_video_count"], 1)

    def test_supplemental_episode_patterns(self) -> None:
        work = self.tv / "补集号"
        _touch(work / "Charlotte - 01 1920x1080 x264 AAC.mp4", b"1")
        _touch(work / "夏目友人帐.第6季.02.中日双语.720p.HDTV.云光字幕组.mp4", b"2")
        _scan, idx = self.build_local()
        resources = next(w for w in idx["works"] if w["title"] == "补集号")["resources"]
        by_name = {r["name"]: r for r in resources}
        first = by_name["Charlotte - 01 1920x1080 x264 AAC.mp4"]
        self.assertEqual((first["type"], first["episode"], first["label"]), (library.TYPE_EPISODE, 1, "01"))
        second = by_name["夏目友人帐.第6季.02.中日双语.720p.HDTV.云光字幕组.mp4"]
        self.assertEqual((second["type"], second["season"], second["episode"]), (library.TYPE_EPISODE, 6, 2))
        self.assertEqual(second["label"], "S06E02")

    def test_rebuild_preserves_existing_metadata(self) -> None:
        _touch(self.tv / "旧番" / "01.mkv", b"v")
        scan_result = library.scan(str(self.tv), str(self.movie))
        old = library.build(scan_result, mode="local")
        old["works"][0]["metadata"] = {"id": 7, "name_cn": "旧番", "manual": True}
        rebuilt = library.build(scan_result, mode="local", existing=old)
        self.assertEqual(rebuilt["works"][0]["metadata"]["id"], 7)
        self.assertTrue(rebuilt["works"][0]["metadata"]["manual"])


class TestAiBuild(LibraryTestBase):
    def _llm(self) -> llm.LlmConfig:
        return llm.LlmConfig(base_url="http://example.invalid/v1", model="test-model", api_key="key")

    def _fixture(self) -> tuple[dict, str]:
        work = self.tv / "罗马上名"
        rel = "[Group] Roman Title [总集篇][1080P].mkv"
        _touch(work / rel, b"v")
        scan_result = library.scan(str(self.tv), str(self.movie))
        return scan_result, rel

    def test_ai_build_applies_titles_and_overrides(self) -> None:
        scan_result, rel = self._fixture()
        fake = {
            "works": [
                {
                    "index": 1,
                    "title_zh": "罗马标题",
                    "title_ja": "ローマタイトル",
                    "title_romaji": "Roma Taitoru",
                    "title_en": "Roman Title",
                    "overrides": [
                        {"rel": rel, "type": "sp"},
                        {"rel": "不存在的路径.mkv", "type": "pv"},  # 无效路径必须被忽略
                        {"rel": rel, "type": "cd"},  # 非视频类型必须被忽略
                    ],
                    "notes": "特别篇",
                }
            ]
        }
        with mock.patch.object(library.llm, "request_json", return_value=(fake, False)) as mocked:
            idx = library.build(scan_result, mode="ai", llm_cfg=self._llm())
        self.assertTrue(mocked.called)
        user_prompt = mocked.call_args.args[2]
        self.assertIn("unknown_videos", user_prompt)
        self.assertIn(rel, user_prompt)

        work = idx["works"][0]
        self.assertEqual(work["ai"]["title_zh"], "罗马标题")
        self.assertEqual(work["ai"]["title_ja"], "ローマタイトル")
        self.assertEqual(work["ai"]["title_romaji"], "Roma Taitoru")
        self.assertEqual(work["ai"]["title_en"], "Roman Title")
        resource = work["resources"][0]
        self.assertEqual(resource["type"], library.TYPE_SP)
        self.assertEqual(resource["type_source"], "ai")
        self.assertEqual(work["stats"]["unknown_count"], 0)
        self.assertEqual(idx["build_mode"], "ai")
        self.assertEqual(idx["warnings"], [])

    def test_ai_build_requires_llm_config(self) -> None:
        scan_result, _rel = self._fixture()
        with self.assertRaises(llm.LlmError):
            library.build(scan_result, mode="ai", llm_cfg=llm.LlmConfig(api_key=""))

    def test_ai_failure_falls_back_to_local_with_warning(self) -> None:
        scan_result, _rel = self._fixture()
        with mock.patch.object(
            library.llm, "request_json", side_effect=llm.LlmError("网络不可达")
        ):
            idx = library.build(scan_result, mode="ai", llm_cfg=self._llm())
        work = idx["works"][0]
        self.assertEqual(work["resources"][0]["type"], library.TYPE_UNKNOWN)
        self.assertTrue(any("AI 批次 1 失败" in w for w in idx["warnings"]))


class TestIndexSearchAndMetadata(LibraryTestBase):
    def _sample_library(self) -> dict:
        w1 = {
            "id": "tv:异世界舅舅",
            "category": "tv",
            "category_label": "番剧",
            "title": "异世界舅舅",
            "folder": "异世界舅舅",
            "path": str(self.tv / "异世界舅舅"),
            "metadata": {
                "name": "異世界おじさん",
                "name_cn": "异世界舅舅",
                "aliases": ["异世界叔叔"],
                "tags": ["搞笑", "异世界"],
            },
            "ai": None,
            "chapter_hints": [],
            "resources": [
                {
                    "kind": "video",
                    "type": "episode",
                    "type_label": "正片",
                    "label": "01",
                    "rel": "[DBD-Raws][Isekai Ojisan][01][1080P].mkv",
                    "name": "[DBD-Raws][Isekai Ojisan][01][1080P].mkv",
                    "group": "DBD-Raws",
                    "external_subtitles": [],
                    "tracks": [],
                }
            ],
            "accessories": [],
            "stats": {
                "resource_count": 1, "video_count": 1, "episode_count": 1,
                "movie_count": 0, "extra_video_count": 0, "unknown_count": 0,
                "cd_album_count": 0, "accessory_count": 0, "subtitle_video_count": 0,
                "total_size": 100, "video_size": 100, "file_count": 1,
            },
        }
        w2 = {
            "id": "movie:空之境界",
            "category": "movie",
            "category_label": "剧场版",
            "title": "空之境界",
            "folder": "空之境界",
            "path": str(self.movie / "空之境界"),
            "metadata": None,
            "ai": None,
            "chapter_hints": [{"episode": 1, "name": "杀人考察", "rel": "01杀人考察"}],
            "resources": [],
            "accessories": [],
            "stats": {
                "resource_count": 0, "video_count": 0, "episode_count": 0,
                "movie_count": 0, "extra_video_count": 0, "unknown_count": 0,
                "cd_album_count": 0, "accessory_count": 0, "subtitle_video_count": 0,
                "total_size": 50, "file_count": 1,
            },
        }
        idx = {"version": library.INDEX_VERSION, "works": [w1, w2]}
        idx["stats"] = library._index_stats(idx)
        return idx

    def test_save_load_and_path_settings(self) -> None:
        idx = self._sample_library()
        target = self.tmp / "data" / "custom.json"
        saved = library.save_index(idx, target)
        self.assertEqual(saved, target)
        self.assertFalse(target.with_name(target.name + ".tmp").exists())
        loaded = library.load_index(target)
        self.assertEqual(loaded["works"][0]["title"], "异世界舅舅")
        self.assertIsNone(library.load_index(self.tmp / "missing.json"))

        path, problem = library.normalize_index_setting("")
        self.assertEqual((path, problem), ("", ""))
        path, problem = library.normalize_index_setting(str(self.tmp / "data"))
        self.assertEqual(problem, "")
        self.assertTrue(path.endswith("index.json"))
        path, problem = library.normalize_index_setting(str(self.tmp / "index.txt"))
        self.assertNotEqual(problem, "")
        path, problem = library.normalize_index_setting("relative/index.json")
        self.assertNotEqual(problem, "")
        self.assertEqual(library.resolve_index_path(""), library.default_index_path())

    def test_search_fields_and_category_filter(self) -> None:
        idx = self._sample_library()
        self.assertEqual([w["title"] for w in library.search_works(idx, "异世界")], ["异世界舅舅"])
        self.assertEqual([w["title"] for w in library.search_works(idx, "おじさん")], ["异世界舅舅"])
        self.assertEqual([w["title"] for w in library.search_works(idx, "Isekai")], ["异世界舅舅"])
        self.assertEqual([w["title"] for w in library.search_works(idx, "DBD")], ["异世界舅舅"])
        self.assertEqual([w["title"] for w in library.search_works(idx, "杀人考察")], ["空之境界"])
        self.assertEqual([w["title"] for w in library.search_works(idx, "异世界 搞笑")], ["异世界舅舅"])
        self.assertEqual(library.search_works(idx, "空之境界", category="tv"), [])
        self.assertEqual([w["title"] for w in library.search_works(idx, "空之境界", category="movie")], ["空之境界"])
        self.assertEqual(library.search_works(idx, "找不到的东西"), [])
        self.assertEqual(len(library.search_works(idx, "")), 2)
        stats = library.library_stats(idx)
        self.assertEqual(stats["works"], 2)
        self.assertEqual(stats["episodes"], 1)
        self.assertEqual(stats["total_size"], 150)

    def test_fetch_metadata_match_skip_manual_and_errors(self) -> None:
        idx = self._sample_library()
        # 加两个作品：一个手动绑定、一个匹配不到
        idx["works"].append(
            {
                "id": "tv:已有", "category": "tv", "category_label": "番剧",
                "title": "已有", "folder": "已有", "path": str(self.tv / "已有"),
                "metadata": {"id": 9, "name_cn": "已有", "manual": True},
                "ai": None, "chapter_hints": [], "resources": [], "accessories": [],
                "stats": {"total_size": 0, "file_count": 0},
            }
        )
        idx["works"].append(
            {
                "id": "tv:不知道", "category": "tv", "category_label": "番剧",
                "title": "不知道", "folder": "不知道", "path": str(self.tv / "不知道"),
                "metadata": None, "ai": None, "chapter_hints": [],
                "resources": [], "accessories": [],
                "stats": {"total_size": 0, "file_count": 0},
            }
        )
        search_results = {
            "异世界舅舅": [
                {"id": 1, "name": "異世界おじさん", "name_cn": "异世界舅舅", "date": "2022-07-06"}
            ],
            "空之境界": [],
        }

        def fake_search(keyword, *, limit=6, timeout=20):
            return search_results.get(keyword, [])

        detail = {
            "id": 1, "name": "異世界おじさん", "name_cn": "异世界舅舅",
            "summary": "简介", "date": "2022-07-06",
            "images": {"large": "http://example.invalid/1.jpg"},
            "rating": {"score": 7.6, "rank": 1500},
            "tags": [{"name": "搞笑", "count": 10}],
            "infobox": [{"key": "别名", "value": "异世界叔叔 / Uncle"}],
        }
        with mock.patch.object(library, "bangumi_search", side_effect=fake_search), \
                mock.patch.object(library, "bangumi_subject", return_value=detail), \
                mock.patch.object(library, "_download_cover", return_value="covers/1.jpg") as cover:
            summary = library.fetch_metadata(idx, index_file=self.tmp / "index.json")
        self.assertEqual(summary["matched"], 1)
        self.assertEqual(summary["skipped"], 1)  # 手动绑定的「已有」
        self.assertEqual(set(summary["unmatched"]), {"不知道", "空之境界"})
        self.assertEqual(summary["failed"], [])
        self.assertTrue(cover.called)

        work = next(w for w in idx["works"] if w["title"] == "异世界舅舅")
        meta = work["metadata"]
        self.assertEqual(meta["id"], 1)
        self.assertEqual(meta["name_cn"], "异世界舅舅")
        self.assertEqual(meta["score"], 7.6)
        self.assertEqual(meta["tags"], ["搞笑"])
        self.assertIn("Uncle", meta["aliases"])
        self.assertEqual(meta["cover_file"], "covers/1.jpg")
        self.assertFalse(meta["manual"])
        self.assertEqual(idx["stats"]["metadata_matched"], 2)
        self.assertEqual(idx["stats"]["metadata_manual"], 1)

        # --all（only_missing=False）也不能覆盖手动绑定
        with mock.patch.object(library, "bangumi_search", return_value=[]):
            summary2 = library.fetch_metadata(
                idx, index_file=self.tmp / "index.json", only_missing=False
            )
        manual_work = next(w for w in idx["works"] if w["title"] == "已有")
        self.assertEqual(manual_work["metadata"]["id"], 9)
        self.assertGreaterEqual(summary2["skipped"], 1)

        # 网络失败记入 failed，不抛异常
        with mock.patch.object(
            library, "bangumi_search", side_effect=library.MetadataError("网络不可达")
        ):
            summary3 = library.fetch_metadata(idx, only_missing=True)
        self.assertTrue(summary3["failed"])
        self.assertIn("网络不可达", summary3["failed"][0]["error"])

    def test_manual_bind_and_unbind(self) -> None:
        idx = self._sample_library()
        detail = {
            "id": 42, "name": "空の境界", "name_cn": "空之境界",
            "summary": "s", "date": "2007", "images": {},
            "rating": {"score": 8.0}, "tags": [], "infobox": [],
        }
        with mock.patch.object(library, "bangumi_subject", return_value=detail) as subject, \
                mock.patch.object(library, "_download_cover", return_value=""):
            meta = library.bind_metadata(
                idx, "movie:空之境界", 42, index_file=self.tmp / "index.json"
            )
        subject.assert_called_once()
        self.assertEqual(meta["id"], 42)
        self.assertTrue(meta["manual"])
        work = next(w for w in idx["works"] if w["id"] == "movie:空之境界")
        self.assertEqual(work["metadata"]["id"], 42)
        self.assertTrue(library.unbind_metadata(idx, "movie:空之境界"))
        self.assertIsNone(work["metadata"])
        self.assertFalse(library.unbind_metadata(idx, "movie:不存在"))
        with mock.patch.object(library, "bangumi_subject", return_value=detail):
            with self.assertRaises(library.MetadataError):
                library.bind_metadata(idx, "movie:不存在", 42)

    def test_subject_metadata_aliases_and_cover_path(self) -> None:
        detail = {
            "id": 5, "name": "Original", "name_cn": "中文名", "summary": "s",
            "date": "2020", "images": {"large": "http://x/5.jpg"},
            "rating": {"score": 7.0}, "tags": [{"name": "标签1"}],
            "infobox": [{"key": "别名", "value": "别名A / 别名B"}],
        }
        meta = library._metadata_from_subject(detail)
        self.assertEqual(meta["name_cn"], "中文名")
        self.assertIn("别名A", meta["aliases"])
        self.assertIn("中文名", meta["aliases"])
        index_file = self.tmp / "idx" / "index.json"
        cover = index_file.parent / "covers" / "5.jpg"
        cover.parent.mkdir(parents=True)
        cover.write_bytes(b"jpg")
        meta["cover_file"] = "covers/5.jpg"
        self.assertEqual(library.cover_path(index_file, meta), cover)
        self.assertIsNone(library.cover_path(index_file, {"cover_file": "covers/404.jpg"}))


class TestLibraryCli(LibraryTestBase):
    def test_scan_build_search_cli(self) -> None:
        _touch(self.tv / "异世界舅舅" / "[DBD] Isekai Ojisan [01][1080P].mkv", b"v")
        _touch(self.movie / "你的名字" / "movie.mp4", b"m")
        cfg_path = self.tmp / "config.json"
        index_path = self.tmp / "data" / "index.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "library_tv_root": str(self.tv),
                    "library_movie_root": str(self.movie),
                    "library_index_path": str(index_path),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        outputs: list[tuple[str, str]] = []

        def out(text: str, level: str = "info") -> None:
            outputs.append((level, text))

        with mock.patch.dict(os.environ, {config_mod.ENV_CONFIG: str(cfg_path)}):
            outputs.clear()
            self.assertEqual(cli_run(["library", "scan", "--json"], out), 0)
            scan_data = json.loads(outputs[-1][1])
            self.assertEqual(scan_data["summary"]["works"], 2)
            self.assertFalse(index_path.exists())

            outputs.clear()
            # 不给 --yes 只预演
            self.assertEqual(cli_run(["library", "build", "--json"], out), 0)
            self.assertFalse(index_path.exists())

            outputs.clear()
            self.assertEqual(
                cli_run(["library", "build", "--mode", "local", "--yes", "--json"], out), 0
            )
            build_data = json.loads(outputs[-1][1])
            self.assertTrue(index_path.exists())
            self.assertEqual(build_data["stats"]["works"], 2)

            outputs.clear()
            self.assertEqual(cli_run(["library", "search", "异世界"], out), 0)
            self.assertTrue(any("异世界舅舅" in text for _lvl, text in outputs))

            outputs.clear()
            self.assertEqual(cli_run(["library", "search", "没有这个", "--json"], out), 0)
            self.assertEqual(json.loads(outputs[-1][1])["count"], 0)

            outputs.clear()
            self.assertEqual(cli_run(["library", "build", "--mode", "ai", "--yes"], out), 1)
            self.assertTrue(any("AI 服务" in text for _lvl, text in outputs))

            outputs.clear()
            self.assertEqual(cli_run(["library", "fetch-meta"], out), 0)  # 预演，不联网
            self.assertTrue(any("预演" in text for _lvl, text in outputs))


if __name__ == "__main__":
    unittest.main()
