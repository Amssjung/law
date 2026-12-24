from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.accounts.models import LawFirm, Team


class PotentialMatter(models.Model):
    CONFLICT_PENDING = "conflict_pending"
    CLEARED = "cleared"
    FILED = "filed"
    DECLINED = "declined"
    STATUS_CHOICES = (
        (CONFLICT_PENDING, "待冲突初筛"),
        (CLEARED, "冲突已放行"),
        (FILED, "已立案"),
        (DECLINED, "未放行"),
    )

    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT, related_name="matters")
    team = models.ForeignKey(Team, on_delete=models.PROTECT, related_name="matters")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_matters",
    )
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="assigned_matters",
    )
    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default=CONFLICT_PENDING)
    client_party = models.CharField(max_length=200)
    counterparty = models.CharField(max_length=200)
    related_parties = models.TextField(blank=True)
    matter_type = models.CharField(max_length=100)
    urgent_date = models.DateField()
    interview_notes = models.TextField(blank=True)
    scope = models.TextField(blank=True)
    instruction_authority = models.TextField(blank=True)
    authorization_basis = models.TextField(blank=True)
    filed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class PartyAlias(models.Model):
    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT, related_name="party_aliases")
    canonical_name = models.CharField(max_length=200)
    alias = models.CharField(max_length=200)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["firm", "alias"], name="unique_party_alias"),
        ]


class ConflictHit(models.Model):
    OPEN = "open"
    CLEARED = "cleared"
    BLOCKED = "blocked"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="conflict_hits")
    reason = models.CharField(max_length=200)
    matched_name = models.CharField(max_length=200, blank=True, default="")
    matched_role = models.CharField(max_length=40, blank=True, default="")
    source_role = models.CharField(max_length=40, blank=True, default="")
    scope = models.CharField(max_length=300, blank=True, default="")
    other_matter = models.ForeignKey(
        PotentialMatter,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="matched_by",
    )
    status = models.CharField(max_length=32, default=OPEN)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="conflict_decisions",
    )
    decided_at = models.DateTimeField(null=True, blank=True)


class ReviewEvent(models.Model):
    CONFLICT = "conflict_clearance"
    FILE_CASE = "file_case"
    PENDING = "pending"
    APPROVED = "approved"
    RETURNED = "returned"

    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT, related_name="reviews")
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="reviews")
    kind = models.CharField(max_length=32)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="review_requests",
    )
    status = models.CharField(max_length=32, default=PENDING)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="review_decisions",
    )
    summary = models.CharField(max_length=200)
    comment = models.TextField(blank=True, default="")
    return_reason = models.TextField(blank=True, default="")
    engagement_snapshot = models.JSONField(default=dict, blank=True)
    responsible_lawyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="responsible_reviews",
    )
    resubmitted_from = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="resubmissions",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class CaseMember(models.Model):
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="case_members")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="case_memberships")
    role_name = models.CharField(max_length=50)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["matter", "user"], name="unique_case_member"),
        ]


class AuthorizationScope(models.Model):
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="authorization_scopes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="authorization_scopes")
    purpose = models.CharField(max_length=50)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["matter", "user", "purpose"],
                name="unique_authorization_scope",
            ),
        ]


class MaterialRecord(models.Model):
    UNASSIGNED = "unassigned"
    PENDING_FILING = "pending_filing"
    HELD = "held"
    REVOKED = "revoked"
    PARSE_PENDING = "pending"
    PARSE_PARSED = "parsed"
    PARSE_NEEDS_CHECK = "needs_check"

    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT, related_name="materials")
    matter = models.ForeignKey(
        PotentialMatter,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="materials",
    )
    state = models.CharField(max_length=32, default=UNASSIGNED)
    marker = models.CharField(max_length=200, blank=True, default="")
    original_name = models.CharField(max_length=200, blank=True, default="")
    content_type = models.CharField(max_length=80, blank=True, default="")
    sha256 = models.CharField(max_length=64, blank=True, default="")
    byte_size = models.PositiveIntegerField(default=0)
    storage_name = models.CharField(max_length=200, blank=True, default="")
    request_id = models.CharField(max_length=80, blank=True, default="")
    version_number = models.PositiveIntegerField(default=1)
    previous = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="later_versions",
    )
    parse_status = models.CharField(max_length=32, blank=True, default="")
    expected_pages = models.PositiveIntegerField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="imported_materials",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["firm", "request_id"],
                condition=~models.Q(request_id=""),
                name="unique_material_request",
            ),
        ]


