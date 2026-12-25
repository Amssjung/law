"""离线复验固定原页，输出待核测试包。没有网络、数据库或发布操作。"""
import argparse
import hashlib
import json
import re
from collections import defaultdict
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

from scripts.ai7.prepare_public import extract, locator
from scripts.r11.catalog import CHANGES, CONTRACT, COURT, VERSIONS
from scripts.r11.reading import reading_copy

PAGES = json.loads(Path(__file__).with_name("pages.json").read_text(encoding="utf-8"))
ARTICLE = re.compile(r"^第[一二三四五六七八九十百千零]+条")
HEADING = re.compile(r"^(?:第[一二三四五六七八九十百零]+[章节]\s|[一二三四五六七八九十]+、|(?:总则|分则|附则)$)")


def compact(value):
    return re.sub(r"\s+", "", value)


class Body(HTMLParser):
    def __init__(self, contract=False):
        super().__init__()
        self.contract = contract
        self.parts = []
        self.depth = self.count = 0

    def handle_starttag(self, tag, attrs):
        if tag == "div":
            selected = (dict(attrs).get("id") == "tex" if self.contract else
                        "txt_txt" in dict(attrs).get("class", "").split())
            if selected:
                self.count += 1
            if selected or self.depth:
                self.depth += 1
        if self.depth:
            if tag in ("script", "style", "iframe", "img", "table", "object", "embed"):
                raise ValueError("原文中存在不能按纯文本核验的内容")
            if tag in ("br", "p", "div"):
                self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.depth and tag in ("p", "div"):
            self.parts.append("\n")
            if tag == "div":
                self.depth -= 1

    def handle_data(self, value):
        if self.depth:
            self.parts.append(value)

    def lines(self, text):
        self.feed(text)
        self.close()
        if self.count != 1 or self.depth:
            raise ValueError("正文容器不唯一或未闭合")
        return [s.strip() for s in "".join(self.parts).splitlines() if s.strip()]


def load_pages(folder):
    if set(PAGES) != {spec.page for spec in VERSIONS}:
        raise ValueError("页面清单与版本不对应")
    pages = {}
    for key, meta in PAGES.items():
        path = folder / (key + ".html")
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 2_000_000:
            raise ValueError(f"{key} 缺页或文件异常")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != meta["sha256"]:
            raise ValueError(f"{key} 原页变化，暂停整理并人工复核版本及差异")
        pages[key] = raw
    return pages


def section(lines, spec):
    if spec.annex:
        # 修改决定引用了旧条号。只在决定之后按附件序号和完整题名双重定位。
        start = lines.index("二十七件民事类司法解释修改后全文") + 1
        offsets = [i for i in range(start, len(lines)) if lines[i] == COURT]
        if len(offsets) != 27:
            raise ValueError("修改决定所附文本数量不符")
        lines = lines[offsets[spec.annex - 1]:(offsets + [len(lines)])[spec.annex]]
        head = compact("".join(lines[:12]))
        if not head.startswith(spec.title + "（") or "2020年12月23日" not in head or "修正）" not in head:
            raise ValueError(f"{spec.key} 附件版本或标题不符")
    if spec.key == "loan08":
        if lines.count("关于审理民间借贷案件适用法律若干问题的规定") != 1:
            raise ValueError("首次修正正文不唯一")
        lines = lines[lines.index("关于审理民间借贷案件适用法律若干问题的规定"):]
    return lines


def numbered(lines, total, key=""):
    records = {}
    current = None
    for line in lines:
        # 担保解释第三部分有三个无标点小标题。不能把其他带括号的实质分项当成标题删掉。
        if key == "security" and line in ("（一）担保合同与担保物权的效力", "（二）不动产抵押", "（三）动产与权利担保"):
            current = None
            continue
        # 首次修正第十三条在引用合同法时被原页拆成两个段落。仅识别该处，不放宽跳号检查。
        if (key == "loan08" and current == "第十三条" and records[current][-1].endswith("《中华人民共和国合同法》")
                and line.startswith("第五十二条以及本规定第十四条")):
            records[current].append(line)
            continue
        match = ARTICLE.match(line)
        if match:
            current = match[0]
            if current != locator(len(records) + 1):
                raise ValueError(f"原文有跳号或重号 {current}")
            records[current] = [line]
        elif HEADING.match(line):
            current = None
        elif current:
            records[current].append(line)
        elif records:
            raise ValueError("存在未归属的正文段落")
    if len(records) != total or any(compact("".join(parts)) == key for key, parts in records.items()):
        raise ValueError(f"条数不符或缺正文 {len(records)}/{total}")
    return {k: "\n".join(v) for k, v in records.items()}


