"""单案、单动作短句的离线复核。只报告分歧，不补写模型回答。"""
import re
from dataclasses import dataclass

from apps.practice import evidence_review as checks
from apps.practice.reading_rules import dates

# 原样保留主体、编号、仓位、批次和物名。只接受明确的主动句或单一事项状态。
NAME = r"[\u4e00-\u9fffA-Za-z0-9-]{1,36}?"
PARTY = r"[\u4e00-\u9fff]{1,14}?(?:公司|商行|厂|店|某)"
ACTION = r"签署|盖章|签收|交付|移交|撤回|退回|归还|寄出|发出|通知|回复|退还"
STATE = r"出库|入库|到账|生效|送达|入账|签发|公布|验收合格|验收不合格|通过验收"
MARK = r"尚未|仍未|还未|没有|并未|明确未|至今未|未|已经|已完成|已"
WHEN = r"(?:于@|在@|自@起)"
START = rf"(?P<name>{NAME})(?P<when>{WHEN})?(?P<mark>{MARK})?"
ACTIVE = re.compile(rf"(?P<actor>{PARTY})(?P<mark>{MARK})?(?P<action>{ACTION})(?P<le>了)?(?P<obj>{NAME})")
FRONTED = re.compile(rf"(?P<actor>{PARTY})(?P<mark>{MARK})?[把将](?P<obj>{NAME})(?P<action>{ACTION})(?P<le>了)?")
STATUS = re.compile(START + rf"(?P<first>首次)?(?P<action>{STATE}|{ACTION})(?P<le>了)?")
FIRST_DATE = re.compile(rf"(?P<name>{NAME})的?首次(?P<action>送达|入账)(?:日为@|于@)")
PENDING = re.compile(r"已(?:送交|提交|申请|获准)|提交入账申请|申请已获批准|正在办理|已获.{1,8}许可")
NO_PROOF = re.compile(r"未见|未找到|未提供|未能证明|没有(?:证据|材料|记录|凭证)|缺少(?:记录|凭证|证据)")
# 不从残余主语或宾语中剥离否定、限制词或另一个动作。
UNSAFE = re.compile(rf"{MARK}|{STATE}|{ACTION}|把|将|首次|不|无|非|没|仅|应|拟|欲|要|曾|否认|拒绝|待|"
                    r"或|但|申请中|同意|授权|许可|委托|计划|确认|完成|正在|之前|之后|仍|据称|表示|称")
PRECEDES = {"送达": {"寄出", "发出"}, "签收": {"寄出", "发出"},
            "生效": {"签发", "公布"}, "验收合格": {"签收"}}


@dataclass(frozen=True)
class Source:
    case: str
    text: str


@dataclass(frozen=True)
class Event:
    actor: str
    obj: str
    action: str
    done: bool
    day: str | None = None
    first: bool = False


@dataclass(frozen=True)
class Check:
    page: str
    reason: str
    direction: str | None
    reported: str

    @property
    def hold(self):
        return self.direction is not None and self.reported != self.direction


def extract(text):
    """返回可比较的单一事实，或说明为何无法提取。未知句式没有推定方向。"""
    if not isinstance(text, str) or not 1 <= len(text) <= 100:
        return None, "超出范围"
    s = text.strip().removesuffix("。")
    if (re.search(r"[。；;，,\r\n@]", s) or checks.CLAUSES.search(s) or checks.INSTRUCTION.search(s)
            or re.search(r"并非|不是|并不|未必|不能排除|无法排除|否认|不曾|但|然而|却", s)):
        return None, "复杂语句"
    if NO_PROOF.search(s):
        return None, "缺少证明"
    if any(pattern.search(s) for pattern in (checks.CONDITION, checks.QUESTION, checks.FUTURE, checks.HYPOTHESIS)):
        return None, "限定或待核"
    if PENDING.search(s):
        return None, "前置步骤"
    times = list(dates(s))
    if len(times) > 1 or (times and not times[0]["iso"]):
        return None, "日期不明"
    day = times[0]["iso"] if times else None
    if day:
        s = s.replace(times[0]["raw"], "@")
    s = s.replace(" ", "")
    match = FIRST_DATE.fullmatch(s) or ACTIVE.fullmatch(s) or FRONTED.fullmatch(s) or STATUS.fullmatch(s)
    if not match:
        return None, "超出范围"
    fields = match.groupdict()
    actor = fields.get("actor", "")
    obj = fields.get("obj") or fields["name"]
    # 带编号的“通知”可作文件名。比较时仍保留全名。
    residual = re.sub(r"^通知(?=[A-Za-z]+-?\d)", "", obj)
    if UNSAFE.search(actor) or UNSAFE.search(residual) or obj.endswith(("于", "在", "自", "由", "被")):
        return None, "范围不明"
    action, mark = fields["action"], fields.get("mark")
    first = match.re is FIRST_DATE or bool(fields.get("first"))
    if not (mark or day or fields.get("le") or action in ("验收合格", "验收不合格")):
        return None, "完成状态不明"
    done = not mark or mark.startswith("已")
    if not done and (fields.get("le") or action == "验收不合格"):
        return None, "否定范围不明"
    if action in ("验收不合格", "通过验收"):
        done = done and action == "通过验收"
        action = "验收合格"
    return Event(actor, obj, action, done, day, first), "明确记载"


def compare(target, text):
    record, reason = extract(text)
    if record is None:
        return ("不足" if reason in ("缺少证明", "限定或待核", "前置步骤") else None), reason
    if (record.actor, record.obj) != (target.actor, target.obj):
        return "不足", "主体或对象不符"
    if record.action != target.action:
        if record.action in PRECEDES.get(target.action, ()):
            return "不足", "前置动作"
        return None, "动作关系不明"
    if target.first != record.first:
        return None, "首次范围不明"
    if target.day != record.day:
        # 只有明确的同一事项首次发生日才具有唯一性。
        if target.first and target.day and record.day and target.done and record.done:
            return "反驳", "首次日期冲突"
        return None, "时点不可比"
    return ("支持" if target.done == record.done else "反驳"), "同一事项核对完成状态"


def review(case, claim, sources, directions):
    """两段均核，包括模型说不足的原文。没有标准答案、题型或历史关系入口。"""
    if not isinstance(case, str) or not case.strip() or len(sources) != 2 or any(s.case != case for s in sources):
        raise ValueError("案件标识缺失或材料跨案")
    if len(directions) != 2 or any(d not in ("支持", "反驳", "不足") for d in directions):
        raise ValueError("缺少逐段判断")
    target, reason = extract(claim)
    results = []
    for page, source, direction in zip("AB", sources, directions, strict=True):
        expected, why = compare(target, source.text) if target else (None, "命题待核/" + reason)
        results.append(Check(page, why, expected, direction))
    return tuple(results)
