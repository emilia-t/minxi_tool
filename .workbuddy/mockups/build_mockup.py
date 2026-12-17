"""生成动漫仓库卡片方案预览页（单文件 HTML，封面内嵌 base64）。"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / "docs" / "mockups" / "library-cards.html"

THUMBS = json.loads((HERE / "thumbs.json").read_text(encoding="utf-8"))

ICON_TV = (
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<rect x="2" y="3" width="12" height="8.5" rx="1.6"/>'
    '<path d="M5.5 14h5M8 11.5V14"/></svg>'
)
ICON_MOVIE = (
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<rect x="2" y="3" width="12" height="10" rx="1.6"/>'
    '<path d="M6.6 5.8 10.4 8l-3.8 2.2V5.8Z" fill="currentColor" stroke="none"/></svg>'
)
ICON_GRID = (
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" '
    'stroke-linejoin="round" aria-hidden="true">'
    '<rect x="2.2" y="2.2" width="4.6" height="4.6" rx="1.1"/>'
    '<rect x="9.2" y="2.2" width="4.6" height="4.6" rx="1.1"/>'
    '<rect x="2.2" y="9.2" width="4.6" height="4.6" rx="1.1"/>'
    '<rect x="9.2" y="9.2" width="4.6" height="4.6" rx="1.1"/></svg>'
)
ICON_SCAN = (
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M2.2 5.2V3.7c0-.8.7-1.5 1.5-1.5h1.5M10.8 2.2h1.5c.8 0 1.5.7 1.5 1.5v1.5'
    'M13.8 10.8v1.5c0 .8-.7 1.5-1.5 1.5h-1.5M5.2 13.8H3.7c-.8 0-1.5-.7-1.5-1.5v-1.5'
    'M2.2 8h11.6"/></svg>'
)

WORKS = [
    dict(
        key="256114", cat="tv", title="五等分的新娘", orig="五等分の花嫁", year="2019",
        score="6.1", bgm="256114", date="2019-01-10", unit="12 集",
        subs=(17, 29), res=34, acc=26, cd=5, size="11.4 GB", mono="五",
    ),
    dict(
        key="27364", cat="tv", title="冰菓", orig="氷菓", year="2012",
        score="8.1", bgm="27364", date="2012-04-22", unit="22 集",
        subs=(23, 23), res=23, acc=1, cd=0, size="9.0 GB", mono="冰",
    ),
    dict(
        key="233", cat="movie", title="空之境界", orig="空の境界", year="2007",
        score="7.9", bgm="233", date="2007-12-01", unit="10 部",
        subs=(11, 12), res=12, acc=16, cd=0, size="29.5 GB", mono="空",
    ),
    dict(
        key="", cat="tv", title="Re：从零开始的异世界生活", orig="Re:ゼロから始める異世界生活", year="",
        score="", bgm="", date="", unit="50 集",
        subs=(27, 77), res=77, acc=5, cd=0, size="39.6 GB", mono="Re",
    ),
]


def sub_state(w) -> tuple[str, str]:
    have, total = w["subs"]
    if total and have >= total:
        return "full", f"字幕 {have}/{total}"
    if have:
        return "partial", f"字幕 {have}/{total}"
    return "zero", f"字幕 {have}/{total}"


def pct(w) -> int:
    have, total = w["subs"]
    return round(100 * have / total) if total else 0


def badge(cat: str, extra: str = "") -> str:
    label = "番剧" if cat == "tv" else "剧场版"
    icon = ICON_TV if cat == "tv" else ICON_MOVIE
    return f'<span class="badge {extra} {cat}">{icon}{label}</span>'


def cover_img(w) -> str:
    if w["key"]:
        return f'<img src="{THUMBS[w["key"]]}" alt="">'
    return ""


# ------------------------------------------------------------------ 方案 A


def card_a(w: dict) -> str:
    state, sub_text = sub_state(w)
    if w["key"]:
        poster = f'<div class="poster">{cover_img(w)}<div class="poster-fade"></div>{badge(w["cat"], "badge-glass")}{score_pill(w)}</div>'
    else:
        poster = (
            f'<div class="poster noimg"><span class="mono">{w["mono"]}</span>'
            f'{badge(w["cat"], "badge-glass")}{score_pill(w)}</div>'
        )
    meta = []
    if w["year"]:
        meta.append(f"<span>{w['year']}</span>")
    meta.append(f"<span>{w['unit']}</span>")
    if w["cd"]:
        meta.append(f"<span>CD {w['cd']}</span>")
    meta_html = "<i></i>".join(meta)
    return f"""
      <article class="card card-a" data-cat="{w['cat']}">
        {poster}
        <div class="body">
          <h3 title="{w['title']}">{w['title']}</h3>
          <p class="orig" title="{w['orig']}">{w['orig']}</p>
          <div class="meta">{meta_html}</div>
          <div class="foot">
            <span class="substat {state}" title="有字幕的视频 / 视频总数"><span class="bar"><b style="width:{pct(w)}%"></b></span>{sub_text}</span>
            <span class="size">{w['size']}</span>
          </div>
        </div>
      </article>"""


def score_pill(w: dict) -> str:
    if w["score"]:
        return f'<span class="score" title="Bangumi 评分"><i>★</i>{w["score"]}</span>'
    return '<span class="score none" title="尚未匹配 Bangumi 元数据">未匹配</span>'


# ------------------------------------------------------------------ 方案 B


def card_b(w: dict) -> str:
    state, sub_text = sub_state(w)
    have, total = w["subs"]
    if w["key"]:
        cover = f'<div class="cover-b">{cover_img(w)}{badge(w["cat"], "badge-glass")}</div>'
    else:
        cover = f'<div class="cover-b noimg"><span class="mono">{w["mono"]}</span>{badge(w["cat"], "badge-glass")}</div>'
    if w["score"]:
        score = f'<span class="score-inline"><i>★</i>{w["score"]}</span>'
    else:
        score = '<span class="score-inline none">未匹配</span>'
    if w["bgm"]:
        mstate = f'<span class="mstate">Bangumi · {w["date"]}</span>'
    else:
        mstate = '<span class="mstate none">未匹配元数据 · 待拉取</span>'
    return f"""
      <article class="card card-b" data-cat="{w['cat']}">
        {cover}
        <div class="info">
          <div class="info-top">
            <h3 title="{w['title']}">{w['title']}</h3>
            {score}
          </div>
          <p class="orig" title="{w['orig']}">{w['orig']}</p>
          <div class="stats">
            <div class="stat"><b>{w['unit']}</b><span>正片</span></div>
            <div class="stat"><b class="{state}" title="有字幕 {have} / 视频 {total}">{have}/{total}</b><span>字幕</span></div>
            <div class="stat"><b>{w['res']}</b><span>资源</span></div>
            <div class="stat"><b>{w['acc']}</b><span>附属</span></div>
          </div>
          <div class="info-foot">{mstate}<span>{w['size']}</span></div>
        </div>
      </article>"""


# ------------------------------------------------------------------ 方案 C


def card_c(w: dict) -> str:
    state, _ = sub_state(w)
    have, total = w["subs"]
    sub_cls = "" if state == "zero" else state
    if w["key"]:
        bg = f'<div class="bg">{cover_img(w)}</div>'
        mono = ""
        cls = "card card-c"
    else:
        bg = ""
        mono = f'<span class="mono-bg">{w["mono"]}</span>'
        cls = "card card-c noimg"
    if w["score"]:
        top_score = f'<span class="score"><i>★</i>{w["score"]}</span>'
    else:
        top_score = '<span class="score none">未匹配</span>'
    return f"""
      <article class="{cls}" data-cat="{w['cat']}">
        {bg}{mono}
        <div class="inner">
          <div class="top">{badge(w['cat'], "badge-glass")}{top_score}</div>
          <div class="bottom">
            <h3 title="{w['title']}">{w['title']}</h3>
            <p class="orig" title="{w['orig']}">{w['orig']}</p>
            <div class="c-stats">
              <span>正片 <b>{w['unit']}</b></span>
              <span>字幕 <b class="{sub_cls}" title="有字幕 {have} / 视频 {total}">{have}/{total}</b></span>
              <span>资源 <b>{w['res']}</b></span>
            </div>
          </div>
        </div>
      </article>"""


# ------------------------------------------------------------------ 方案 D


def card_d(w: dict, no: int) -> str:
    state, _ = sub_state(w)
    have, total = w["subs"]
    if w["key"]:
        thumb = f'<div class="thumb">{cover_img(w)}</div>'
    else:
        thumb = '<div class="thumb noimg"></div>'
    if w["score"]:
        rscore = f'<span class="rscore"><i>★</i>{w["score"]}</span>'
        mstate = f'<span class="mstate">Bangumi · {w["date"]}</span>'
        bgm = f'BGM #{w["bgm"]}'
    else:
        rscore = '<span class="rscore none">未匹配</span>'
        mstate = '<span class="mstate none">未匹配元数据 · 待拉取</span>'
        bgm = "BGM —"
    cd_text = f"{w['cd']} 张" if w["cd"] else "—"
    cd_cls = "" if w["cd"] else ' class="zero"'
    return f"""
      <article class="card card-d" data-cat="{w['cat']}">
        <span class="accent"></span>
        <div class="main">
          <div class="row-top">{badge(w['cat'], "badge-solid")}<span class="no">{bgm}</span></div>
          <h3 title="{w['title']}">{w['title']}</h3>
          <p class="orig" title="{w['orig']}">{w['orig']}</p>
          <div class="dash"></div>
          <div class="dgrid">
            <div><span>正片</span><b>{w['unit']}</b></div>
            <div><span>字幕</span><b class="{state}" title="有字幕 {have} / 视频 {total}">{have}/{total}</b></div>
            <div><span>资源</span><b>{w['res']}</b></div>
            <div><span>附属</span><b>{w['acc']}</b></div>
            <div><span>CD 专辑</span><b{cd_cls}>{cd_text}</b></div>
            <div><span>体积</span><b>{w['size']}</b></div>
          </div>
          <div class="d-foot">{mstate}<span class="go">明细 →</span></div>
        </div>
        <div class="rail">{thumb}{rscore}</div>
      </article>"""


CSS = r"""
*,*::before,*::after{box-sizing:border-box}
[hidden]{display:none!important}
.card.hide{display:none!important}
html[data-theme="dark"]{
  color-scheme:dark;
  --bg:#0A0F15;--top:#0D131B;--panel:#121A23;--panel2:#0F161E;--raised:#172230;--input:#090E14;
  --line:#1F2C3A;--line2:#2A3B4D;--card-line:#223141;
  --text:#E8F0F6;--text2:#C4D1DD;--muted:#8597AA;--faint:#6C8094;
  --teal:#46D3B6;--teal-ink:#04231E;--teal-hover:#5ADFC3;--teal-soft:rgba(70,211,182,.16);--teal-line:rgba(70,211,182,.45);--teal-text:#6FE6CF;
  --amber:#F2B65A;--amber-soft:rgba(242,182,90,.16);--amber-line:rgba(242,182,90,.45);--amber-text:#F6C271;
  --blue:#7FB0FF;--red:#FF8585;
  --bar-track:#223141;
  --shadow:0 16px 36px rgba(0,0,0,.44);--shadow-strong:0 22px 48px rgba(0,0,0,.5);
  --accent-tv:linear-gradient(180deg,#46D3B6,#2B9E8A);--accent-mv:linear-gradient(180deg,#F2B65A,#C98A2E);
  --page-grad:radial-gradient(900px 420px at 10% -10%,rgba(70,211,182,.09),transparent 62%),radial-gradient(820px 460px at 95% -14%,rgba(127,176,255,.08),transparent 62%);
  --fab-shadow:0 12px 28px rgba(0,0,0,.46),0 0 0 1px rgba(70,211,182,.22);
}
html[data-theme="light"]{
  color-scheme:light;
  --bg:#EEF2F6;--top:#FFFFFF;--panel:#FFFFFF;--panel2:#F4F7FA;--raised:#E9EFF4;--input:#F4F7FA;
  --line:#DCE5ED;--line2:#C6D3DF;--card-line:#D6E0E9;
  --text:#14212E;--text2:#2F4254;--muted:#586C7E;--faint:#6B7E90;
  --teal:#0A7869;--teal-ink:#FFFFFF;--teal-hover:#0C8A79;--teal-soft:rgba(10,120,105,.10);--teal-line:rgba(10,120,105,.34);--teal-text:#0A6B5E;
  --amber:#9A5B06;--amber-soft:rgba(154,91,6,.10);--amber-line:rgba(154,91,6,.34);--amber-text:#955A08;
  --blue:#2563B8;--red:#C03A3A;
  --bar-track:#E2EAF1;
  --shadow:0 16px 32px rgba(23,46,68,.14);--shadow-strong:0 20px 40px rgba(23,46,68,.18);
  --accent-tv:linear-gradient(180deg,#0D8A78,#0A6B5E);--accent-mv:linear-gradient(180deg,#C27B1A,#9A5B06);
  --page-grad:none;
  --fab-shadow:0 12px 24px rgba(10,120,105,.30);
}
html{font-size:16px}
body{
  margin:0;background:var(--bg);background-image:var(--page-grad);background-attachment:fixed;color:var(--text);
  font-family:"Microsoft YaHei UI","Microsoft YaHei","PingFang SC","Segoe UI",system-ui,-apple-system,sans-serif;
  font-size:14px;line-height:1.5;-webkit-font-smoothing:antialiased;
  transition:background-color .25s ease,color .25s ease;
}
button{font-family:inherit}
b,strong{font-weight:600}

.preview-bar{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:8px 32px;font-size:12px;color:var(--muted);background:var(--panel2);border-bottom:1px solid var(--line)}
.preview-bar b{color:var(--text2);font-weight:600}

.shell{max-width:1180px;margin:0 auto;padding:26px 32px 120px}

.page-head{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap}
.eyebrow{font-size:11px;font-weight:700;letter-spacing:.18em;color:var(--faint);text-transform:uppercase}
.page-head h1{margin:6px 0 0;font-size:25px;font-weight:700;letter-spacing:.01em;color:var(--text);line-height:1.25}
.sub{margin:6px 0 0;font-size:12.5px;color:var(--muted);font-variant-numeric:tabular-nums}
.sub .sep{margin:0 6px;opacity:.5}

.seg{display:inline-flex;align-items:center;gap:2px;padding:3px;border-radius:10px;background:var(--panel2);border:1px solid var(--line)}
.seg button{appearance:none;border:0;background:transparent;color:var(--muted);font-size:12px;font-weight:600;height:28px;padding:0 12px;border-radius:7px;cursor:pointer;display:inline-flex;align-items:center;gap:5px;white-space:nowrap;transition:background .18s,color .18s,box-shadow .18s}
.seg button:hover{color:var(--text)}
.seg button.on{background:var(--raised);color:var(--text)}
.seg button b{font-weight:600;font-variant-numeric:tabular-nums;opacity:.72}

.filterbar{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;margin-top:20px}
.seg.filter{background:var(--panel2)}
.seg.filter button{height:32px;padding:0 14px;font-size:12.5px}
.seg.filter button.on{background:var(--teal-soft);color:var(--teal-text);box-shadow:inset 0 0 0 1px var(--teal-line)}
.filter-meta{font-size:12px;color:var(--faint);font-variant-numeric:tabular-nums}
.filter-meta b{color:var(--text2)}

.intro{margin:14px 0 0;font-size:12.5px;line-height:1.7;color:var(--muted);max-width:900px}
.intro b{color:var(--text2)}

/* ---------- 方案区块 ---------- */
.scheme{margin-top:34px;padding-top:28px;border-top:1px solid var(--line);scroll-margin-top:16px}
.scheme:first-of-type{border-top:0;padding-top:8px}
.scheme-head{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:16px}
.scheme-tag{display:inline-flex;align-items:center;height:22px;padding:0 9px;border-radius:6px;font-size:11px;font-weight:700;letter-spacing:.08em;background:var(--raised);border:1px solid var(--line);color:var(--text2)}
.scheme-head h2{margin:0;font-size:17px;font-weight:600;color:var(--text);display:inline-flex;align-items:baseline;gap:8px}
.scheme-head h2 small{font-size:11.5px;font-weight:500;letter-spacing:.08em;color:var(--faint);text-transform:uppercase}
.scheme-head .rec{display:inline-flex;align-items:center;height:22px;padding:0 9px;border-radius:6px;font-size:11px;font-weight:600;background:var(--teal-soft);border:1px solid var(--teal-line);color:var(--teal-text)}
.scheme-desc{flex-basis:100%;margin:0;font-size:12.5px;line-height:1.7;color:var(--muted);max-width:900px}

.grid{display:grid}
.grid-a{grid-template-columns:repeat(4,minmax(0,1fr));gap:18px}
.grid-b{grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.grid-c{grid-template-columns:repeat(4,minmax(0,1fr));gap:16px}
.grid-d{grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}

/* ---------- 角标 / 徽章 / 评分 ---------- */
.badge{display:inline-flex;align-items:center;gap:4px;height:22px;padding:0 8px;border-radius:6px;font-size:11px;font-weight:600;line-height:1;letter-spacing:.02em;white-space:nowrap}
.badge svg{width:11px;height:11px;flex:none}
.badge.tv svg{color:#6FE6CF}
.badge.movie svg{color:#F8C97B}
.badge.badge-glass{background:rgba(8,13,19,.66);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border:1px solid rgba(255,255,255,.17);color:#F2F7FB}
.badge.badge-solid.tv{background:var(--teal-soft);border:1px solid var(--teal-line);color:var(--teal-text)}
.badge.badge-solid.movie{background:var(--amber-soft);border:1px solid var(--amber-line);color:var(--amber-text)}

.score{display:inline-flex;align-items:center;gap:3px;height:24px;padding:0 8px;border-radius:7px;background:rgba(8,13,19,.66);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border:1px solid rgba(255,255,255,.17);color:#F5C56B;font-size:11.5px;font-weight:700;font-variant-numeric:tabular-nums;white-space:nowrap}
.score i{font-style:normal;font-size:10px;line-height:1;color:#F2B65A}
.score.none{color:#E3EBF2;font-weight:600;font-size:11px}
.score.none::before{content:"";width:5px;height:5px;border-radius:50%;background:#F2B65A}

/* ---------- 方案 A：海报墙 ---------- */
.card-a{display:flex;flex-direction:column;background:var(--panel);border:1px solid var(--card-line);border-radius:14px;overflow:hidden;transition:transform .22s ease,border-color .22s ease,box-shadow .22s ease}
.card-a:hover{transform:translateY(-3px);border-color:var(--teal-line);box-shadow:var(--shadow)}
.poster{position:relative;aspect-ratio:5/7;overflow:hidden;background:#0d151e}
.poster img{display:block;width:100%;height:100%;object-fit:cover;transition:transform .5s ease}
.card-a:hover .poster img{transform:scale(1.045)}
.poster-fade{position:absolute;left:0;right:0;top:0;height:66px;background:linear-gradient(180deg,rgba(6,10,15,.5),transparent);pointer-events:none}
.poster > .badge-glass{position:absolute;top:10px;left:10px;height:24px;padding:0 9px;border-radius:7px}
.poster > .score{position:absolute;top:10px;right:10px}
.poster.noimg{display:flex;align-items:center;justify-content:center;background:radial-gradient(90% 70% at 18% 6%,rgba(70,211,182,.26),transparent 60%),radial-gradient(90% 80% at 100% 100%,rgba(127,176,255,.16),transparent 62%),linear-gradient(160deg,#111c27,#0c131b)}
.poster.noimg .mono{font-size:78px;font-weight:800;letter-spacing:-.05em;line-height:1;color:rgba(232,240,246,.13);user-select:none}
.poster.noimg::after{content:"暂无封面";position:absolute;left:0;right:0;bottom:16px;text-align:center;font-size:10.5px;letter-spacing:.16em;color:rgba(232,240,246,.34)}
.card-a .body{display:flex;flex-direction:column;flex:1;padding:12px 14px 13px}
.card-a h3{margin:0;font-size:14.5px;font-weight:600;line-height:1.4;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.orig{margin:3px 0 0;font-size:11.5px;line-height:1.45;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-height:16px}
.meta{display:flex;align-items:center;gap:7px;margin-top:9px;font-size:12px;color:var(--text2);font-variant-numeric:tabular-nums;white-space:nowrap}
.meta i{width:3px;height:3px;border-radius:50%;background:var(--faint);opacity:.75;flex:none}
.foot{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:11px;padding-top:10px;border-top:1px solid var(--line);font-size:11.5px;color:var(--muted);font-variant-numeric:tabular-nums}
.substat{display:inline-flex;align-items:center;gap:6px;white-space:nowrap;font-weight:600}
.bar{display:inline-block;width:34px;height:4px;border-radius:99px;background:var(--bar-track);overflow:hidden;flex:none}
.bar b{display:block;height:100%;border-radius:99px;background:var(--amber)}
.substat.full{color:var(--teal-text)}
.substat.full .bar b{background:var(--teal)}
.substat.partial{color:var(--amber-text)}
.substat.zero{color:var(--faint)}
.substat.zero .bar b{background:var(--faint)}

/* ---------- 方案 B：情报卡 ---------- */
.card-b{display:flex;gap:14px;min-height:152px;padding:12px;background:var(--panel);border:1px solid var(--card-line);border-radius:14px;transition:transform .22s ease,border-color .22s ease,box-shadow .22s ease}
.card-b:hover{transform:translateY(-2px);border-color:var(--teal-line);box-shadow:var(--shadow)}
.cover-b{position:relative;flex:0 0 92px;width:92px;aspect-ratio:5/7;border-radius:10px;overflow:hidden;background:#0d151e}
.cover-b img{display:block;width:100%;height:100%;object-fit:cover;transition:transform .45s ease}
.card-b:hover .cover-b img{transform:scale(1.05)}
.cover-b .badge-glass{position:absolute;top:6px;left:6px;height:20px;padding:0 6px;gap:3px;border-radius:6px;font-size:10px}
.cover-b .badge-glass svg{width:9px;height:9px}
.cover-b.noimg{display:flex;align-items:center;justify-content:center;background:radial-gradient(90% 70% at 18% 6%,rgba(70,211,182,.28),transparent 60%),linear-gradient(160deg,#111c27,#0c131b)}
.cover-b.noimg .mono{font-size:30px;font-weight:800;letter-spacing:-.04em;line-height:1;color:rgba(232,240,246,.16);user-select:none}
.info{flex:1;min-width:0;display:flex;flex-direction:column}
.info-top{display:flex;align-items:flex-start;justify-content:space-between;gap:10px}
.info-top h3{margin:0;font-size:15.5px;font-weight:600;line-height:1.38;color:var(--text);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.score-inline{flex:none;display:inline-flex;align-items:center;gap:3px;padding-top:2px;font-size:13px;font-weight:700;color:var(--amber-text);font-variant-numeric:tabular-nums;white-space:nowrap}
.score-inline i{font-style:normal;font-size:10px}
.score-inline.none{padding:2px 7px;margin-top:1px;font-size:11px;font-weight:600;line-height:1.4;background:var(--amber-soft);border:1px solid var(--amber-line);border-radius:6px}
.stats{display:flex;margin-top:auto;padding-top:12px}
.stat{flex:1;min-width:0;padding:0 10px;border-left:1px solid var(--line)}
.stat:first-child{padding-left:0;border-left:0}
.stat b{display:block;font-size:14.5px;font-weight:600;line-height:1.25;color:var(--text);font-variant-numeric:tabular-nums;white-space:nowrap}
.stat b.full{color:var(--teal-text)}
.stat b.partial{color:var(--amber-text)}
.stat b.zero{color:var(--faint)}
.stat span{display:block;margin-top:2px;font-size:10.5px;letter-spacing:.05em;color:var(--faint)}
.info-foot{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:9px;padding-top:8px;border-top:1px solid var(--line);font-size:11px;color:var(--muted);font-variant-numeric:tabular-nums}
.mstate{display:inline-flex;align-items:center;gap:5px;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mstate::before{content:"";flex:none;width:6px;height:6px;border-radius:50%;background:var(--teal)}
.mstate.none{color:var(--amber-text)}
.mstate.none::before{background:var(--amber)}

/* ---------- 方案 C：幕布卡 ---------- */
.card-c{position:relative;height:220px;border-radius:16px;overflow:hidden;border:1px solid var(--card-line);background:#0d151e;isolation:isolate;transition:transform .22s ease,border-color .22s ease,box-shadow .22s ease}
.card-c:hover{transform:translateY(-3px);border-color:rgba(255,255,255,.26);box-shadow:var(--shadow-strong)}
.card-c .bg{position:absolute;inset:-8%;z-index:-2;overflow:hidden}
.card-c .bg img{width:100%;height:100%;object-fit:cover;filter:blur(10px) saturate(1.18) brightness(.6);transform:scale(1.08);transition:transform .55s ease,filter .55s ease}
.card-c:hover .bg img{transform:scale(1.13);filter:blur(8px) saturate(1.22) brightness(.74)}
.card-c .bg::after{content:"";position:absolute;inset:0;background:linear-gradient(180deg,rgba(6,10,15,.16) 0%,rgba(6,10,15,.46) 36%,rgba(6,10,15,.93) 100%)}
.card-c.noimg .bg{display:none}
.card-c.noimg{background:radial-gradient(100% 85% at 12% 0%,rgba(70,211,182,.34),transparent 60%),radial-gradient(100% 90% at 96% 100%,rgba(127,176,255,.22),transparent 62%),linear-gradient(160deg,#12202c,#0a1018)}
.mono-bg{position:absolute;right:8px;bottom:42px;z-index:-1;font-size:92px;font-weight:800;letter-spacing:-.06em;line-height:1;color:rgba(232,240,246,.07);user-select:none}
.card-c .inner{position:absolute;inset:0;display:flex;flex-direction:column;justify-content:space-between;padding:13px 14px}
.card-c .top{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}
.card-c .top .badge-glass{height:24px;padding:0 9px;border-radius:7px}
.card-c h3{margin:0;font-size:16.5px;font-weight:700;line-height:1.34;color:#F5F9FC;text-shadow:0 1px 12px rgba(0,0,0,.5);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.card-c .orig{margin:3px 0 0;font-size:11.5px;color:rgba(232,240,246,.68);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.c-stats{display:flex;align-items:center;margin-top:9px;font-size:11.5px;color:rgba(232,240,246,.66);white-space:nowrap;font-variant-numeric:tabular-nums}
.c-stats span{display:inline-flex;align-items:baseline;gap:4px}
.c-stats span + span::before{content:"";align-self:center;width:1px;height:9px;margin:0 9px;background:rgba(255,255,255,.24)}
.c-stats b{font-weight:600;color:#F2F7FB}
.c-stats b.full{color:#7FEBD6}
.c-stats b.partial{color:#F8C97B}
.c-stats b.zero{color:rgba(232,240,246,.45)}

/* ---------- 方案 D：档案卡 ---------- */
.card-d{position:relative;display:flex;background:var(--panel);border:1px solid var(--card-line);border-radius:12px;overflow:hidden;transition:transform .22s ease,border-color .22s ease,box-shadow .22s ease}
.card-d:hover{transform:translateY(-2px);border-color:var(--teal-line);box-shadow:var(--shadow)}
.card-d .accent{flex:0 0 4px;background:var(--accent-tv)}
.card-d[data-cat="movie"] .accent{background:var(--accent-mv)}
.card-d .main{flex:1;min-width:0;display:flex;flex-direction:column;padding:12px 14px 12px 15px}
.row-top{display:flex;align-items:center;gap:8px}
.row-top .no{margin-left:auto;font-family:ui-monospace,"Cascadia Mono",Consolas,monospace;font-size:10.5px;letter-spacing:.03em;color:var(--faint);white-space:nowrap}
.card-d .badge-solid{height:22px;padding:0 8px;border-radius:6px}
.card-d h3{margin:9px 0 0;font-size:16.5px;font-weight:600;line-height:1.34;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.card-d .orig{margin:3px 0 0}
.card-d .dash{margin:10px 0 9px;border-top:1px dashed var(--line2)}
.dgrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));row-gap:8px;column-gap:12px}
.dgrid div{min-width:0}
.dgrid span{display:block;font-size:10.5px;letter-spacing:.05em;color:var(--faint)}
.dgrid b{display:block;margin-top:1px;font-size:13px;font-weight:600;color:var(--text);font-variant-numeric:tabular-nums;white-space:nowrap}
.dgrid b.full{color:var(--teal-text)}
.dgrid b.partial{color:var(--amber-text)}
.dgrid b.zero{color:var(--faint);font-weight:500}
.d-foot{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:auto;padding-top:10px;font-size:11px;color:var(--muted);font-variant-numeric:tabular-nums}
.d-foot .go{color:var(--faint);font-weight:600;white-space:nowrap;transition:color .18s ease}
.card-d:hover .d-foot .go{color:var(--teal-text)}
.rail{flex:0 0 72px;display:flex;flex-direction:column;align-items:center;gap:8px;padding:12px 12px 12px 0}
.thumb{width:56px;aspect-ratio:5/7;border-radius:8px;overflow:hidden;border:1px solid var(--line);background:#0d151e;flex:none}
.thumb img{display:block;width:100%;height:100%;object-fit:cover}
.thumb.noimg{display:flex;align-items:center;justify-content:center;border-style:dashed;border-color:var(--line2);background:var(--panel2)}
.thumb.noimg::after{content:"无封面";font-size:9.5px;letter-spacing:.06em;color:var(--faint)}
.rscore{display:inline-flex;align-items:center;gap:2px;font-size:13px;font-weight:700;color:var(--amber-text);font-variant-numeric:tabular-nums;white-space:nowrap}
.rscore i{font-style:normal;font-size:9.5px}
.rscore.none{font-size:10.5px;font-weight:600}

/* ---------- 对比表 ---------- */
.compare{margin-top:40px;padding-top:28px;border-top:1px solid var(--line)}
.compare h2{margin:0 0 14px;font-size:16px;font-weight:600;color:var(--text)}
.table{border:1px solid var(--line);border-radius:12px;overflow:hidden;background:var(--panel)}
.tr{display:grid;grid-template-columns:104px 1.2fr .62fr 1.35fr 1.75fr;gap:12px;align-items:center;padding:11px 16px;font-size:12.5px;color:var(--text2);border-top:1px solid var(--line)}
.tr:first-child{border-top:0}
.tr.th{background:var(--panel2);color:var(--faint);font-size:11px;font-weight:600;letter-spacing:.05em}
.tr .nm{font-weight:600;color:var(--text)}
.mix{margin:12px 0 0;font-size:12.5px;line-height:1.7;color:var(--muted)}
.mix b{color:var(--text2)}

.page-foot{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:34px;padding-top:16px;border-top:1px solid var(--line);font-size:11.5px;color:var(--faint)}

/* ---------- 现有扫描构建页（示意） ---------- */
.build-head{margin-bottom:18px}
.build-head h1{margin:6px 0 0;font-size:25px;font-weight:700;color:var(--text);line-height:1.25}
.wire{display:flex;flex-direction:column;gap:10px;padding:16px;background:var(--panel);border:1px solid var(--line);border-radius:14px}
.wire-root{display:flex;align-items:center;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--muted)}
.wire-root .path{font-family:ui-monospace,"Cascadia Mono",Consolas,monospace;font-size:11.5px;color:var(--text2)}
.wire-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.wire-input{flex:1;min-width:220px;height:32px;display:flex;align-items:center;padding:0 10px;border-radius:8px;border:1px solid var(--line);background:var(--input);font-size:12px;color:var(--faint)}
.wire-select{height:32px;display:inline-flex;align-items:center;padding:0 10px;border-radius:8px;border:1px solid var(--line);background:var(--input);font-size:12px;color:var(--text2)}
.wire-count{font-size:12px;color:var(--muted)}
.wire-btn{display:inline-flex;align-items:center;height:30px;padding:0 12px;border-radius:8px;border:1px solid var(--line2);background:var(--panel2);font-size:12px;color:var(--text2);white-space:nowrap}
.wire-btn.primary{background:var(--teal);border-color:var(--teal);color:var(--teal-ink);font-weight:700}
.wire-btn.small{height:26px;padding:0 10px;font-size:11.5px}
.wire-split{display:grid;grid-template-columns:1.15fr 1fr;gap:10px;height:236px}
.wire-pane{display:flex;align-items:center;justify-content:center;padding:14px;text-align:center;font-size:12px;line-height:1.7;color:var(--faint);border:1px solid var(--line);border-radius:10px;background:var(--panel2)}
.wire-summary{padding-top:8px;border-top:1px solid var(--line);font-size:11.5px;color:var(--faint);font-variant-numeric:tabular-nums}

/* ---------- 右下角切换键 ---------- */
.fab{position:fixed;right:28px;bottom:26px;z-index:60;display:inline-flex;align-items:center;gap:8px;height:46px;padding:0 20px 0 17px;border:0;border-radius:999px;background:var(--teal);color:var(--teal-ink);font-size:14px;font-weight:700;letter-spacing:.02em;cursor:pointer;box-shadow:var(--fab-shadow);transition:transform .18s ease,background .18s ease,box-shadow .18s ease}
.fab:hover{background:var(--teal-hover);transform:translateY(-2px)}
.fab:active{transform:translateY(0)}
.fab:focus-visible{outline:2px solid var(--blue);outline-offset:3px}
.fab .ico{display:inline-flex}
.fab svg{display:block;width:17px;height:17px}

@media (max-width:900px){
  .c-stats span:nth-child(3){display:none}
}
@media (max-width:840px){
  .grid-a,.grid-c{grid-template-columns:repeat(3,minmax(0,1fr))}
  .grid-b,.grid-d{grid-template-columns:minmax(0,1fr)}
  .wire-split{grid-template-columns:minmax(0,1fr);height:auto}
  .wire-pane{min-height:110px}
}
@media (max-width:720px){
  .shell{padding:20px 16px 110px}
  .preview-bar{padding:8px 16px}
  .grid-a,.grid-c{grid-template-columns:repeat(2,minmax(0,1fr))}
  .card-c{height:196px}
  .tr{grid-template-columns:84px 1fr;row-gap:2px}
  .tr > *:nth-child(n+3){display:none}
  .fab{right:16px;bottom:16px}
}
@media (prefers-reduced-motion:reduce){
  *{transition:none!important}
}
"""

SCHEME_DESC = {
    "A": "3:7 竖版海报占卡片约 72% 高度，左上角类型角标压在封面上、右上角评分；封面下方三行：标题 / 原名 / 「字幕覆盖进度条 + 体积」。最像实体碟盒，凭封面一眼认片。",
    "B": "左图右文横版：92 px 封面 + 标题与原名 + 一条四格数据带（正片 / 字幕 / 资源 / 附属）+ 底部元数据状态与体积。单卡信息量最大，适合核对「资源齐不齐」。",
    "C": "整张卡片铺封面虚化 + 底部渐变压暗，文字浮在画面上，只留标题、原名与三项关键数字（窄窗时只留正片 / 字幕）。氛围感最强；卡片内文字恒为浅色（压在封面上），夜航 / 白昼主题都成立。",
    "D": "弱化封面，只留 56 px「证件照」缩略图 + 评分；强调排版与数据：左侧 4 px 类型色条、虚线分隔、等宽数字六格台账（正片 / 字幕 / 资源 / 附属 / CD / 体积）。像一张资料卡。",
}


def scheme(tag: str, title: str, en: str, grid: str, cards: list[str], rec: bool = False) -> str:
    rec_html = '<span class="rec">推荐</span>' if rec else ""
    body = "".join(cards)
    return f"""
    <section class="scheme" id="s-{tag}">
      <div class="scheme-head">
        <span class="scheme-tag">方案 {tag}</span>
        <h2>{title}<small>{en}</small></h2>{rec_html}
        <p class="scheme-desc">{SCHEME_DESC[tag]}</p>
      </div>
      <div class="grid grid-{grid}">{body}
      </div>
    </section>"""


def build_html() -> str:
    cards_a = [card_a(w) for w in WORKS]
    cards_b = [card_b(w) for w in WORKS]
    cards_c = [card_c(w) for w in WORKS]
    cards_d = [card_d(w, i + 1) for i, w in enumerate(WORKS)]

    cards_view = f"""
  <section class="view" id="view-cards">
    <header class="page-head">
      <div>
        <div class="eyebrow">LIBRARY · 动漫仓库</div>
        <h1>动漫仓库</h1>
        <p class="sub">95 部作品<span class="sep">·</span>2,291 个资源<span class="sep">·</span>1.41 TB<span class="sep">·</span>Bangumi 已匹配 57 / 95</p>
      </div>
      <div class="seg" role="group" aria-label="主题">
        <button type="button" class="on" data-set-theme="dark">夜航</button>
        <button type="button" data-set-theme="light">白昼</button>
      </div>
    </header>

    <div class="filterbar">
      <div class="seg filter" role="tablist" aria-label="类型筛选">
        <button type="button" class="on" data-filter="all">全部 <b>95</b></button>
        <button type="button" data-filter="tv">番剧 <b>62</b></button>
        <button type="button" data-filter="movie">剧场版 <b>33</b></button>
      </div>
      <div class="filter-meta">已匹配元数据 <b>57</b> / 95<span class="sep" style="margin:0 6px;opacity:.5">·</span>封面缓存 <b>52</b></div>
    </div>

    <p class="intro">同一批<b>真实数据</b>（取自本机索引与封面缓存）、同一套顶部筛选器与右下角切换键，下面四套只换<b>卡片本体</b>。点右下角按钮可在「扫描构建」与「卡片列表」之间切换；右上角可切夜航 / 白昼。</p>

    {scheme("A", "海报墙", "Poster Wall", "a", cards_a, rec=True)}
    {scheme("B", "情报卡", "Info Landscape", "b", cards_b)}
    {scheme("C", "幕布卡", "Cinematic", "c", cards_c)}
    {scheme("D", "档案卡", "Archive Ledger", "d", cards_d)}

    <section class="compare" id="compare">
      <h2>四套方案怎么选</h2>
      <div class="table">
        <div class="tr th"><span>方案</span><span>每行张数（1180 px 宽）</span><span>信息密度</span><span>封面占比</span><span>最适合</span></div>
        <div class="tr"><span class="nm">A · 海报墙</span><span>4 张</span><span>中</span><span>高 · 海报占卡高 72%</span><span>收藏浏览、凭封面找片</span></div>
        <div class="tr"><span class="nm">B · 情报卡</span><span>2 张</span><span>高</span><span>中 · 封面占卡宽 20%</span><span>快速核对集数 / 字幕 / 附属是否齐全</span></div>
        <div class="tr"><span class="nm">C · 幕布卡</span><span>4 张</span><span>中</span><span>最高 · 整卡铺满虚化封面</span><span>氛围感、展示性强于信息检索</span></div>
        <div class="tr"><span class="nm">D · 档案卡</span><span>2 张</span><span>最高</span><span>低 · 56 px 小缩略图</span><span>当台账逐项核对、排错</span></div>
      </div>
      <p class="mix">也可以混搭：比如 <b>A 的海报卡 + B 的字幕进度条 + D 的虚线分隔与等宽数字</b>。选中一套后，我再按 PySide6（QWidget 卡片 + 流式网格）落地，并复用现有的夜航 / 白昼令牌。</p>
    </section>

    <footer class="page-foot">
      <span>动漫仓库 · 卡片方案预览（4 选 1）</span>
      <span>数据取自本机索引（2026-12-17）· 本内容由 AI 生成，请核实后使用</span>
    </footer>
  </section>"""

    build_view = """
  <section class="view" id="view-build" hidden>
    <header class="build-head">
      <div class="eyebrow">LIBRARY · 动漫管理</div>
      <h1>扫描构建</h1>
      <p class="sub">现有页面保持不变：只读扫描、本地 / AI 构建、拉取与手动绑定 Bangumi 元数据、搜索。</p>
    </header>
    <div class="wire">
      <div class="wire-root">
        <span>番剧 <span class="path">E:\\anime\\B番剧</span></span>
        <span>剧场版 <span class="path">E:\\anime\\A剧场版</span></span>
        <span>索引 <span class="path">…\\minxi\\library\\index.json</span></span>
        <span class="wire-btn small">去设置…</span>
      </div>
      <div class="wire-row">
        <div class="wire-input">搜索作品 / 原名 / 别名 / 章节名…</div>
        <div class="wire-select">全部</div>
        <span class="wire-count">95 部</span>
      </div>
      <div class="wire-row">
        <span class="wire-btn">扫描</span>
        <span class="wire-btn">构建（本地）</span>
        <span class="wire-btn primary">构建（AI）</span>
        <span class="wire-btn">拉取元数据</span>
        <span class="wire-btn">元数据…</span>
        <span class="wire-btn">打开所在目录</span>
      </div>
      <div class="wire-split">
        <div class="wire-pane">作品表（两列树）<br>标题 / 元数据 / 资源 / 字幕覆盖 / 体积全部保留</div>
        <div class="wire-pane">资源明细（两列树）<br>视频 → 外挂字幕 / 独立音轨 · CD 专辑 → 曲目 · 附属文件</div>
      </div>
      <div class="wire-summary">95 部作品（番剧 62 / 剧场版 33）· 2,291 个资源 · 正片 1,470 集 · 剧场版 54 · CD 46 张 · 附属 1,050 · 1.41 TB</div>
    </div>
  </section>"""

    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>动漫仓库 · 卡片方案预览（4 选 1）</title>
<style>{CSS}</style>
</head>
<body>
<div class="preview-bar">
  <span><b>设计预览</b> · 动漫仓库卡片方案（4 选 1）</span>
  <span>真实数据来自本机索引 · 仅示意，未改动应用代码</span>
</div>
<main class="shell">
  {cards_view}
  {build_view}
</main>

<button type="button" class="fab" id="fab" aria-label="切换到扫描构建页面">
  <span class="ico" id="fab-ico-scan" hidden>{ICON_SCAN}</span>
  <span class="ico" id="fab-ico-grid">{ICON_GRID}</span>
  <span id="fab-label">扫描构建</span>
</button>

<script>
(function () {{
  var root = document.documentElement;
  document.querySelectorAll('[data-set-theme]').forEach(function (btn) {{
    btn.addEventListener('click', function () {{
      root.setAttribute('data-theme', btn.getAttribute('data-set-theme'));
      document.querySelectorAll('[data-set-theme]').forEach(function (b) {{
        b.classList.toggle('on', b === btn);
      }});
    }});
  }});
  document.querySelectorAll('[data-filter]').forEach(function (btn) {{
    btn.addEventListener('click', function () {{
      var f = btn.getAttribute('data-filter');
      document.querySelectorAll('[data-filter]').forEach(function (b) {{
        b.classList.toggle('on', b === btn);
      }});
      document.querySelectorAll('#view-cards .card').forEach(function (card) {{
        card.classList.toggle('hide', f !== 'all' && card.getAttribute('data-cat') !== f);
      }});
    }});
  }});
  var fab = document.getElementById('fab');
  var cardsView = document.getElementById('view-cards');
  var buildView = document.getElementById('view-build');
  var label = document.getElementById('fab-label');
  var icoScan = document.getElementById('fab-ico-scan');
  var icoGrid = document.getElementById('fab-ico-grid');
  var onCards = true;
  function sync() {{
    cardsView.hidden = !onCards;
    buildView.hidden = onCards;
    label.textContent = onCards ? '扫描构建' : '卡片列表';
    icoScan.hidden = onCards;
    icoGrid.hidden = !onCards;
    fab.setAttribute('aria-label', onCards ? '切换到扫描构建页面' : '切换到卡片列表页面');
  }}
  fab.addEventListener('click', function () {{
    onCards = !onCards;
    sync();
    window.scrollTo({{ top: 0, behavior: 'smooth' }});
  }});
  sync();
}})();
</script>
</body>
</html>
"""


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build_html(), encoding="utf-8")
    print("written", OUT, OUT.stat().st_size)


if __name__ == "__main__":
    main()
