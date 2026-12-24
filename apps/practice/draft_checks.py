"""文书的独立核对。仅使用当前方案、交易和原页，不采信草稿自报的依据。"""
import re
from decimal import Decimal

from apps.practice import legal_sources, payment_terms
from apps.practice.amount_mentions import amounts
from apps.practice.ledger import normalize_serial
from apps.practice.model_access import current_materials
from apps.practice.models import DecisionRecord, FactStatement, MaterialPage
from apps.practice.skills import negotiation_only, transactions_on_page
from apps.practice.team_analysis import digest

BALANCE = re.compile(r"尚欠|仍欠|余欠|欠付|未付清?金额|余额|剩余应付|尚应支付|还欠|未付货款|尚未支付")
LEGAL = re.compile(r"《|第[零〇一二三四五六七八九十百千万\d]+条|依照法律|依据法律|法律规定")
SPECULATION = re.compile(r"推测|猜测|假设|据说|资金紧张|周转困难|疑似")
COMMON = "反对使用本稿。"
STALE = "核算依据不完整或已变更，请重新核对原件、归属及交易后再核算。"


def recompute(decision):
    """从核算所指向的每条收入重算，不能用和解金额或其他案件的同额流水替代。"""
    matter = decision.matter
    facts = FactStatement.objects.filter(matter=matter)
    active = facts.filter(status=FactStatement.CONFIRMED, attribution="this_matter",
                          direction="income").exclude(origin="balance")
    transactions = set(active.values_list("ledger_transaction_id", flat=True))
    if not decision.basis_balance_id:
        return None, [], [], []
    balance = facts.filter(pk=decision.basis_balance_id, origin="balance", status=FactStatement.CONFIRMED).first()
    if not balance or not balance.balance_sources:
        return None, [], [STALE], []
    sources = balance.balance_sources
    receipts = sources["receipts"]
    seen, total, cites, pages = set(), Decimal(0), [], []
    for index, source in enumerate([sources["claim"], *receipts]):
        fact = facts.select_related("ledger_transaction").filter(
            pk=source["id"], record_version=source["version"], source_material_id=source["material_id"],
            source_page=source["page"], attribution=source["attribution"]).first()
        if (not fact or fact.amount is None or str(fact.amount) != source["amount"]
                or (fact.currency or "CNY") != balance.currency or fact.currency != source["currency"]):
            return None, [], [STALE], []
        if not index:
            if fact.kind != FactStatement.CLIENT_CLAIM:
                return None, [], [STALE], []
            total = fact.amount
            label = "客户陈述，非确权金额"
        else:
            txn = fact.ledger_transaction
            if (not txn or txn.pk != source["transaction_id"] or txn.pk in seen or txn.matter_id != matter.pk
                    or txn.amount != fact.amount or txn.amount <= 0 or txn.currency != balance.currency
                    or txn.direction != "income" or not normalize_serial(txn.serial)
                    or fact.status != FactStatement.CONFIRMED or fact.attribution != "this_matter"
                    or fact.direction != "income" or not fact.source_material_id):
                return None, [], [STALE], []
            seen.add(txn.pk)
            total -= txn.amount
            label = f"已确认收入 · 交易 #{txn.pk}"
        location = f"事实 #{fact.pk} 第 {fact.record_version} 版"
        if fact.source_material_id:
            page = MaterialPage.objects.filter(material__in=current_materials(matter),
                material_id=fact.source_material_id, material__version_number=source["material_version"],
                page_number=fact.source_page, status=MaterialPage.EXTRACTED).first()
            if not page or not page.text.strip():
                return None, [], [STALE], []
            pages.append(digest(page.text))
            location += f" · 材料 #{fact.source_material_id} 第 {source['material_version']} 版第 {fact.source_page} 页"
            if index:
                rows = [row for row in transactions_on_page(page.text)
                        if normalize_serial(row["serial"]) == normalize_serial(txn.serial)]
                if (len(rows) != 1 or rows[0]["ambiguous"] or rows[0]["amount"] != txn.amount
                        or rows[0]["currency"] != txn.currency or rows[0]["direction"] != txn.direction):
                    return None, [], [STALE], []
                pages.append(digest([txn.pk, txn.serial, str(txn.amount), txn.direction, txn.currency]))
        cites.append(dict(label=label, source=location, text=f"{fact.amount} {balance.currency} · {fact.body}"))
    if not receipts or total != balance.amount or total < 0:
        return None, [], [STALE], []
    cites.append(dict(label="条件核算，非和解余款", source=f"核算 #{balance.pk}",
                      text=f"{total:.2f} {balance.currency}"))
    errors = [] if transactions == seen else ["有本案已确认收入尚未纳入该核算，请核对是否属于同一笔债权。"]
    return (total, balance.currency), cites, errors, pages


