"""命令行入口：参数解析与命令分发。

约定：
  * 任何写盘操作都必须显式给 --yes（M2 起生效），默认只做 dry-run。
  * --json 输出机器可读结构，供图形界面或脚本消费。
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from typing import Callable

from .. import __version__
from ..core import config as config_mod
from ..core import execute, fs, journal as journal_mod, lang, llm, logfile, pipeline, split
from ..core import subcheck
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
        description="minxi_tool —— 个人日常工具箱（命令行调试入口）",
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
    match.add_argument("--ext", default=None, help="字幕扩展名")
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
    sub_exts = fs.normalize_exts(args.ext)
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
        evidence = pipeline.subdir_evidence(run.sub_root, sub_exts[0])
        if evidence:
            out(f"{evidence}，加 -r 递归扫描", "warn")
        return EXIT_FAILED
    if not run.videos:
        out(f"视频目录里没有 {', '.join(video_exts)} 文件", "error")
        evidence = pipeline.subdir_evidence(run.video_root, video_exts[0])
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
        evidence = pipeline.subdir_evidence(report.root, video_exts[0])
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


def lang_name(code: str) -> str:
    return lang.label(code)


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

    if args.command == "subcheck":
        verb = getattr(args, "verb", None)
        if verb == "scan":
            return _cmd_subcheck_scan(args, out)
        parser.parse_args(["subcheck", "--help"])
        return EXIT_USAGE

    parser.print_help()
    return EXIT_USAGE


def main(argv: list[str] | None = None) -> int:
    return run(list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
