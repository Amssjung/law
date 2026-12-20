import hashlib
import re

from apps.practice.models import FactStatement, LedgerTransaction, MaterialPage

_LABELS = {
    "account": ("账户名", "账号"),
    "counterparty": ("交易对方", "对方户名", "对方"),
    "memo": ("附言", "摘要", "用途"),
    "serial": ("银行流水号", "交易流水号", "流水号"),
}
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SERIAL_NOISE = set("。．！？，、,.!?;；:：")
_SERIAL_PLACEHOLDERS = {"NA", "N/A", "NONE", "NULL", "NIL", "UNKNOWN", "NOTAVAILABLE", "NOTAPPLICABLE"}


def assign_serial(fact: FactStatement, serial: str):
    cleaned = _norm(serial)
    if fact.origin == "balance" or fact.direction not in {"income", "expense"} or fact.amount is None:
        return None, "not_money"
    if not cleaned:
        return None, "missing_serial"
    key = hashlib.sha256(f"serial|{cleaned}".encode("utf-8")).hexdigest()
    if fact.ledger_transaction_id and fact.ledger_transaction.transaction_key != key:
        return None, "bound"
    existing = LedgerTransaction.objects.filter(matter_id=fact.matter_id, transaction_key=key).first()
    mismatch = _money_mismatch(existing, fact)
    if mismatch is not None:
        return None, mismatch
    txn, _created = LedgerTransaction.objects.get_or_create(
        matter_id=fact.matter_id,
        transaction_key=key,
        defaults={
            "direction": fact.direction,
            "amount": fact.amount,
            "currency": _currency(fact.currency),
            "occurred_on": fact.occurred_on,
            "counterparty": "",
            "memo": "",
            "serial": cleaned[:80],
        },
    )
    if not txn.serial:
        txn.serial = cleaned[:80]
        txn.save(update_fields=["serial"])
    fact.ledger_transaction = txn
    fact.save(update_fields=["ledger_transaction"])
    return txn, "ready"


def attach_transaction(fact: FactStatement, page_text: str = ""):
    txn, reason = resolve_transaction(fact, page_text)
    if reason != "ready":
        return None
    return txn


def resolve_transaction(fact: FactStatement, page_text: str = ""):
    if fact.origin == "balance" or fact.direction not in {"income", "expense"} or fact.amount is None:
        return None, "not_money"
    if fact.ledger_transaction_id:
        linked = fact.ledger_transaction
        if not normalize_serial(linked.serial):
            return None, "missing_serial"
        problem = _serial_problem(_page_text(fact), linked.serial or "", fact)
        if problem is not None:
            return None, problem
        return linked, "ready"
    full = _page_text(fact)
    identified = _serial_from_quote(fact, full or page_text, page_text)
    if identified is not None:
        serial, block_text = identified
    else:
        serial, block_text = _serial_for_fact(fact, full or page_text)
    if not serial:
        return None, "missing_serial"
    problem = _serial_problem(full or page_text, serial, fact)
    if problem is not None:
        return None, problem
    key = hashlib.sha256(f"serial|{serial}".encode("utf-8")).hexdigest()
    existing = LedgerTransaction.objects.filter(matter_id=fact.matter_id, transaction_key=key).first()
    mismatch = _money_mismatch(existing, fact)
    if mismatch is not None:
        return None, mismatch
    markers = page_markers(block_text or full or page_text)
    txn, _created = LedgerTransaction.objects.get_or_create(
        matter_id=fact.matter_id,
        transaction_key=key,
        defaults={
            "direction": fact.direction,
            "amount": fact.amount,
            "currency": _currency(fact.currency),
            "occurred_on": fact.occurred_on,
            "counterparty": markers["counterparty"][:80],
            "memo": markers["memo"][:80],
            "serial": serial[:80],
        },
    )
    fact.ledger_transaction = txn
    fact.save(update_fields=["ledger_transaction"])
    return txn, "ready"


def _same_money(fact: FactStatement, row: dict) -> bool:
    if row.get("ambiguous") or row.get("currency_conflict"):
        return False
    if row.get("amount") is None or not row.get("direction"):
        return False
    if fact.amount is not None and fact.amount != row["amount"]:
        return False
    if fact.direction and fact.direction != row["direction"]:
        return False
    fact_currency = str(fact.currency or "").strip().upper()
    row_currency = str(row.get("currency") or "").strip().upper()
    return not (fact_currency and row_currency and fact_currency != row_currency)


def _serial_for_fact(fact: FactStatement, text: str) -> tuple[str, str]:
    from apps.practice.skills import transactions_on_page

    rows = transactions_on_page(text)
    matched = [row for row in rows if _same_money(fact, row)]
    if len(matched) == 1:
        return _norm(matched[0].get("serial") or ""), matched[0]["text"]
    return "", ""