def articles(spec, raw):
    if spec.key in ("code", "terms"):
        old = extract(spec.page, raw)
        if (old["identifier"], old["version"], old["effective"]) != (spec.title, spec.version, spec.effective):
            raise ValueError("与 R6 的版次元数据不一致")
        return old["articles"]
    text = raw.decode("utf-8-sig")
    lines = Body(spec.key == "contract").lines(text)
    body = compact("".join(lines))
    visible = compact(re.sub(r"<[^>]*>", "", text))
    d = date.fromisoformat(spec.effective)
    marker = f"自{d.year}年{d.month}月{d.day}日起施行"
    stamp = {"sale12": "2012年3月31日", "contract": "1999年3月15日"}.get(spec.key, spec.version.split("修正")[0])
    if spec.title not in visible or stamp not in visible or marker not in (visible if spec.key == "sale12" else body):
        raise ValueError(f"{spec.key} 文件题名、版本标记或施行日期不符")
    if spec.key == "reply":
        result = dict(zip(("一、", "二、", "三、"), lines[-3:], strict=True))
        if any(not v.startswith(k) for k, v in result.items()):
            raise ValueError("批复分项不符")
        return result
    return numbered(section(lines, spec), spec.count, spec.key)


def map_changes(docs, pages):
    notes = defaultdict(list)
    changes = []
    if CONTRACT not in docs["code"][locator(1260)] or "同时废止" not in docs["code"][locator(1260)]:
        raise ValueError("未定位废止依据")
    for before, after, deleted, decision in CHANGES:
        old, new = docs[before], docs[after]
        spec = next(v for v in VERSIONS if v.key == after)
        source = compact("".join(Body().lines(pages[spec.page].decode("utf-8-sig"))))
        if spec.annex:
            heading = ("三" if after == "sale20" else "二十七") + "、修改《" + spec.title + "》"
            part = source.split(heading)[1].split("条文顺序作相应调整。")[0]
            if "删除" + "、".join(map(locator, deleted)) + "。" not in part:
                raise ValueError("未定位删除项")
        elif not all(item in source for item in ("将第三十一条删除", "将第三十二条改为第三十一条",
                                                 "将第三十三条改为第三十二条")):
            raise ValueError("首次修正删除及改号依据不完整")
        if len(old) - len(deleted) != len(new):
            raise ValueError("条文增删关系不一致")
        j = 0
        for i, (place, text) in enumerate(old.items(), 1):
            target = None
            if i in deleted:
                change = "删除"
                notes[before, place].append(f"{decision}删除此条，不得对应到新版同号条文。")
            else:
                j += 1
                target = locator(j)
                a = compact(text.removeprefix(place))
                b = compact(new[target].removeprefix(target))
                change = "正文一致" if a == b else "正文变化"
                notes[before, place].append(f"{decision}后顺序对应{target}，{change}。")
                notes[after, target].append(f"{decision}前顺序对应{place}，{change}。")
            changes.append(dict(before=before, after=after, old=place, new=target, change=change, basis=decision))
    return notes, changes


def build(folder, collected):
    if not date(2023, 12, 5) <= collected <= date.today():
        raise ValueError("采集日异常")
    pages = load_pages(folder)
    docs = {spec.key: articles(spec, pages[spec.page]) for spec in VERSIONS}
    notes, changes = map_changes(docs, pages)
    entries = []
    for spec in VERSIONS:
        page = PAGES[spec.page]
        law = spec.key in ("code", "contract")
        if len(docs[spec.key]) != spec.count:
            raise ValueError("版本条数不符")
        for place, text in docs[spec.key].items():
            entries.append(dict(
                jurisdiction="中国大陆", authority="全国人民代表大会" if law else COURT,
                kind="法律" if law else "司法解释", identifier=spec.title, version=spec.version,
                locator=place, text=text, language="简体中文", translation=False,
                conditions="公开历史快照，待专业复核。未排除后续变更。" + spec.scope,
                transition=spec.transition + "".join(notes[spec.key, place]),
                effective=spec.effective, expires=spec.expires, verified_on=collected.isoformat(),
                source=page["url"], test_source_sha256=page["sha256"],
            ))
    return dict(label=f"TEST-法源沿革待核-{collected}", through=collected.isoformat(), entries=entries), changes


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("folder", type=Path)
    cli.add_argument("--collected", type=date.fromisoformat, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    pack, changes = build(args.folder, args.collected)
    args.output.mkdir(parents=True, exist_ok=False)
    for name, data in (("test-pack", pack), ("changes", changes)):
        path = args.output / f"{name}.json"
        with path.open("x", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(name, path.stat().st_size, "bytes", hashlib.sha256(path.read_bytes()).hexdigest())
    with (args.output / "reading.html").open("x", encoding="utf-8") as out:
        out.write(reading_copy(pack, changes))
    print("pages", len(PAGES), "versions", len(VERSIONS), "entries", len(pack["entries"]), "changes", len(changes))


if __name__ == "__main__":
    main()
