"""字幕文件 ↔ 本地视频的 AI 配对。

和 ``match.py`` 的确定性规则不同，这里不靠集号正则去猜配对，而是把
解压出来的每个字幕文件名和本地视频文件名一起交给大模型，让它理解
「这是哪部作品、哪一季、哪一集」的关系；规则解析只用于**否决**明显
不可信的配对，绝不用于凑配对。

「保证不错匹配」靠四层：

1. 提示词要求宁缺毋滥，并明确列出不能混配的情况（续作、外传、迷你动画、
   剧场版、不同作品）。
2. 第一轮只接受模型自己标成 ``confidence = high`` 的配对；中/低置信、
   给同一字幕多个候选的一律丢弃。
3. 第二轮把候选配对再交给模型做「挑刺复核」，只有明确 ``keep`` 的才留下；
   漏答、格式异常按不通过处理（fail closed）。
4. 本地硬性校验：解析出的明确集号不一致、同类型对应不上、同一视频收到
   不同集号的字幕，整组丢弃。校验只当安全网，不会产生新配对。

任何一轮调用失败都直接报错并保持「一个字幕都不写」，绝不悄悄回退到
规则配对——那正是此前把《Steins;Gate》字幕挂到《Steins;Gate 0》上的原因。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from . import llm, match, media

# 提示词或校验规则一改就让旧缓存失效
PROMPT_VERSION = "3"

# 同一个视频最多接受几份字幕（简繁日英等多语言版本，留一点余量）
MAX_PER_VIDEO = 6

# 集号解析置信度低于这个值时不拿来做否决，避免误伤标题里的数字
_VETO_CONFIDENCE = 0.6

PAIR_NAMESPACE = f"submatch-pair-{PROMPT_VERSION}"
VERIFY_NAMESPACE = f"submatch-verify-{PROMPT_VERSION}"

PAIR_PROMPT = """你是一位极其严谨的动画字幕与视频文件配对审核员。你要判断一批从字幕包解压出来的字幕文件，分别对应本地哪一个视频文件。

最高原则：**宁可不配，也绝对不能错配。** 只有高度确定时才输出配对；任何犹豫、猜测、信息不足的情况都必须放进 unmatched。

每一条配对必须同时满足下面两条：

【一、作品身份一致】
字幕和视频必须属于同一部作品、同一季（或同一部剧场版）。
- 同一作品的不同译名/写法算同一部：中文名、日文名、英文名、罗马音、简称都视为同一部。
  例如「凉宫春日的忧郁」「涼宮ハルヒの憂鬱」「The Melancholy of Haruhi Suzumiya」是同一部；
  「命运石之门」与「Steins;Gate」是同一部。
- 以下情况一律不是同一部，禁止配对（即使集号相同、标题有相同词）：
  · 正传与续作 / 前传 / 外传 / 衍生作：例如 Steins;Gate ≠ Steins;Gate 0；某番 第二季 ≠ 某番 第一季；某番 ≠ 某番 续作。
  · 正片与迷你动画 / Q 版 / 泡面番：例如 Suzumiya Haruhi no Yuuutsu ≠ Suzumiya Haruhi-chan no Yuuutsu、Nyoron Churuya san、小凉宫春日的忧郁。
  · TV 正片与剧场版 / 总集篇 / OVA / SP / 特典：例如 TV 正片 ≠ 涼宮ハルヒの消失 剧场版；不要把剧场版字幕配到正片某一集。
  · 完全不同的作品（哪怕都叫第 1 集）。
- 本地视频可能包含同一系列的多部作品（不同季 / 续作 / 剧场版各放在不同子目录，路径会一并提供）。
  必须用视频文件名或子目录里的作品标记判断它属于哪一部，只配给作品身份和季数都一致的那一组；
  绝不能因为集号相同就把字幕配到另一季 / 续作 / 剧场版 / 别的作品上。
  例如字幕是「Steins;Gate 第一季」，视频里有 `Steins;Gate S1/` 与 `Steins;Gate 0/` 两组，
  只能配给 `Steins;Gate S1/` 的同集，不能配给 `Steins;Gate 0/`；找不到同季视频就放进 unmatched。