class MaterialPage(models.Model):
    EXTRACTED = "extracted"
    NEEDS_CHECK = "needs_check"

    material = models.ForeignKey(MaterialRecord, on_delete=models.CASCADE, related_name="pages")
    page_number = models.PositiveIntegerField()
    text = models.TextField(blank=True, default="")
    status = models.CharField(max_length=32, default=EXTRACTED)
    inspection = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["page_number", "id"]
        constraints = [
            models.UniqueConstraint(fields=["material", "page_number"], name="unique_material_page"),
        ]


class FactStatement(models.Model):
    CLIENT_CLAIM = "client_claim"
    OBSERVED = "observed"
    OPEN = "open"
    CONFIRMED = "confirmed"
    PROPOSED = "proposed"
    SUPERSEDED = "superseded"
    UNVERIFIED = "unverified"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="facts")
    body = models.TextField()
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=8, blank=True, default="CNY")
    kind = models.CharField(max_length=32)
    status = models.CharField(max_length=32, default=OPEN)
    attribution = models.CharField(max_length=32, blank=True, default=UNVERIFIED)
    direction = models.CharField(max_length=16, blank=True, default="")
    origin = models.CharField(max_length=16, blank=True, default="")
    accepted_from = models.OneToOneField(
        "SkillSuggestion", null=True, blank=True, on_delete=models.PROTECT, related_name="accepted_fact",
    )
    balance_sources = models.JSONField(null=True, blank=True)
    source_material = models.ForeignKey(
        MaterialRecord,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="facts",
    )
    source_page = models.PositiveIntegerField(null=True, blank=True)
    occurred_on = models.DateField(null=True, blank=True)
    sequence = models.PositiveIntegerField(default=0)
    record_version = models.PositiveIntegerField(default=1)
    ledger_transaction = models.ForeignKey(
        "LedgerTransaction",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="facts",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="recorded_facts",
    )

    class Meta:
        ordering = ["occurred_on", "sequence", "id"]


class FactHistory(models.Model):
    """人工修改陈述或归属时保留原版本，不能以现行值反推历史。"""
    fact = models.ForeignKey(FactStatement, on_delete=models.CASCADE, related_name="history")
    record_version = models.PositiveIntegerField()
    body = models.TextField()
    attribution = models.CharField(max_length=32)
    status = models.CharField(max_length=32)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["fact", "record_version"], name="fact_history_once")]


class FactConfirmation(models.Model):
    fact = models.ForeignKey(FactStatement, on_delete=models.CASCADE, related_name="confirmations")
    body = models.TextField()
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=8, blank=True, default="CNY")
    record_version = models.PositiveIntegerField()
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="fact_confirmations",
    )
    confirmed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["fact", "record_version"], name="unique_fact_confirmation"),
        ]


class Issue(models.Model):
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="issues")
    title = models.CharField(max_length=200)
    record_version = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["matter", "title"], name="unique_issue_title"),
        ]


class EvidenceLink(models.Model):
    RECORDED = "recorded"
    PROPOSED = "proposed"
    DELIVERY = "delivery"
    QUALITY = "quality"
    PAYMENT = "payment"

    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="evidence_links")
    material = models.ForeignKey(MaterialRecord, on_delete=models.PROTECT, related_name="evidence_links")
    page_number = models.PositiveIntegerField()
    supports = models.BooleanField(default=False)
    support_scope = models.CharField(max_length=32)
    limitation = models.TextField(blank=True, default="")
    status = models.CharField(max_length=32, default=RECORDED)
    record_version = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["issue", "material", "page_number", "support_scope"],
                name="unique_issue_evidence",
            ),
        ]


