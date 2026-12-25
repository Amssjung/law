"""从已校验的条文构建可直接打开的本地对照页，无脚本与网络资源。"""
from collections import defaultdict
from html import escape

from scripts.r11.catalog import VERSIONS

STYLE = """
*{box-sizing:border-box}body{margin:0;color:#203331;background:#fbfaf6;font:16px/1.75 system-ui}
.layout{display:grid;grid-template-columns:285px minmax(0,1fr);margin:auto;max-width:1350px}
nav{background:#143936;color:#f0f7ed;padding:28px 20px;position:sticky;top:0;height:100vh;overflow:auto}
a{color:#106259;text-underline-offset:.2em}nav a{color:inherit;text-decoration:none;display:block;
padding:7px 8px;border-bottom:1px solid #ffffff25;line-height:1.45;font-size:14px}
nav a:hover,nav a:focus{background:#ffffff18}nav small{color:#99ccc0}nav b{font-size:20px}
main{padding:40px clamp(20px,5vw,75px);min-width:0}h1,h2{font-family:serif;line-height:1.45}
h1{font-size:2.1em;margin:10px 0}h2{font-size:1.55em;margin:0 0 10px}
section{border-top:2px solid #18695f;padding:24px 0;margin-top:32px}
aside{background:#f6eedb;color:#674514;padding:14px 18px;border-left:4px solid #b68531}
article{border-bottom:1px solid #c9d6cf;scroll-margin:16px;padding:15px 0}
article:target{background:#faf0cf;outline:8px solid #faf0cf}article p{font:18px/1.9 serif;white-space:pre-wrap;margin:6px 0}
.jump{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}.jump a{background:#e1eee9;border-radius:3px;padding:3px 11px}
small{color:#536b66}article a{margin-right:14px;font-size:14px}.warn{color:#8b431a}section:target h2{color:#12665e}
@media(max-width:770px){.layout{display:block}nav{height:auto;max-height:260px;position:static}main{padding:20px}}
@media print{nav,.jump{display:none}.layout{display:block}section{break-before:page}article{break-inside:avoid}}
"""


def reading_copy(pack, changes):
    links = defaultdict(list)
    versions = {v.key: v for v in VERSIONS}
    anchors = {}
    by_version = defaultdict(list)
    for row in pack["entries"]:
        by_version[row["identifier"], row["version"]].append(row)
    nav, sections = [], []
    for spec in VERSIONS:
        rows = by_version[spec.title, spec.version]
        if len(rows) != spec.count:
            raise ValueError("阅读页条数不符")
        for i, row in enumerate(rows, 1):
            anchors[spec.key, row["locator"]] = f"{spec.key}-{i}"
        short = spec.title.removeprefix("最高人民法院关于").removeprefix("适用《中华人民共和国民法典》")
        nav.append(f'<a href="#{spec.key}">{escape(short)}<br><small>{spec.effective} · {spec.count} 项</small></a>')
    for change in changes:
        before, after = (change["before"], change["old"]), (change["after"], change["new"])
        if not after[1]:
            links[before].append(f'<small class="warn">{escape(change["basis"])}删除该条</small>')
            continue
        for src, dst, caption in ((before, after, "后一版"), (after, before, "前一版")):
            label = f'{caption} · {versions[dst[0]].effective} · {dst[1]} · {change["change"]}'
            links[src].append(f'<a href="#{anchors[dst]}">{escape(label)}</a>')
    for spec in VERSIONS:
        rows = by_version[spec.title, spec.version]
        sections.append(f'<section id="{spec.key}"><h2>{escape(spec.title)}</h2>'
                        f'<b>{escape(spec.version)}</b> · 本版起日 {spec.effective} · 首个失效日 {spec.expires or "未列明"}'
                        f' <a href="{escape(rows[0]["source"])}" target="_blank" rel="noreferrer noopener">官方原页 ↗</a>'
                        f'<p>{escape(spec.scope)}{escape(spec.transition)}</p>')
        for i, row in enumerate(rows, 1):
            key = spec.key, row["locator"]
            sections.append(f'<article id="{anchors[key]}"><small>{spec.effective} · {i} / {spec.count}</small>'
                            f'<p>{escape(row["text"])}</p>{"".join(links[key])}'
                            f' <a href="#{spec.key}">回到本版</a> <a href="#top">目录</a></article>')
        sections.append("</section>")
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="referrer" content="no-referrer"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>民事法源沿革 · 待核阅读本</title><style>{STYLE}</style></head>
<body id="top"><div class="layout"><nav aria-label="版本目录"><b>民事法源沿革</b><br>
<small>本地阅读本 · 目录可滚动</small>{"".join(nav)}</nav><main>
<small>采集日 {escape(pack["through"])}　/　{len(VERSIONS)} 个版本　/　{len(pack["entries"])} 条及分项</small>
<h1>按版本对照原文</h1>
<aside>待专业复核，不可作为办案依据。未核尽后续修改和废止，未列失效日不表示现行有效。
只展示条文或批复分项，完整公告请打开官方原页。条号顺序对应不代表法律含义一致。</aside>
<p>按 Ctrl+F 搜索正文。买卖合同及民间借贷条文下方有版本跳转。正文比较忽略条号和排版空白，保留标点差异。</p>
<div class="jump"><a href="#sale12-24">买卖合同改号示例</a><a href="#loan08-32">借贷新旧规定</a>
<a href="#time-20">跨期合同</a><a href="#code-1260">废止依据</a></div>
{"".join(sections)}</main></div></body></html>"""