【二、同一集 / 同一部】
- 集号可能写成：第01話、第01话、第01集、第一话、第十二話、[01]、(01)、EP01、E01、S01E01、" - 01"、#01、01.ass、01_标题.ass 等。
  中文数字要换算成阿拉伯数字（第一话=1、第十二话=12）；集号也可能写在上级目录名里，目录路径会一并提供。
- 注意区分「字幕包内文件序号」和「TV 集号」：开头的 01_、14_ 可能只是字幕包自己的排序，不等于 TV 集号。
  如果文件名里另有明确的集号标记（如「TV 19」「第19话」）与开头序号不一致，或同一套字幕里出现序号跳变/压缩
  （例如 12 号文件标 TV 12、13 号文件标 TV 19、后面又从 14 号继续），说明这套字幕经过重排或合并，
  不能再用开头序号直接对应视频集号。这时只有能从标题文字、明确集号标记或可靠常识明确确认真实集号的才配，
  无法确认的一律放进 unmatched，绝不能按开头序号顺延。
- 字幕写第 N 集，就只能配视频里的第 N 集，不能按列表顺序猜。
- 若字幕与视频的编号体系明显对不上（例如字幕是 13-24 连续编号而视频只有 01-12，或分季编号不同），不要按顺序或偏移硬凑，放进 unmatched。
- 无集号的剧场版 / 单部电影：作品身份一致，且视频列表里该作品相关视频只有一部、能明确对应时才配；系列多部电影、信息不足时不配。
- 字幕属于 SP / OVA / NCOP / NCED / PV / CM / Menu / 副音轨 / 特典 / 其他作品，而视频列表里没有同作品同类型的对应文件时，放进 unmatched，不要因为数字相同就配到正片某一集。

【三、多语言与唯一性】
- 一份字幕只能配一个视频；不能把同一份字幕同时配给多个视频。
- 同一集视频可以同时对应多份不同语言（简 / 繁 / 日 / 英）的字幕，这些都应配到同一个视频。
- 同一个视频不能接收两集不同正片的字幕。

【四、置信度】
- confidence 只能是 "high" / "medium" / "low"。
- 只有文件名里的作品身份和集号都有明确证据、你确定无疑时才标 "high"。
- 有任何不确定一律标 "medium" 或 "low"；程序会丢弃非 high 的配对，所以拿不准的直接写进 unmatched 更清楚。
- 每条配对都要给出简短 reason，引用字幕与视频两边对应的作品、季、集号证据。

只输出一个 JSON 对象，不要 markdown 代码块，不要额外解释。格式：
{"pairs":[{"sub":1,"video":3,"confidence":"high","reason":"同作品第1集，简体字幕"}],"unmatched":[{"sub":2,"reason":"不同作品：Steins;Gate 0 不是 Steins;Gate"}]}
下标从 1 开始，对应下面两个列表的序号。"""

VERIFY_PROMPT = """你是字幕配对结果的严格复核员。上游给出了若干「字幕 → 视频」候选配对，你要逐条复核，找出其中可能错配的条目。

对每一条候选，只根据两边文件名判断：它们是否**确定无疑**属于同一部作品、同一季（或同一部剧场版），并且是同一集（或明确对应的同一部电影）？

复核标准：
- 同一作品的不同译名（中文 / 日文 / 英文 / 罗马音）可以算同一部。
- 正传与续作 / 前传 / 外传 / 衍生作、正片与迷你动画 / Q 版 / OVA / SP / 剧场版 / 总集篇、不同作品，都不算同一部，必须 reject。
- 同一系列的多部作品分目录存放时（如 `Steins;Gate S1/` 与 `Steins;Gate 0/`），核对字幕与候选视频所在目录 / 文件名标示的是同一季、同一部；
  只是同系列但不是同一季 / 同一部（正传 vs 续作 vs 剧场版）的，必须 reject。
- 集号必须能明确对应；编号体系对不上、需要靠猜顺序或偏移才能成立的，必须 reject。
- 检查编号体系是否自洽：如果候选中出现「按字幕顺序，前一条配到视频第 19 集、后一条却配到视频第 14 集」这种倒退，
  或字幕包内开头序号与文件名里明确写出的 TV 集号对不上（例如 13 号标 TV 19、14 号却配视频 14），
  说明这套字幕经过重排/压缩，凡是靠序号顺延推断出来的候选都必须 reject。
