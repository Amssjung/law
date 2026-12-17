from apps.accounts.models import AuditEvent


def record_audit(actor, action: str, summary: str, *, target_type: str = "", target_id: int | None = None) -> None:
    if actor is None or actor.firm_id is None:
        return
    AuditEvent.objects.create(
        firm_id=actor.firm_id,
        actor=actor,
        action=action[:80],
        summary=summary[:200],
        target_type=target_type[:40],
        target_id=target_id,
    )
