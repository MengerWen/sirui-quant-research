"""生成 README 配图的 HTML 源文件（浅色、深色各一份）。

按 diagram-design skill 的做法，HTML 是配图的源文件，README 引用的 SVG 由它导出：

    python docs/assets/readme/build_figures.py
    python <diagram-design>/scripts/export_svg.py docs/assets/readme/<name>.html --system-fonts

配色取 GitHub Primer 的浅色与深色值；字体用系统字体，因为 README 里的
SVG 以图片方式加载，不能下载网页字体。数据来源写在各图的函数注释里。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

OUT = Path(__file__).resolve().parent

SANS = ("-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Noto Sans', Helvetica, Arial, "
        "'PingFang SC', 'Microsoft YaHei', 'Noto Sans CJK SC', sans-serif")
MONO = "ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, 'Liberation Mono', monospace"

SKINS = {
    "light": {
        "paper": "#ffffff", "paper2": "#f6f8fa", "ink": "#1f2328", "muted": "#59636e",
        "border": "#818b98", "rule": "#d1d9e0", "accent": "#0969da", "tint": "#ddf4ff",
        "bar": "#e6e8e9",  # muted 15% 叠在纸色上，甘特图普通条
        # 折线图四个系列：头尾各 1%、5%、10%、20%（20% 为重点，用强调色）
        "series": ["#bc4c00", "#8250df", "#1a7f37", "#0969da"],
    },
    "dark": {
        "paper": "#0d1117", "paper2": "#151b23", "ink": "#f0f6fc", "muted": "#9198a1",
        "border": "#656c76", "rule": "#3d444d", "accent": "#4493f8", "tint": "#13233a",
        "bar": "#21252c",
        "series": ["#db6d28", "#a371f7", "#2ea043", "#4493f8"],
    },
}


def page(slug: str, title: str, desc: str, width: int, height: int, body: str, skin: dict) -> str:
    """套用 diagram-design 模板：系统字体，SVG 放在可横向滚动的容器里。"""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title}</title>
  <style>
    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    :root {{
      --color-paper: {skin['paper']};
      --color-ink: {skin['ink']};
      --color-muted: {skin['muted']};
      --color-accent: {skin['accent']};
      --font-sans: {SANS};
      --font-mono: {MONO};
    }}
    body {{
      font-family: var(--font-sans);
      background: var(--color-paper);
      color: var(--color-ink);
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 3rem 2rem;
    }}
    .frame {{ max-width: 1200px; width: 100%; }}
    .diagram-container {{ width: 100%; overflow-x: auto; }}
    h1 {{ font-size: 1.5rem; font-weight: 600; margin-bottom: 1.5rem; }}
    .nm {{ font-family: var(--font-sans); font-size: 12px; font-weight: 600; }}
    .zh {{ font-family: var(--font-sans); font-size: 12px; font-weight: 500; }}
    .sub {{ font-family: var(--font-mono); font-size: 9px; }}
    .tick {{ font-family: var(--font-mono); font-size: 10px; }}
    .val {{ font-family: var(--font-sans); font-size: 11px; font-weight: 600; }}
    svg {{ width: 100%; min-width: {width}px; display: block; }}
    @media print {{
      .diagram-container {{ overflow-x: visible; }}
      svg {{ min-width: 0; }}
    }}
  </style>
</head>
<body>
  <div class="frame">
    <h1>{title}</h1>
    <div class="diagram-container">
      <svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" role="img" aria-labelledby="{slug}-title {slug}-desc">
        <title id="{slug}-title">{title}</title>
        <desc id="{slug}-desc">{desc}</desc>
        <defs>
          <marker id="arrow" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto"><polygon points="0 0, 8 3, 0 6" fill="{skin['muted']}"/></marker>
          <marker id="arrow-accent" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto"><polygon points="0 0, 8 3, 0 6" fill="{skin['accent']}"/></marker>
          <marker id="arrow-link" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto"><polygon points="0 0, 8 3, 0 6" fill="{skin['accent']}"/></marker>
        </defs>
        <rect width="100%" height="100%" fill="{skin['paper']}"/>
{body}
      </svg>
    </div>
  </div>
</body>
</html>
"""


