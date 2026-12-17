"""确定性配对：把字幕文件对应到视频文件。

只做「有把握」的部分：集号相同、类型合理。跨类型（如迷你动画配正片）、
缺集号、一号多义这些情况不猜，留给大模型或人工决定。
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from pathlib import Path

from . import media

CROSS_KIND = "跨类型"


@dataclass
class Pair:
    sub: media.MediaInfo
    video: media.MediaInfo
    target: Path
    score: float
    reason: str
    by_llm: bool = False


@dataclass
class MatchResult:
    pairs: list[Pair] = field(default_factory=list)
    unmatched: list[tuple[Path, str]] = field(default_factory=list)
    unused_videos: list[media.MediaInfo] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.pairs) and not self.conflicts


def _title_score(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()


def _pick(candidates: list[media.MediaInfo], sub: media.MediaInfo) -> media.MediaInfo | None:
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    # 多个候选时，先按标题相似度，再按解析置信度
    return max(candidates, key=lambda v: (_title_score(v.title, sub.title), v.confidence))


def target_name(video: Path, sub: Path, lang: str | None, used: set[str]) -> Path:
    """目标名 = 视频名 + 语言标签 + 原字幕扩展名，播放器靠这个自动挂载。"""
    base = video.stem
    suffix = sub.suffix
    candidates: list[str] = []
    if lang:
        candidates.append(f"{base}.{lang}{suffix}")
    candidates.append(f"{base}{suffix}")
    candidates.append(f"{base}.sub{suffix}")

    for name in candidates:
        if name.lower() not in used:
            used.add(name.lower())
            return video.with_name(name)

    index = 2
    while True:
        name = f"{base}.{lang or 'sub'}.{index}{suffix}"
        if name.lower() not in used:
            used.add(name.lower())
            return video.with_name(name)
        index += 1


def match(
    subs: list[Path],
    videos: list[Path],
    policy: str = "auto",
) -> MatchResult:
    """policy: auto 同类型优先、必要时跨类型；strict 同类型才配；number 只看集号。"""
    result = MatchResult()
    sub_infos = [media.parse(p) for p in subs]
    video_infos = [media.parse(p) for p in videos]

    by_episode: dict[int, list[media.MediaInfo]] = {}
    for info in video_infos:
        if info.episode is not None:
            by_episode.setdefault(info.episode, []).append(info)

    used_names: set[str] = set()
    used_videos: dict[str, int] = {}

    for info in sub_infos:
        chosen: media.MediaInfo | None = None
        reason = ""
        score = 1.0
        if info.episode is None:
            # 剧场版 / 没有集号的视频（如单部电影）：同类型且同样没有集号的视频是候选，
            # 只有一个时直接配；有多个（系列剧场版）时按标题相似度挑最接近的那一部。
            bare = [
                video
                for video in video_infos
                if video.episode is None
                and media.kind_family(video.kind) == media.kind_family(info.kind)
            ]
            if len(bare) == 1:
                chosen = bare[0]
                reason = "无集号，同类型唯一视频"
                score = 0.9
            elif len(bare) > 1:
                ranked = sorted(
                    bare,
                    key=lambda video: (
                        _title_score(video.title, info.title),
                        video.confidence,
                    ),
                    reverse=True,
                )
                best = _title_score(ranked[0].title, info.title)
                runner_up = _title_score(ranked[1].title, info.title)
                if info.title and ranked[0].title and best >= 0.6 and best > runner_up:
                    chosen = ranked[0]
                    reason = f"无集号，标题相似（{best:.2f}）"
                    score = max(0.6, best)
            if chosen is None:
                result.unmatched.append((info.path, "无法从文件名识别集号"))
                continue
        else:
            candidates = by_episode.get(info.episode, [])
            if not candidates:
                result.unmatched.append(
                    (info.path, f"没有第 {info.episode:02d} 集对应的视频")
                )
                continue

            same_kind = [v for v in candidates if v.kind == info.kind]
            if not same_kind:
                # OVA 与 SP 是同一类东西，只是各家写法不同：视频叫 [OVA]、字幕叫 [SP01]
                # 很常见。同类型优先，退一步再按大类配，免得拆细类型后反而配不上。
                family = media.kind_family(info.kind)
                if family != info.kind:
                    same_kind = [
                        v for v in candidates if media.kind_family(v.kind) == family
                    ]

            if same_kind:
                chosen = _pick(same_kind, info)
                reason = f"集号一致（{info.kind_label}）"
            elif policy == "strict":
                result.unmatched.append(
                    (info.path, f"类型不同：字幕是{info.kind_label}，视频里没有同类型第 {info.episode:02d} 集")
                )
                continue
            elif info.kind in media.NO_CROSS_KIND:
                # CM01 的 1 和正片第 1 集只是数字撞了，不是同一集
                result.unmatched.append(
                    (info.path, f"{info.kind_label} 与正片不是同一套编号，不做跨类型配对")
                )
                continue
            else:
                chosen = _pick(candidates, info)
                reason = f"{CROSS_KIND}：{info.kind_label} → {chosen.kind_label}"
                score = 0.6

            if chosen is None:
                result.unmatched.append((info.path, "候选视频为空"))
                continue

        # 不同字幕格式（.ass / .srt / .vtt）目标名各有各的后缀，互不占用槽位；
        # 只有同视频、同格式的多份字幕才按「语言是否标注」判冲突。
        key = (str(chosen.path).lower(), info.path.suffix.lower())
        if key in used_videos and policy != "number":
            if info.lang and info.lang != "sub":
                pass  # 同一集的多语言字幕，允许共用同一视频
            else:
                result.conflicts.append(
                    f"两个字幕都指向同一视频且语言、格式相同：{info.path.name} / {chosen.path.name}"
                )

        target = target_name(chosen.path, info.path, info.lang, used_names)
        result.pairs.append(
            Pair(
                sub=info,
                video=chosen,
                target=target,
                score=score,
                reason=reason,
            )
        )
        used_videos[key] = used_videos.get(key, 0) + 1

    matched_videos = {str(p.video.path).lower() for p in result.pairs}
    result.unused_videos = [
        v for v in video_infos if str(v.path).lower() not in matched_videos
    ]
    return result