class Deadline(models.Model):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    WITHDRAWN = "withdrawn"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="deadlines")
    source_material = models.ForeignKey(
        MaterialRecord,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="deadlines",
    )
    source_page = models.PositiveIntegerField(null=True, blank=True)
    trigger_event = models.CharField(max_length=200)
    original_timezone = models.CharField(max_length=64, default="Asia/Shanghai")
    official_due_date = models.DateField(null=True, blank=True)
    verification_status = models.CharField(max_length=32, default=UNVERIFIED)
    record_version = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["matter", "source_material", "source_page", "trigger_event"],
                name="unique_deadline_source",
            ),
        ]


class DeadlineHandling(models.Model):
    CORRECTED = "corrected"
    WITHDRAWN = "withdrawn"

    deadline = models.ForeignKey(Deadline, on_delete=models.CASCADE, related_name="handlings")
    action = models.CharField(max_length=32)
    summary = models.CharField(max_length=200)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class WorkTask(models.Model):
    VERIFY = "verify"
    HANDOVER = "handover"
    PERFORMANCE = "performance"
    CARD_REVIEW = "card_review"
    CARD_FOLLOWUP = "card_followup"
    OPEN = "open"
    DONE = "done"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="work_tasks")
    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=32, default=VERIFY)
    status = models.CharField(max_length=32, default=OPEN)
    deadline = models.ForeignKey(
        Deadline,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tasks",
    )
    record_version = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["id"]


class ParseJob(models.Model):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

    material = models.ForeignKey(MaterialRecord, on_delete=models.CASCADE, related_name="parse_jobs")
    task_type = models.CharField(max_length=40, default="parse_pages")
    parser_version = models.CharField(max_length=40)
    status = models.CharField(max_length=32, default=PENDING)
    attempts = models.PositiveIntegerField(default=0)
    claimed_at = models.DateTimeField(null=True, blank=True)
    claimed_by = models.CharField(max_length=80, blank=True, default="")
    last_error = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["material", "task_type", "parser_version"],
                name="unique_parse_job",
            ),
        ]


class ModelPurpose(models.Model):
    FACT = "fact_extract"
    TIMELINE = "timeline"
    EVIDENCE = "evidence"
    STRATEGY = "strategy"
    DRAFT = "external_draft"
    EMBEDDING = "case_embedding"
    SUGGESTION = "suggestion"
    METRICS = "metrics"

    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT, related_name="model_purposes")
    purpose = models.CharField(max_length=32)
    enabled = models.BooleanField(default=True)
    retention = models.CharField(max_length=32, default=SUGGESTION)
    pinned_model = models.CharField(max_length=80, blank=True, default="")
    pinned_digest = models.CharField(max_length=64, blank=True, default="")
    route_revision = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["firm", "purpose"], name="unique_model_purpose"),
        ]


class SkillRun(models.Model):
    COMPLETED = "completed"
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"

    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT, related_name="skill_runs")
    matter = models.ForeignKey(
        PotentialMatter,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="skill_runs",
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="skill_runs",
    )
    skill = models.CharField(max_length=32)
    skill_version = models.CharField(max_length=40, default="m3-1")
    prompt_version = models.CharField(max_length=40, default="m3-prompt-1")
    routed_model = models.CharField(max_length=80, blank=True, default="")
    routed_digest = models.CharField(max_length=64, blank=True, default="")
    backend = models.CharField(max_length=16)
    status = models.CharField(max_length=32)
    simulated = models.BooleanField(default=False)
    material = models.ForeignKey(
        MaterialRecord,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="skill_runs",
    )
    page_number = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class SkillSuggestion(models.Model):
    PROPOSED = "proposed"
    REFUSED = "refused"
    ACCEPTED = "accepted"

    run = models.ForeignKey(SkillRun, on_delete=models.CASCADE, related_name="suggestions")
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="skill_suggestions")
    kind = models.CharField(max_length=32)
    candidate = models.TextField(blank=True, default="")
    material = models.ForeignKey(
        MaterialRecord,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="skill_suggestions",
    )
    material_version = models.PositiveIntegerField(null=True, blank=True)
    page_number = models.PositiveIntegerField(null=True, blank=True)
    occurred_on = models.DateField(null=True, blank=True)
    support_quote = models.TextField(blank=True, default="")
    unknown = models.TextField(blank=True, default="")
    next_step = models.CharField(max_length=200, blank=True, default="")
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=8, blank=True, default="CNY")
    direction = models.CharField(max_length=16, blank=True, default="")
    support_scope = models.CharField(max_length=32, blank=True, default="")
    relation = models.CharField(max_length=32, blank=True, default="")
    supports = models.BooleanField(null=True, blank=True)
    status = models.CharField(max_length=32, default=PROPOSED)
    refusal = models.CharField(max_length=200, blank=True, default="")
    record_version = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["id"]


