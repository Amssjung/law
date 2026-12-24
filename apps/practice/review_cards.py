"""人工维护的核对卡。只提供质疑方向，不能把假设回填为案情。"""
import hashlib
import json
import re

CARDS = {
    "acceptance": {
        "check": "核对检验条款和双方签署记录，签收与质量验收分开判断。",
        "scope": "从收货记录判断质量验收时",
        "challenge": "收件人可能只清点了数量，签收记录能否证明质量合格？",
        "exception": "如有明确验收约定或另附检验结论，需核对适用批次、签署人和检验范围。",
    },
    "payer": {
        "check": "核对付款主体、委托关系、流水和款项归属。",
        "scope": "把一笔支付归入本次结算时",
        "challenge": "可能存在代付、预付款或多笔交易，如何确定清偿对象和余额？",
        "exception": "有明确用途或对账确认时，仍要比对交易编号、金额与后续冲退。",
    },
    "date": {
        "check": "核对日期、批次及原始凭证，保留相反记录。",
        "scope": "同批次动作出现不同日期时",
        "challenge": "不同日期可能对应分次履行或补记，是否确属同一交易和同一动作？",
        "exception": "如有更正说明，保留原始版本并核对更正人、时间和对应凭证。",
    },
    "authority": {
        "check": "核对授权范围和有效期，区分谈判与签约权限。",
        "scope": "从磋商记录判断签约权限时",
        "challenge": "经办人可能仅负责沟通，哪些材料能证明其签约权限？",
        "exception": "若另有授权文件或后续确认，核对事项、期限和确认主体。",
    },
}
TRIGGERS = {
    "acceptance": re.compile(r"已签收|已收货|已收到.{0,12}货物"),
    "payer": re.compile(r"已付款|已支付|已汇款|已转账|代付了"),
    "authority": re.compile(r"负责谈判|参与谈判|参加磋商|负责磋商"),
}


def fingerprint(code):
    return hashlib.sha256(json.dumps(CARDS[code], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
