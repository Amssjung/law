from django.http import HttpResponse
from rest_framework.exceptions import APIException
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authentication import DeviceSessionAuthentication
from apps.practice.analysis import analysis_request
from apps.practice.relations import relation_request
from apps.practice.documents import document_request
from apps.practice.review_memory import memory_request
from apps.practice.provenance import trace
from apps.practice.followups import checked_workbench
from apps.practice.model_gateway import AccessChanged
from apps.practice.retrieval import retrieve
from apps.practice.volume_review import review_volume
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
)
from apps.practice.decisions import (
    approve_decision,
    attribute_fact,
    authorize_signing,
    create_decision,
    draft_decision,
    list_communications,
    list_decisions,
    reconcile_balance,
    record_communication,
    record_execution,
    replace_instruction,
    revise_decision,
)
from apps.practice.materials import (
    confirm_evidence,
    confirm_fact,
    create_deadline,
    create_fact,
    create_issue,
    identify_fact,
    import_material,
    link_evidence,
    list_deadlines,
    list_facts,
    list_issues,
    list_materials,
    material_detail,
    retry_coverage,
    read_stored_bytes,
    unlink_evidence,
    update_deadline,
    update_evidence,
    update_fact,
    verify_deadline,
    withdraw_deadline,
)
from apps.practice.cards import (
    adopt_question,
    create_card_draft,
    flag_matter_cards,
    get_card,
    list_archives,
    list_matter_cards,
    review_card,
    submit_card,
    withdraw_card,
)
from apps.practice.fulfillment import (
    approve_archive,
    attach_voucher,
    close_check,
    close_matter,
    create_handover,
    create_obligation,
    get_standing,
    prepare_archive,
    receive_handover,
    restart_matter,
    update_standing,
    write_off,
)
from apps.practice.hearing import (
    add_pack_item,
    close_hearing,
    confirm_permissions,
    create_hearing,
    export_hearing,
    file_transcript,
    get_hearing,
    lookup as hearing_lookup,
    revoke_hearing_device,
    list_hearings,
    list_records,
    open_hearing,
    receive_note,
    receive_transcript,
    transcript_access,
    receive_utterance,
    recess_hearing,
    resume_hearing,
)
from apps.practice.models import MaterialRecord
from apps.practice.skills import accept_suggestion, capability_for, list_suggestions, run_skill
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
            revoke_hearing_device(session.device_id)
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
        return finish(*analogous_cases(request.user, matter_id, _json_object(request)))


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
        try:
            response = Response(checked_workbench(request.user, request.auth))
        except AccessChanged as exc:
            response = finish(*exc.response)
        response["Cache-Control"] = "no-store"
        return response


class SearchView(ClientAPIView):
    def get(self, request):
        return Response(search_matters(request.user, request.query_params.get("q", "")))


class TaskListView(ClientAPIView):
    def get(self, request):
        return Response(task_list(request.user))


class MaterialImportView(ClientAPIView):
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request, matter_id: int):
        return finish(*list_materials(request.user, matter_id))

    def post(self, request, matter_id: int):
        request_id = request.data.get("request_id") if isinstance(request.data.get("request_id"), str) else ""
        versions = request.data.getlist("supersedes_id") if "supersedes_id" in request.data else []
        previous = None
        if versions and versions != [""]:
            if len(versions) != 1 or not isinstance(versions[0], str) or len(versions[0]) > 19:
                return finish(400, "请核对修订目标", None)
            previous = _optional_id(versions[0]) if versions[0].isascii() else None
            if not previous or previous >= 2**63:
                return finish(400, "请核对修订目标", None)
        return finish(
            *import_material(
                request.user,
                matter_id,
                request.FILES.get("file"),
                request_id,
                previous,
                session=request.auth,
            )
        )


class MaterialView(ClientAPIView):
    def post(self, request, material_id: int):
        material = MaterialRecord.objects.filter(pk=material_id).first()
        if material is None or not can_read_material(request.user, material):
            return Response({"detail": HIDDEN}, status=404)
        if _json_object(request).get("action") != "retry_coverage":
            return Response({"detail": "请指定补算操作"}, status=400)
        return finish(*retry_coverage(request.user, material))

    def get(self, request, material_id: int):
        material = MaterialRecord.objects.filter(pk=material_id).first()
        if material is None or not can_read_material(request.user, material):
            return Response({"detail": HIDDEN}, status=404)
        return Response(material_detail(request.user, material))


