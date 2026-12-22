"""Bounded local extraction for public schedules. Run native decoders in a child."""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

FORMATS = {"application/pdf": "PDF", "image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}


def read_schedule(body, mime, timeout):
    if timeout <= 0:
        return {"status": "source_timeout"}
    env = {"PYTHONPATH": os.pathsep.join(sys.path), "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), FORMATS[mime]],
                                input=body, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=env, timeout=timeout, check=True)
        pages = json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        return {"status": "source_timeout"}
    except (OSError, subprocess.CalledProcessError, ValueError):
        return {"status": "source_decode_error"}
    if not pages:
        return {"status": "source_no_text"}
    return {"status": "read", "schedule_pages": pages, "text": "", "published": None}


def extract(body, kind):
    from PIL import Image, ImageOps

    engine = None
    def recognize(image):
        nonlocal engine
        import numpy as np
        import cv2
        cv2.setNumThreads(1)
        from rapidocr_onnxruntime import RapidOCR
        if engine is None:
            engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        image.thumbnail((2000, 2000))
        rows, _ = engine(np.asarray(image.convert("RGB"))[:, :, ::-1].copy())
        return "\n".join(text for _, text, score in rows or [] if float(score) >= 0.90)

    pages = []
    if kind == "PDF":
        import pypdfium2 as pdfium
        if not body.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF")
        with pdfium.PdfDocument(body) as doc:
            remaining = 200_000
            for number in range(min(len(doc), 40)):
                if remaining <= 0:
                    break
                page = doc[number]
                try:
                    layer = page.get_textpage()
                    try:
                        if layer.count_chars() > 50000:
                            raise ValueError("Excessive text")
                        text = layer.get_text_bounded().strip()
                    finally:
                        layer.close()
                    method = "pdf_text"
                    if not text and number < 3:
                        bitmap = page.render(scale=min(3, 2000 / max(page.get_size())))
                        try:
                            text = recognize(bitmap.to_pil())
                        finally:
                            bitmap.close()
                        method = "pdf_ocr"
                    if text:
                        pages.append({"number": number + 1, "method": method, "text": text[:remaining]})
                        remaining -= len(text)
                finally:
                    page.close()
    else:
        with Image.open(io.BytesIO(body), formats=[kind]) as image:
            if image.width * image.height > 8000000 or getattr(image, "is_animated", False):
                raise ValueError("Unsupported image")
            text = recognize(ImageOps.exif_transpose(image))
            if text:
                pages.append({"number": 1, "method": "image_ocr", "text": text[:50000]})
    return pages


if __name__ == "__main__":
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (2048 * 1024**2, 2048 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
    print(json.dumps(extract(sys.stdin.buffer.read(), sys.argv[1])))
