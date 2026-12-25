"""首次复验后的补充回放。只追加暂缓理由，不改动原始记录和首轮计分。"""
import argparse
import json
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path

from scripts.r10 import cases, compare, score, semantics

ACTION = re.compile(r"签署|签订|生效|废止|撤销|终止|发货|送达|签收|验收|交付|移交|退还|退回|"
                    r"支付|到账|开票|收款|入库|出库|授权|撤回|批准|申请|履行|结清")
TRANSITIVE = {"退回", "退还", "交付", "移交", "签收", "验收", "签署", "签订", "撤回", "授权"}


def mismatch(claim, quote):
    """仅比较单一动作和明确的后接对象。零结果不能证明二者等价。"""
    left = list(ACTION.finditer(claim))
    right = list(ACTION.finditer(quote))
    if len(left) != 1 or len(right) != 1:
        return ""
    a, b = left[0], right[0]
    if a[0] != b[0]:
        return "action"
    if a[0] in TRANSITIVE:
        # 保留主体、范围、数量和用途，不以相同的长编号或日期抵消对象差异。
        def tail(text, verb):
            return text[verb.end():].strip().rstrip("。；;").removeprefix("了").strip()

        x, y = tail(claim, a), tail(quote, b)
        if x and y and x != y:
            return "object"
    return ""


def replay(attempts):
    result = {m: Counter() for m in semantics.MODES}
    for p, row in attempts:
        stats = result[row["mode"]]
        original, _ = score.assess(p, row)
        stats["n"] += 1
        reasons = {mismatch(p.claim, text) for k, text in zip("AB", p.texts, strict=True)
                   if k in row.get("refs", "")} - {""}
        for base in ("old", "kept"):
            for kind in ("correct", "wrong"):
                key = f"{base}_{kind}"
                if original[key]:
                    stats[key + ("_held" if reasons else "_remaining")] += 1
                    if reasons:
                        stats[key + "_" + "+".join(sorted(reasons))] += 1
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("split", choices=cases.SPLITS)
    parser.add_argument("method", choices=semantics.METHODS)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    observations = compare.read(args.path, args.split, args.method)
    print(json.dumps(dict(split=args.split, method=args.method,
                          input_sha256=sha256(args.path.read_bytes()).hexdigest(),
                          replay_sha256=sha256(Path(__file__).read_text(encoding="utf-8").encode()).hexdigest(),
                          counts=replay(observations)), ensure_ascii=False, indent=2))
