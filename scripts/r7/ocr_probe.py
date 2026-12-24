"""测试环境，生成虚构百页卷，只记录质量计数，不落盘原图和候选文字。"""
import os

import django

from scripts.ai3.check_ocr import sample


def main():
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_test"
    django.setup()
    from apps.practice.parse import extract_pages

    for blur in (0, 6, 8, 9, 10, 12):
        pages = extract_pages(sample(blur), "application/pdf")
        scan = pages[40]
        reason = scan.inspection["reason"]
        item = scan.inspection["ocr"]
        print("blur", blur, "pages", len(pages), "reason", reason, "score", item["score"],
              "amount_match", "780" in item["text"], "term_match", "货款" in item["text"], flush=True)
        assert len(pages) == 100 and not scan.text and scan.status == "needs_check"
        assert pages[16].inspection["reason"] == "failed" and pages[65].inspection["reason"] == "unit"
        assert "Exhibit 100" in pages[-1].text
        if blur == 0:
            assert "780" in item["text"] and "货款" in item["text"]
        if blur == 12:
            assert reason in ("low", "unreadable")


if __name__ == "__main__":
    main()
