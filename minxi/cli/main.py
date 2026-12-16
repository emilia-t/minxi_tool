"""命令行入口：参数解析与命令分发。

约定：
  * 任何写盘操作都必须显式给 --yes（M2 起生效），默认只做 dry-run。
  * --json 输出机器可读结构，供图形界面或脚本消费。
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
import time
from pathlib import Path
from typing import Callable

from .. import __version__
from ..core import config as config_mod
from ..core import airename
from ..core import bt, btclient, btsearch, torrent as torrent_mod
from ..core import cleanup
from ..core import execute, fs, journal as journal_mod, lang, llm, logfile, pipeline, split
from ..core import subcheck
from ..core import subsearch
from . import output

OutFn = Callable[[str, str], None]

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_FAILED = 1


def _console_out(text: str, level: str = "info") -> None:
    prefix = {"warn": "! ", "error": "x "}.get(level, "")
    stream = sys.stderr if level == "error" else sys.stdout
    stream.write(prefix + text + "\n")
    stream.flush()
    logfile.write(level, text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="minxi",
        description="mx_anime_tool —— 个人日常工具箱（命令行调试入口）",
    )
    parser.add_argument("--version", action="version", version=f"minxi {__version__}")

    sub = parser.add_subparsers(dest="command", metavar="<命令>")

    sub.add_parser("doctor", help="环境自检")
    sub.add_parser("ui", help="启动图形界面")

    rename = sub.add_parser("rename", help="批量文件重命名")
    rsub = rename.add_subparsers(dest="verb", metavar="<动作>")

    scan = rsub.add_parser("scan", help="扫描目录中可处理的文件")
    scan.add_argument("path", nargs="?", default=".", help="目标目录，默认当前目录")
    scan.add_argument("-r", "--recursive", action="store_true", help="递归子目录")
    scan.add_argument("--ext", default=None, help=f"扩展名，默认 {','.join(fs.DEFAULT_EXTS)}")
    scan.add_argument("--exclude", default=None, help="排除关键词，逗号分隔")
    scan.add_argument("--json", action="store_true", help="输出 JSON")

    plan = rsub.add_parser("plan", help="生成重命名计划（尚未实现）")
    plan.add_argument("path", nargs="?", default=".")

    match = rsub.add_parser("match", help="把字幕配对到视频文件名（播放器靠同名自动挂载）")
    match.add_argument("subs", nargs="?", default=".", help="字幕所在目录")
    match.add_argument("--video-dir", dest="video_dir", required=True, help="视频所在目录")
    match.add_argument("-r", "--recursive", action="store_true", help="递归扫描子目录")
    match.add_argument(
        "--ext", default=None,
        help="字幕扩展名，逗号分隔；默认 " + ",".join(e.lstrip(".") for e in pipeline.DEFAULT_SUB_EXTS),
    )
    match.add_argument("--video-ext", dest="video_ext", default=None, help="视频扩展名")
    match.add_argument(
        "--policy", choices=("auto", "strict", "number"), default="auto",
        help="auto 同类型优先可跨类型；strict 只配同类型；number 只看集号",
    )
    match.add_argument("--llm", action="store_true", help="用外部大模型仲裁未能确定的配对")
    match.add_argument("--no-cache", action="store_true", help="忽略大模型结果缓存")
    match.add_argument("--apply", action="store_true", help="真正执行改名")
    match.add_argument("--yes", action="store_true", help="确认执行（--apply 必须同时给）")
    match.add_argument(
        "--keep-origin", dest="keep_origin", action="store_true",
        help="复制到视频目录，保留原字幕（默认移动，原字幕目录不再保留）",
    )
    match.add_argument("--json", action="store_true", help="输出 JSON")

    undo = rsub.add_parser("undo", help="撤销上一次执行")
    undo.add_argument("--id", default=None, help="指定日志 ID，默认撤销最近一次")

    rsub.add_parser("journal", help="列出执行记录")

    # ---------------------------------------------------------- AI 批量改名

    ainame = sub.add_parser("ainame", help="按一句需求让在线 AI 给文件改名字")
    asub = ainame.add_subparsers(dest="verb", metavar="<动作>")

    def _ainame_common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "paths", nargs="+", help="文件或目录；目录会展开成里面的文件（含子目录）"
        )
        parser.add_argument(
            "--need", required=True,
            help=f"改名需求，最多 {airename.MAX_NEED_LEN} 字，例如：把「某番」加到集号前",
        )
        parser.add_argument(
            "--no-recursive", dest="no_recursive", action="store_true",
            help="目录只取第一层，不进子目录",
        )
        parser.add_argument(
            "--ext", default=None,
            help="只处理这些扩展名，逗号分隔，例如 ass,mkv；none 表示无后缀。默认全部",
        )
        parser.add_argument("--no-cache", action="store_true", help="忽略模型结果缓存")
        parser.add_argument("--json", action="store_true", help="输出 JSON")

    plan_ai = asub.add_parser("plan", help="请在线模型给出改名方案（不动硬盘）")
    _ainame_common(plan_ai)

    run_ai = asub.add_parser("run", help="按方案真正改名")
    _ainame_common(run_ai)
    run_ai.add_argument("--yes", action="store_true", help="确认写盘（不给则只预演）")

    # ---------------------------------------------------------- 字幕拆分

    group = sub.add_parser("split", help="多语言字幕批量拆分")
    ssub = group.add_subparsers(dest="verb", metavar="<动作>")

    def _split_common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("path", nargs="?", default=".", help="字幕所在目录，默认当前目录")
        parser.add_argument("-r", "--recursive", action="store_true", help="递归子目录")
        parser.add_argument(
            "--mode",
            choices=(split.MODE_AUTO, split.MODE_STYLE, split.MODE_LINE, split.MODE_INLINE),
            default=split.MODE_AUTO,
            help="切分依据：auto 依次试样式/行/分隔符，默认 auto",
        )
        parser.add_argument("--ext", default=None, help="字幕扩展名，默认 ass,ssa,srt,vtt")
        parser.add_argument(
            "--out", default=None,
            help="输出目录，默认与源文件同目录；给目录时按源目录结构镜像",
        )

    scan_split = ssub.add_parser("scan", help="扫描目录并预览拆分方案")
    _split_common(scan_split)
    scan_split.add_argument("--json", action="store_true", help="输出 JSON")

    run_split = ssub.add_parser("run", help="执行拆分")
    _split_common(run_split)
    run_split.add_argument(
        "--langs", default=None,
        help="只导出这些语言，逗号分隔，例如 zh,ja（用基础语言代码，不看 sc/jp 写法）；默认全部",
    )
    run_split.add_argument(
        "--strip-fonts", dest="strip_fonts", action="store_true",
        help="丢弃 [Fonts]/[Graphics] 段（内嵌字体有几 MB，拆成 N 份就是 N 倍）",
    )
    run_split.add_argument(
        "--overwrite", action="store_true", help="覆盖已存在的输出文件（默认跳过）"
    )
    run_split.add_argument("--yes", action="store_true", help="确认写盘（不给则只预演）")
    run_split.add_argument("--json", action="store_true", help="输出 JSON")

    # ---------------------------------------------------------- 剧集字幕检查

    check = sub.add_parser("subcheck", help="MKV 剧集字幕检查：每个视频有没有字幕")
    csub = check.add_subparsers(dest="verb", metavar="<动作>")

    scan_check = csub.add_parser("scan", help="扫描目录并列表统计内嵌/外挂字幕")
    scan_check.add_argument("path", nargs="?", default=".", help="视频所在目录，默认当前目录")
    scan_check.add_argument("-r", "--recursive", action="store_true", help="递归子目录")
    scan_check.add_argument(
        "--ext", default=None, help=f"视频扩展名，默认 {','.join(subcheck.VIDEO_EXTS)}"
    )
    scan_check.add_argument(
        "--sub-ext", dest="sub_ext", default=None,
        help=f"外挂字幕扩展名，默认 {','.join(e.lstrip('.') for e in subcheck.EXTERNAL_EXTS)}",
    )
    scan_check.add_argument(
        "--no-embedded", dest="no_embedded", action="store_true", help="不解析容器内嵌字幕轨"
    )
    scan_check.add_argument(
        "--no-external", dest="no_external", action="store_true", help="不查找外挂字幕"
    )
    scan_check.add_argument("--csv", default=None, help="把结果写成 CSV（UTF-8 BOM，Excel 直接开）")
    scan_check.add_argument("--json", action="store_true", help="输出 JSON")

    search_check = csub.add_parser("search", help="在线搜索字幕（伪射手 / 动漫花园）")
    search_check.add_argument("query", help="搜索关键词，一般填作品名")
    search_check.add_argument(
        "--source", default="all",
        help=f"来源，逗号分隔：{','.join(subsearch.PROVIDER_KEYS)}，或 all（默认）",
    )
    search_check.add_argument("--limit", type=int, default=30, help="每个来源最多几条，默认 30")
    search_check.add_argument("--json", action="store_true", help="输出 JSON")

    grab_check = csub.add_parser("grab", help="取搜索结果的第 N 条，下载并补齐到视频目录")
    grab_check.add_argument("query", help="搜索关键词，一般填作品名")
    grab_check.add_argument("--index", type=int, default=1, help="取第几条结果，默认 1")
    grab_check.add_argument("--source", default="all", help="来源，同 search")
    grab_check.add_argument(
        "--out", default="",
        help="下载缓存目录，默认 %%APPDATA%%\\minxi\\subsearch",
    )
    grab_check.add_argument(
        "--video-dir", dest="video_dir", default="",
        help="把这些字幕按集号配到该目录的视频上（需要同时给 -r 才会进子目录）",
    )
    grab_check.add_argument("--video-ext", dest="video_ext", default=None, help="视频扩展名")
    grab_check.add_argument("-r", "--recursive", action="store_true", help="递归子目录找视频")
    grab_check.add_argument("--overwrite", action="store_true", help="覆盖已存在的目标字幕")
    grab_check.add_argument(
        "--set", dest="sub_set", default="",
        help="压缩包里有多套字幕时用哪一套（名字见 grab 输出，如「雪飘」）",
    )
    grab_check.add_argument("--yes", action="store_true", help="确认下载并写盘（不给则只预演）")
    grab_check.add_argument("--json", action="store_true", help="输出 JSON")

    # ---------------------------------------------------------- 文件批量删除

    cleanup = sub.add_parser("cleanup", help="文件批量删除：按类型统计后删除或丢回收站")
    cclean = cleanup.add_subparsers(dest="verb", metavar="<动作>")

    scan_clean = cclean.add_parser("scan", help="扫描目录，按文件类型统计数量与体积")
    scan_clean.add_argument("path", nargs="?", default=".", help="目标目录，默认当前目录")
    scan_clean.add_argument("-r", "--recursive", action="store_true", help="递归子目录")
    scan_clean.add_argument("--json", action="store_true", help="输出 JSON")

    del_clean = cclean.add_parser("delete", help="删除指定类型的文件（默认只预演）")
    del_clean.add_argument("path", nargs="?", default=".", help="目标目录")
    del_clean.add_argument("-r", "--recursive", action="store_true", help="递归子目录")
    del_clean.add_argument(
        "--ext", default="",
        help="要删的扩展名，逗号分隔，例如 mkv,srt；none 表示无扩展名的文件。必须显式给",
    )
    del_clean.add_argument(
        "--all", dest="all_types", action="store_true",
        help="删除目录下全部文件（不给 --ext 时用；危险，必须同时给 --yes）",
    )
    del_clean.add_argument(
        "--trash", action="store_true", help="丢进回收站而不是永久删除（Windows）",
    )
    del_clean.add_argument("--yes", action="store_true", help="确认删除（不给则只预演）")
    del_clean.add_argument("--json", action="store_true", help="输出 JSON")

    # ---------------------------------------------------------- 动漫番剧搜索下载

    anime = sub.add_parser("anime", help="动漫番剧搜索下载：多站搜索 BT 种子并用内置下载器 / 比特彗星下载")
    asub = anime.add_subparsers(dest="verb", metavar="<动作>")

    search_anime = asub.add_parser("search", help="在多个动漫资源站搜索 BT 种子")
    search_anime.add_argument("query", nargs="+", help="搜索关键词，一般填作品名（空格可直接写，不必加引号）")
    search_anime.add_argument(
        "--source", default="all",
        help=f"来源，逗号分隔：{','.join(btsearch.PROVIDER_KEYS)}，或 all（默认）",
    )
    search_anime.add_argument("--limit", type=int, default=20, help="每个来源最多几条，默认 20")
    search_anime.add_argument("--json", action="store_true", help="输出 JSON")

    get_anime = asub.add_parser("get", help="取搜索结果的第 N 条并下载（默认只预演）")
    get_anime.add_argument("query", nargs="+", help="搜索关键词")
    get_anime.add_argument("--index", type=int, default=1, help="取第几条结果（序号同 search 表），默认 1")
    get_anime.add_argument("--source", default="all", help="来源，同 search")
    get_anime.add_argument(
        "--save", default="",
        help="保存目录，默认用设置里的下载目录（未设置则 ~\\Downloads\\minxi_anime）",
    )
    get_anime.add_argument(
        "--engine", choices=btclient.ENGINE_KEYS, default=None,
        help="下载方式：builtin 内置下载器（默认）/ bitcomet 比特彗星",
    )
    get_anime.add_argument(
        "--timeout", type=float, default=0.0,
        help="内置下载器无进展超时秒数（默认 0 不限；命令行可给 300 避免死等）",
    )
    get_anime.add_argument("--yes", action="store_true", help="确认下载并开始（不给则只预演）")
    get_anime.add_argument("--json", action="store_true", help="输出 JSON")

    add_anime = asub.add_parser("add", help="直接下载本地 .torrent / 种子 URL / 磁力链接（默认只预演）")
    add_anime.add_argument("target", help="本地 .torrent 路径、http(s) 种子链接或 magnet: 链接")
    add_anime.add_argument("--save", default="", help="保存目录")
    add_anime.add_argument("--engine", choices=btclient.ENGINE_KEYS, default=None, help="下载方式，同 get")
    add_anime.add_argument("--title", default="", help="任务显示名（可选）")
    add_anime.add_argument("--timeout", type=float, default=0.0, help="内置下载器无进展超时秒数")
    add_anime.add_argument("--yes", action="store_true", help="确认开始（不给则只预演）")
    add_anime.add_argument("--json", action="store_true", help="输出 JSON")

    return parser


def _cmd_doctor(out: OutFn) -> int:
    cfg = config_mod.Config.load()
    checks: list[tuple[str, str, str]] = []

    checks.append(("Python", f"{sys.version.split()[0]}", f"{sys.executable}"))

    has_qt = importlib.util.find_spec("PySide6") is not None
    checks.append(
        ("PySide6", "已安装" if has_qt else "未安装",
         "可启动图形界面" if has_qt else "仅命令行可用，安装：pip install PySide6")
    )

    cfg_path = config_mod.config_path()
    source, _note = config_mod.config_source()
    label = {"env": "环境变量", "pointer": "指针文件", "default": "默认位置"}[source]
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        probe = cfg_path.parent / ".minxi_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        checks.append(("配置文件", f"可写（{label}）", str(cfg_path)))
    except OSError as exc:
        checks.append(("配置文件", "不可写", f"{cfg_path}：{exc}"))

    try:
        log_path = logfile.log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        checks.append(("运行日志", "可写", str(log_path)))
    except OSError as exc:
        checks.append(("运行日志", "不可写", str(exc)))

    checks.append(("控制台编码", sys.stdout.encoding or "?", "非 UTF-8 时中文可能乱码"))

    key = llm.resolve_key(cfg.llm_api_key)
    checks.append(
        (
            "大模型",
            "已配置" if key else "未配置",
            f"{cfg.llm_model} @ {cfg.llm_base_url}"
            if key
            else "设置环境变量 MINXI_LLM_API_KEY 后可用 --llm",
        )
    )

    engine = btclient.normalize_engine(cfg.anime_engine)
    if engine == btclient.ENGINE_BUILTIN:
        checks.append(
            (
                "BT下载",
                "内置下载器",
                f"纯标准库，监听端口 {cfg.bt_port}，最多 {cfg.bt_max_peers} 个节点，"
                f"失败自动重试 {cfg.bt_max_retries} 次",
            )
        )
    else:
        probe = btclient.probe_bitcomet(cfg.bitcomet_dir)
        checks.append(
            (
                "BT下载",
                "比特彗星可用" if probe.ok else "比特彗星不可用",
                probe.message if probe.message else "请在设置页填写 BitComet 程序目录",
            )
        )

    out(f"minxi {__version__}", "info")
    out("", "info")
    output.table(("检查项", "结果", "说明"), checks, out)
    return EXIT_OK


def _cmd_rename_scan(args: argparse.Namespace, out: OutFn) -> int:
    exts = fs.normalize_exts(args.ext)
    excludes = fs.normalize_excludes(args.exclude)

    result = fs.scan(args.path, recursive=args.recursive, exts=exts, excludes=excludes)

    if args.json:
        output.emit_json(
            {
                "root": str(result.root),
                "count": len(result.files),
                "files": [str(p) for p in result.files],
                "skipped": [{"path": str(p), "reason": r} for p, r in result.skipped],
            },
            out,
        )
        return EXIT_OK

    if not result.root.is_dir():
        out(f"目录不存在：{result.root}", "error")
        return EXIT_FAILED

    out(f"目录    {result.root}", "info")
    out(f"扩展名  {' '.join(exts)}", "info")
    out(f"排除词  {' '.join(excludes)}", "info")
    out("", "info")
    out(f"命中 {len(result.files)} 个，跳过 {len(result.skipped)} 个", "ok")

    if result.files:
        out("", "info")
        rows = [(str(i + 1).rjust(3), p.name) for i, p in enumerate(result.files)]
        output.table(("序号", "文件名"), rows, out)

    if result.skipped:
        out("", "info")
        out("跳过明细", "warn")
        rows = [(p.name, reason) for p, reason in result.skipped[:50]]
        output.table(("文件名", "原因"), rows, out)
        if len(result.skipped) > 50:
            out(f"... 其余 {len(result.skipped) - 50} 条省略", "warn")

    return EXIT_OK


def _clip(text: str, width: int = 44) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def _cmd_rename_match(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    # 不给 --ext 时用流水线的多格式默认值（ass / ssa / srt / vtt / ...），
    # 不要退回 fs.DEFAULT_EXTS——那会让 CLI 与界面扫到的字幕格式不一致。
    raw_exts = args.ext if args.ext is not None else pipeline.DEFAULT_SUB_EXTS
    sub_exts = fs.normalize_exts(raw_exts)
    video_exts = fs.normalize_exts(args.video_ext or cfg.video_exts)

    run = pipeline.scan_inputs(
        args.subs,
        args.video_dir,
        recursive=args.recursive,
        sub_exts=sub_exts,
        video_exts=video_exts,
    )

    if run.sub_missing:
        out(f"字幕目录不存在：{run.sub_root}", "error")
        return EXIT_FAILED
    if run.video_missing:
        out(f"视频目录不存在：{run.video_root}", "error")
        return EXIT_FAILED
    if not run.subs:
        out(f"字幕目录里没有 {', '.join(sub_exts)} 文件", "error")
        evidence = pipeline.subdir_evidence(run.sub_root, sub_exts)
        if evidence:
            out(f"{evidence}，加 -r 递归扫描", "warn")
        return EXIT_FAILED
    if not run.videos:
        out(f"视频目录里没有 {', '.join(video_exts)} 文件", "error")
        evidence = pipeline.subdir_evidence(run.video_root, video_exts)
        if evidence:
            out(f"{evidence}，加 -r 递归扫描", "warn")
        return EXIT_FAILED

    out(f"字幕 {len(run.subs)} 个 · 视频 {len(run.videos)} 个", "info")
    run = pipeline.pair(run, policy=args.policy)
    result = run.result
    out(f"规则配对成功 {run.paired} 条，待定 {run.pending} 条", "ok")

    if args.llm:
        llm_cfg = llm.LlmConfig(
            base_url=cfg.llm_base_url,
            model=cfg.llm_model,
            api_key=llm.resolve_key(cfg.llm_api_key),
            max_items=cfg.llm_max_items,
        )
        if not llm_cfg.ready:
            out("未配置 API Key。设置环境变量 MINXI_LLM_API_KEY，或写入配置文件 llm_api_key。", "error")
            return EXIT_FAILED

        out(
            f"请求 {llm_cfg.model} 仲裁 {run.pending} 条字幕 / "
            f"{len(result.unused_videos)} 个视频 ...",
            "info",
        )
        run = pipeline.pair(
            run,
            policy=args.policy,
            llm_cfg=llm_cfg,
            use_cache=not args.no_cache,
        )
        result = run.result

        if run.llm_status == "失败":
            out(f"大模型调用失败：{run.llm_detail}", "error")
            return EXIT_FAILED
        if run.llm_status == "无需调用":
            out("规则已全部配上，跳过模型仲裁", "ok")
        elif run.llm_status == "无候选":
            out("没有剩余视频可供大模型选择，待定项需要人工处理", "warn")
        else:
            out(
                f"大模型返回 {run.llm_added} 条配对"
                f"（{'命中缓存' if run.llm_status == '缓存' else '在线调用'}）",
                "ok" if run.llm_added else "warn",
            )

    rows = [
        (_clip(p.sub.path.name), _clip(p.target.name), p.reason)
        for p in result.pairs
    ]

    if args.json:
        output.emit_json(
            {
                "subs_root": str(run.sub_root),
                "video_root": str(run.video_root),
                "pairs": [
                    {
                        "sub": str(p.sub.path),
                        "video": str(p.video.path),
                        "target": str(p.target),
                        "reason": p.reason,
                        "score": p.score,
                        "by_llm": p.by_llm,
                    }
                    for p in result.pairs
                ],
                "unmatched": [{"path": str(p), "reason": r} for p, r in result.unmatched],
                "conflicts": result.conflicts,
            },
            out,
        )
    else:
        if rows:
            out("", "info")
            output.table(("字幕", "改成", "依据"), rows, out)

        if result.unmatched:
            out("", "info")
            out(f"未能配对 {len(result.unmatched)} 条", "warn")
            output.table(("字幕", "原因"), [(_clip(p.name), r) for p, r in result.unmatched], out)

        if result.unused_videos:
            out("", "info")
            out(f"未被使用的视频 {len(result.unused_videos)} 个", "warn")
            for info in result.unused_videos[:15]:
                out(f"  {_clip(info.path.name, 70)}", "info")
            if len(result.unused_videos) > 15:
                out(f"  ... 其余 {len(result.unused_videos) - 15} 个省略", "info")

        for conflict in result.conflicts:
            out(f"冲突：{conflict}", "error")

    if not args.apply:
        out("", "info")
        out("这是预演。确认无误后加 --apply --yes 执行。", "info")
        out("默认把字幕移动过去（原字幕目录不再保留）；要留下原件加 --keep-origin。", "info")
        return EXIT_OK if result.pairs else EXIT_FAILED

    if not args.yes:
        out("--apply 需要同时给 --yes 明确确认。", "error")
        return EXIT_USAGE
    if result.conflicts:
        out("存在冲突，拒绝执行。先处理上面的冲突项。", "error")
        return EXIT_FAILED

    mode = execute.MODE_COPY if args.keep_origin else execute.MODE_MOVE
    label = execute.MODE_LABELS[mode]
    pairs = [(p.sub.path, p.target) for p in result.pairs]
    problems = execute.precheck(pairs, mode)
    if problems:
        for problem in problems:
            out(problem, "error")
        return EXIT_FAILED

    out("", "info")
    out(f"开始执行（{label}模式）：{len(pairs)} 项", "info")
    result_exec = execute.apply(pairs, out, mode)
    if result_exec.state == "已完成":
        kept = "原字幕已保留" if mode == execute.MODE_COPY else "原字幕已移走"
        out(f"完成 {result_exec.done} 个文件（{label}，{kept}）。撤销：minxi rename undo", "ok")
        return EXIT_OK
    out(f"执行未完成：{result_exec.state}", "error")
    return EXIT_FAILED


def _cmd_undo(args: argparse.Namespace, out: OutFn) -> int:
    if args.id:
        target = next((j for j in journal_mod.list_journals(50) if j.id == args.id), None)
    else:
        target = journal_mod.latest_usable()

    if target is None:
        out("没有可撤销的执行记录", "warn")
        return EXIT_FAILED
    if target.state != "committed":
        out(f"该记录状态为 {target.state}，不执行撤销", "warn")
        return EXIT_FAILED

    out(f"撤销 {target.id}（{len(target.items)} 项，{execute.MODE_LABELS.get(getattr(target, 'mode', 'move'), '移动')}模式）", "info")
    result = execute.undo(target, out)
    if result.mode == execute.MODE_COPY:
        if result.errors:
            out(f"撤销部分失败：{result.state}", "error")
            return EXIT_FAILED
        out(result.state, "ok")
        return EXIT_OK
    if result.state == "已完成":
        out(f"已还原 {result.done} 个文件", "ok")
        return EXIT_OK
    out(f"撤销失败：{result.state}", "error")
    return EXIT_FAILED


def _cmd_split_scan(args: argparse.Namespace, out: OutFn) -> int:
    exts = fs.normalize_exts(args.ext or split.SUBTITLE_EXTS)
    result = split.scan(
        args.path,
        recursive=args.recursive,
        mode=args.mode,
        out_dir=args.out,
        exts=exts,
    )

    if args.json:
        output.emit_json(
            {
                "root": str(result.root),
                "out_root": str(result.out_root) if result.out_root else None,
                "plans": [
                    {
                        "source": str(plan.source),
                        "mode": plan.mode,
                        "ok": plan.ok,
                        "note": plan.note,
                        "error": plan.error,
                        "und": plan.und,
                        "groups": [
                            {
                                "lang": group.lang,
                                "count": group.count,
                                "chars": group.chars,
                                "styles": list(group.styles),
                                "target": str(group.target),
                                "badge": group.badge,
                                "duplicate": group.duplicate,
                                "conflict": group.conflict,
                            }
                            for group in plan.groups
                        ],
                    }
                    for plan in result.plans
                ],
            },
            out,
        )
        return EXIT_OK if result.plans else EXIT_FAILED

    if not result.root.is_dir():
        out(f"目录不存在：{result.root}", "error")
        return EXIT_FAILED

    out(f"目录    {result.root}", "info")
    out(f"切分    {split.MODE_LABELS.get(args.mode, args.mode)}", "info")
    out(f"扩展名  {' '.join(exts)}", "info")
    if result.out_root:
        out(f"输出到  {result.out_root}", "info")
    out("", "info")

    if not result.plans:
        out("没有找到可拆分的字幕文件。", "warn")
        return EXIT_FAILED

    rows = []
    for plan in result.plans:
        if plan.ok:
            detail = " ".join(
                f"{lang.label(g.lang)}:{g.count}" + ("*" if g.duplicate else "")
                for g in plan.groups
            )
            rows.append((_clip(plan.source.name), split.MODE_LABELS[plan.mode],
                         detail, str(plan.files)))
        else:
            rows.append((_clip(plan.source.name),
                         split.MODE_LABELS.get(plan.mode, plan.mode),
                         _clip(plan.summary(), 46), "0"))
    out("", "info")
    output.table(("文件", "方式", "语言分布", "产出"), rows, out)

    out("", "info")
    if any(g.duplicate for plan in result.plans for g in plan.groups):
        out("＊ 同一集、同一语言的两份源文件内容一致，只写一份", "info")
    out(result.summary(), "ok" if result.ready else "warn")
    # 「扩展名不符」是视频、封面之类的正常排除，不值得逐条念
    noise = ("扩展名不符", "隐藏文件")
    noted = [(p, r) for p, r in result.skipped if r not in noise]
    for path, reason in noted[:10]:
        out(f"跳过 {path.name}：{reason}", "info")
    out("", "info")
    out("这是预演。确认无误后：minxi split run <目录> --yes", "info")
    return EXIT_OK if result.ready else EXIT_FAILED


def _cmd_split_run(args: argparse.Namespace, out: OutFn) -> int:
    exts = fs.normalize_exts(args.ext or split.SUBTITLE_EXTS)
    result = split.scan(
        args.path,
        recursive=args.recursive,
        mode=args.mode,
        out_dir=args.out,
        exts=exts,
    )

    if not result.root.is_dir():
        out(f"目录不存在：{result.root}", "error")
        return EXIT_FAILED
    if not result.ready:
        out(result.summary(), "warn")
        for plan in result.plans:
            out(f"  {plan.source.name}：{plan.summary()}", "info")
        return EXIT_FAILED

    langs = None
    if args.langs:
        langs = {token.strip().lower() for token in args.langs.split(",") if token.strip()}

    if not args.yes:
        out(f"{len(result.ready)} 个文件会产生 {result.outputs} 份输出：", "info")
        for plan in result.ready:
            for group in plan.groups:
                if langs and group.lang not in langs:
                    continue
                out(f"  {group.target.name}  ←  {lang_name(group.lang)} {group.count} 条", "info")
        out("", "info")
        out("这是预演。确认无误后加 --yes 执行。", "info")
        return EXIT_OK

    written = split.apply(
        result,
        out,
        overwrite=args.overwrite,
        strip_fonts=args.strip_fonts,
        langs=langs,
    )

    if args.json:
        output.emit_json(
            {
                "written": [str(path) for path in written.written],
                "skipped": [{"path": str(p), "reason": r} for p, r in written.skipped],
                "failed": [{"path": str(p), "reason": r} for p, r in written.failed],
            },
            out,
        )
    out("", "info")
    out(
        f"{written.state}：写入 {len(written.written)} 份，跳过 {len(written.skipped)} 份，"
        f"失败 {len(written.failed)} 份",
        "ok" if written.written and not written.failed else "warn",
    )
    if written.failed:
        return EXIT_FAILED
    return EXIT_OK if written.written else EXIT_FAILED


def _cmd_subcheck_scan(args: argparse.Namespace, out: OutFn) -> int:
    video_exts = fs.normalize_exts(args.ext or subcheck.VIDEO_EXTS)
    sub_exts = fs.normalize_exts(args.sub_ext or subcheck.EXTERNAL_EXTS)

    report = subcheck.scan(
        args.path,
        recursive=args.recursive,
        video_exts=video_exts,
        sub_exts=sub_exts,
        check_embedded=not args.no_embedded,
        check_external=not args.no_external,
    )

    if args.json:
        output.emit_json(
            {
                "root": str(report.root),
                "video_exts": list(report.video_exts),
                "recursive": report.recursive,
                "embedded_checked": report.embedded_checked,
                "external_checked": report.external_checked,
                "summary": {
                    "groups": len(report.groups),
                    "videos": report.total,
                    "with_subtitle": report.with_subtitle,
                    "without_subtitle": len(report.without_subtitle),
                    "embedded": report.embedded_count,
                    "external": report.external_count,
                    "loose": report.loose_count,
                },
                "groups": [
                    {
                        "title": group.title,
                        "parent": str(group.parent),
                        "episodes": [
                            {
                                "video": str(entry.video),
                                "episode": entry.parsed.episode,
                                "season": entry.parsed.season,
                                "kind": entry.parsed.kind,
                                "episode_label": entry.episode_label,
                                "status": entry.status,
                                "ok": entry.ok,
                                "embedded": [
                                    {
                                        "number": track.number,
                                        "codec": track.codec,
                                        "format": track.codec_label,
                                        "language": track.language,
                                        "lang_label": track.lang_label,
                                        "name": track.name,
                                        "forced": track.forced,
                                    }
                                    for track in entry.embedded
                                ],
                                "external": [str(sub.path) for sub in entry.external],
                                "loose": [str(sub.path) for sub in entry.loose],
                                "error": entry.info.error if entry.info else "",
                            }
                            for entry in group.episodes
                        ],
                    }
                    for group in report.groups
                ],
                "skipped": [{"path": str(p), "reason": r} for p, r in report.skipped],
            },
            out,
        )
        return EXIT_OK if report.total else EXIT_FAILED

    if report.missing_root:
        out(f"目录不存在：{report.root}", "error")
        return EXIT_FAILED

    out(f"目录    {report.root}", "info")
    out(f"视频    {' '.join(video_exts)}{'' if report.recursive else '（不含子目录）'}", "info")
    checked = []
    if report.embedded_checked:
        checked.append("内嵌")
    if report.external_checked:
        checked.append("外挂")
    out(f"检查    {' + '.join(checked) if checked else '未检查任何来源'}", "info")
    out("", "info")

    if not report.total:
        out(f"目录里没有 {', '.join(video_exts)} 文件", "error")
        evidence = pipeline.subdir_evidence(report.root, video_exts)
        if evidence:
            out(f"{evidence}，加 -r 递归扫描", "warn")
        return EXIT_FAILED

    for group in report.groups:
        out(f"■ {group.header_text()}", "warn" if group.missing else "ok")
        out(f"  {group.parent}", "info")
        rows = [
            (
                entry.episode_label,
                _clip(entry.video.name, 56),
                entry.embedded_text,
                entry.external_text,
                entry.status,
            )
            for entry in group.episodes
        ]
        output.table(("集号", "视频文件", "内嵌字幕", "外挂字幕", "结论"), rows, out)
        out("", "info")

    out(report.summary(), "ok" if not report.without_subtitle else "warn")

    for entry in report.without_subtitle[:10]:
        detail = entry.info.error if entry.info is not None and entry.info.error else entry.status
        out(f"  无字幕：{entry.episode_label} {_clip(entry.video.name, 60)}（{detail}）", "warn")
    if len(report.without_subtitle) > 10:
        out(f"  ... 其余 {len(report.without_subtitle) - 10} 个见上表", "info")

    if args.csv:
        try:
            target = subcheck.write_csv(report, args.csv)
        except OSError as exc:
            out(f"CSV 写入失败：{exc}", "error")
            return EXIT_FAILED
        out(f"CSV 已写入 {target}", "ok")

    return EXIT_OK


def _sources_of(raw: str) -> tuple[str, ...]:
    """``all`` 或 ``assrt,dmhy`` → 来源元组的写法。"""
    text = (raw or "").strip().lower()
    if not text or text == "all":
        return subsearch.PROVIDER_KEYS
    return tuple(token.strip() for token in text.split(",") if token.strip())


def _cmd_subcheck_search(args: argparse.Namespace, out: OutFn) -> int:
    try:
        reports = subsearch.search(
            args.query, sources=_sources_of(args.source), limit=args.limit
        )
    except subsearch.SearchError as exc:
        out(str(exc), "error")
        return EXIT_FAILED

    hits = [hit for report in reports for hit in report.hits]

    if args.json:
        output.emit_json(
            {
                "query": args.query,
                "reports": [
                    {
                        "provider": report.provider,
                        "error": report.error,
                        "hits": [
                            {
                                "provider": hit.provider,
                                "title": hit.title,
                                "page": hit.page,
                                "download": hit.download,
                                "magnet": hit.magnet,
                                "langs": hit.langs,
                                "format": hit.fmt,
                                "date": hit.date,
                                "publisher": hit.publisher,
                                "note": hit.note,
                                "downloads": hit.downloads,
                            }
                            for hit in report.hits
                        ],
                    }
                    for report in reports
                ],
            },
            out,
        )
        return EXIT_OK if hits else EXIT_FAILED

    out(f"关键词  {args.query}", "info")
    out("", "info")
    # 序号跨来源连续编：grab --index N 取的就是这张表里的第 N 条
    offset = 0
    for report in reports:
        out(f"■ {report.summary()}", "info" if report.ok else "error")
        if report.error or not report.hits:
            continue
        rows = [
            (
                str(offset + index + 1),
                _clip(hit.title, 62),
                _clip(hit.detail_text, 34),
                hit.date,
                f"{hit.downloads}" if hit.downloads else "",
            )
            for index, hit in enumerate(report.hits)
        ]
        offset += len(report.hits)
        output.table(("序号", "标题", "说明", "日期", "下载"), rows, out)
        out("", "info")

    if not hits:
        out("没有搜到结果。换个关键词试试：优先用中文名，实在没有再用日文原名。", "warn")
        return EXIT_FAILED

    out(
        "取第 N 条：minxi subcheck grab \"关键词\" --index N "
        "--video-dir <视频目录> --yes",
        "info",
    )
    return EXIT_OK


def _cmd_subcheck_grab(args: argparse.Namespace, out: OutFn) -> int:
    try:
        reports = subsearch.search(
            args.query, sources=_sources_of(args.source), limit=max(30, args.index)
        )
    except subsearch.SearchError as exc:
        out(str(exc), "error")
        return EXIT_FAILED

    hits = [hit for report in reports for hit in report.hits]
    if not hits:
        for report in reports:
            if report.error:
                out(f"{report.label}：{report.error}", "warn")
        out("没有搜到结果，无法下载。", "error")
        return EXIT_FAILED
    if not 1 <= args.index <= len(hits):
        out(f"--index 超出范围（1~{len(hits)}）", "error")
        return EXIT_USAGE

    hit = hits[args.index - 1]
    out(f"选中  {hit.provider_label} · {hit.title}", "info")
    if hit.detail_text:
        out(f"      {hit.detail_text}", "info")

    videos: list = []
    if args.video_dir:
        video_exts = fs.normalize_exts(args.video_ext or subcheck.VIDEO_EXTS)
        scan_result = fs.scan(
            args.video_dir, recursive=args.recursive, exts=video_exts, excludes=()
        )
        if not scan_result.root.is_dir():
            out(f"视频目录不存在：{scan_result.root}", "error")
            return EXIT_FAILED
        videos = scan_result.files
        out(f"将匹配 {len(videos)} 个视频（{scan_result.root}）", "info")

    if not args.yes:
        out("", "info")
        out("这是预演：确认后加 --yes 才会下载并写盘。", "info")
        return EXIT_OK

    cache = Path(args.out).expanduser() if args.out else subsearch.cache_dir(config_mod.app_dir())
    try:
        result = subsearch.grab(
            hit,
            dest_dir=cache,
            videos=videos,
            overwrite=args.overwrite,
            prefer_set=args.sub_set or None,
        )
    except subsearch.SearchError as exc:
        out(f"下载失败：{exc}", "error")
        return EXIT_FAILED

    if args.json:
        output.emit_json(
            {
                "hit": {"provider": hit.provider, "title": hit.title, "page": hit.page},
                "saved": str(result.saved) if result.saved else None,
                "files": [str(path) for path in result.files],
                "placed": [
                    {"source": str(src), "target": str(dst)} for src, dst in result.placed
                ],
                "skipped": [
                    {"path": str(path), "reason": reason} for path, reason in result.skipped
                ],
                "note": result.note,
                "set": result.chosen,
                "sets": [{"name": s.label, "files": len(s.files)} for s in result.sets],
                "torrent": (
                    {
                        "name": result.meta.name,
                        "files": len(result.meta.files),
                        "subtitles": len(result.meta.subtitle_files()),
                        "size": result.meta.size_text,
                    }
                    if result.meta is not None
                    else None
                ),
            },
            out,
        )
    out("", "info")
    out(result.summary(), "ok" if result.ok else "warn")
    if len(result.sets) > 1:
        # 包里几套字幕都列出来：--set 后面填的就是这里的名字
        out("", "info")
        out(f"压缩包里 {len(result.sets)} 套字幕，这次用「{result.chosen}」：", "info")
        for subset in result.sets:
            mark = "*" if subset.label == result.chosen else " "
            out(f" {mark} {subset.label}：{len(subset.files)} 个文件", "info")
        out("   想换一套：加 --set 雪飘 重跑（压缩包已缓存，不会重复下载）", "info")
    for source, target in result.placed:
        out(f"  {source.name} → {target}", "ok")
    for path, reason in result.skipped[:10]:
        out(f"  跳过 {path.name}：{reason}", "info")
    if len(result.skipped) > 10:
        out(f"  ... 其余 {len(result.skipped) - 10} 个省略", "info")

    if result.meta is not None:
        out("", "info")
        out(result.meta.describe(), "info")
        out(result.saved.as_uri() if result.saved else "", "info")
        out("种子已保存，可用 BT 客户端打开：只勾选字幕文件即可。", "info")

    return EXIT_OK if result.ok else EXIT_FAILED


def _ainame_json(plan: airename.Plan) -> dict:
    return {
        "need": plan.need,
        "engine": plan.engine,
        "rules": [{"old": r.old, "new": r.new} for r in plan.rules],
        "cached": plan.cached,
        "error": plan.error,
        "state": plan.state,
        "journal": plan.journal_id,
        "items": [
            {
                "source": str(p.source),
                "target": str(p.target),
                "new_name": p.new_name,
                "status": p.status,
                "reason": p.reason,
                "detail": p.detail,
            }
            for p in plan.proposals
        ],
    }


def _cmd_ainame(args: argparse.Namespace, out: OutFn, *, apply: bool) -> int:
    cfg = config_mod.Config.load()
    llm_cfg = llm.LlmConfig(
        base_url=cfg.llm_base_url,
        model=cfg.llm_model,
        api_key=llm.resolve_key(cfg.llm_api_key),
        max_items=cfg.llm_max_items,
    )

    exts = None
    if args.ext is not None:
        exts = [
            airename.normalize_ext(part) for part in args.ext.split(",") if part.strip()
        ]
    files = airename.expand(args.paths, recursive=not args.no_recursive, exts=exts)
    need = " ".join(args.need.split())
    if not files:
        out("没有找到可改名的文件（隐藏文件不计入，检查一下 --ext）。", "error")
        return EXIT_FAILED
    if len(need) > airename.MAX_NEED_LEN:
        out(f"需求最多 {airename.MAX_NEED_LEN} 字。", "error")
        return EXIT_USAGE
    # 纯替换需求在本地就能算，没配模型也照样预演
    local_rules = airename.parse_replace_rules(need)
    if not llm_cfg.ready and not local_rules:
        out("未配置在线 AI 服务：先在设置里填地址 / 模型 / API Key，或设 MINXI_LLM_API_KEY。", "error")
        return EXIT_FAILED

    engine = "字面替换（本地）" if local_rules else f"模型 {llm_cfg.model}"
    out(f"文件 {len(files)} 个 · 需求「{need}」 · {engine}", "info")
    types = airename.scan_types(files)
    if types:
        out(
            "类型："
            + "、".join(f"{airename.ext_label(ext)} {count}" for ext, count in types),
            "info",
        )
    plan = airename.analyze(
        files, need, llm_cfg, on_event=out, use_cache=not args.no_cache
    )
    if not plan.proposals:
        out(plan.error or "没有可改名的文件", "error")
        return EXIT_FAILED

    if plan.error and not plan.state:
        out(plan.error, "error")

    rows = [
        (
            _clip(p.source.name, 46),
            _clip(p.new_name, 46),
            p.status,
            _clip(p.reason or p.detail, 30),
        )
        for p in plan.proposals
    ]
    if not args.json:
        out("", "info")
        output.table(("旧名称", "新名称", "状态", "说明"), rows, out)

    if apply and args.yes and plan.ready:
        out("", "info")
        plan = airename.apply(plan, out)

    if args.json:
        output.emit_json(_ainame_json(plan), out)
        if plan.error and apply and not plan.state:
            return EXIT_FAILED
        return EXIT_OK if (plan.state == "已完成" or plan.ready or not apply) else EXIT_FAILED

    out("", "info")
    out(plan.summary(), "ok" if plan.ready or plan.state == "已完成" else "warn")

    if not apply:
        out("这是预演。确认无误后：minxi ainame run <路径…> --need \"…\" --yes", "info")
        return EXIT_OK if plan.ready else EXIT_FAILED
    if not args.yes:
        out(f"共 {len(plan.ready)} 条待执行：确认后加 --yes 才会改名。", "info")
        return EXIT_OK
    if plan.state == "已完成":
        out(f"完成 {plan.count(airename.STATUS_DONE)} 个文件；撤销：minxi rename undo", "ok")
        return EXIT_OK
    out(f"执行未完成：{plan.error or plan.state}", "error")
    return EXIT_FAILED


def _cleanup_scan_json(scan: cleanup.CleanScan) -> dict:
    return {
        "root": str(scan.root),
        "count": scan.total,
        "size": scan.total_size,
        "types": [
            {"ext": stat.ext, "label": stat.label, "count": stat.count, "size": stat.size}
            for stat in scan.types
        ],
        "skipped": [{"path": str(p), "reason": r} for p, r in scan.skipped],
    }


def _cmd_cleanup_scan(args: argparse.Namespace, out: OutFn) -> int:
    scan = cleanup.scan(args.path, recursive=args.recursive)
    if not scan.root.is_dir():
        out(f"目录不存在：{scan.root}", "error")
        return EXIT_FAILED

    if args.json:
        output.emit_json(_cleanup_scan_json(scan), out)
        return EXIT_OK

    out(f"目录    {scan.root}", "info")
    out(f"子目录  {'包含' if args.recursive else '只看这一层'}", "info")
    out("", "info")
    out(scan.summary(), "ok" if scan.total else "warn")
    if scan.types:
        out("", "info")
        rows = [
            (stat.label, str(stat.count), cleanup.format_size(stat.size))
            for stat in scan.types
        ]
        output.table(("类型", "数量", "体积"), rows, out)
    if scan.skipped:
        out("", "info")
        out(f"跳过 {len(scan.skipped)} 个（无权限 / 符号链接等）", "warn")
    return EXIT_OK


def _cmd_cleanup_delete(args: argparse.Namespace, out: OutFn) -> int:
    folder = Path(args.path).expanduser()
    problem = cleanup.root_problem(folder)
    if problem:
        out(f"{problem}：{folder}", "error")
        return EXIT_FAILED

    if args.ext and args.all_types:
        out("--ext 和 --all 只能选一个。", "error")
        return EXIT_USAGE
    exts = cleanup.split_exts(args.ext)
    if not exts and not args.all_types:
        out("必须用 --ext 指定要删的类型；确实要删全部就显式给 --all。", "error")
        out("先跑 minxi cleanup scan <目录> 看看有哪些类型。", "info")
        return EXIT_USAGE

    scan = cleanup.scan(folder, recursive=args.recursive)
    targets = (
        list(scan.files)
        if args.all_types
        else [item for item in scan.files if item.ext in exts]
    )
    known = {stat.ext for stat in scan.types}
    absent = [cleanup.ext_label(ext) for ext in exts if ext not in known]

    mode = "移到回收站" if args.trash else "永久删除"
    if not targets:
        out(f"这个目录里没有可删的文件（要删：{' 全部类型' if args.all_types else ' '.join(cleanup.ext_label(e) for e in exts)}）", "warn")
        if scan.types:
            out("现有类型：" + " ".join(stat.label for stat in scan.types), "info")
        return EXIT_OK

    total_size = sum(item.size for item in targets)
    if args.json and not args.yes:
        output.emit_json(
            {
                "root": str(scan.root),
                "mode": mode,
                "dry_run": True,
                "count": len(targets),
                "size": total_size,
                "files": [str(item.path) for item in targets],
                "missing_types": absent,
            },
            out,
        )
        return EXIT_OK

    out(f"目录    {scan.root}", "info")
    out(f"动作    {mode}（{len(targets)} 个文件，{cleanup.format_size(total_size)}）", "info")
    if absent:
        out(f"没有这些类型：{' '.join(absent)}", "warn")
    out("", "info")
    rows = [
        (str(index + 1).rjust(3), item.path.name, cleanup.format_size(item.size))
        for index, item in enumerate(targets[:20])
    ]
    output.table(("序号", "文件名", "体积"), rows, out)
    if len(targets) > 20:
        out(f"…… 其余 {len(targets) - 20} 个略", "info")

    if not args.yes:
        out("", "info")
        out(f"这是预演，没有动任何文件。确认后加 --yes 才会{mode}。", "warn")
        return EXIT_OK

    result = cleanup.delete_files(
        [item.path for item in targets], to_trash=args.trash
    )
    if args.json:
        output.emit_json(
            {
                "root": str(scan.root),
                "mode": result.mode,
                "dry_run": False,
                "done": [str(p) for p in result.done],
                "failed": [{"path": str(p), "reason": r} for p, r in result.failed],
                "freed": result.freed,
            },
            out,
        )
        return EXIT_OK if not result.failed else EXIT_FAILED

    out("", "info")
    out(result.summary(), "ok" if not result.failed else "warn")
    for path, reason in result.failed[:10]:
        out(f"  失败 {path}：{reason}", "error")
    if len(result.failed) > 10:
        out(f"  ... 其余 {len(result.failed) - 10} 个", "error")
    return EXIT_OK if not result.failed else EXIT_FAILED


def lang_name(code: str) -> str:
    return lang.label(code)


# ------------------------------------------------------------------ 动漫番剧搜索下载


def _anime_sources(raw: str) -> tuple[str, ...]:
    text = (raw or "").strip().lower()
    if not text or text == "all":
        return btsearch.PROVIDER_KEYS
    return tuple(token.strip() for token in text.split(",") if token.strip())


def _anime_engine(args_engine: str | None, cfg: config_mod.Config) -> str:
    return btclient.normalize_engine(args_engine or cfg.anime_engine)


def _anime_save_dir(args_save: str, cfg: config_mod.Config) -> Path:
    return btclient.resolve_save_dir(args_save or cfg.anime_save_dir)


def _release_json(release: btsearch.Release) -> dict:
    return {
        "provider": release.provider,
        "title": release.title,
        "page": release.page,
        "torrent": release.torrent,
        "magnet": release.magnet,
        "size": release.size_text,
        "date": release.date,
        "category": release.category,
        "publisher": release.publisher,
        "seeders": release.seeders,
        "leechers": release.leechers,
        "downloads": release.downloads,
        "source": release.source_text,
    }


def _cmd_anime_search(args: argparse.Namespace, out: OutFn) -> int:
    query = " ".join(args.query).strip()
    reports = btsearch.search(
        query, sources=_anime_sources(args.source), limit=max(1, args.limit)
    )
    hits = [hit for report in reports for hit in report.releases]

    if args.json:
        output.emit_json(
            {
                "query": query,
                "reports": [
                    {
                        "provider": report.provider,
                        "label": report.label,
                        "error": report.error,
                        "releases": [_release_json(item) for item in report.releases],
                    }
                    for report in reports
                ],
            },
            out,
        )
        return EXIT_OK if hits else EXIT_FAILED

    out(f"关键词  {query}", "info")
    out("", "info")
    offset = 0
    for report in reports:
        out(f"■ {report.summary()}", "info" if report.ok else "error")
        if report.error or not report.releases:
            continue
        rows = []
        for index, release in enumerate(report.releases):
            seeders = str(release.seeders) if release.seeders >= 0 else "—"
            rows.append(
                (
                    str(offset + index + 1),
                    _clip(release.title, 58),
                    release.size_text,
                    release.date,
                    seeders,
                    release.source_text,
                )
            )
        offset += len(report.releases)
        output.table(("序号", "标题", "大小", "日期", "做种", "下载"), rows, out)
        out("", "info")

    if not hits:
        out("没有搜到结果。换关键词试试：中文名优先；Nyaa 用原名 / 罗马音更准。", "warn")
        return EXIT_FAILED

    out(f'取第 N 条并下载：minxi anime get "{query}" --index N --yes', "info")
    return EXIT_OK


def _cli_progress(stats: bt.BtStats) -> None:
    """命令行进度：状态变化立刻打，下载中每 2 秒一行。"""
    state = stats.state
    now = time.monotonic()
    last_state = _cli_progress.__dict__.get("state")
    last_time = _cli_progress.__dict__.get("time", 0.0)
    if state != last_state:
        _cli_progress.__dict__["state"] = state
        _cli_progress.__dict__["time"] = now
        if state in (
            bt.ST_VERIFYING,
            bt.ST_CONNECTING,
            bt.ST_PAUSED,
            bt.ST_CANCELLED,
            bt.ST_FAILED,
            bt.ST_COMPLETED,
        ):
            _console_out(f"[{stats.state_label}] {stats.message}")
        return
    if state == bt.ST_DOWNLOADING and now - last_time >= 2.0:
        _cli_progress.__dict__["time"] = now
        _console_out(
            f"  {stats.percent:5.1f}%  {bt.format_size(stats.downloaded)} / {bt.format_size(stats.total)}"
            f"  {bt.format_speed(stats.speed)}  节点 {stats.peers}  剩余 {bt.format_eta(stats.eta)}"
        )


def _run_builtin_cli(
    torrent_bytes: bytes,
    *,
    title: str,
    save_dir: Path,
    cfg: config_mod.Config,
    timeout: float,
    out: OutFn,
) -> tuple[bool, dict]:
    try:
        detail = torrent_mod.parse_detail(torrent_bytes)
    except torrent_mod.TorrentError as exc:
        out(f"种子解析失败：{exc}", "error")
        return False, {"ok": False, "error": str(exc)}

    out(f"任务    {title or detail.name}", "info")
    out(f"大小    {detail.size_text} · {detail.piece_count} 块 · 端口 {cfg.bt_port}", "info")
    out(f"保存到  {bt.target_dir(detail, save_dir)}", "info")
    out("", "info")

    task_name = title or detail.name
    max_retries = max(0, int(getattr(cfg, "bt_max_retries", 2)))
    retry_base = max(0.0, float(getattr(cfg, "bt_retry_delay", 5)))
    attempts = 0
    while True:
        _cli_progress.__dict__["state"] = None
        stats = bt.BtDownloader(
            detail,
            save_dir,
            port=cfg.bt_port,
            max_peers=cfg.bt_max_peers,
            on_update=_cli_progress,
            idle_timeout=timeout if timeout and timeout > 0 else None,
        ).run()
        _cli_progress.__dict__["state"] = None

        payload = {
            "ok": stats.state == bt.ST_COMPLETED,
            "state": stats.state,
            "state_label": stats.state_label,
            "name": stats.name,
            "info_hash": stats.info_hash,
            "total": stats.total,
            "downloaded": stats.downloaded,
            "percent": round(stats.percent, 1),
            "save_dir": stats.save_dir,
            "output_dir": stats.output_dir,
            "error": stats.error,
            "message": stats.message,
            "retries": attempts,
        }
        if stats.state == bt.ST_COMPLETED:
            out(f"下载完成：{stats.name}（{bt.format_size(stats.total)}）→ {stats.output_dir}", "ok")
            return True, payload
        if stats.state == bt.ST_PAUSED:
            out("已暂停：已校验的分片已保留，下次重新运行时会先校验再续传。", "warn")
            return False, payload
        if stats.state == bt.ST_CANCELLED:
            out("已取消。", "warn")
            return False, payload

        error = stats.error or stats.message or "未知错误"
        if attempts < max_retries and not bt.is_permanent_failure(error):
            attempts += 1
            wait = retry_base * attempts
            when = f"{wait:.0f} 秒后" if wait >= 1 else "马上"
            out(
                f"下载失败：{error}；{when}自动重试（第 {attempts}/{max_retries} 次）",
                "warn",
            )
            if wait > 0:
                time.sleep(wait)
            continue

        suffix = f"（已自动重试 {attempts} 次）" if attempts else ""
        out(f"下载失败：{error}{suffix}", "error")
        if bool(getattr(cfg, "bt_notify", True)):
            out(
                f"【提醒】下载没有完成：{task_name}。\n"
                "可以在界面「动漫番剧搜索下载」页选中该任务点「继续」重试，或重新运行本命令。",
                "error",
            )
        return False, payload


def _download_release_cli(
    release: btsearch.Release,
    *,
    cfg: config_mod.Config,
    save_dir: Path,
    engine: str,
    timeout: float,
    out: OutFn,
) -> tuple[bool, dict]:
    if engine == btclient.ENGINE_BITCOMET:
        try:
            target, resolved = btclient.prepare_target(release, config_mod.app_dir())
            save_dir.mkdir(parents=True, exist_ok=True)
            exe = btclient.launch_bitcomet(cfg.bitcomet_dir, target)
        except (btsearch.SearchError, torrent_mod.TorrentError, btclient.ClientError, OSError) as exc:
            out(f"交给比特彗星失败：{exc}", "error")
            return False, {"ok": False, "engine": engine, "error": str(exc)}
        shown = target if not target.lower().startswith("magnet:") else "磁力链接"
        out(f"已交给比特彗星（{exe.name}）：{shown}", "ok")
        out(f"下载目录由 BitComet 自己的设置决定；这里记录的保存目录：{save_dir}", "info")
        return True, {
            "ok": True,
            "engine": engine,
            "target": target,
            "exe": str(exe),
            "save_dir": str(save_dir),
            "title": resolved.title,
        }

    try:
        resolved, data = btsearch.fetch_torrent(release)
    except btsearch.SearchError as exc:
        out(f"获取种子失败：{exc}", "error")
        return False, {"ok": False, "engine": engine, "error": str(exc)}
    out(f"选中    {resolved.provider_name} · {resolved.title}", "info")
    return _run_builtin_cli(
        data,
        title=resolved.title,
        save_dir=save_dir,
        cfg=cfg,
        timeout=timeout,
        out=out,
    )


def _cmd_anime_get(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    query = " ".join(args.query).strip()
    engine = _anime_engine(args.engine, cfg)
    save_dir = _anime_save_dir(args.save, cfg)

    reports = btsearch.search(
        query, sources=_anime_sources(args.source), limit=max(20, args.index)
    )
    hits = [hit for report in reports for hit in report.releases]
    if not hits:
        for report in reports:
            if report.error:
                out(f"{report.label}：{report.error}", "warn")
        out("没有搜到结果，无法下载。", "error")
        return EXIT_FAILED
    if not 1 <= args.index <= len(hits):
        out(f"--index 超出范围（1~{len(hits)}）", "error")
        return EXIT_USAGE

    release = hits[args.index - 1]
    if args.json and not args.yes:
        output.emit_json(
            {
                "preview": True,
                "engine": engine,
                "save_dir": str(save_dir),
                "release": _release_json(release),
            },
            out,
        )
        return EXIT_OK

    out(f"选中    {release.provider_name} · {release.title}", "info")
    out(f"大小    {release.size_text} · {release.date or '日期未知'} · {release.source_text}", "info")
    out(f"方式    {btclient.engine_label(engine)}", "info")
    out(f"保存到  {save_dir}", "info")

    if not args.yes:
        out("", "info")
        out("这是预演：确认后加 --yes 才会下载。", "info")
        return EXIT_OK

    ok, payload = _download_release_cli(
        release, cfg=cfg, save_dir=save_dir, engine=engine, timeout=args.timeout, out=out
    )
    if args.json:
        output.emit_json({**payload, "release": _release_json(release)}, out)
    return EXIT_OK if ok else EXIT_FAILED


def _cmd_anime_add(args: argparse.Namespace, out: OutFn) -> int:
    cfg = config_mod.Config.load()
    engine = _anime_engine(args.engine, cfg)
    save_dir = _anime_save_dir(args.save, cfg)
    target = args.target.strip()
    lowered = target.lower()
    out(f"方式    {btclient.engine_label(engine)}", "info")
    out(f"保存到  {save_dir}", "info")

    if lowered.startswith("magnet:"):
        if engine != btclient.ENGINE_BITCOMET:
            out(
                "这是磁力链接：内置下载器需要 .torrent 种子文件，无法直接处理磁力。"
                "可以在设置里把下载方式改成比特彗星，或用 --engine bitcomet 重试。",
                "error",
            )
            return EXIT_FAILED
        if not args.yes:
            out("这是预演：确认后加 --yes 才会交给比特彗星。", "info")
            return EXIT_OK
        try:
            save_dir.mkdir(parents=True, exist_ok=True)
            exe = btclient.launch_bitcomet(cfg.bitcomet_dir, target)
        except (btclient.ClientError, OSError) as exc:
            out(f"交给比特彗星失败：{exc}", "error")
            return EXIT_FAILED
        out(f"已交给比特彗星（{exe.name}）：磁力链接", "ok")
        if args.json:
            output.emit_json({"ok": True, "engine": engine, "target": target, "exe": str(exe)}, out)
        return EXIT_OK

    if lowered.startswith(("http://", "https://")):
        if not args.yes:
            out("这是预演：确认后加 --yes 才会下载种子并开始。", "info")
            return EXIT_OK
        try:
            data = subsearch._http_get(target, timeout=30)
        except subsearch.SearchError as exc:
            out(f"下载种子失败：{exc}", "error")
            return EXIT_FAILED
    else:
        path = Path(target).expanduser()
        if not path.is_file():
            out(f"找不到种子文件：{path}", "error")
            return EXIT_FAILED
        if not args.yes:
            if engine == btclient.ENGINE_BUILTIN:
                try:
                    detail = torrent_mod.read_detail(path)
                    out(f"种子    {detail.name} · {detail.size_text} · {detail.piece_count} 块", "info")
                except torrent_mod.TorrentError as exc:
                    out(f"种子解析失败：{exc}", "error")
                    return EXIT_FAILED
            out("", "info")
            out("这是预演：确认后加 --yes 才会开始。", "info")
            return EXIT_OK
        if engine == btclient.ENGINE_BITCOMET:
            try:
                save_dir.mkdir(parents=True, exist_ok=True)
                exe = btclient.launch_bitcomet(cfg.bitcomet_dir, path.resolve())
            except (btclient.ClientError, OSError) as exc:
                out(f"交给比特彗星失败：{exc}", "error")
                return EXIT_FAILED
            out(f"已交给比特彗星（{exe.name}）：{path.name}", "ok")
            if args.json:
                output.emit_json(
                    {"ok": True, "engine": engine, "target": str(path.resolve()), "exe": str(exe)},
                    out,
                )
            return EXIT_OK
        try:
            data = path.read_bytes()
        except OSError as exc:
            out(f"读取种子失败：{exc}", "error")
            return EXIT_FAILED

    if engine == btclient.ENGINE_BITCOMET:
        try:
            cached = btclient.cache_torrent_bytes(data, config_mod.app_dir())
            save_dir.mkdir(parents=True, exist_ok=True)
            exe = btclient.launch_bitcomet(cfg.bitcomet_dir, cached)
        except (torrent_mod.TorrentError, btclient.ClientError, OSError) as exc:
            out(f"交给比特彗星失败：{exc}", "error")
            return EXIT_FAILED
        out(f"已交给比特彗星（{exe.name}）：{cached.name}", "ok")
        if args.json:
            output.emit_json({"ok": True, "engine": engine, "target": str(cached), "exe": str(exe)}, out)
        return EXIT_OK

    ok, payload = _run_builtin_cli(
        data,
        title=args.title,
        save_dir=save_dir,
        cfg=cfg,
        timeout=args.timeout,
        out=out,
    )
    if args.json:
        output.emit_json(payload, out)
    return EXIT_OK if ok else EXIT_FAILED


def _cmd_journal(out: OutFn) -> int:
    journals = journal_mod.list_journals(20)
    if not journals:
        out("还没有执行记录", "info")
        return EXIT_OK
    rows = [
        (
            j.id,
            str(len(j.items)),
            execute.MODE_LABELS.get(getattr(j, "mode", "move"), "移动"),
            j.state,
            j.root,
        )
        for j in journals
    ]
    output.table(("时间", "项数", "方式", "状态", "目录"), rows, out)
    return EXIT_OK


def run(argv: list[str], out: OutFn | None = None) -> int:
    """执行一条命令行。GUI 终端面板直接调用这个函数。"""
    out = out or _console_out
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        return _cmd_doctor(out)

    if args.command == "ui":
        from ..gui.main_window import run_gui

        return run_gui([])

    if args.command == "rename":
        verb = getattr(args, "verb", None)
        if verb == "scan":
            return _cmd_rename_scan(args, out)
        if verb == "match":
            return _cmd_rename_match(args, out)
        if verb == "undo":
            return _cmd_undo(args, out)
        if verb == "journal":
            return _cmd_journal(out)
        if verb == "plan":
            out("rename plan 属于 M1 里程碑，当前未实现。", "warn")
            out("可先用：minxi rename match <字幕目录> --video-dir <视频目录>", "info")
            return EXIT_FAILED
        parser.parse_args(["rename", "--help"])
        return EXIT_USAGE

    if args.command == "split":
        verb = getattr(args, "verb", None)
        if verb == "scan":
            return _cmd_split_scan(args, out)
        if verb == "run":
            return _cmd_split_run(args, out)
        parser.parse_args(["split", "--help"])
        return EXIT_USAGE

    if args.command == "cleanup":
        verb = getattr(args, "verb", None)
        if verb == "scan":
            return _cmd_cleanup_scan(args, out)
        if verb == "delete":
            return _cmd_cleanup_delete(args, out)
        parser.parse_args(["cleanup", "--help"])
        return EXIT_USAGE

    if args.command == "ainame":
        verb = getattr(args, "verb", None)
        if verb == "plan":
            return _cmd_ainame(args, out, apply=False)
        if verb == "run":
            return _cmd_ainame(args, out, apply=True)
        parser.parse_args(["ainame", "--help"])
        return EXIT_USAGE

    if args.command == "subcheck":
        verb = getattr(args, "verb", None)
        if verb == "scan":
            return _cmd_subcheck_scan(args, out)
        if verb == "search":
            return _cmd_subcheck_search(args, out)
        if verb == "grab":
            return _cmd_subcheck_grab(args, out)
        parser.parse_args(["subcheck", "--help"])
        return EXIT_USAGE

    if args.command == "anime":
        verb = getattr(args, "verb", None)
        if verb == "search":
            return _cmd_anime_search(args, out)
        if verb == "get":
            return _cmd_anime_get(args, out)
        if verb == "add":
            return _cmd_anime_add(args, out)
        parser.parse_args(["anime", "--help"])
        return EXIT_USAGE

    parser.print_help()
    return EXIT_USAGE


def main(argv: list[str] | None = None) -> int:
    return run(list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
