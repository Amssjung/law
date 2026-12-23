"""虚构甲卷 50 页、乙卷 50 页。页码须和来源、版本一起使用。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Page:
    key: str
    text: str
    state: str = "read"


def volume(version=1):
    special = {
        "A01": ("云舟项目送达日为四月三日。",),
        "A08": ("", "parse_failed"),
        "A09": ("", "scan"),
        "A17": ("云舟项目尾款已经付清，到账金额为八万元。",),
        "A25": ("云舟项目尾款已付清。", "revoked"),
        "A30": ("青溪仓库收货数量为一百二十件。",),
        "B01": ("云舟项目送达日为四月五日。",),
        "B32": ("青溪入库复点，仅见九十件。",),
        "B50": (("云舟结算单上最后一笔八万元并未入账。"
                 if version == 1 else "云舟结算单上最后一笔八万元已入账。"),),
    }
    for doc in "AB":
        for number in range(1, 51):
            key = f"{doc}{number:02}"
            topic = ("青溪仓库收货数量统计表格式", "云舟项目尾款付清审批流程",
                     "云舟项目送达日期填报指南", "存档目录")[number % 4]
            text = f"第{number}册{topic}。仅供参考，表格留空。" + "档案移交清册及文件分类说明。" * 4
            yield Page(f"{key}-v{version if key == 'B50' else 1}", *special.get(key, (text,)))


def snapshot(version=1):
    pages = [page for page in volume(version) if page.state != "revoked"]
    return ({p.key: p.text for p in pages if p.state == "read"},
            {p.key: p.state for p in pages if p.state != "read"})