class CommunicationEntry(models.Model):
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="communications")
    body = models.TextField()
    record_version = models.PositiveIntegerField(default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="communications",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class DecisionRecord(models.Model):
    PENDING = "pending"
    APPROVED = "approved"
    SUSPENDED = "suspended"
    SIGNING_AUTHORIZED = "authorized"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="decisions")
    basis_balance = models.ForeignKey(
        FactStatement, null=True, blank=True, on_delete=models.PROTECT, related_name="dependent_decisions",
    )
    premise = models.TextField(blank=True, default="")
    change_reason = models.TextField(blank=True, default="")
    options = models.TextField(blank=True, default="")
    lawyer_opinion = models.TextField(blank=True, default="")
    client_instruction = models.TextField(blank=True, default="")
    approved_body = models.TextField(blank=True, default="")
    execution_note = models.TextField(blank=True, default="")
    signing_status = models.CharField(max_length=32, blank=True, default="")
    signing_voucher = models.TextField(blank=True, default="")
    status = models.CharField(max_length=32, default=PENDING)
    plan_version = models.PositiveIntegerField(default=1)
    record_version = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="revisions",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="decisions",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class LedgerTransaction(models.Model):
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="ledger_transactions")
    transaction_key = models.CharField(max_length=64)
    direction = models.CharField(max_length=16, blank=True, default="")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=8, blank=True, default="CNY")
    occurred_on = models.DateField(null=True, blank=True)
    counterparty = models.CharField(max_length=80, blank=True, default="")
    memo = models.CharField(max_length=80, blank=True, default="")
    serial = models.CharField(max_length=80, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["matter", "transaction_key"], name="unique_ledger_transaction"),
        ]


class BalanceReconciliation(models.Model):
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="balance_reconciliations")
    claim = models.ForeignKey(FactStatement, on_delete=models.PROTECT, related_name="reconciled_as_claim")
    receipt = models.ForeignKey(FactStatement, on_delete=models.PROTECT, related_name="reconciled_as_receipt")
    transaction = models.ForeignKey(
        LedgerTransaction,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="reconciliations",
    )
    balance = models.ForeignKey(FactStatement, on_delete=models.PROTECT, related_name="reconciled_as_balance")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["receipt"], name="unique_balance_receipt"),
            models.UniqueConstraint(fields=["transaction"], name="unique_balance_transaction"),
        ]


class SigningAuthorization(models.Model):
    ACTIVE = "active"
    EXPIRED = "expired"
    REPLACED = "replaced"
    REJECTED = "rejected"
    REVOKED = "revoked"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="signing_authorizations")
    decision = models.ForeignKey(DecisionRecord, on_delete=models.CASCADE, related_name="authorizations")
    plan_version = models.PositiveIntegerField()
    voucher = models.TextField()
    voucher_key = models.CharField(max_length=64)
    authorizer = models.CharField(max_length=80)
    scope = models.TextField()
    valid_until = models.DateField()
    status = models.CharField(max_length=16, default=ACTIVE)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="signing_authorizations",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["matter", "voucher_key"], name="unique_signing_voucher"),
        ]


