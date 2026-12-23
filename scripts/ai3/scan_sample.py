"""用 OCR 独立环境生成虚构扫描件。标准输出仅包含 1200×400 灰度像素。"""
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

image = Image.new("L", (1200, 400), 255)
draw = ImageDraw.Draw(image)
font = ImageFont.truetype(sys.argv[1], 68)
draw.text((76, 80), "虚构收据 2026-03-05", font=font, fill=0)
draw.text((76, 205), "货款金额 780 元", font=font, fill=0)
image = image.filter(ImageFilter.GaussianBlur(float(sys.argv[2])))
sys.stdout.buffer.write(image.tobytes())
