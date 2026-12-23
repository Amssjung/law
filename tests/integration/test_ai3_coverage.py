import io
import os
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from apps.practice import parse, worker
from apps.practice.models import Deadline, MaterialPage, MaterialRecord, ParseJob
from tests.integration.test_m7_ops import material_host


def volume(count=100, *, repaired=False, scan=None):
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    for n in range(1, count + 1):
        page = writer.add_blank_page(width=520, height=280)
        resources = page["/Resources"]
        resources[NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
        if n == 17 and not repaired:
            page[NameObject("/Contents")] = NumberObject(42)
            continue
        stream = DecodedStreamObject()
        if n == 41 and not repaired:
            width, height, pixels = scan or (2, 2, b"\x80" * 4)
            image = DecodedStreamObject()
            image.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"),
                          NameObject("/ColorSpace"): NameObject("/DeviceGray"), NameObject("/BitsPerComponent"): NumberObject(8),
                          NameObject("/Width"): NumberObject(width), NameObject("/Height"): NumberObject(height)})
            image.set_data(pixels)
            resources[NameObject("/XObject")] = DictionaryObject({NameObject("/Scan"): writer._add_object(image)})
            stream.set_data(b"q 480 0 0 160 20 60 cm /Scan Do Q")
        else:
            lines = [f"Exhibit {n} - synthetic record"]
            if n == 65:
                lines = ["Item | Amount USD", "A | 520"]
            if n == 66:
                lines = ["B | 780 USD" if repaired else "B | 780"]
            content = "BT /F1 18 Tf 40 210 Td " + " 0 -32 Td ".join(f"({line}) Tj" for line in lines) + " ET"
            stream.set_data(content.encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class PageTests(SimpleTestCase):
    def test_blank_and_invalid_text(self):
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(buffer)
        self.assertEqual(parse.extract_pages(buffer.getvalue(), "application/pdf")[0].inspection["reason"], "blank")
        for text in [b"\xff", b"X\0Y"]:
            self.assertEqual(parse.extract_pages(text, "text/plain")[0].inspection["reason"], "encoding")

    def test_count_mismatch_does_not_shift_sources(self):
        data = volume(2).replace(b"/Count 2", b"/Count 3")
        pages = parse.extract_pages(data, "application/pdf")
        self.assertEqual([p.inspection["reason"] for p in pages], ["count"] * 3)
        self.assertFalse(any(p.text for p in pages))

    def test_table_line_positions_and_ambiguous_unit(self):
        page = parse.extract_pages("金额\t货物\n600\t样品".encode(), "text/plain")[0]
        self.assertEqual(page.inspection["reason"], "unit")
        self.assertEqual(page.inspection["rows"], [{"line": 1, "columns": 2}, {"line": 2, "columns": 2}])

    def test_ocr_unavailable_fails_closed(self):
        with patch.dict(os.environ, LAW_OCR_PYTHON="relative.exe"):
            result = parse.extract_pages(volume(41), "application/pdf")
        self.assertEqual(result[-1].inspection["reason"], "ocr_error")
        self.assertEqual(result[-1].status, MaterialPage.NEEDS_CHECK)

    def test_low_score_and_unreadable_are_distinct(self):
        import sys
        with patch.dict(os.environ, LAW_OCR_PYTHON=sys.executable), patch("apps.practice.parse.subprocess.run") as call:
            call.return_value.stdout = b'{"41":{"text":"USD 9","score":0.61},"42":{"text":"","score":0}}'
            pages = [parse._page(n, reason="scan") for n in (41, 42)]
            parse._recognize(b"synthetic", pages)
            self.assertEqual([p.inspection["reason"] for p in pages], ["low", "unreadable"])
            self.assertTrue(all(not p.text for p in pages))


class CoverageTests(TestCase):
    def setUp(self):
        self.host = material_host(self)
        self.mid, self.headers = self.host.filed_matter()
        self.env = patch.dict(os.environ, LAW_OCR_PYTHON="")
        self.env.start()
        self.addCleanup(self.env.stop)

    def upload(self, data, previous=None):
        result = self.host.upload(self.headers, self.mid, "volume.pdf", data, f"ai3-import-{previous}", previous)
        self.assertEqual(result.status_code, 201, result.content)
        worker.process_pending()
        return result.json()["id"]

    def detail(self, pk):
        return self.client.get(f"/api/v1/materials/{pk}/", **self.headers).json()

    def retry(self, pk, headers=None):
        return self.client.post(f"/api/v1/materials/{pk}/", {"action": "retry_coverage"},
                                content_type="application/json", **(headers or self.headers))

    def test_volume_and_incremental_version(self):
        data = volume()
        pk = self.upload(data)
        report = self.detail(pk)
        self.assertEqual(report["coverage"]["counts"], {"failed": 1, "scan": 1, "unit": 1, "extracted": 97})
        self.assertEqual([p["page_number"] for p in report["pages"]], list(range(1, 101)))
        self.assertEqual(report["pages"][65]["possible_continuation"], 65)
        self.assertIn("Exhibit 100", report["pages"][-1]["text"])
        self.assertEqual(self.client.get(f"/api/v1/materials/{pk}/original/", **self.headers).content, data)
        from pypdf import PageObject
        with patch.object(PageObject, "extract_text", autospec=True, side_effect=PageObject.extract_text) as extract:
            repaired = self.upload(volume(repaired=True), pk)
        fixed = self.detail(repaired)
        self.assertEqual(fixed["coverage"]["reused"], 97)
        self.assertEqual(extract.call_count, 3)
        self.assertEqual(fixed["coverage"]["counts"], {"extracted": 100})
        self.assertEqual(self.detail(pk)["coverage"]["check"], 3)
        self.assertEqual(self.retry(repaired).status_code, 409)

    def test_missing_page_blocks_joint_and_timeline_until_retry(self):
        pk = self.upload(volume(4))
        old = MaterialPage.objects.get(material_id=pk, page_number=1)
        MaterialPage.objects.filter(material_id=pk, page_number=2).delete()
        self.assertEqual(self.detail(pk)["pages"][1]["reason"], "missing")
        for endpoint, body in [("analysis", {"action": "start", "request_id": "00000000-0000-4000-8000-000000000001",
                                             "material_id": pk, "page": 1}), ("skills", {"skill": "timeline"})]:
            response = self.client.post(f"/api/v1/matters/{self.mid}/{endpoint}/", body,
                                        content_type="application/json", **self.headers)
            self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(self.retry(pk).status_code, 202)
        self.assertEqual(self.retry(pk).status_code, 409)
        worker.process_pending()
        self.assertEqual(self.detail(pk)["coverage"]["reused"], 3)
        self.assertEqual(self.detail(pk)["coverage"]["extracted"], 4)
        old.refresh_from_db()

    def test_no_leak_or_unauthorized_retry(self):
        pk = self.upload(volume(17))
        other = self.host.auth("demo-reviewer")
        self.assertEqual(self.retry(pk, other).status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/materials/{pk}/", **other).status_code, 404)
        self.assertEqual(ParseJob.objects.get(material_id=pk).status, ParseJob.DONE)

    def test_ocr_candidate_cannot_trigger_deadline_or_single_skill(self):
        import sys
        with patch.dict(os.environ, LAW_OCR_PYTHON=sys.executable), patch("apps.practice.parse.subprocess.run") as call:
            call.return_value.stdout = '{"41":{"text":"期限七日内","score":0.99}}'.encode()
            pk = self.upload(volume(41))
        page = self.detail(pk)["pages"][-1]
        self.assertEqual(page["ocr"]["text"], "期限七日内")
        self.assertEqual((page["text"], page["reason"]), ("", "ocr"))
        self.assertFalse(Deadline.objects.filter(source_material_id=pk).exists())
        result = self.client.post(f"/api/v1/matters/{self.mid}/skills/",
                                  {"skill": "fact_extract", "source_material_id": pk, "source_page": 41},
                                  content_type="application/json", **self.headers)
        self.assertEqual(result.status_code, 400)

    def test_invalid_document_reports_failure_without_fake_page(self):
        pk = self.upload(b"broken pdf")
        worker.process_pending()
        worker.process_pending()
        result = self.detail(pk)
        self.assertEqual(result["pages"], [])
        self.assertIsNone(result["coverage"]["expected"])
        self.assertEqual(result["coverage"]["job"], "failed")
        self.assertTrue(result["coverage"]["can_retry"])

    def test_reused_worker_name_cannot_commit_old_attempt(self):
        pk = self.upload(volume(2))
        job = ParseJob.objects.get(material_id=pk)
        ParseJob.objects.filter(pk=job.pk).update(status=ParseJob.RUNNING, attempts=job.attempts + 1)
        self.assertFalse(worker._commit_pages(job, MaterialRecord.objects.get(pk=pk), [(1, "old", "extracted")]))
        self.assertEqual(len(self.detail(pk)["pages"]), 2)