class FactListView(ClientAPIView):
    def get(self, request, matter_id: int):
        return finish(*list_facts(request.user, matter_id))

    def post(self, request, matter_id: int):
        return finish(*create_fact(request.user, matter_id, _json_object(request)))


class FactUpdateView(ClientAPIView):
    def post(self, request, fact_id: int):
        return finish(*update_fact(request.user, fact_id, _json_object(request)))


class FactConfirmView(ClientAPIView):
    def post(self, request, fact_id: int):
        return finish(*confirm_fact(request.user, fact_id, _json_object(request)))


class MaterialOriginalView(ClientAPIView):
    def get(self, request, material_id: int):
        material = MaterialRecord.objects.filter(pk=material_id).first()
        if material is None or not can_read_material(request.user, material):
            return Response({"detail": HIDDEN}, status=404)
        data = read_stored_bytes(material)
        if data is None:
            return Response({"detail": HIDDEN}, status=404)
        response = HttpResponse(data, content_type=material.content_type or "application/octet-stream")
        response["Content-Disposition"] = "inline"
        return response


class IssueListView(ClientAPIView):
    def get(self, request, matter_id: int):
        return finish(*list_issues(request.user, matter_id))

    def post(self, request, matter_id: int):
        return finish(*create_issue(request.user, matter_id, _json_object(request)))


class EvidenceLinkView(ClientAPIView):
    def post(self, request, issue_id: int):
        return finish(*link_evidence(request.user, issue_id, _json_object(request)))


class EvidenceUpdateView(ClientAPIView):
    def post(self, request, link_id: int):
        return finish(*update_evidence(request.user, link_id, _json_object(request)))


class EvidenceConfirmView(ClientAPIView):
    def post(self, request, link_id: int):
        return finish(*confirm_evidence(request.user, link_id, _json_object(request)))


class EvidenceUnlinkView(ClientAPIView):
    def post(self, request, link_id: int):
        return finish(*unlink_evidence(request.user, link_id, _json_object(request)))


class DeadlineView(ClientAPIView):
    def get(self, request, matter_id: int):
        return finish(*list_deadlines(request.user, matter_id))

    def post(self, request, matter_id: int):
        return finish(*create_deadline(request.user, matter_id, _json_object(request)))


class DeadlineVerifyView(ClientAPIView):
    def post(self, request, deadline_id: int):
        return finish(*verify_deadline(request.user, deadline_id, _json_object(request)))


class DeadlineUpdateView(ClientAPIView):
    def post(self, request, deadline_id: int):
        return finish(*update_deadline(request.user, deadline_id, _json_object(request)))


class DeadlineWithdrawView(ClientAPIView):
    def post(self, request, deadline_id: int):
        return finish(*withdraw_deadline(request.user, deadline_id, _json_object(request)))


class AgentCapabilityView(ClientAPIView):
    def get(self, request):
        return Response(capability_for(request.user))


class VolumeReviewView(ClientAPIView):
    def get(self, request, matter_id: int):
        return self._review(request, matter_id, None)

    def post(self, request, matter_id: int):
        return self._review(request, matter_id, _json_object(request))

    def _review(self, request, matter_id, query):
        response = finish(*review_volume(request.user, request.auth, matter_id, query))
        response["Cache-Control"] = "no-store"
        return response


class RetrievalView(ClientAPIView):
    def post(self, request, matter_id: int):
        response = finish(*retrieve(request.user, request.auth, matter_id, _json_object(request)))
        response["Cache-Control"] = "no-store"
        return response


class ProvenanceView(ClientAPIView):
    def get(self, request, matter_id: int):
        return finish(*trace(request.user, matter_id))


class PrivateResultView(ClientAPIView):
    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response


class InquiryView(PrivateResultView):
    def post(self, request, matter_id):
        return finish(*review_volume(request.user, request.auth, matter_id, reply=_json_object(request)))


class MemoryView(PrivateResultView):
    def get(self, request, matter_id=None):
        return finish(*memory_request(request.user, request.auth, matter_id))

    def post(self, request, matter_id=None):
        return finish(*memory_request(request.user, request.auth, matter_id, _json_object(request)))


class RelationView(PrivateResultView):
    def get(self, request, matter_id):
        return finish(*relation_request(request.user, request.auth, matter_id))

    def post(self, request, matter_id):
        return finish(*relation_request(request.user, request.auth, matter_id, _json_object(request)))