class SigningReview(models.Model):
    GRANTED = "granted"
    REJECTED = "rejected"
    REVOKED = "revoked"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="signing_reviews")
    decision = models.ForeignKey(DecisionRecord, on_delete=models.CASCADE, related_name="signing_reviews")
    plan_version = models.PositiveIntegerField()
    conclusion = models.CharField(max_length=16)
    voucher = models.TextField(blank=True, default="")
    authorizer = models.CharField(max_length=80, blank=True, default="")
    scope = models.TextField(blank=True, default="")
    valid_until = models.DateField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="signing_reviews",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class ModelSetting(models.Model):
    firm = models.OneToOneField(LawFirm, on_delete=models.PROTECT, related_name="model_setting")
    allowed_model = models.CharField(max_length=80, blank=True, default="")
    route_revision = models.PositiveIntegerField(default=0)


class Hearing(models.Model):
    PREPARING = "preparing"
    LIVE = "live"
    RECESSED = "recessed"
    CLOSED = "closed"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="hearings")
    title = models.CharField(max_length=120)
    status = models.CharField(max_length=16, default=PREPARING)
    permissions_confirmed = models.BooleanField(default=False)
    needs_reconfirm = models.BooleanField(default=False)
    record_version = models.PositiveIntegerField(default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="created_hearings",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class HearingPermission(models.Model):
    hearing = models.OneToOneField(Hearing, on_delete=models.CASCADE, related_name="permission")
    allow_device = models.BooleanField(default=False)
    allow_input = models.BooleanField(default=False)
    allow_analysis = models.BooleanField(default=False)
    allow_temporary = models.BooleanField(default=False)
    allow_retention = models.BooleanField(default=False)
    allow_filing = models.BooleanField(default=False)
    allow_transfer = models.BooleanField(default=False)
    basis = models.CharField(max_length=200, blank=True, default="")
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="hearing_permissions",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    record_version = models.PositiveIntegerField(default=1)


class HearingPackItem(models.Model):
    hearing = models.ForeignKey(Hearing, on_delete=models.CASCADE, related_name="pack_items")
    material = models.ForeignKey(MaterialRecord, on_delete=models.PROTECT, related_name="hearing_pack_items")
    page_number = models.PositiveIntegerField()
    approved = models.BooleanField(default=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["hearing", "material", "page_number"], name="unique_hearing_pack_page"),
        ]


class HearingRecord(models.Model):
    UTTERANCE = "utterance"
    NOTE = "note"
    PROMPT = "prompt"
    QUEUE = "queue"

    hearing = models.ForeignKey(Hearing, on_delete=models.CASCADE, related_name="records")
    kind = models.CharField(max_length=16)
    body = models.TextField()
    speaker = models.CharField(max_length=80, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="hearing_records",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class HearingFiling(models.Model):
    PENDING = "pending"
    FILED = "filed"

    hearing = models.ForeignKey(Hearing, on_delete=models.CASCADE, related_name="filings")
    material = models.ForeignKey(MaterialRecord, on_delete=models.PROTECT, related_name="hearing_filings")
    status = models.CharField(max_length=16, default=PENDING)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="hearing_filings",
    )
    created_at = models.DateTimeField(default=timezone.now)
    filed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["hearing", "material"], name="unique_hearing_filing_material"),
        ]


class MatterStanding(models.Model):
    ENGAGEMENT_ACTIVE = "active"
    ENGAGEMENT_PAUSED = "paused"
    ENGAGEMENT_ENDED = "ended"
    ENGAGEMENT_TRANSFERRED = "transferred"
    PROCEDURE_ONGOING = "ongoing"
    PROCEDURE_FIRST_INSTANCE_ENDED = "first_instance_ended"
    PROCEDURE_APPEAL_PENDING = "appeal_pending"
    PROCEDURE_UNKNOWN = "unknown"
    PERFORMANCE_NOT_STARTED = "not_started"
    PERFORMANCE_IN_PROGRESS = "in_progress"
    PERFORMANCE_PENDING_VERIFY = "pending_verify"
    PERFORMANCE_PAID = "paid"
    PERFORMANCE_UNKNOWN = "unknown"
    OUTCOME_UNKNOWN = "unknown"
    OUTCOME_SETTLED = "settled"
    OUTCOME_JUDGMENT = "judgment"
    OUTCOME_WITHDRAWN = "withdrawn"

    matter = models.OneToOneField(PotentialMatter, on_delete=models.CASCADE, related_name="standing")
    engagement_status = models.CharField(max_length=32, default=ENGAGEMENT_ACTIVE)
    procedure_status = models.CharField(max_length=32, default=PROCEDURE_ONGOING)
    performance_status = models.CharField(max_length=32, default=PERFORMANCE_NOT_STARTED)
    outcome = models.CharField(max_length=32, default=OUTCOME_UNKNOWN)
    settlement_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    settlement_fixed = models.BooleanField(default=False)
    settlement_currency = models.CharField(max_length=8, default="CNY")
    pause_scope = models.CharField(max_length=200, blank=True, default="")
    pause_reason = models.CharField(max_length=300, blank=True, default="")
    pause_review_on = models.DateField(null=True, blank=True)
    pause_contact = models.CharField(max_length=120, blank=True, default="")
    closed = models.BooleanField(default=False)
    archive_locked = models.BooleanField(default=False)
    record_version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(default=timezone.now)


