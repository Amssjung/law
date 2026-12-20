from apps.accounts.models import AuditEvent


def record_audit(
    actor,
    action: str,
    summary: str,
    *,
    target_type: str = "",
    target_id: int | None = None,
    firm=None,
    anonymous: bool = False,
) -> None:
    firm_id = getattr(firm, "id", None)
    if firm_id is None and actor is not None:
        firm_id = actor.firm_id
    if firm_id is None:
        return
    AuditEvent.objects.create(
        firm_id=firm_id,
        actor=None if anonymous else actor,
        action=action[:80],
        summary=summary[:200],
        target_type="" if anonymous else target_type[:40],
        target_id=None if anonymous else target_id,
    )