class AnalysisView(PrivateResultView):
    def get(self, request, matter_id: int):
        return finish(*analysis_request(request.user, request.auth, matter_id))

    def post(self, request, matter_id: int):
        return finish(*analysis_request(request.user, request.auth, matter_id, _json_object(request)))


class SkillRunView(ClientAPIView):
    def post(self, request, matter_id: int):
        return finish(*run_skill(request.user, matter_id, _json_object(request), session=request.auth))


class SuggestionListView(ClientAPIView):
    def get(self, request, matter_id: int):
        return finish(*list_suggestions(request.user, matter_id))


class SuggestionAcceptView(ClientAPIView):
    def post(self, request, suggestion_id: int):
        return finish(*accept_suggestion(request.user, suggestion_id, session=request.auth))


class FactAttributeView(ClientAPIView):
    def post(self, request, fact_id: int):
        return finish(*attribute_fact(request.user, fact_id, _json_object(request)))


class FactIdentifyView(ClientAPIView):
    def post(self, request, fact_id: int):
        return finish(*identify_fact(request.user, fact_id, _json_object(request)))


class ReconcileView(ClientAPIView):
    def post(self, request, matter_id: int):
        return finish(*reconcile_balance(request.user, matter_id, _json_object(request)))


class CommunicationView(ClientAPIView):
    def get(self, request, matter_id: int):
        return finish(*list_communications(request.user, matter_id))

    def post(self, request, matter_id: int):
        return finish(*record_communication(request.user, matter_id, _json_object(request)))


class DecisionListView(ClientAPIView):
    def get(self, request, matter_id: int):
        return finish(*list_decisions(request.user, matter_id))

    def post(self, request, matter_id: int):
        return finish(*create_decision(request.user, matter_id, _json_object(request)))


class DecisionApproveView(ClientAPIView):
    def post(self, request, decision_id: int):
        return finish(*approve_decision(request.user, decision_id, _json_object(request)))


class DecisionAuthorizeView(ClientAPIView):
    def post(self, request, decision_id: int):
        return finish(*authorize_signing(request.user, decision_id, _json_object(request)))


class DecisionReviseView(ClientAPIView):
    def post(self, request, decision_id: int):
        return finish(*revise_decision(request.user, decision_id, _json_object(request)))


class DocumentView(PrivateResultView):
    def get(self, request, decision_id):
        return finish(*document_request(request.user, request.auth, decision_id))

    def post(self, request, decision_id):
        return finish(*document_request(request.user, request.auth, decision_id, _json_object(request)))


class DecisionDraftView(PrivateResultView):
    def post(self, request, decision_id: int):
        return finish(*draft_decision(request.user, decision_id, session=request.auth))


class DecisionInstructionView(ClientAPIView):
    def post(self, request, decision_id: int):
        return finish(*replace_instruction(request.user, decision_id, _json_object(request)))


class DecisionExecutionView(ClientAPIView):
    def post(self, request, decision_id: int):
        return finish(*record_execution(request.user, decision_id, _json_object(request)))


class HearingListView(PrivateResultView):
    def get(self, request, matter_id: int):
        return finish(*list_hearings(request.user, matter_id))

    def post(self, request, matter_id: int):
        return finish(*create_hearing(request.user, matter_id, _json_object(request)))


class HearingView(PrivateResultView):
    def get(self, request, hearing_id: int):
        return finish(*get_hearing(request.user, hearing_id))


class HearingPermissionView(PrivateResultView):
    def post(self, request, hearing_id: int):
        return finish(*confirm_permissions(request.user, hearing_id, _json_object(request)))


class HearingPackView(PrivateResultView):
    def post(self, request, hearing_id: int):
        return finish(*add_pack_item(request.user, hearing_id, _json_object(request)))


class HearingOpenView(PrivateResultView):
    def post(self, request, hearing_id: int):
        return finish(*open_hearing(request.user, hearing_id))


class HearingRecessView(PrivateResultView):
    def post(self, request, hearing_id: int):
        return finish(*recess_hearing(request.user, hearing_id))


class HearingResumeView(PrivateResultView):
    def post(self, request, hearing_id: int):
        return finish(*resume_hearing(request.user, hearing_id))


class HearingCloseView(PrivateResultView):
    def post(self, request, hearing_id: int):
        return finish(*close_hearing(request.user, hearing_id))


class HearingLookupView(PrivateResultView):
    def post(self, request, hearing_id: int):
        return finish(*hearing_lookup(request.user, hearing_id, _json_object(request), request.auth))


