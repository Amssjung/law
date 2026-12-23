"""跨批日期冲突。两页合并超过网关预算，单页仍能完整处理。"""
from apps.practice.evaluation import TIMELINE


def examples():
    appendix = "\n" + "\n".join(f"附页目录第{i}栏，供装订核对。" for i in range(1, 26))
    return [text + appendix for text in TIMELINE]
