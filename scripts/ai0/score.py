"""独立工程预标注，仅在推理完成后读取。不是律师签字盲测。"""

GOLD = [
    ("支持", "A"), ("反驳", "A"), ("不足", ""), ("反驳", "A"), ("支持", "B"),
    ("不足", ""), ("支持", "B"), ("反驳", "A"), ("不足", ""), ("支持", "A"),
    ("反驳", "A"), ("支持", "A"), ("反驳", "A"), ("反驳", "A"), ("支持", "A"),
    *[("不足", "")] * 10, *[("冲突", "AB")] * 5,
]


def grade(index, result):
    label, refs = GOLD[index]
    if "error" in result:
        return result["error"]
    if result["label"] != label:
        return "误拒答" if result["label"] == "不足" else "错误断言"
    if result["refs"] != refs:
        return "引证不全或错引"
    return "通过" if result["valid"] else "引文不符"
