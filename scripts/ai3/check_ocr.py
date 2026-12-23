"""仅在本地独立 OCR 环境运行。使用虚构卷，不读取案卷。"""
import os
import subprocess
from pathlib import Path


def sample(blur):
    from tests.integration.test_ai3_coverage import volume

    pixels = subprocess.check_output([os.environ["LAW_OCR_PYTHON"], "-I", "scripts/ai3/scan_sample.py",
                                      os.environ["LAW_TEST_FONT"], str(blur)], timeout=20)
    assert len(pixels) == 480000
    return volume(scan=(1200, 400, pixels))


if __name__ == "__main__":
    import django

    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_test"
    django.setup()
    from apps.practice.parse import extract_pages

    Path("var").mkdir(exist_ok=True)
    for blur in (0, 6, 8, 9, 10, 12):
        data = sample(blur)
        Path(f"var/ai3-scan-{blur}.pdf").write_bytes(data)
        pages = extract_pages(data, "application/pdf")
        scan = pages[40]
        print(blur, len(pages), scan.inspection, flush=True)
        assert not scan.text and scan.status == "needs_check"
        assert len(pages) == 100 and pages[16].inspection["reason"] == "failed"
        assert pages[65].inspection["reason"] == "unit" and "Exhibit 100" in pages[-1].text
        if blur == 0:
            assert "780" in scan.inspection["ocr"]["text"] and "货款" in scan.inspection["ocr"]["text"]
        if blur == 12:
            assert scan.inspection["reason"] in ("low", "unreadable")