def _identity_conflict(fact: FactStatement, row: dict) -> bool:
    if row.get("ambiguous") or row.get("currency_conflict"):
        return True
    if fact.amount is not None and row.get("amount") is not None and fact.amount != row["amount"]:
        return True
    if fact.direction and row.get("direction") and fact.direction != row["direction"]:
        return True
    fact_currency = str(fact.currency or "").strip().upper()
    row_currency = str(row.get("currency") or "").strip().upper()
    return bool(fact_currency and row_currency and fact_currency != row_currency)


def _serial_from_quote(fact: FactStatement, page_text: str, quote: str) -> tuple[str, str] | None:
    from apps.practice.skills import _quote_identifies, transactions_on_page

    needle = (quote or "").strip()
    if not needle:
        return None
    rows = transactions_on_page(page_text)
    identified = [row for row in rows if _quote_identifies(row, needle)]
    if len(identified) != 1:
        return ("", "") if identified else None
    row = identified[0]
    if _identity_conflict(fact, row):
        return "", ""
    return _norm(row.get("serial") or ""), row.get("text") or needle


def _date_key(value) -> str:
    if value is None or value == "":
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _serial_problem(text: str, serial: str, fact: FactStatement) -> str | None:
    from apps.practice.skills import transactions_on_page

    wanted = _norm(serial)
    if not wanted:
        return None
    same = [row for row in transactions_on_page(text) if _norm(row.get("serial") or "") == wanted]
    directions = {row.get("direction") for row in same if row.get("direction")}
    currencies = {str(row.get("currency") or "").strip().upper() for row in same if row.get("currency")}
    amounts = {row.get("amount") for row in same if row.get("amount") is not None}
    dates = {_date_key(row.get("occurred_on")) for row in same if _date_key(row.get("occurred_on"))}
    if fact.direction:
        directions.add(fact.direction)
    if str(fact.currency or "").strip():
        currencies.add(str(fact.currency).strip().upper())
    if fact.amount is not None:
        amounts.add(fact.amount)
    if _date_key(fact.occurred_on):
        dates.add(_date_key(fact.occurred_on))
    if len(directions) > 1:
        return "direction"
    if len(currencies) > 1:
        return "currency"
    if len(amounts) > 1:
        return "conflict"
    if len(dates) > 1:
        return "date"
    return None


def page_markers(text: str) -> dict:
    return {
        "account": _labeled(text, _LABELS["account"]),
        "counterparty": _labeled(text, _LABELS["counterparty"]),
        "memo": _labeled(text, _LABELS["memo"]),
        "serial": _labeled(text, _LABELS["serial"]),
        "occurred_on": _DATE.search(text or "").group(0) if _DATE.search(text or "") else "",
    }


def _page_text(fact: FactStatement) -> str:
    if not fact.source_material_id or not fact.source_page:
        return fact.body or ""
    page = MaterialPage.objects.filter(material_id=fact.source_material_id, page_number=fact.source_page).first()
    return page.text if page is not None else (fact.body or "")


def _labeled(text: str, labels: tuple[str, ...]) -> str:
    for line in (text or "").splitlines():
        for label in labels:
            if label in line:
                rest = re.split(r"[:：]", line, maxsplit=1)
                if len(rest) == 2 and rest[1].strip():
                    return rest[1].strip()
    return ""


def serial_is_incomplete(value: str) -> bool:
    for char in value or "":
        if char.isspace() or char in _SERIAL_NOISE:
            continue
        if char.isascii() and (char.isalnum() or char in "/_-"):
            continue
        return True
    return False


def normalize_serial(value: str) -> str:
    if serial_is_incomplete(value):
        return ""
    cleaned = []
    for char in value or "":
        if char.isspace() or char in _SERIAL_NOISE:
            continue
        if char.isascii() and (char.isalnum() or char in "/_-"):
            cleaned.append(char)
    serial = "".join(cleaned)
    if not any(char.isalnum() for char in serial) or serial.upper() in _SERIAL_PLACEHOLDERS:
        return ""
    return serial


def _norm(value: str) -> str:
    return normalize_serial(value)


def _currency(value) -> str:
    text = str(value or "").strip().upper()
    return text or "CNY"


def _money_mismatch(existing, fact) -> str | None:
    if existing is None:
        return None
    if existing.direction and fact.direction and existing.direction != fact.direction:
        return "direction"
    if existing.amount != fact.amount:
        return "conflict"
    if _currency(existing.currency) != _currency(fact.currency):
        return "currency"
    if existing.occurred_on and fact.occurred_on and existing.occurred_on != fact.occurred_on:
        return "date"
    linked = FactStatement.objects.filter(ledger_transaction=existing).exclude(pk=fact.pk)
    for other in linked:
        if other.direction and fact.direction and other.direction != fact.direction:
            return "direction"
        if other.amount != fact.amount:
            return "conflict"
        if _currency(other.currency) != _currency(fact.currency):
            return "currency"
        if other.occurred_on and fact.occurred_on and other.occurred_on != fact.occurred_on:
            return "date"
    return None