- 字幕属于 SP / OVA / NCOP / NCED / PV / CM / Menu / 特典等，但候选视频是正片某一集的，必须 reject（除非有明确证据不是）。
- 只要有一项证据对不上，或者你有一丝犹豫，就判 "reject"。
- 只有完全确定、找不到任何疑点，才判 "keep"。宁缺毋滥，错配比漏配严重得多。

只输出一个 JSON 对象，不要 markdown 代码块，不要解释：
{"results":[{"id":1,"verdict":"keep","reason":"..."},{"id":2,"verdict":"reject","reason":"..."}]}
id 是候选编号；verdict 只能是 "keep" 或 "reject"；必须对每一条候选都给出结果。"""


def _display_path(path: Path, base: Path | None) -> str:
    """给模型看的字幕路径：尽量保留套内相对路径（目录名常带季/集信息）。"""
    if base is not None:
        try:
            return path.relative_to(base).as_posix()
        except ValueError:
            pass
    return path.name


def _video_names(paths: list[Path]) -> list[str]:
    """给模型看的视频名：多个子目录并存时带上相对目录，季/续作信息不丢。

    普通作品（视频都在同一目录）就是文件名；合集目录里 ``Steins;Gate S1/...``
    与 ``Steins;Gate 0/...`` 会保留各自的目录前缀，方便模型区分是哪一部。
    """
    if len(paths) <= 1:
        return [path.name for path in paths]
    parents = {str(path.parent) for path in paths}
    if len(parents) <= 1:
        return [path.name for path in paths]
    try:
        common = Path(os.path.commonpath(sorted(parents)))
    except (ValueError, OSError):
        return [path.name for path in paths]
    names: list[str] = []
    for path in paths:
        try:
            names.append(path.relative_to(common).as_posix() or path.name)
        except ValueError:
            names.append(path.name)
    return names


def _pair_user_prompt(
    sub_names: list[str],
    video_names: list[str],
    *,
    work_title: str,
    pack_title: str,
    set_label: str,
) -> str:
    lines: list[str] = []
    if work_title:
        lines.append(f"本次目标作品：{work_title}")
    if pack_title:
        lines.append(f"字幕包标题（仅供参考，包内可能混有多部作品/特典）：{pack_title}")
    if set_label:
        lines.append(f"字幕套名称：{set_label}")
    lines.append("")
    lines.append(f"字幕文件（共 {len(sub_names)} 个）：")
    lines.extend(f"{i + 1}. {name}" for i, name in enumerate(sub_names))
    lines.append("")
    lines.append(f"本地视频文件（共 {len(video_names)} 个）：")
    lines.extend(f"{i + 1}. {name}" for i, name in enumerate(video_names))
    return "\n".join(lines)


def _verify_user_prompt(
    proposals: list[tuple[int, int, str]],
    sub_names: list[str],
    video_names: list[str],
    *,
    work_title: str,
    pack_title: str,
) -> str:
    lines: list[str] = []
    if work_title:
        lines.append(f"本次目标作品：{work_title}")
    if pack_title:
        lines.append(f"字幕包标题（仅供参考）：{pack_title}")
    lines.append("")
    lines.append("候选配对：")
    for index, (sub_idx, video_idx, reason) in enumerate(proposals, 1):
        lines.append(f"{index}. 字幕：{sub_names[sub_idx]}  →  视频：{video_names[video_idx]}")
        if reason:
            lines.append(f"   上游理由：{reason}")
    return "\n".join(lines)


def _normalize_unmatched(raw: object) -> dict[int, str]:
    out: dict[int, str] = {}
    if not isinstance(raw, list):
        return out
    for item in raw:
        reason = "AI 判定不确定或不属于这批视频"
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            idx = item - 1
        elif isinstance(item, dict):
            try:
                idx = int(item.get("sub")) - 1
            except (TypeError, ValueError):
                continue
            reason = str(item.get("reason") or reason).strip() or reason
        else:
            continue
        if idx >= 0:
            out.setdefault(idx, reason)
    return out


def _collect_proposals(
    data: dict,
    sub_count: int,
    video_count: int,
) -> tuple[list[tuple[int, int, str]], dict[int, str]]:
    """解析第一轮输出。只留下 well-formed 且 confidence=high 的唯一候选。"""
    rejections: dict[int, str] = {}
    raw = data.get("pairs", [])
    if not isinstance(raw, list):
        raise llm.LlmError("模型返回的 pairs 不是列表")

    by_sub: dict[int, list[tuple[int, str, str]]] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            sub_idx = int(item["sub"]) - 1
            video_idx = int(item["video"]) - 1
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= sub_idx < sub_count) or not (0 <= video_idx < video_count):
            continue  # 越界下标直接丢弃
        confidence = str(item.get("confidence") or "").strip().lower()
        reason = str(item.get("reason") or "").strip()
        by_sub.setdefault(sub_idx, []).append((video_idx, confidence, reason))

    proposals: list[tuple[int, int, str]] = []
    for sub_idx in sorted(by_sub):
        answers = by_sub[sub_idx]
        if len({video for video, _conf, _reason in answers}) > 1:
            rejections[sub_idx] = "AI 给出多个候选视频，无法确定，不做配对"
            continue
        video_idx, confidence, reason = answers[0]
        if confidence != "high":
            label = confidence or "未标注"
            rejections[sub_idx] = f"AI 置信度不足（{label}），不做配对"
            continue
        proposals.append((sub_idx, video_idx, reason))

    # 模型乱配时别把几十条字幕全压在一个视频上：整组丢弃
    counts: dict[int, int] = {}
    for _sub_idx, video_idx, _reason in proposals:
        counts[video_idx] = counts.get(video_idx, 0) + 1
    over = {video for video, count in counts.items() if count > MAX_PER_VIDEO}
    allowed: list[tuple[int, int, str]] = []
    for sub_idx, video_idx, reason in proposals:
        if video_idx in over:
            rejections[sub_idx] = "同一视频候选字幕过多，无法确认，全部不写入"
            continue
        allowed.append((sub_idx, video_idx, reason))
    return allowed, rejections


def _verify(
    cfg: llm.LlmConfig,
    proposals: list[tuple[int, int, str]],
    sub_names: list[str],
    video_names: list[str],
    *,
    work_title: str,
    pack_title: str,
    use_cache: bool,
) -> tuple[list[tuple[int, int, str]], dict[int, str], bool]:
    """第二轮挑刺复核。漏答 / 异常结论一律按不通过处理。"""
    if not proposals:
        return [], {}, False

    user_prompt = _verify_user_prompt(
        proposals, sub_names, video_names, work_title=work_title, pack_title=pack_title
    )
    data, cached = llm.request_json(
        cfg, VERIFY_PROMPT, user_prompt, namespace=VERIFY_NAMESPACE, use_cache=use_cache
    )
    results = data.get("results")
    if not isinstance(results, list):
        raise llm.LlmError("模型复核返回缺少 results 列表")

    verdicts: dict[int, tuple[str, str]] = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("id")) - 1
        except (TypeError, ValueError):
            continue
        if not (0 <= idx < len(proposals)) or idx in verdicts:
            continue
        verdict = str(item.get("verdict") or "").strip().lower()
        reason = str(item.get("reason") or "").strip()
        verdicts[idx] = (verdict, reason)

    kept: list[tuple[int, int, str]] = []
    rejected: dict[int, str] = {}
    for idx, proposal in enumerate(proposals):
        verdict, reason = verdicts.get(idx, ("", ""))
        if verdict == "keep":
            kept.append(proposal)
        elif verdict == "reject":
            message = "AI 复核未通过"
            rejected[proposal[0]] = f"{message}：{reason}" if reason else message
        else:
            rejected[proposal[0]] = "AI 复核未给出明确结论，按未通过处理"
    return kept, rejected, cached


def _kind_veto(sub: media.MediaInfo, video: media.MediaInfo) -> str:
    """类型安全网：只否决明确不能混配的组合，不对普通命名下结论。"""
    sub_family, video_family = media.kind_family(sub.kind), media.kind_family(video.kind)
    if sub_family == video_family:
        return ""
    if sub.kind in media.NO_CROSS_KIND or video.kind in media.NO_CROSS_KIND:
        return f"类型不一致：字幕是{sub.kind_label}，视频是{video.kind_label}"
    if sub.kind != media.KIND_NORMAL and video.kind != media.KIND_NORMAL:
        return f"类型不一致：字幕是{sub.kind_label}，视频是{video.kind_label}"
    return ""


def _veto_reason(sub: media.MediaInfo, video: media.MediaInfo) -> str:
    reason = _kind_veto(sub, video)
    if reason:
        return reason
    if media.kind_family(sub.kind) != media.kind_family(video.kind):
        return ""
    if (
        sub.episode is not None
        and video.episode is not None
        and sub.confidence >= _VETO_CONFIDENCE
        and video.confidence >= _VETO_CONFIDENCE
        and sub.episode != video.episode
    ):
        return f"集号不一致：字幕第 {sub.episode:02d} 集，视频第 {video.episode:02d} 集"
    return ""


# 字幕包开头的排序序号：`14_涼宮春日的嘆息 I.ass`、`01.x.ass`
_LEADING_ORDER = re.compile(r"^\s*(\d{1,3})(?:v\d)?\s*[_.\-\s]")


def _leading_order(path: Path) -> int | None:
    found = _LEADING_ORDER.match(path.stem)
    return int(found.group(1)) if found else None


def _apply_sequence_check(
    accepted: list[tuple[int, int, str]],
    sub_paths: list[Path],
    sub_infos: list[media.MediaInfo],
    video_infos: list[media.MediaInfo],
    rejected: dict[int, str],
) -> None:
    """顺序一致性安全网：字幕序号与视频集号不能倒退。

    典型陷阱：字幕包把 8 集「漫无止境的八月」压成 2 个文件，包内序号 14 其实是
    TV 第 20 集。模型若只按开头序号把 14→14、15→15 配下去，会和前一条
    13→19 形成倒退；这种靠顺延猜出来的配对整段否决，宁可少补。
    """
    ordered: list[tuple[int, int, int]] = []  # (字幕序号, 视频集号, 字幕下标)
    for sub_idx, video_idx, _reason in accepted:
        sub_info, video_info = sub_infos[sub_idx], video_infos[video_idx]
        if sub_info.kind != media.KIND_NORMAL or video_info.kind != media.KIND_NORMAL:
            continue
        if video_info.episode is None or video_info.confidence < _VETO_CONFIDENCE:
            continue
        order = _leading_order(sub_paths[sub_idx])
        if order is None:
            continue
        ordered.append((order, video_info.episode, sub_idx))
    if not ordered:
        return

    ordered.sort()
    per_order: dict[int, set[int]] = {}
    for order, episode, _sub_idx in ordered:
        per_order.setdefault(order, set()).add(episode)
    for order, episodes in per_order.items():
        if len(episodes) <= 1:
            continue
        for item_order, _episode, sub_idx in ordered:
            if item_order == order:
                rejected[sub_idx] = (
                    "同一字幕序号对应了多个视频集号，无法确定，不写入"
                )

    highest: int | None = None
    for _order, episode, sub_idx in ordered:
        if sub_idx in rejected:
            continue
        if highest is not None and episode < highest:
            rejected[sub_idx] = (
                "字幕序号与视频集号顺序不一致（疑似编号体系被重排/压缩），不写入"
            )
            continue
        highest = episode if highest is None else max(highest, episode)


def match_subtitles(
    subs: list[Path],
    videos: list[Path],
    cfg: llm.LlmConfig,
    *,
    work_title: str = "",
    pack_title: str = "",
    set_label: str = "",
    sub_base: Path | None = None,
    use_cache: bool = True,
) -> tuple[match.MatchResult, bool]:
    """用大模型把字幕逐一对应到本地视频。

    返回 ``(MatchResult, 是否命中缓存)``。只有通过两轮模型判断与本地安全
    校验的配对才会出现在 ``pairs`` 里；其余都在 ``unmatched`` 并带原因。
    """
    sub_paths = list(subs)
    video_paths = list(videos)
    result = match.MatchResult()
    if not sub_paths:
        return result, False
    if not video_paths:
        result.unmatched = [(path, "没有可供配对的本地视频") for path in sub_paths]
        return result, False
    if not cfg.ready:
        raise llm.LlmError(
            "尚未配置 AI 服务，请先到「设置 → 在线 AI 服务」填写接口地址、模型与 API Key。"
        )

    sub_names = [_display_path(path, sub_base) for path in sub_paths]
    video_names = _video_names(video_paths)

    data, pair_cached = llm.request_json(
        cfg,
        PAIR_PROMPT,
        _pair_user_prompt(
            sub_names,
            video_names,
            work_title=work_title,
            pack_title=pack_title,
            set_label=set_label,
        ),
        namespace=PAIR_NAMESPACE,
        use_cache=use_cache,
    )
    model_unmatched = _normalize_unmatched(data.get("unmatched"))
    proposals, rejected = _collect_proposals(data, len(sub_paths), len(video_paths))

    kept, verify_rejected, verify_cached = _verify(
        cfg,
        proposals,
        sub_names,
        video_names,
        work_title=work_title,
        pack_title=pack_title,
        use_cache=use_cache,
    )
    rejected.update(verify_rejected)

    sub_infos = [media.parse(path) for path in sub_paths]
    video_infos = [media.parse(path) for path in video_paths]

    accepted: list[tuple[int, int, str]] = []
    for sub_idx, video_idx, reason in kept:
        veto = _veto_reason(sub_infos[sub_idx], video_infos[video_idx])
        if veto:
            rejected[sub_idx] = f"AI 配对未通过校验：{veto}"
            continue
        label = "AI 高置信配对"
        accepted.append((sub_idx, video_idx, f"{label}：{reason}" if reason else label))

    # 同一个视频收到多份「解析得出不同集号」的字幕：模型内部自相矛盾，整组丢弃
    by_video: dict[int, list[int]] = {}
    for sub_idx, video_idx, _reason in accepted:
        by_video.setdefault(video_idx, []).append(sub_idx)
    conflicting_videos: dict[int, list[int]] = {}
    for video_idx, sub_indexes in by_video.items():
        episodes = {
            sub_infos[idx].episode
            for idx in sub_indexes
            if sub_infos[idx].episode is not None
            and sub_infos[idx].confidence >= _VETO_CONFIDENCE
        }
        if len(episodes) > 1:
            conflicting_videos[video_idx] = sorted(episodes)

    final_pairs: list[tuple[int, int, str]] = []
    for sub_idx, video_idx, reason in accepted:
        if video_idx in conflicting_videos:
            listing = "、".join(f"{ep:02d}" for ep in conflicting_videos[video_idx])
            rejected[sub_idx] = (
                f"同一视频收到多个不同集号（{listing}）的字幕，无法确定，均不写入"
            )
            continue
        final_pairs.append((sub_idx, video_idx, reason))

    _apply_sequence_check(final_pairs, sub_paths, sub_infos, video_infos, rejected)
    final_pairs = [
        (sub_idx, video_idx, reason)
        for sub_idx, video_idx, reason in final_pairs
        if sub_idx not in rejected
    ]

    used_names: set[str] = set()
    matched_subs: set[int] = set()
    matched_videos: set[int] = set()
    for sub_idx, video_idx, reason in sorted(final_pairs):
        sub_info = sub_infos[sub_idx]
        video_info = video_infos[video_idx]
        target = match.target_name(
            video_paths[video_idx], sub_paths[sub_idx], sub_info.lang, used_names
        )
        result.pairs.append(
            match.Pair(
                sub=sub_info,
                video=video_info,
                target=target,
                score=1.0,
                reason=reason,
                by_llm=True,
            )
        )
        matched_subs.add(sub_idx)
        matched_videos.add(video_idx)

    result.unmatched = [
        (
            path,
            rejected.get(idx)
            or model_unmatched.get(idx)
            or "AI 未确认配对（宁缺毋滥）",
        )
        for idx, path in enumerate(sub_paths)
        if idx not in matched_subs
    ]
    result.unused_videos = [
        info for idx, info in enumerate(video_infos) if idx not in matched_videos
    ]

    verified = bool(proposals)
    cached = pair_cached and (not verified or verify_cached)
    return result, cached
