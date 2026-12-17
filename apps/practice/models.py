from django.conf import settings
from django.db import models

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

    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT, related_name="materials")
    matter = models.ForeignKey(
        PotentialMatter,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="materials",
    )
    state = models.CharField(max_length=32, default=UNASSIGNED)
    marker = models.CharField(max_length=200)

    class Meta:
        ordering = ["id"]