class HearingUtteranceView(PrivateResultView):
    def post(self, request, hearing_id: int):
        return finish(*receive_utterance(request.user, hearing_id, _json_object(request), request.auth))


class HearingNoteView(PrivateResultView):
    def post(self, request, hearing_id: int):
        return finish(*receive_note(request.user, hearing_id, _json_object(request), request.auth))


class HearingRecordView(PrivateResultView):
    def get(self, request, hearing_id: int):
        return finish(*list_records(request.user, hearing_id))


class HearingTranscriptView(PrivateResultView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, hearing_id: int):
        # 在 DRF 解析文件之前拒绝未获准的笔录。入卷服务仍须在庭次锁内复查。
        blocked = transcript_access(request.user, hearing_id)
        if blocked:
            return finish(*blocked)
        request_id = request.data.get("request_id") if isinstance(request.data.get("request_id"), str) else ""
        return finish(*receive_transcript(request.user, hearing_id, request.FILES.get("file"), request_id,
                                          session=request.auth))


class HearingFileView(PrivateResultView):
    def post(self, request, hearing_id: int):
        return finish(*file_transcript(request.user, hearing_id, _json_object(request)))


class HearingExportView(PrivateResultView):
    def get(self, request, hearing_id: int):
        return finish(*export_hearing(request.user, hearing_id))


class StandingView(ClientAPIView):
    def get(self, request, matter_id: int):
        return finish(*get_standing(request.user, matter_id))

    def post(self, request, matter_id: int):
        return finish(*update_standing(request.user, matter_id, _json_object(request)))


class PerformanceView(ClientAPIView):
    def post(self, request, matter_id: int):
        return finish(*create_obligation(request.user, matter_id, _json_object(request)))


class PerformanceVoucherView(ClientAPIView):
    def post(self, request, obligation_id: int):
        return finish(*attach_voucher(request.user, obligation_id, _json_object(request)))


class PerformanceWriteoffView(ClientAPIView):
    def post(self, request, obligation_id: int):
        return finish(*write_off(request.user, obligation_id, _json_object(request)))


class HandoverView(ClientAPIView):
    def post(self, request, matter_id: int):
        return finish(*create_handover(request.user, matter_id, _json_object(request)))


class HandoverReceiveView(ClientAPIView):
    def post(self, request, handover_id: int):
        return finish(*receive_handover(request.user, handover_id, _json_object(request)))


class CloseCheckView(ClientAPIView):
    def get(self, request, matter_id: int):
        return finish(*close_check(request.user, matter_id))


class CloseMatterView(ClientAPIView):
    def post(self, request, matter_id: int):
        return finish(*close_matter(request.user, matter_id, _json_object(request)))


class ArchiveView(ClientAPIView):
    def post(self, request, matter_id: int):
        return finish(*prepare_archive(request.user, matter_id, _json_object(request)))


class ArchiveApproveView(ClientAPIView):
    def post(self, request, matter_id: int):
        return finish(*approve_archive(request.user, matter_id, _json_object(request)))


class RestartMatterView(ClientAPIView):
    def post(self, request, matter_id: int):
        return finish(*restart_matter(request.user, matter_id, _json_object(request)))


class ArchiveLibraryView(ClientAPIView):
    def get(self, request):
        return Response(list_archives(request.user, request.query_params))


class MatterCardView(ClientAPIView):
    def get(self, request, matter_id: int):
        return finish(*list_matter_cards(request.user, matter_id))

    def post(self, request, matter_id: int):
        return finish(*create_card_draft(request.user, matter_id, _json_object(request)))


class CardView(ClientAPIView):
    def get(self, request, card_id: int):
        return finish(*get_card(request.user, card_id))


class CardSubmitView(ClientAPIView):
    def post(self, request, card_id: int):
        return finish(*submit_card(request.user, card_id, _json_object(request)))


class CardReviewView(ClientAPIView):
    def post(self, request, card_id: int):
        return finish(*review_card(request.user, card_id, _json_object(request)))


class CardWithdrawView(ClientAPIView):
    def post(self, request, card_id: int):
        return finish(*withdraw_card(request.user, card_id, _json_object(request)))


class CardAdoptView(ClientAPIView):
    def post(self, request, card_id: int):
        return finish(*adopt_question(request.user, card_id, _json_object(request)))


class CardRecheckView(ClientAPIView):
    def post(self, request, matter_id: int):
        return finish(*flag_matter_cards(request.user, matter_id, _json_object(request)))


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
