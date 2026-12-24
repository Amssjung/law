"""单次推理的业务授权。只保存当前请求所需的引用，留存范围只能收紧。"""
from django.conf import settings

from apps.accounts.models import DeviceSession, User
from apps.practice.access import HIDDEN, matter_for_member
from apps.practice.coverage import complete
from apps.practice.model_gateway import AccessChanged, RETENTIONS, local_name, valid_digest
from apps.practice.models import MaterialPage, MaterialRecord, ModelPurpose, ModelSetting, PotentialMatter


def current_materials(matter):
    # 换版后，旧版仍可查阅原件，但不得进入新推理或重新采纳。
    return MaterialRecord.objects.filter(
        firm_id=matter.firm_id, matter=matter, state=MaterialRecord.HELD,
    ).exclude(later_versions__state=MaterialRecord.HELD)


def active_actor(user, session):
    if not User.objects.filter(pk=user.pk, is_active=True, firm_id=user.firm_id).exists():
        return False
    # 内部服务调用可无桌面会话。桌面 API 必须传入已认证的原始会话。
    return session is None or DeviceSession.objects.filter(
        pk=session.pk, user_id=user.pk, revoked_at__isnull=True, device_id=session.device_id,
        device__user_id=user.pk, device__firm_id=user.firm_id, device__enabled=True,
    ).exists()


def route(policy, setting):
    """用途固定优先。受损配置必须停用，不能静默落回服务默认。"""
    if policy.pinned_model or policy.pinned_digest:
        valid = local_name(policy.pinned_model) and valid_digest(policy.pinned_digest)
        return dict(name=policy.pinned_model if valid else "", digest=policy.pinned_digest,
                    revision=policy.route_revision)
    return dict(name=setting.allowed_model or settings.OLLAMA_MODEL, digest="",
                revision=policy.route_revision, default_revision=setting.route_revision)


class ModelAccess:
    def __init__(self, user, session, matter, policy, setting):
        self.user = user
        self.session = session
        self.matter = matter
        self.policy = policy
        self.route = route(policy, setting)
        self.model = self.route["name"]
        self.digest = self.route["digest"]
        self.retention = policy.retention
        self.backend = settings.MODEL_BACKEND

    def check(self, *, lock=False):
        current = matter_for_member(self.user, self.matter.pk)
        if current is None or current.status != PotentialMatter.FILED or not active_actor(self.user, self.session):
            raise AccessChanged(404, HIDDEN)
        policies = ModelPurpose.objects
        models = ModelSetting.objects
        if lock:
            policies = policies.select_for_update()
            models = models.select_for_update()
        policy = policies.filter(pk=self.policy.pk, purpose=self.policy.purpose, firm=current.firm, enabled=True).first()
        setting = models.filter(firm=current.firm).first()
        if (policy is None or setting is None or route(policy, setting) != self.route
                or self.backend != settings.MODEL_BACKEND or policy.retention not in RETENTIONS):
            raise AccessChanged(403, "模型或用途授权已变更，请重新核对")
        if policy.retention == ModelPurpose.METRICS:
            self.retention = ModelPurpose.METRICS

    def check_pages(self, pages, *, lock=False):
        self.check(lock=lock)
        if not pages:
            return
        materials = current_materials(self.matter)
        if self.policy.purpose == ModelPurpose.TIMELINE and not complete(materials, pages):
            raise AccessChanged(409, "材料覆盖已变化，请重新核对")
        query = MaterialPage.objects.filter(material__in=materials)
        if self.policy.purpose != ModelPurpose.TIMELINE:
            query = query.filter(pk__in=[p.pk for p in pages])
        if lock:
            query = query.select_for_update()
        current = query.order_by("material_id", "page_number").values_list(
            "pk", "material_id", "material__version_number", "page_number", "status", "text",
        )
        expected = [(p.pk, p.material_id, p.material.version_number, p.page_number, p.status, p.text) for p in pages]
        if list(current) != expected:
            raise AccessChanged(404, HIDDEN)