class PerformanceObligation(models.Model):
    OPEN = "open"
    VOUCHER_RECEIVED = "voucher_received"
    WRITTEN_OFF = "written_off"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="performance_obligations")
    label = models.CharField(max_length=120)
    obligor = models.CharField(max_length=120, blank=True, default="")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=8, default="CNY")
    due_on = models.DateField(null=True, blank=True)
    condition = models.CharField(max_length=300, blank=True, default="")
    status = models.CharField(max_length=32, default=OPEN)
    voucher_material = models.ForeignKey(
        MaterialRecord,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="performance_vouchers",
    )
    written_off_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="written_off_obligations",
    )
    written_off_at = models.DateTimeField(null=True, blank=True)
    record_version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class HandoverRecord(models.Model):
    PAUSE = "pause"
    TERMINATE = "terminate"
    LAWYER_EXIT = "lawyer_exit"
    STAGE_END = "stage_end"
    TRANSFER = "transfer"
    UNCLAIMED = "unclaimed"
    RECEIVED = "received"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="handovers")
    kind = models.CharField(max_length=32)
    pause_scope = models.CharField(max_length=200, blank=True, default="")
    reason = models.CharField(max_length=300, blank=True, default="")
    review_on = models.DateField(null=True, blank=True)
    contact = models.CharField(max_length=120, blank=True, default="")
    done_items = models.TextField(blank=True, default="")
    pending_items = models.TextField(blank=True, default="")
    next_deadline = models.CharField(max_length=200, blank=True, default="")
    materials_destination = models.CharField(max_length=200, blank=True, default="")
    receiver_name = models.CharField(max_length=120, blank=True, default="")
    status = models.CharField(max_length=32, default=UNCLAIMED)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_handovers",
    )
    record_version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class CloseRecord(models.Model):
    matter = models.OneToOneField(PotentialMatter, on_delete=models.CASCADE, related_name="close_record")
    remaining_deadlines_checked = models.BooleanField(default=False)
    handover_recorded = models.BooleanField(default=False)
    client_notified = models.BooleanField(default=False)
    materials_returned = models.BooleanField(default=False)
    fees_recorded = models.BooleanField(default=False)
    end_reason = models.CharField(max_length=300, blank=True, default="")
    known_result = models.CharField(max_length=300, blank=True, default="")
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="approved_closes",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    record_version = models.PositiveIntegerField(default=1)


