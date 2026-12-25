"""仅处理两项、同一明确主体、已发生的肯定命题。范围不明交回人工。"""
import re

SUBJECT = re.compile(r"^(?P<actor>[\u4e00-\u9fff]{1,12}?(?:公司|商行|厂|店|某))已")
ACTION = re.compile(r"(?:交付|移交|签收|退回|寄出|收回|归还|支付|结清|退还|开具|偿还|收取|撤回|通知|确认(?!函)|回复|批准|签署|发送)")
UNSAFE = re.compile(r"[不未无尚将拟如若除待当因倘才则仅或再均曾]|应(?!商)|没有|并非|否认|计划|准备|即使|据称|传闻|"
                    r"必须|需要|同时|以及|随后|之前|之后|分别|可能|据说|听说|要求|同意|委托|代为|拒绝|已经")


def split_claim(claim):
    """只读命题。两个动作都保留原文，第二项省略的相同主体和“已”由首项补齐。"""
    if not isinstance(claim, str) or not re.fullmatch(r"[\u4e00-\u9fff]{8,64}", claim):
        return None
    match = SUBJECT.match(claim)
    if not match or UNSAFE.search(claim) or re.search("并|且|已", match["actor"]):
        return None
    prefix = match[0]
    parts = re.split("并且|且|并", claim[match.end():])
    if len(parts) != 2:
        return None
    first, second = parts
    second = second.removeprefix(prefix) if second.startswith(prefix) else second.removeprefix("已")
    for part in (first, second):
        verb = ACTION.match(part)
        if (not verb or len(ACTION.findall(part)) != 1 or "已" in part
                or not 1 <= len(part[verb.end():]) <= 12):
            return None
    if first == second:
        return None
    return prefix + first, prefix + second


def combine(left, right):
    """两个回答必须来自同一题的同一对原文，禁止跨段凑成完整支持。"""
    if left is None or right is None:
        return None
    result = {}
    for k in "AB":
        pair = (left[k], right[k])
        if any(v not in ("支持", "反驳", "不足") for v in pair):
            raise ValueError("非预期方向")
        result[k] = "反驳" if "反驳" in pair else "支持" if pair == ("支持", "支持") else "不足"
    return result


def review(claim, left, right):
    """仅展示本次核对中的分项、正反出处和缺口，保留同一段内的反证。"""
    parts = split_claim(claim)
    if parts is None or left is None or right is None:
        return {"status": "待核", "items": [], "answer": None}
    answer = combine(left, right)
    items = []
    for part, row in zip(parts, (left, right), strict=True):
        yes = [k for k in "AB" if row[k] == "支持"]
        no = [k for k in "AB" if row[k] == "反驳"]
        items.append(dict(claim=part, supports=yes, refutes=no))
    if any(item["refutes"] for item in items):
        status = "存在反证，核对原文"
    elif "支持" in answer.values():
        status = "同段支持两项，待审核"
    elif all(item["supports"] for item in items):
        status = "依据分散，待确认是否属于同一事项"
    else:
        status = "依据不全，待补证"
    return dict(status=status, items=items, answer=answer)
