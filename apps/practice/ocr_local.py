"""仅由材料工作进程以独立解释器运行。原件通过标准输入传递，不写临时文件。"""
import json
import math
import sys


def main():
    import pypdfium2 as pdfium
    from rapidocr_onnxruntime import RapidOCR

    engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1, text_score=0.35)
    output = {}
    remaining = 2_000_000
    with pdfium.PdfDocument(sys.stdin.buffer.read()) as doc:
        for value in sys.argv[1].split(","):
            try:
                page = doc[int(value) - 1]
                bitmap = None
                try:
                    width, height = page.get_size()
                    if not all(math.isfinite(x) and x > 0 for x in (width, height)):
                        continue
                    bitmap = page.render(scale=min(2.5, 2200 / max(width, height)))
                    results, _ = engine(bitmap.to_numpy())
                    lines = results or []
                    text = "\n".join(line[1] for line in lines)
                    score = min((float(line[2]) for line in lines), default=0)
                    if len(text) <= min(50000, remaining) and 0 <= score <= 1:
                        remaining -= len(text)
                        output[value] = {"text": text, "score": round(score, 5)}
                finally:
                    if bitmap is not None:
                        bitmap.close()
                    page.close()
            except Exception:
                continue
    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