def limited_authority(value):
    compact = re.sub(r"[\s，。、；：,.!?！？]", "", value)
    return negotiation_only(value) or bool(re.search(
        r"仅(?:限|可|能|允许|同意|授权)?(?:协商|谈判|沟通|谈)|只(?:限|能|可|许)?(?:谈|协商)|可以谈(?:谈)?$|"
        r"(?:不得|暂缓|拒绝|不可以|不同意|不允许|不授权|无权)(?:代表客户|代为|代)?签|"
        r"(?:须|需|待|未经|另行|仅在).{0,32}(?:同意|确认|批准|授权).{0,12}签", compact))


def periods(text):
    numbers = {c: str(i) for i, c in enumerate("零一二三四五六七八九十")}
    numbers["两"] = "2"

    def normalize(n):
        if re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", n):
            tens, ones = n.split("十")
            return numbers.get(tens, "1") + numbers.get(ones, "0")
        return numbers.get(n, n)

    digits = r"一二两三四五六七八九十百零\d"
    return {normalize(n) for n in re.findall(rf"(?<![第{digits}])([{digits}]+)\s*期", text)}


def inspect_terms(decision, text, balance):
    errors, warnings, disputes = [], [], []
    original = decision.approved_body.strip()
    if decision.status != DecisionRecord.APPROVED or not original:
        errors.append("方案未确认或已暂停，请回到方案重新审核。")
    if not decision.client_instruction.strip() or limited_authority(decision.client_instruction):
        errors.append("客户仅同意协商或尚无指示，不能据此签约。")
    instruction = decision.client_instruction
    instructed_periods = periods(instruction)
    if instructed_periods and periods(text) != instructed_periods:
        errors.append("客户指示与正文的分期数不一致，请重新取得明确指示。")
    problem = payment_terms.compare(instruction, text)
    if problem:
        errors.append(problem)
    if text != original:
        errors.append("与确认方案不一致。金额、分期、违约条款或其他正文变动须另行修订方案并重新授权。")
    if decision.lawyer_opinion.strip() and decision.lawyer_opinion.strip() in text:
        errors.append("包含内部意见，请移除并复核保密范围。")
    if SPECULATION.search(text):
        errors.append("发现推测性内容，请从事实段移除并另行核实。")
    if LEGAL.search(text):
        errors.append("正文含未绑定法源的表述，请将引文移至单独核验段。")
    if re.search(r"([，。！？；])\1+", text):
        warnings.append("请核对重复标点。修改正文后须重新送审。")
    for clause in re.split(r"[。；;\n]", text):
        values = amounts(clause)
        if BALANCE.search(clause):
            if not balance or values != [balance]:
                errors.append("余额与当前核算不一致或依据不唯一，须核对付款后重算。")
        elif values and not balance:
            disputes.append("金额仅见于方案，未关联核算。请核对付款和让步范围，不得作为当前余额使用。")
        elif values and balance and any(value != balance for value in values):
            disputes.append("方案金额与核算不同。请分别核对和解让步、各期金额和已收款，不能互相替代。")
    return errors, warnings, list(dict.fromkeys(disputes))


def check_citation(edition, query):
    if not query:
        return None
    if not edition or query["edition"] != edition.pk or not query["version"] or not query["quote"]:
        return None
    result = legal_sources.verify(edition, query)
    if not result["checked_quote"]:
        return None
    entry = result["candidates"][0]
    return dict(label="法源引文 · 逐字匹配，适用性待人工判断",
                source=f"{entry['jurisdiction']} · {entry['identifier']} {entry['locator']} · {entry['version']} · {entry['source']}",
                text=query["quote"], context=entry["text"], conditions=entry["conditions"],
                dates=f"{query['start']} 至 {query['end']}")
