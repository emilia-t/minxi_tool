"""生成 docs/mockups/nav-icons.html（导航图标重设计方案预览，自包含）。"""

from __future__ import annotations

import re
from pathlib import Path

import nav_icon_schemes as S

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "minxi" / "gui" / "widgets.py"
OUT = ROOT / "docs" / "mockups" / "nav-icons.html"


def load_existing() -> dict[str, str]:
    text = SRC.read_text(encoding="utf-8")
    block = re.search(r"NAV_ICON_BODIES: dict\[str, str\] = \{(.*?)\n\}", text, re.S)
    assert block is not None
    out: dict[str, str] = {}
    current: str | None = None
    for line in block.group(1).splitlines():
        key = re.match(r'\s*"(\w+)":', line)
        if key:
            current = key.group(1)
            out[current] = ""
        for piece in re.findall(r"'([^']*)'", line):
            if current is not None:
                out[current] += piece
    return out

EXISTING = load_existing()
ANIME = EXISTING["anime"]
SETTINGS = EXISTING["settings"]


def svg(body: str, size: int, cls: str = "") -> str:
    return (
        f'<svg class="ico {cls}" width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" '
        f'stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" '
        f'aria-hidden="true">{body}</svg>'
    )


def mini_rail(scheme: dict, active: str) -> str:
    items = [
        ("番剧下载", ANIME),
        ("动漫管理", scheme["manage"]),
        ("动漫仓库", scheme["warehouse"]),
        ("设置", SETTINGS),
    ]
    rows = []
    for label, body in items:
        is_active = active == label
        rows.append(
            f'<div class="rail-item{" active" if is_active else ""}">'
            f'<span class="rail-ico">{svg(body, 21)}</span>'
            f'<span class="rail-label">{label}</span>'
            f"</div>"
        )
    return f'<div class="rail">{"".join(rows)}</div>'


def scheme_section(scheme: dict, index: int) -> str:
    s = scheme
    return f"""
<section class="scheme" id="s-{s['key']}">
  <div class="scheme-head">
    <span class="letter">{s['key']}</span>
    <div class="scheme-title">
      <h2>{s['name']}</h2>
      <p>{s['tag']}</p>
    </div>
    <span class="score" title="综合推荐度">{s['score']}</span>
  </div>
  <div class="scheme-body">
    <div class="visual">
      <div class="pair">
        <div class="tile">
          <div class="big">{svg(s['manage'], 64)}</div>
          <b>动漫管理</b>
          <em>manage · 列表 / 扫描 / 元数据</em>
        </div>
        <div class="tile">
          <div class="big">{svg(s['warehouse'], 64)}</div>
          <b>动漫仓库</b>
          <em>warehouse · 卡片列表</em>
        </div>
      </div>
      <div class="rails">
        <div class="rail-wrap">
          <div class="cap">实寸 21px · 选中「动漫管理」</div>
          {mini_rail(s, '动漫管理')}
        </div>
        <div class="rail-wrap">
          <div class="cap">实寸 21px · 选中「动漫仓库」</div>
          {mini_rail(s, '动漫仓库')}
        </div>
      </div>
    </div>
    <div class="notes">
      <div class="note">
        <span class="chip teal">动漫管理</span>
        <p>{s['manage_note']}</p>
      </div>
      <div class="note">
        <span class="chip amber">动漫仓库</span>
        <p>{s['warehouse_note']}</p>
      </div>
      <dl class="spec">
        <div><dt>形态</dt><dd>{s['spec']}</dd></div>
        <div><dt>21px 风险</dt><dd>{s['risk']}</dd></div>
        <div><dt>气质</dt><dd>{s['feel']}</dd></div>
      </dl>
      <div class="mini-pair">
        <span>单看剪影</span>
        <span class="mono">{svg(s['manage'], 30)}</span>
        <span class="mono">{svg(s['warehouse'], 30)}</span>
        <span class="faint">← 管理 / 仓库 →</span>
      </div>
    </div>
  </div>
</section>"""


def build() -> None:
    anchors = "".join(
        f'<a href="#s-{s["key"]}">{s["key"]} · {s["name"]}</a>' for s in S.SCHEMES
    )
    sections = "".join(scheme_section(s, i) for i, s in enumerate(S.SCHEMES))
    rows = "".join(
        f'<div class="tr"><span class="nm">{s["key"]} · {s["name"]}</span>'
        f'<span class="mono sm">{svg(s["manage"], 24)}</span>'
        f'<span class="mono sm">{svg(s["warehouse"], 24)}</span>'
        f'<span>{s["tag"]}</span><span>{s["feel"].split("；")[0]}</span><span class="sc">{s["score"]}</span></div>'
        for s in S.SCHEMES
    )
    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>导航图标重设计 · 动漫管理 × 动漫仓库</title>
