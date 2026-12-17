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
    UNVERIFIED = "unverified"

    matter = models.ForeignKey(PotentialMatter, on_delete=models.CASCADE, related_name="facts")
    body = models.TextField()
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=8, blank=True, default="CNY")
    kind = models.CharField(max_length=32)
    status = models.CharField(max_length=32, default=OPEN)
    attribution = models.CharField(max_length=32, blank=True, default=UNVERIFIED)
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
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="recorded_facts",
    )

    class Meta:
        ordering = ["occurred_on", "sequence", "id"]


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