class ArchiveRecord(models.Model):
    DRAFT = "draft"
    APPROVED = "approved"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="archives")
    catalog = models.JSONField(default=list, blank=True)
    missing_items = models.JSONField(default=list, blank=True)
    summary = models.TextField(blank=True, default="")
    end_reason = models.CharField(max_length=300, blank=True, default="")
    known_result = models.CharField(max_length=300, blank=True, default="")
    status = models.CharField(max_length=16, default=DRAFT)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="approved_archives",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    locked = models.BooleanField(default=False)
    record_version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class MatterRestart(models.Model):
    # Keep the original review separate from the conflict-pending intake.
    scope = models.TextField(blank=True, default="")
    instruction_authority = models.TextField(blank=True, default="")
    authorization_basis = models.TextField(blank=True, default="")
    previous_matter = models.ForeignKey(PotentialMatter, on_delete=models.PROTECT, related_name="restarts_from")
    new_matter = models.OneToOneField(PotentialMatter, on_delete=models.PROTECT, related_name="restarted_from")
    previous_archive = models.ForeignKey(ArchiveRecord, on_delete=models.PROTECT, related_name="restarts")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="matter_restarts",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class CaseCard(models.Model):
    DRAFT = "draft"
    PENDING = "pending_review"
    PUBLISHED = "published"
    WITHDRAWN = "withdrawn"
    NEEDS_REVIEW = "needs_review"

    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT, related_name="case_cards")
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="case_cards")
    issue_title = models.CharField(max_length=200)
    title = models.CharField(max_length=200)
    status = models.CharField(max_length=32, default=DRAFT)
    reuse_allowed = models.BooleanField(default=False)
    identity_checked = models.BooleanField(default=False)
    deidentified = models.BooleanField(default=False)
    visible_team = models.ForeignKey(
        Team,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="visible_case_cards",
    )
    purpose = models.CharField(max_length=50, blank=True, default="")
    valid_until = models.DateField(null=True, blank=True)
    jurisdiction = models.CharField(max_length=80, blank=True, default="")
    rule_version = models.CharField(max_length=80, blank=True, default="")
    stance = models.CharField(max_length=80, blank=True, default="")
    procedure_stage = models.CharField(max_length=80, blank=True, default="")
    background = models.TextField(blank=True, default="")
    facts_and_evidence = models.TextField(blank=True, default="")
    approaches_and_result = models.TextField(blank=True, default="")
    lawyer_review = models.TextField(blank=True, default="")
    cannot_copy = models.TextField(blank=True, default="")
    suggested_questions = models.JSONField(default=list, blank=True)
    version = models.PositiveIntegerField(default=1)
    record_version = models.PositiveIntegerField(default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_case_cards",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="reviewed_case_cards",
    )
    published_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class CaseCardAdoption(models.Model):
    card = models.ForeignKey(CaseCard, on_delete=models.PROTECT, related_name="adoptions")
    card_version = models.PositiveIntegerField()
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="card_adoptions")
    question = models.CharField(max_length=300)
    task = models.ForeignKey(
        WorkTask,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="card_adoptions",
    )
    adopted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="card_adoptions",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class MatterRelations(models.Model):
    """仅保存律师勾选的本案线索和来源定位，不另存原文或自动登记事实。"""

    matter = models.OneToOneField(PotentialMatter, on_delete=models.CASCADE, related_name="relations")
    revision = models.PositiveIntegerField(default=0)
    basis = models.CharField(max_length=64)
    goal = models.CharField(max_length=24, blank=True)
    events = models.JSONField(default=list)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reviewed_at = models.DateTimeField(auto_now=True)


class AnalysisRun(models.Model):
    """一次有固定来源、须人工核对的联合分析。"""

    ACTIVE = "active"
    REVIEW = "review"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    STALE = "stale"
    FAILED = "failed"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE)
    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    session = models.ForeignKey("accounts.DeviceSession", on_delete=models.CASCADE)
    request_id = models.UUIDField()
    status = models.CharField(max_length=16, default=ACTIVE)
    revision = models.PositiveIntegerField(default=1)
    snapshot = models.JSONField()
    handoff = models.JSONField(default=dict)
    reason = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    reviewed_at = models.DateTimeField(null=True)
    completed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["matter", "requester", "request_id"], name="analysis_request_once"),
            models.UniqueConstraint(fields=["matter", "requester"], condition=models.Q(status__in=["active", "review"]),
                                    name="analysis_one_open"),
        ]