<style>
:root, [data-theme="dark"] {{
  --bg: #0A0F15; --rail: #0C1219; --panel: #121A23; --panel-2: #0F161E; --line: #1F2C3A;
  --card-line: #223141; --text: #E8F0F6; --text-2: #C3D2DF; --muted: #8597AA; --faint: #5F7285;
  --ink: #7F93A7; --ink-hover: #B6C8D8; --hover-bg: rgba(255,255,255,.04);
  --active-ink: #66E1C9; --active-bg: rgba(70,211,182,.11);
  --teal: #46D3B6; --teal-ink: #06201C; --teal-soft: rgba(70,211,182,.14);
  --amber: #F2B65A; --amber-soft: rgba(242,182,90,.14);
  --shadow: 0 18px 46px rgba(0,0,0,.4);
}}
[data-theme="light"] {{
  --bg: #EEF2F6; --rail: #F2F6F9; --panel: #FFFFFF; --panel-2: #F4F7FA; --line: #DCE5ED;
  --card-line: #D6E0E9; --text: #14212E; --text-2: #33485A; --muted: #586C7E; --faint: #7A8B9B;
  --ink: #5C7083; --ink-hover: #263A4C; --hover-bg: rgba(15,35,53,.045);
  --active-ink: #0A7264; --active-bg: rgba(10,120,105,.10);
  --teal: #0A7869; --teal-ink: #FFFFFF; --teal-soft: rgba(10,120,105,.10);
  --amber: #9A5B06; --amber-soft: rgba(154,91,6,.10);
  --shadow: 0 18px 46px rgba(20,40,60,.16);
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; background: var(--bg); color: var(--text);
  font-family: -apple-system, "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif;
  line-height: 1.55; transition: background .2s, color .2s;
}}
.page {{ max-width: 1180px; margin: 0 auto; padding: 34px 28px 70px; }}
.hero {{ display: flex; gap: 24px; align-items: flex-start; justify-content: space-between; flex-wrap: wrap; }}
.eyebrow {{ font-size: 11px; letter-spacing: 1.6px; text-transform: uppercase; color: var(--teal); font-weight: 700; }}
.hero h1 {{ margin: 6px 0 8px; font-size: 27px; letter-spacing: -.2px; }}
.hero p {{ margin: 0; max-width: 720px; color: var(--muted); font-size: 13px; }}
.hero p b {{ color: var(--text-2); font-weight: 600; }}
.actions {{ display: flex; gap: 8px; align-items: center; }}
button.toggle {{
  height: 36px; padding: 0 14px; border-radius: 9px; border: 1px solid var(--card-line);
  background: var(--panel); color: var(--text); font: 600 12.5px inherit; cursor: pointer;
}}
button.toggle:hover {{ border-color: var(--teal); }}
.nav {{
  position: sticky; top: 0; z-index: 5; margin: 22px -28px 0; padding: 10px 28px;
  background: color-mix(in srgb, var(--bg) 86%, transparent); backdrop-filter: blur(10px);
  border-bottom: 1px solid var(--line); display: flex; gap: 8px; flex-wrap: wrap;
}}
.nav a {{
  padding: 6px 12px; border-radius: 8px; font-size: 12.5px; font-weight: 600;
  color: var(--muted); text-decoration: none; border: 1px solid transparent;
}}
.nav a:hover {{ color: var(--text); background: var(--panel); border-color: var(--card-line); }}
.basis {{
  margin-top: 22px; padding: 14px 18px; border: 1px solid var(--line); border-radius: 12px;
  background: var(--panel); font-size: 12.5px; color: var(--muted);
}}
.basis b {{ color: var(--text); }}
.basis code {{
  font: 600 12px/1 ui-monospace, Consolas, monospace; color: var(--active-ink);
  background: var(--teal-soft); padding: 2px 6px; border-radius: 5px;
}}
.scheme {{ margin-top: 30px; padding-top: 26px; border-top: 1px solid var(--line); scroll-margin-top: 64px; }}
.scheme-head {{ display: flex; align-items: center; gap: 12px; }}
.letter {{
  width: 34px; height: 34px; border-radius: 10px; background: var(--teal); color: var(--teal-ink);
  display: grid; place-items: center; font-weight: 800; font-size: 16px; flex: none;
}}
.scheme-title h2 {{ margin: 0; font-size: 18px; }}
.scheme-title p {{ margin: 2px 0 0; color: var(--muted); font-size: 12px; }}
.score {{ margin-left: auto; color: var(--amber); font-size: 15px; letter-spacing: 1px; }}
.scheme-body {{ display: grid; grid-template-columns: minmax(0, 1.02fr) minmax(0, .98fr); gap: 22px; margin-top: 16px; }}
.visual {{
  background: var(--panel); border: 1px solid var(--card-line); border-radius: 16px;
  padding: 18px 18px 20px; box-shadow: var(--shadow);
}}
.pair {{ display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }}
.tile {{
  background: var(--panel-2); border: 1px solid var(--line); border-radius: 13px;
  padding: 16px 10px 12px; text-align: center;
}}
.tile .big {{
  height: 92px; display: grid; place-items: center; color: var(--active-ink);
  background: var(--active-bg); border-radius: 12px; margin-bottom: 10px;
}}
.tile b {{ display: block; font-size: 14px; }}
.tile em {{ display: block; font-style: normal; font-size: 11px; color: var(--muted); margin-top: 2px; }}
.rails {{ display: flex; gap: 18px; margin-top: 18px; align-items: flex-start; }}
.rail-wrap {{ flex: 1; min-width: 0; }}
.cap {{ font-size: 11px; color: var(--muted); margin-bottom: 7px; }}
.rail {{
  width: 76px; background: var(--rail); border: 1px solid var(--line); border-radius: 11px;
  padding: 8px 8px 10px; display: flex; flex-direction: column; gap: 4px;
}}
.rail-item {{
  position: relative; height: 58px; border-radius: 8px; display: flex; flex-direction: column;
  align-items: center; justify-content: center; gap: 2px; color: var(--ink);
}}
.rail-item:hover {{ color: var(--ink-hover); background: var(--hover-bg); }}
.rail-item.active {{ color: var(--active-ink); background: var(--active-bg); }}
.rail-item.active::before {{
  content: ""; position: absolute; left: 0; top: 50%; transform: translateY(-50%);
  width: 3.4px; height: 30px; border-radius: 1.7px; background: var(--teal);
}}
.rail-ico {{ height: 21px; display: grid; place-items: center; margin-top: -7px; }}
.rail-label {{ font-size: 10px; font-weight: 600; letter-spacing: .2px; line-height: 15px; }}
.rail-item:not(.active) .rail-label {{ font-weight: 400; }}
.notes {{ display: flex; flex-direction: column; gap: 12px; }}
.note {{
  background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 12px 14px;
}}
.note p {{ margin: 7px 0 0; font-size: 12.5px; color: var(--text-2); }}
.chip {{
  display: inline-block; font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 6px;
}}
.chip.teal {{ color: var(--active-ink); background: var(--teal-soft); }}
.chip.amber {{ color: var(--amber); background: var(--amber-soft); }}
.spec {{ margin: 0; display: grid; gap: 7px; font-size: 12.5px; }}
.spec div {{ display: grid; grid-template-columns: 74px 1fr; gap: 10px; }}
.spec dt {{ color: var(--muted); }}
.spec dd {{ margin: 0; color: var(--text-2); }}
.mini-pair {{
  display: flex; align-items: center; gap: 8px; font-size: 11px; color: var(--muted);
  padding-top: 2px;
}}
.mini-pair .mono {{
  display: grid; place-items: center; width: 44px; height: 44px; border-radius: 10px;
  background: var(--rail); border: 1px solid var(--line); color: var(--active-ink);
}}
.mini-pair .mono:first-of-type {{ color: var(--ink); }}
.mini-pair .faint {{ color: var(--faint); margin-left: 2px; }}
.compare {{ margin-top: 36px; padding-top: 26px; border-top: 1px solid var(--line); }}
.compare h2 {{ margin: 0 0 12px; font-size: 18px; }}
.table {{
  background: var(--panel); border: 1px solid var(--card-line); border-radius: 14px; overflow: hidden;
}}
.tr {{
  display: grid; grid-template-columns: 150px 52px 52px 1.05fr 1.5fr 92px; gap: 10px;
  align-items: center; padding: 10px 16px; font-size: 12.5px; color: var(--text-2);
  border-top: 1px solid var(--line);
}}
.tr:first-child {{ border-top: none; }}
.tr.th {{ font-size: 11px; color: var(--muted); font-weight: 600; background: var(--panel-2); }}
.tr .nm {{ color: var(--text); font-weight: 600; }}
.tr .mono {{ display: grid; place-items: center; color: var(--text); }}
.tr .mono:last-of-type {{ color: var(--active-ink); }}
.tr .sc {{ color: var(--amber); letter-spacing: 1px; }}
.reco {{
  margin-top: 16px; display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px;
}}
.reco .card {{
  background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 13px 15px;
}}
.reco h3 {{ margin: 0 0 6px; font-size: 13px; }}
.reco p {{ margin: 0; font-size: 12px; color: var(--muted); }}
.reco p b {{ color: var(--text-2); font-weight: 600; }}
footer {{ margin-top: 30px; color: var(--faint); font-size: 11.5px; }}
@media (max-width: 900px) {{
  .scheme-body {{ grid-template-columns: 1fr; }}
  .tr {{ grid-template-columns: 120px 40px 40px 1fr 1.3fr 76px; }}
  .reco {{ grid-template-columns: 1fr; }}
}}
</style>
</head>
<body>
<div class="page">
  <header class="hero">
    <div>
      <div class="eyebrow">Navigation Icons · Redesign Proposals</div>
      <h1>「动漫管理」×「动漫仓库」导航图标重设计</h1>
      <p>四套成对方案。都遵守现有图标规范：<b>24×24 viewBox、1.7 描边、圆头圆角、单色跟随选中态</b>，由左侧竖轨（76px 收起 / 248px 展开）自动上色。下方每套都给出 <b>64px 放大</b> 与 <b>21px 实寸导航轨</b>，右上角可切夜航 / 白昼。</p>
    </div>
    <div class="actions">
      <button class="toggle" id="themeBtn" type="button">切到白昼</button>
    </div>
  </header>

  <nav class="nav">{anchors}</nav>

  <div class="basis">
    <b>为什么要换：</b>现在的「动漫管理」是三本书（偏图书馆 / 书架），「动漫仓库」是 2×2 通用四格（像应用菜单），两者都缺少「动漫」与「整理 / 收藏」的动作暗示，而且四格气泡在 21px 下四块几乎一样大，收起态辨识度弱。
    新方案要求：① 管理 = 动作（扫描 / 构建 / 补全），仓库 = 集合（卡片 / 收藏）；② 两个剪影在 21px 下轮廓不同；③ 笔画间距 ≥ 1.4 格，避免糊成一团；④ 与现有 7 个图标（钢笔、星芒、分屏、监视器、垃圾桶、下载箭头、齿轮）不撞形。
    <br><b>统一规格：</b><code>viewBox 0 0 24 24</code> · <code>stroke-width 1.7</code> · <code>round cap / join</code> · 未选中 <code>#7F93A7</code> / 选中 <code>#66E1C9</code>（夜航）· <code>#5C7083</code> / <code>#0A7264</code>（白昼）。
  </div>

  {sections}

  <section class="compare" id="compare">
    <h2>四套方案对比</h2>
    <div class="table">
      <div class="tr th"><span>方案</span><span>管理</span><span>仓库</span><span>关键词</span><span>气质</span><span>推荐度</span></div>
      {rows}
    </div>
    <div class="reco">
      <div class="card">
        <h3>最稳妥：A · 片单 × 卡叠</h3>
        <p>语义最直白，第一次打开也知道哪个是「整理构建」哪个是「卡片仓库」；<b>适合直接落地</b>，不需要适应期。</p>
      </div>
      <div class="card">
        <h3>最有味道：D · 场记 × 星卡</h3>
        <p>场记板 + 星标的 ACG 属性最强，竖轨更有个性；落地时可把拍板加厚到 3.6 保证 21px 清晰。<b>适合想强调“番剧收藏”</b>。</p>
      </div>
      <div class="card">
        <h3>折中：A 管理 + D 仓库</h3>
        <p>管理要实用（片单对勾），仓库要好看（星标卡）；两者一斜一正、一小一大，<b>剪影差距最大</b>。</p>
      </div>
    </div>
  </section>

  <footer>本页为设计预览，选定方案后才会写入 <code>minxi/gui/widgets.py</code> 的 NAV_ICON_BODIES。本内容由 AI 生成，请核实后使用。</footer>
</div>
<script>
  const btn = document.getElementById('themeBtn');
  btn.addEventListener('click', () => {{
    const root = document.documentElement;
    const dark = root.getAttribute('data-theme') !== 'light';
    root.setAttribute('data-theme', dark ? 'light' : 'dark');
    btn.textContent = dark ? '切到夜航' : '切到白昼';
  }});
</script>
</body>
</html>
"""
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html, encoding="utf-8")
    print("wrote", OUT, len(html))


if __name__ == "__main__":
    build()
