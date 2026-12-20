"""Exercise simultaneous writes using separate PostgreSQL connections."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import Client, TransactionTestCase

from apps.practice.models import MaterialRecord, PerformanceObligation
from tests.integration import test_m5_fulfillment as m5


class M5ConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.host = m5.M5FulfillmentTests(methodName="test_first_installment_leaves_second_pending")
        self.host.client = self.client
        self.host.setUp()

    def simultaneous(self, left, right):
        barrier = Barrier(2, timeout=10)

        def submit(action):
            try:
                client = Client()
                barrier.wait()
                return action(client).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return tuple(pool.map(submit, (left, right)))

    def test_competing_allocations_of_one_voucher(self):
        host = self.host
        voucher = host.upload_voucher("m5-shared-receipt")
        first, second = [host.add_obligation(label)["created_id"] for label in ("首期", "第二期")]

        def attach(pk):
            return lambda client: client.post(
                f"/api/v1/performance/{pk}/voucher/",
                {"record_version": 1, "voucher_material_id": voucher},
                content_type="application/json", **host.assistant,
            )

        self.assertCountEqual(self.simultaneous(attach(first), attach(second)), [200, 409])
        self.assertEqual(PerformanceObligation.objects.filter(voucher_material_id=voucher).count(), 1)

    def test_import_and_approval_cannot_diverge(self):
        host = self.host
        host.close_case()
        version = host.post("archive", {})["archive"]["record_version"]
        root = f"/api/v1/matters/{host.matter_id}/"
        results = self.simultaneous(
            lambda client: client.post(root + "materials/", {
                "file": SimpleUploadedFile("late.txt", b"new material"), "request_id": "m5-import-and-lock",
            }, **host.assistant),
            lambda client: client.post(root + "archive/approve/", {"record_version": version},
                                       content_type="application/json", **host.lawyer),
        )
        self.assertIn(results, [(201, 409), (403, 200)])
        state = host.standing()
        self.assertEqual(state["archive_locked"], results[1] == 200)
        if state["archive_locked"]:
            held = MaterialRecord.objects.filter(matter_id=host.matter_id, state=MaterialRecord.HELD)
            self.assertCountEqual([row["id"] for row in state["archive"]["catalog"]], held.values_list("id", flat=True))