def label(cx: float, top: float, width: int, text: str, s: dict, anchor: str = "middle") -> str:
    """带纸色遮罩的中文标签：12px、16px 高，遮罩宽度按每个汉字 1em、其他字符 0.6em 估算。"""
    x = cx - width / 2 if anchor == "middle" else cx
    tx = cx if anchor == "middle" else cx + 4
    return (f'        <rect x="{x:g}" y="{top:g}" width="{width}" height="16" rx="2" fill="{s["paper"]}"/>\n'
            f'        <text x="{tx:g}" y="{top + 12.5:g}" class="zh" fill="{s["muted"]}" text-anchor="{anchor}">{text}</text>\n')


# ---------------------------------------------------------------- 1. 计算流程

def pipeline(s: dict) -> str:
    """计算流程：同一套回放与行为评分跑两遍，定标得到冻结参数包，正式计算只读引用它。

    依据：README 的计算流程与三条基本做法，docs/project-architecture.md。
    """
    W, H = 960, 280
    w, h = 160, 64
    c = [48, 288, 496, 752]  # 四列左边界
    r = [48, 176]  # 两行上边界
    nodes = [
        # (列, 行, 名称, 副标, 副标是否等宽, 处理方式)
        (0, 0, "Doris L2", "order / trade / cancel", True, "input"),
        (1, 0, "订单簿回放", "深市撮合 / 沪市还原", False, "backend"),
        (2, 0, "行为证据", "生命周期与行为评分", False, "backend"),
        (3, 0, "定标", "全期估计一次", False, "backend"),
        (0, 1, "L1 与 RQData", "股票池与收益标签", False, "input"),
        (1, 1, "评价", "IC、分组、LightGBM", False, "backend"),
        (2, 1, "正式因子", "深市 344 / 沪市 340", False, "backend"),
        (3, 1, "冻结参数包", "核尺度与结构参数", False, "focal"),
    ]
    fills = {
        "input": (s["paper"], s["muted"]),
        "backend": (s["paper2"], s["border"]),
        "focal": (s["tint"], s["accent"]),
    }
    y1, y2 = r[0] + h // 2, r[1] + h // 2
    out = ["        <!-- 连线先画，节点后画 -->\n"]
    line = '        <line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{col}" stroke-width="{sw}" marker-end="url(#{m})"/>\n'
    mu, ac = s["muted"], s["accent"]
    out.append(line.format(x1=c[0] + w, y1=y1, x2=c[1] - 1, y2=y1, col=mu, sw=1.2, m="arrow"))
    out.append(line.format(x1=c[1] + w, y1=y1, x2=c[2] - 1, y2=y1, col=mu, sw=1.2, m="arrow"))
    out.append(line.format(x1=c[2] + w, y1=y1, x2=c[3] - 1, y2=y1, col=mu, sw=1.2, m="arrow"))
    out.append(line.format(x1=c[3] + w // 2, y1=r[0] + h, x2=c[3] + w // 2, y2=r[1] - 1, col=mu, sw=1.2, m="arrow"))
    out.append(line.format(x1=c[3], y1=y2, x2=c[2] + w + 1, y2=y2, col=ac, sw=1.6, m="arrow-accent"))
    out.append(line.format(x1=c[2] + w // 2, y1=r[0] + h, x2=c[2] + w // 2, y2=r[1] - 1, col=mu, sw=1.2, m="arrow"))
    out.append(line.format(x1=c[2], y1=y2, x2=c[1] + w + 1, y2=y2, col=mu, sw=1.2, m="arrow"))
    out.append(line.format(x1=c[0] + w, y1=y2, x2=c[1] - 1, y2=y2, col=mu, sw=1.2, m="arrow"))
    # 连线标签：横线上方留 6px，竖线右侧留 8px
    out.append(label((c[0] + w + c[1]) / 2, y1 - 22, 56, "单日分页", s))
    out.append(label((c[2] + w + c[3]) / 2, y1 - 22, 76, "601 日观测", s))
    out.append(label((c[2] + w + c[3]) / 2, y2 - 22, 56, "只读引用", s))
    out.append(label((c[0] + w + c[1]) / 2, y2 - 22, 56, "收益标签", s))
    out.append(label(c[2] + w // 2 + 8, (r[0] + h + r[1]) / 2 - 8, 56, "逐日评分", s, anchor="start"))
    out.append("        <!-- 节点 -->\n")
    for col, row, name, sub, mono, kind in nodes:
        x, y = c[col], r[row]
        fill, stroke = fills[kind]
        sw = 1.4 if kind == "focal" else 1
        out.append(f'        <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{s["paper"]}"/>\n')
        out.append(f'        <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>\n')
        out.append(f'        <text x="{x + w // 2}" y="{y + 26}" class="nm" fill="{s["ink"]}" text-anchor="middle">{name}</text>\n')
        cls = "sub" if mono else "zh"
        out.append(f'        <text x="{x + w // 2}" y="{y + 47}" class="{cls}" fill="{s["muted"]}" text-anchor="middle">{sub}</text>\n')
    # 不设图例：数据源从名称可辨，冻结参数包由强调色和“只读引用”标签说明
    return W, H, "".join(out)


# ---------------------------------------------------------------- 2. 持有周期

# 数据：reports/2026-10/2026-10-29-signal-horizon-decay.md「原始收益 A」表。
# 176 个测试日，每笔收益 A = (多头均值 + 空头取负均值) / 2，单位 bp，毛收益。
# 13:00 出场点的 VWAP 越界率偏高（报告已标注），图中不画。
HORIZON_MIN = [5, 10, 20, 30, 60, 90, 114, 145, 175, 205, 235]
HORIZON = {
    "头尾各 1%": [12.44, 17.85, 19.65, 22.74, 27.02, 29.04, 31.53, 29.68, 32.84, 35.25, 33.77],
    "头尾各 5%": [5.96, 8.62, 9.93, 11.62, 14.45, 15.65, 16.97, 15.74, 16.88, 17.30, 17.21],
    "头尾各 10%": [4.42, 6.46, 7.36, 8.37, 10.52, 11.63, 12.99, 12.87, 13.70, 14.08, 14.19],
    "头尾各 20%": [3.32, 4.84, 5.38, 5.93, 7.86, 8.79, 9.70, 9.80, 10.41, 10.81, 11.09],
}
TICKS = [(10, "09:45"), (30, "10:05"), (60, "10:35"), (114, "11:29"), (175, "14:00"), (235, "收盘")]


def horizon(s: dict) -> str:
    W, H = 960, 468
    x0, px_min = 80, 3  # 第 0 分钟在 x=80，每分钟 3px
    yb, px_bp = 360, 8  # 0bp 在 y=360，每 bp 8px

    def X(m):
        return x0 + m * px_min

    def Y(bp):
        return yb - bp * px_bp

    out = []
    out.append(f'        <text x="40" y="24" class="zh" fill="{s["muted"]}">每笔毛收益（bp）</text>\n')
    for v in (0, 10, 20, 40):
        out.append(f'        <line x1="{x0}" y1="{Y(v):g}" x2="{X(240)}" y2="{Y(v):g}" stroke="{s["rule"]}" stroke-width="{1 if v == 0 else 0.8}"/>\n')
    for v in (0, 10, 20, 30, 40):
        out.append(f'        <text x="{x0 - 8}" y="{Y(v) + 3.5:g}" class="tick" fill="{s["muted"]}" text-anchor="end">{v}</text>\n')
    for m, t in TICKS:
        out.append(f'        <line x1="{X(m)}" y1="{yb}" x2="{X(m)}" y2="{yb + 4}" stroke="{s["border"]}" stroke-width="1"/>\n')
        cls = "zh" if t == "收盘" else "tick"
        out.append(f'        <text x="{X(m)}" y="380" class="{cls}" fill="{s["muted"]}" text-anchor="middle">{t}</text>\n')
    out.append(f'        <text x="{(X(0) + X(240)) // 2}" y="404" class="zh" fill="{s["muted"]}" text-anchor="middle">出场时间（09:35 进场，午休不计入持有时间）</text>\n')
    # 30bp 目标线
    out.append(f'        <line x1="{x0}" y1="{Y(30):g}" x2="{X(240)}" y2="{Y(30):g}" stroke="{s["muted"]}" stroke-width="1.2" stroke-dasharray="4,3"/>\n')
    out.append(label(84, Y(30) - 22, 68, "目标 30bp", s, anchor="start"))
    names = list(HORIZON)
    for i, name in enumerate(names):
        col = s["series"][i]
        focal = i == len(names) - 1
        pts = " ".join(f"{X(m)},{Y(v):g}" for m, v in zip(HORIZON_MIN, HORIZON[name]))
        out.append(f'        <polyline points="{pts}" fill="none" stroke="{col}" stroke-width="{2 if focal else 1.5}" stroke-linejoin="round"/>\n')
        if focal:
            for m, v in zip(HORIZON_MIN, HORIZON[name]):
                out.append(f'        <circle cx="{X(m)}" cy="{Y(v):g}" r="4" fill="{col}" stroke="{s["paper"]}" stroke-width="2"/>\n')
    # 直接标注：各线收盘值；重点系列另标 10 分钟值
    for i, name in enumerate(names):
        v = HORIZON[name][-1]
        out.append(f'        <text x="{X(240) + 12}" y="{Y(v) + 4:g}" class="val" fill="{s["ink"]}">{name[4:]}　{v:.1f}</text>\n')
        out.append(f'        <line x1="{X(235) + 2}" y1="{Y(v):g}" x2="{X(240) + 6}" y2="{Y(v):g}" stroke="{s["series"][i]}" stroke-width="2"/>\n')
    v10 = HORIZON[names[-1]][1]
    out.append(f'        <text x="{X(10) + 6}" y="{Y(v10) + 16:g}" class="val" fill="{s["ink"]}">{v10:.1f}</text>\n')
    # 图例
    ly = 424
    out.append(f'        <line x1="40" y1="{ly}" x2="{W - 40}" y2="{ly}" stroke="{s["rule"]}" stroke-width="0.8"/>\n')
    out.append(f'        <text x="40" y="{ly + 24}" class="zh" fill="{s["muted"]}">图例</text>\n')
    for i, name in enumerate(names):
        x = 96 + i * 128
        focal = i == len(names) - 1
        out.append(f'        <line x1="{x}" y1="{ly + 20}" x2="{x + 24}" y2="{ly + 20}" stroke="{s["series"][i]}" stroke-width="{2 if focal else 1.5}"/>\n')
        if focal:
            out.append(f'        <circle cx="{x + 12}" cy="{ly + 20}" r="4" fill="{s["series"][i]}"/>\n')
        out.append(f'        <text x="{x + 32}" y="{ly + 24}" class="zh" fill="{s["ink"]}">{name}</text>\n')
    x = 96 + 4 * 128
    out.append(f'        <line x1="{x}" y1="{ly + 20}" x2="{x + 24}" y2="{ly + 20}" stroke="{s["muted"]}" stroke-width="1.2" stroke-dasharray="4,3"/>\n')
    out.append(f'        <text x="{x + 32}" y="{ly + 24}" class="zh" fill="{s["ink"]}">目标 30bp</text>\n')
    return W, H, "".join(out)


# ---------------------------------------------------------------- 3. 研究时间线

# 数据：internship-dashboard 的 content/chains.json（各任务链的记录起止日期，10-22 复核），
# 10-24 以后的进展取自本仓库 reports/2026-10 与 PLAN。结束日期为 None 表示截至图中日期仍在进行。
AS_OF = dt.date(2026, 10, 30)
TIMELINE = [
    ("上手与论文复现", [("2026-06-23", "2026-07-14", "work")]),
    ("逐笔快照重建", [("2026-06-24", "2026-07-15", "work")]),
    ("迁移服务器与 Doris", [("2026-07-13", "2026-08-10", "work")]),
    ("正式因子框架与补算", [("2026-07-14", "2026-08-10", "work")]),
    ("多模型族比较", [("2026-08-04", "2026-08-24", "work")]),
    ("开盘五分钟因子库", [("2026-08-06", "2026-08-19", "work")]),
    ("撤单相位与深度匹配", [("2026-08-19", "2026-10-15", "work")]),
    ("旧因子定标与 328 列重算", [("2026-08-26", "2026-10-19", "work")]),
    ("LightGBM 因果复算", [("2026-09-18", "2026-09-21", "work")]),
    ("沪市委托还原与定参", [("2026-08-19", "2026-10-24", "work"), ("2026-10-24", None, "now")]),
    ("深市回放修正与 344 列", [("2026-10-17", "2026-10-24", "work"), ("2026-10-24", None, "now")]),
    ("信号周期与新因子", [("2026-10-27", None, "work")]),
]


def timeline(s: dict) -> str:
    W = 960
    d0, d1 = dt.date(2026, 6, 22), dt.date(2026, 11, 1)
    xa, xb = 224, 920
    per_day = (xb - xa) / (d1 - d0).days

    def X(d):
        if isinstance(d, str):
            d = dt.date.fromisoformat(d)
        return xa + (d - d0).days * per_day

    top, row_h = 64, 32
    bottom = top + row_h * len(TIMELINE)
    out = []
    for month in (7, 8, 9, 10):
        x = X(dt.date(2026, month, 1))
        out.append(f'        <line x1="{x:.1f}" y1="{top - 8}" x2="{x:.1f}" y2="{bottom}" stroke="{s["rule"]}" stroke-width="0.8"/>\n')
        out.append(f'        <text x="{x + 4:.1f}" y="{top - 12}" class="zh" fill="{s["muted"]}">{month} 月</text>\n')
    xt = X(AS_OF)
    out.append(f'        <line x1="{xt:.1f}" y1="{top - 8}" x2="{xt:.1f}" y2="{bottom}" stroke="{s["muted"]}" stroke-width="1.2" stroke-dasharray="4,3"/>\n')
    out.append(f'        <text x="{xt - 4:.1f}" y="{top - 12}" class="tick" fill="{s["muted"]}" text-anchor="end">{AS_OF:%m-%d}</text>\n')
    for i, (name, segs) in enumerate(TIMELINE):
        y = top + i * row_h
        out.append(f'        <text x="208" y="{y + 20}" class="nm" fill="{s["ink"]}" text-anchor="end">{name}</text>\n')
        for start, end, kind in segs:
            xs, xe = X(start), X(end or AS_OF)
            if kind == "now":
                fill, stroke, sw = s["tint"], s["accent"], 1.4
            else:
                fill, stroke, sw = s["bar"], s["muted"], 1
            out.append(f'        <rect x="{xs:.1f}" y="{y + 8}" width="{max(xe - xs, 4):.1f}" height="16" rx="4" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>\n')
    ly = bottom + 16
    out.append(f'        <line x1="40" y1="{ly}" x2="{W - 40}" y2="{ly}" stroke="{s["rule"]}" stroke-width="0.8"/>\n')
    out.append(f'        <text x="40" y="{ly + 24}" class="zh" fill="{s["muted"]}">图例</text>\n')
    out.append(f'        <rect x="96" y="{ly + 12}" width="24" height="16" rx="4" fill="{s["bar"]}" stroke="{s["muted"]}" stroke-width="1"/>\n')
    out.append(f'        <text x="128" y="{ly + 24}" class="zh" fill="{s["ink"]}">工作线的记录起止</text>\n')
    out.append(f'        <rect x="272" y="{ly + 12}" width="24" height="16" rx="4" fill="{s["tint"]}" stroke="{s["accent"]}" stroke-width="1.4"/>\n')
    out.append(f'        <text x="304" y="{ly + 24}" class="zh" fill="{s["ink"]}">正在运行的正式计算</text>\n')
    out.append(f'        <line x1="460" y1="{ly + 20}" x2="484" y2="{ly + 20}" stroke="{s["muted"]}" stroke-width="1.2" stroke-dasharray="4,3"/>\n')
    out.append(f'        <text x="492" y="{ly + 24}" class="zh" fill="{s["ink"]}">图中日期</text>\n')
    H = ly + 40
    return W, H, "".join(out)


FIGURES = {
    "pipeline": ("计算流程",
                 "Doris 逐笔数据经订单簿回放得到行为证据；定标用 601 日行为证据估计一次参数并冻结，"
                 "正式因子按冻结参数逐日计算，再结合 L1 与 RQData 的收益标签做评价。",
                 pipeline),
    "horizon": ("持有周期与每笔收益",
                "176 个测试日上，头尾各 1%、5%、10%、20% 四种选股的每笔毛收益都随持有时间上升；"
                "只有头尾各 1% 在 11:29 之后的多数出场时点超过 30bp。",
                horizon),
    "timeline": ("研究时间线",
                 "2026 年 6 月下旬到 10 月底的 12 条研究工作线及其起止；"
                 "深市 344 列正式计算和沪市 340 列定参截至 10 月 30 日仍在运行。",
                 timeline),
}


def main() -> None:
    for name, (title, desc, draw) in FIGURES.items():
        for mode, skin in SKINS.items():
            slug = name if mode == "light" else f"{name}-dark"
            width, height, body = draw(skin)
            html = page(slug, title, desc, width, height, body, skin)
            (OUT / f"{slug}.html").write_text(html, encoding="utf-8", newline="\n")
            print(f"wrote {slug}.html  viewBox 0 0 {width} {height}")


if __name__ == "__main__":
    main()
