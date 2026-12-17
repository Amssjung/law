from django.contrib.auth.models import AbstractUser
from django.db import models


class LawFirm(models.Model):
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=50, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["slug"]

    def __str__(self) -> str:
        return self.name


class User(AbstractUser):
    firm = models.ForeignKey(
        LawFirm,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="users",
    )
    display_name = models.CharField(max_length=100, blank=True)

    def __str__(self) -> str:
        return self.display_name or self.username


class Team(models.Model):
    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT, related_name="teams")
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=50)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["firm", "slug"], name="unique_team_slug_per_firm"),
        ]
        ordering = ["firm_id", "slug"]

    def __str__(self) -> str:
        return self.name


class TeamMembership(models.Model):
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey("accounts.User", on_delete=models.CASCADE, related_name="memberships")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["team", "user"], name="unique_team_member"),
        ]


class Device(models.Model):
    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT, related_name="devices")
    user = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="devices")
    label = models.CharField(max_length=100)
    device_key = models.CharField(max_length=80, unique=True)
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    disabled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class DeviceSession(models.Model):
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="sessions")
    user = models.ForeignKey("accounts.User", on_delete=models.CASCADE, related_name="device_sessions")
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)


class AuditEvent(models.Model):
    firm = models.ForeignKey(LawFirm, on_delete=models.PROTECT, related_name="audit_events")
    actor = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="audit_events",
    )
    action = models.CharField(max_length=80)
    summary = models.CharField(max_length=200)
    target_type = models.CharField(max_length=40, blank=True, default="")
    target_id = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
