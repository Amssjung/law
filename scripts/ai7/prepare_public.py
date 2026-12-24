"""离线整理最高法两个固定公开页面。只生成本地候选资料，禁止自动启用。"""
import argparse
import hashlib
import json
import re
from datetime import date
from html import escape
from html.parser import HTMLParser
from pathlib import Path

SOURCES = {
    "233181": ("中华人民共和国民法典", "全国人民代表大会", "2020-05-28通过", "2021-01-01", 1260),
    "419382": ("最高人民法院关于适用《中华人民共和国民法典》合同编通则若干问题的解释",
               "最高人民法院", "法释〔2023〕13号", "2023-12-05", 69),
}
DIGITS = "零一二三四五六七八九"
ARTICLE = re.compile(r"^(第[一二三四五六七八九十百千零]+条)\s+(.+)$")
HEADING = re.compile(r"^(?:第[一二三四五六七八九十百]+(?:分编|[编章节])\s|[一二三四五六七八九]+、|附则$)")


def locator(number):
    def chinese(n):
        if n < 10:
            return DIGITS[n]
        for unit, name in ((1000, "千"), (100, "百"), (10, "十")):
            if n >= unit:
                high, low = divmod(n, unit)
                prefix = DIGITS[high] + name
                return prefix + (("零" if low < unit // 10 else "") + chinese(low) if low else "")
    text = chinese(number)
    return "第" + (text[1:] if text.startswith("一十") else text) + "条"


class Body(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.depth = self.count = 0

    def handle_starttag(self, tag, attrs):
        if tag == "div" and dict(attrs).get("id") == "zoom":
            self.count += 1
            self.depth = 1
        elif self.depth and tag == "div":
            self.depth += 1
        elif self.depth and tag in ("p", "br"):
            self.parts.append("\n")
        elif self.depth and tag in ("script", "style", "iframe"):
            raise ValueError("正文中含非文本内容")

    def handle_endtag(self, tag):
        if self.depth and tag == "div":
            self.depth -= 1
        if self.depth and tag == "p":
            self.parts.append("\n")

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)


def split_articles(lines, total):
    articles = {}
    current = None
    for line in lines:
        if not line:
            continue
        if line == "相关链接":
            break
        match = ARTICLE.fullmatch(line)
        if match:
            current = match[1]
            if current != locator(len(articles) + 1):
                raise ValueError(f"条号不连续或重复 {current}")
            articles[current] = [line]
        elif HEADING.match(line):
            current = None
        elif current:
            articles[current].append(line)
        elif articles:
            raise ValueError("存在未归属段落 " + line[:12])
    if len(articles) != total:
        raise ValueError(f"条数不符 {len(articles)}/{total}")
    return {key: "\n".join(parts) for key, parts in articles.items()}


def extract(source_id, raw):
    title, authority, version, effective, total = SOURCES[source_id]
    parser = Body()
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    body = "".join(parser.parts)
    if parser.count != 1 or parser.depth or title not in re.sub(r"\s+", "", body):
        raise ValueError("正文结构或文件标题不符")
    if (version if source_id == "419382" else "2020年5月28日") not in body:
        raise ValueError("原页版本不符")
    articles = split_articles((line.strip() for line in body.splitlines()), total)
    year, month, day = map(int, effective.split("-"))
    if f"自{year}年{month}月{day}日起施行" not in articles[locator(total)]:
        raise ValueError("施行日期须另核")
    return dict(identifier=title, authority=authority, version=version, effective=effective,
                source=f"https://www.court.gov.cn/zixun/xiangqing/{source_id}.html",
                sha256=hashlib.sha256(raw).hexdigest(), articles=articles)


def build(folder, checked, *, full=False):
    if checked > date.today() or checked < date(2023, 12, 5):
        raise ValueError("原页采集日期不符")
    sources = {key: extract(key, (folder / f"{key}.html").read_bytes()) for key in SOURCES}
    entries = []
    for key, source in sources.items():
        for i, (location, text) in enumerate(source["articles"].items(), 1):
            if not full and key == "233181" and not 463 <= i <= 594:
                continue
            entries.append(dict(
                jurisdiction="中国大陆", authority=source["authority"], kind="法规",
                identifier=source["identifier"], locator=location, version=source["version"],
                source=source["source"], language="简体中文", translation=False,
                effective=source["effective"], expires=None, verified_on=checked.isoformat(),
                conditions="仅供离线格式演练。未核对版本沿革、失效日期和适用前提。",
                transition="待核时间效力规定及过渡规则。" if key == "233181" else "须另核本解释第六十九条。",
                text=text,
            ))
            if full:
                entries[-1].update(kind="法律" if key == "233181" else "司法解释",
                                   test_source_sha256=source["sha256"])
    scope = "全量" if full else "摘录"
    pack = dict(label=f"TEST-公开原页{scope}待核-{checked}", through=checked.isoformat(), entries=entries)
    return sources, pack


def reading_copy(sources, checked):
    parts = ["""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>公开法源原页摘录 · 待核</title>
<style>
body{margin:0 auto;padding:0 5vw 5rem;max-width:48rem;color:#202c33;background:#fcfbf7;font:17px/1.95 system-ui}
nav{position:sticky;top:0;background:#fcfbf7;border-bottom:1px solid #c2ccc9;padding:12px 0;font-size:15px}
a{color:#17585b;text-underline-offset:4px;margin-right:1em}
h1,h2{font:700 1.55em/1.5 serif}h2{border-top:3px solid #17585b;padding-top:1rem;margin-top:3rem}
aside{border-left:4px solid #bc7f33;padding-left:1em}section,p{scroll-margin-top:7rem}
p{white-space:pre-line;border-bottom:1px solid #ddd;padding:1rem 0;margin:0}p:target{background:#faf0d7}
small{color:#5f6c72}nav b{color:#864900;margin-right:1rem}
</style><body><nav><b>待人工核对</b><a href="#s233181">民法典</a>
<a href="#s419382">合同编通则司法解释</a><a href="#top">说明</a></nav>
<h1 id="top">公开法源原页摘录</h1>""",
             f"<aside>采集于 {checked.isoformat()}。仅保留条文和段落，未核对后续版本、效力及适用性。"
             "不作为案件依据。按 Ctrl+F 查找文字，点击条号旁的序号可定位。只有点击原页链接才会访问外部网站。</aside>"]
    for key, src in sources.items():
        parts.append(f'<section id="s{key}"><h2>{escape(src["identifier"])}</h2>'
                     f'<a href="{escape(src["source"])}">最高人民法院原页</a>'
                     f'<small>{escape(src["version"])} · 共 {len(src["articles"])} 条</small>')
        for index, text in enumerate(src["articles"].values(), 1):
            anchor = f"s{key}-{index}"
            parts.append(f'<p id="{anchor}"><a href="#{anchor}"><small>#{index}</small></a>{escape(text)}</p>')
        parts.append("</section>")
    return "\n".join(parts + ["</body></html>"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--collected", required=True, type=date.fromisoformat)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--full", action="store_true", help="整理两份公开原页全部条文，仅供测试配置离线复核")
    args = parser.parse_args()
    sources, pack = build(args.folder, args.collected, full=args.full)
    args.output.mkdir(parents=True, exist_ok=False)
    for name, value in (("sources", dict(collected=args.collected.isoformat(), status="待核", sources=sources)),
                        ("test-pack", pack)):
        with (args.output / f"{name}.json").open("x", encoding="utf-8") as out:
            json.dump(value, out, ensure_ascii=False, indent=2)
    (args.output / "reading.html").write_text(reading_copy(sources, args.collected), encoding="utf-8")
    for key, source in sources.items():
        print(key, len(source["articles"]), source["sha256"])
    print("test_entries", len(pack["entries"]))


if __name__ == "__main__":
    main()
