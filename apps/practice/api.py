from rest_framework.exceptions import APIException
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authentication import DeviceSessionAuthentication
from apps.practice.access import (
    HIDDEN,
    analogous_cases,
    can_read_material,
    create_matter,
    decide_review,
    file_matter,
    matter_for_member,
    public_matter,
    review_payload,
    save_engagement,
    save_interview,
    search_matters,
    task_list,
    visible_matters,
    visible_reviews,
    withdraw_filing,
    workbench,
)
from apps.practice.models import MaterialRecord
from config.version import MIN_CLIENT_VERSION, version_at_least


class ClientTooOld(APIException):
    status_code = 403
    default_detail = "客户端版本过低，暂时不能写入"
    default_code = "client_too_old"


def reject_old_client(request):
    client = request.headers.get("X-Client-Version", "")
    if version_at_least(client, MIN_CLIENT_VERSION):
        return None
    return Response({"detail": ClientTooOld.default_detail}, status=403)


def finish(status: int, detail: str, payload):
    if payload is None:
        return Response({"detail": detail}, status=status)
    return Response(payload, status=status)


class ClientAPIView(APIView):
    authentication_classes = [DeviceSessionAuthentication]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if reject_old_client(request) is not None:
            raise ClientTooOld()


class LoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        from apps.accounts.session import login_device

        blocked = reject_old_client(request)
        if blocked is not None:
            return blocked
        status, detail, payload = login_device(
            _text(request.data.get("username")),
            request.data.get("password") if isinstance(request.data.get("password"), str) else "",
            _text(request.data.get("device_key")),
        )
        return finish(status, detail, payload)


class LockView(ClientAPIView):
    def post(self, request):
        session = request.auth
        if session is not None and session.revoked_at is None:
            from django.utils import timezone

            session.revoked_at = timezone.now()
            session.save(update_fields=["revoked_at"])
        return Response({"detail": "已锁屏"})


class MatterListView(ClientAPIView):
    def get(self, request):
        return Response({"results": [public_matter(matter, request.user) for matter in visible_matters(request.user)]})

    def post(self, request):
        return finish(*create_matter(request.user, request.data))


class MatterDetailView(ClientAPIView):
    def get(self, request, matter_id: int):
        matter = matter_for_member(request.user, matter_id)
        if matter is None:
            return Response({"detail": HIDDEN}, status=404)
        return Response(public_matter(matter, request.user))


class InterviewView(ClientAPIView):
    def post(self, request, matter_id: int):
        notes = request.data.get("notes") if isinstance(request.data, dict) else ""
        return finish(*save_interview(request.user, matter_id, notes if isinstance(notes, str) else ""))


class EngagementView(ClientAPIView):
    def post(self, request, matter_id: int):
        return finish(*save_engagement(request.user, matter_id, request.data))


class FileMatterView(ClientAPIView):
    def post(self, request, matter_id: int):
        data = _json_object(request)
        return finish(*file_matter(request.user, matter_id, _optional_id(data.get("responsible_lawyer_id"))))


class AnalogousView(ClientAPIView):
    def post(self, request, matter_id: int):
        return finish(*analogous_cases(request.user, matter_id))


class ReviewListView(ClientAPIView):
    def get(self, request):
        return Response({"results": [review_payload(review, request.user) for review in visible_reviews(request.user)]})


class ReviewWithdrawView(ClientAPIView):
    def post(self, request, review_id: int):
        return finish(*withdraw_filing(request.user, review_id))


class ReviewDecisionView(ClientAPIView):
    def post(self, request, review_id: int):
        data = _json_object(request)
        decision = data.get("decision") if isinstance(data.get("decision"), str) else ""
        comment = data.get("comment") if isinstance(data.get("comment"), str) else ""
        return_reason = data.get("return_reason") if isinstance(data.get("return_reason"), str) else ""
        return finish(*decide_review(request.user, review_id, decision, comment, return_reason))


class WorkbenchView(ClientAPIView):
    def get(self, request):
        return Response(workbench(request.user))


class SearchView(ClientAPIView):
    def get(self, request):
        return Response(search_matters(request.user, request.query_params.get("q", "")))


class TaskListView(ClientAPIView):
    def get(self, request):
        return Response(task_list(request.user))


class MaterialView(ClientAPIView):
    def get(self, request, material_id: int):
        material = MaterialRecord.objects.filter(pk=material_id).first()
        if material is None or not can_read_material(request.user, material):
            return Response({"detail": HIDDEN}, status=404)
        return Response({"id": material.id, "marker": material.marker})


def _text(value) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _json_object(request) -> dict:
    media = (request.content_type or "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        return {}
    return request.data if isinstance(request.data, dict) else {}


def _optional_id(value) -> int | None:
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None
