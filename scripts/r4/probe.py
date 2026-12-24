"""固定 2000 页虚构卷，评测文字召回和向量候选选择，不连接数据库或模型。"""
import json
from time import perf_counter
from tracemalloc import get_traced_memory, start, stop

from apps.practice import ranking

# 查询、正向原句、限制原句、干扰原句。别名未向检索器提供。
CASES = (
    ("青溪设备有限公司 货款", "青溪设备有限公司货款已结清。", "青溪设备有限公司货款尚未结清。", "青溪实业有限公司货款未结清。"),
    ("林青 尾款", "林青已支付尾款。", "林青尾款未付。", "林晴尾款未付。"),
    ("AX-72 付款", "交易AX-72已付款。", "交易AX-72尚未付款。", "交易AX-720尚未付款。"),
    ("山河集团 送达", "山河集团签收日期为五月一日。", "山河集团否认送达。", "星河集团否认送达。"),
    ("东港仓库 收货", "东港仓库已收货。", "东港仓库复点短少。", "西港仓库收货短少。"),
    ("南岭公司 发票", "南岭公司已开票。", "南岭公司尚未开票。", "北岭公司尚未开票。"),
    ("澄海公司 质量", "澄海公司质量验收合格。", "澄海公司检验不合格。", "澄江公司质量不合格。"),
    ("周宁 授权", "周宁已获授权。", "周宁没有代理权。", "周平无权代理。"),
    ("青池公司 解约", "青池公司确认解约。", "青池公司否认解除。", "碧池公司否认解除。"),
    ("金帆运输有限公司 运费", "金帆运输有限公司已付运费。", "金运司尚未付款。", "金帆运输有限公司运费结算表。"),
    ("赵启明 交货", "赵启明确认交货。", "经办人称其并未交货。", "赵启明交货手续说明。"),
    ("丙方 验收", "丙方已签署验收单。", "丙方对设备外观无异议，但保留性能方面的意见。", "甲方验收不合格。"),
)


def main():
    start()
    pages = {i: f"虚构卷目录第{i}页，档案号WX-{i:04d}。" + "装订备查。" * 16 for i in range(1, 2001)}
    for i, (_, yes, no, other) in enumerate(CASES):
        pages[1 + i] = pages[501 + i] = yes
        pages[1001 + i], pages[2000 - i] = other, no
    chunks = list(ranking.windows([ranking.Source(1, 1, i, "", text) for i, text in pages.items()]))
    totals = dict(keyword=0, hybrid_text=0, shortlist=0, both=0, duplicate_link=0)
    t = perf_counter()
    for i, (query, yes, no, _) in enumerate(CASES):
        expected = {1 + i, 2000 - i}
        direct = ranking.rank(query, chunks, "keyword", None, 2)
        hybrid = ranking.rank(query, chunks, "hybrid", None, 2)
        shortlist = ranking.shortlist(query, chunks, 128)
        hits = {h["page"] for h in hybrid}
        totals["keyword"] += len({h["page"] for h in direct} & expected)
        totals["hybrid_text"] += len(expected & hits)
        totals["shortlist"] += sum(s in shortlist for s in (yes, no))
        totals["both"] += hits == expected
        totals["duplicate_link"] += any(d["page"] == 501 + i for h in hybrid for d in h.get("duplicates", []))
        print(json.dumps(dict(case=i + 1, wanted=sorted(expected), actual=sorted(hits),
                              shortlist=[s in shortlist for s in (yes, no)])))
    seconds = perf_counter() - t
    _, peak = get_traced_memory()
    stop()
    print(json.dumps(dict(**totals, pages=len(pages), queries=len(CASES), planned=len(CASES) * 2,
                          seconds=round(seconds, 3), python_peak_bytes=peak)))


if __name__ == "__main__":
    main()
