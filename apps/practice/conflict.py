import re

from apps.practice.models import ConflictHit, PartyAlias, PotentialMatter

CONFLICT_SCOPE = "本所现有及历史事项中的客户、对方主体、关联方，以及本所登记的主体别名"
NO_MATCH_REASON = "检索范围内未发现相同主体"
SPLIT_RE = re.compile(r"[\n,，;；、]+")
SPACE_RE = re.compile(r"\s+")
ROLE_REASON = {
    "客户": "与现有或历史客户相同",
    "对方主体": "与已登记对方主体相同",
    "关联方": "与已登记关联方相同",
}


def normalize_party(value: str) -> str:
    return SPACE_RE.sub("", value.strip()).casefold()


def split_parties(value: str) -> list[str]:
    return [part.strip() for part in SPLIT_RE.split(value or "") if part.strip()]


def _subjects(matter: PotentialMatter) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if matter.client_party.strip():
        rows.append((matter.client_party.strip(), "客户"))
    if matter.counterparty.strip():
        rows.append((matter.counterparty.strip(), "对方主体"))
    for name in split_parties(matter.related_parties):
        rows.append((name, "关联方"))
    return rows


def _known_parties(firm_id: int, exclude_id: int) -> list[dict]:
    rows = []
    matters = PotentialMatter.objects.filter(firm_id=firm_id).exclude(pk=exclude_id).only(
        "id",
        "client_party",
        "counterparty",
        "related_parties",
    )
    for other in matters:
        fields = (
            (other.client_party, "客户"),
            (other.counterparty, "对方主体"),
        )
        for raw, role in fields:
            key = normalize_party(raw)
            if key:
                rows.append({"key": key, "display": raw.strip(), "role": role, "id": other.id})
        for name in split_parties(other.related_parties):
            key = normalize_party(name)
            if key:
                rows.append({"key": key, "display": name, "role": "关联方", "id": other.id})
    return rows


def _identity_index(aliases: list[PartyAlias]):
    """Map every alias and its standard name onto one identity before history is compared."""
    parent: dict[str, str] = {}
    standard_names: dict[str, str] = {}
    for alias in aliases:
        alias_key = normalize_party(alias.alias)
        canonical_key = normalize_party(alias.canonical_name)
        if not alias_key or not canonical_key or alias_key == canonical_key:
            continue
        parent[alias_key] = canonical_key
        standard_names[canonical_key] = alias.canonical_name.strip()

    def resolve(key: str) -> str:
        seen: list[str] = []
        current = key
        while current in parent and current not in seen:
            seen.append(current)
            current = parent[current]
        if current in seen:
            return min(seen[seen.index(current) :])
        return current

    registered = set(parent) | set(standard_names)

    def standard_name(key: str, fallback: str) -> str:
        identity = resolve(key)
        return (standard_names.get(identity) or fallback).strip()

    return resolve, standard_name, registered


def _linked_name(standard: str, historical: str) -> str:
    historical = historical.strip()
    standard = standard.strip()
    if standard and standard != historical:
        text = f"{standard}（历史记载：{historical}）"
    else:
        text = historical or standard
    return text[:200]


def screen_conflicts(matter: PotentialMatter) -> None:
    known = _known_parties(matter.firm_id, matter.id)
    resolve, standard_name, registered = _identity_index(list(PartyAlias.objects.filter(firm_id=matter.firm_id)))
    hits: list[ConflictHit] = []
    seen: set[tuple] = set()

    def add(reason: str, matched_name: str, matched_role: str, source_role: str, other_id: int | None) -> None:
        matched_name = matched_name[:200]
        token = (reason, normalize_party(matched_name), source_role, other_id)
        if token in seen:
            return
        seen.add(token)
        hits.append(
            ConflictHit(
                matter=matter,
                reason=reason,
                matched_name=matched_name,
                matched_role=matched_role,
                source_role=source_role,
                scope=CONFLICT_SCOPE,
                other_matter_id=other_id,
            )
        )

    for raw, source_role in _subjects(matter):
        key = normalize_party(raw)
        if not key:
            continue
        identity = resolve(key)
        matched_known = False
        for item in known:
            if resolve(item["key"]) != identity:
                continue
            matched_known = True
            if item["key"] == key:
                add(ROLE_REASON[item["role"]], item["display"], item["role"], source_role, item["id"])
            else:
                add(
                    "与主体别名相同",
                    _linked_name(standard_name(key, item["display"]), item["display"]),
                    "别名",
                    source_role,
                    item["id"],
                )
        if not matched_known and key in registered:
            label = standard_name(key, raw.strip())
            if label:
                add("与主体别名相同", label, "别名", source_role, None)
    if not hits:
        hits.append(ConflictHit(matter=matter, reason=NO_MATCH_REASON, scope=CONFLICT_SCOPE))
    ConflictHit.objects.bulk_create(hits)
