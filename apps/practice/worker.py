import hashlib
import os
import socket
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.practice.access import read_material_for_worker
from apps.practice.materials import read_stored_bytes
from apps.practice.models import MaterialRecord, ParseJob
from apps.practice.parse import apply_extracted_text, extract_pages

MAX_ATTEMPTS = 3
LEASE = timedelta(minutes=15)


def worker_identity() -> str:
    configured = os.environ.get("LAW_WORKER_ID", "").strip()
    if configured:
        return configured[:80]
    return f"{socket.gethostname()}:{os.getpid()}"[:80]


def recover_expired(now=None) -> int:
    """Only a claim that has outlived its lease is queued again."""
    now = now or timezone.now()
    cutoff = now - LEASE
    return (
        ParseJob.objects.filter(status=ParseJob.RUNNING)
        .filter(Q(claimed_at__isnull=True) | Q(claimed_at__lt=cutoff))
        .update(status=ParseJob.PENDING, claimed_by="", last_error="解析超时，已重新排队")
    )


def process_pending() -> int:
    recover_expired()
    completed = 0
    seen: set[int] = set()
    while True:
        job = _claim_job(seen)
        if job is None:
            return completed
        seen.add(job.id)
        _run_job(job)
        completed += 1


def _claim_job(seen: set[int]) -> ParseJob | None:
    with transaction.atomic():
        job = (
            ParseJob.objects.select_for_update(skip_locked=True)
            .filter(status=ParseJob.PENDING)
            .exclude(id__in=seen)
            .order_by("id")
            .first()
        )
        if job is None:
            return None
        job.status = ParseJob.RUNNING
        job.attempts += 1
        job.claimed_at = timezone.now()
        job.claimed_by = worker_identity()
        job.save(update_fields=["status", "attempts", "claimed_at", "claimed_by"])
        return job


def _owned_claim(job):
    return ParseJob.objects.filter(
        pk=job.pk, status=ParseJob.RUNNING, claimed_by=job.claimed_by,
        attempts=job.attempts, claimed_at=job.claimed_at, claimed_at__gte=timezone.now() - LEASE,
    )


def _run_job(job: ParseJob) -> None:
    if not _owned_claim(job).exists():
        return
    material = MaterialRecord.objects.select_related("matter").get(pk=job.material_id)
    if read_material_for_worker(material) is None:
        _settle(job, ParseJob.CANCELLED, "材料已不可处理")
        return
    data = read_stored_bytes(material)
    if data is None:
        _fail(job, "找不到原件")
        return
    if hashlib.sha256(data).hexdigest() != material.sha256:
        _fail(job, "原件摘要不一致")
        return
    if not _owned_claim(job).exists():
        return
    try:
        source = material if material.expected_pages else MaterialRecord.objects.filter(
            pk=material.previous_id, firm=material.firm, matter=material.matter, state=MaterialRecord.HELD,
        ).first()
        previous = {p.page_number: p for p in source.pages.all()} if source else {}
        pages = extract_pages(data, material.content_type, previous)
    except Exception:
        _fail(job, "解析失败")
        return
    try:
        _commit_pages(job, material, pages)
    except Exception:
        _fail(job, "解析失败")


def _commit_pages(job: ParseJob, material: MaterialRecord, pages) -> bool:
    """Write pages only while this worker still owns the job, in the same transaction."""
    with transaction.atomic():
        current = ParseJob.objects.select_for_update().get(pk=job.pk)
        if (current.status != ParseJob.RUNNING or current.claimed_by != job.claimed_by
                or current.attempts != job.attempts or not current.claimed_at or current.claimed_at != job.claimed_at
                or current.claimed_at < timezone.now() - LEASE):
            return False
        fresh = MaterialRecord.objects.select_for_update(of=("self",)).select_related("matter").get(pk=material.pk)
        if read_material_for_worker(fresh) is None or fresh.sha256 != material.sha256:
            current.status = ParseJob.CANCELLED
            current.last_error = "材料已不可处理"
            current.save(update_fields=["status", "last_error"])
            return False
        apply_extracted_text(fresh, pages)
        current.status = ParseJob.DONE
        current.last_error = ""
        current.save(update_fields=["status", "last_error"])
        return True


def _fail(job: ParseJob, message: str) -> None:
    status = ParseJob.FAILED if job.attempts >= MAX_ATTEMPTS else ParseJob.PENDING
    _settle(job, status, message)


def _settle(job: ParseJob, status: str, message: str) -> int:
    claimed_by = "" if status == ParseJob.PENDING else job.claimed_by
    return _owned_claim(job).update(
        status=status,
        last_error=message,
        claimed_by=claimed_by,
    )