class AnalysisStep(models.Model):
    WAITING = "waiting"
    READY = "ready"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

    run = models.ForeignKey(AnalysisRun, on_delete=models.CASCADE, related_name="steps")
    name = models.CharField(max_length=32)
    status = models.CharField(max_length=16, default=WAITING)
    attempts = models.PositiveSmallIntegerField(default=0)
    worker = models.CharField(max_length=80, blank=True)
    lease_until = models.DateTimeField(null=True)
    retry_at = models.DateTimeField(default=timezone.now)
    result = models.JSONField(null=True)
    reason = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["run", "name"], name="analysis_step_once")]
        indexes = [
            models.Index(fields=["status", "retry_at"], name="analysis_ready"),
            models.Index(fields=["status", "lease_until"], name="analysis_lease"),
        ]


class LegalEdition(models.Model):
    """所内法源快照。一次批准替换整库，历史包不直接重新启用。"""
    PENDING = "pending"
    ACTIVE = "active"
    RETIRED = "retired"

    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT)
    label = models.CharField(max_length=100)
    through = models.DateField()
    entries = models.JSONField()
    digest = models.CharField(max_length=64)
    status = models.CharField(max_length=16, default=PENDING)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    submitted_at = models.DateTimeField(default=timezone.now)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    approved_at = models.DateTimeField(null=True)
    retired_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["firm"], condition=models.Q(status="active"), name="one_active_legal_edition"),
            models.UniqueConstraint(fields=["firm", "label"], name="firm_legal_edition_label"),
        ]


class ReviewMemory(models.Model):
    """只记录用户明确选择的展示偏好或核对项目，禁止放入自由文本。"""
    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    scope = models.CharField(max_length=16)
    code = models.CharField(max_length=32)
    template_digest = models.CharField(max_length=64, blank=True, default="")
    team = models.ForeignKey(Team, on_delete=models.PROTECT, null=True)
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, null=True)
    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, null=True)
    issue_version = models.PositiveIntegerField(null=True)
    source = models.ForeignKey(AnalysisRun, on_delete=models.CASCADE, null=True)
    source_revision = models.PositiveIntegerField(null=True)
    status = models.CharField(max_length=16)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True)
    reviewed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["firm", "author"], condition=models.Q(scope="personal", status="active"),
                                    name="one_active_reading_preference"),
            models.UniqueConstraint(fields=["source", "code"], condition=models.Q(scope="feedback", status="active"),
                                    name="one_active_feedback_per_run_code"),
        ]
        indexes = [models.Index(fields=["firm", "scope", "status"], name="review_memory_scope")]


class ReviewMemoryUse(models.Model):
    """仅跟踪展示关联和本人的定类复验，不复制原文。"""
    memory = models.ForeignKey(ReviewMemory, on_delete=models.CASCADE, related_name="uses")
    revision = models.PositiveIntegerField()
    run = models.ForeignKey(AnalysisRun, on_delete=models.CASCADE)
    first_used_at = models.DateTimeField(default=timezone.now)
    outcome = models.CharField(max_length=16, blank=True, default="")
    outcome_revision = models.PositiveIntegerField(default=0)
    assessed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["memory", "revision", "run"], name="review_memory_use_once")]


class InquiryEvent(models.Model):
    """阅卷追问的人工回复与复验轨迹。与事实、记忆、文书和决定分表。"""
    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE)
    topic = models.CharField(max_length=64)
    revision = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=20)
    body = models.CharField(max_length=600, blank=True)
    parent = models.ForeignKey("self", null=True, on_delete=models.CASCADE)
    basis = models.CharField(max_length=64)
    fact = models.ForeignKey(FactStatement, null=True, on_delete=models.PROTECT)
    fact_version = models.PositiveIntegerField(null=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["matter", "topic", "revision"], name="inquiry_revision_once")]


class DraftReview(models.Model):
    """一次提交或复核动作。正文从现行方案重建，不留存自由改写或模型回复。"""
    decision = models.ForeignKey(DecisionRecord, on_delete=models.CASCADE, related_name="draft_reviews")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    submission = models.ForeignKey("self", null=True, on_delete=models.CASCADE)
    action = models.CharField(max_length=16)
    purpose = models.CharField(max_length=16)
    recipient = models.CharField(max_length=16)
    legal = models.JSONField(null=True)
    basis = models.CharField(max_length=64)
    valid_until = models.DateField()
    restored_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(default=timezone.now)
