"""Run from backend/ in a fresh process per mode, with cached Paddle weights.

    python - --baseline < scripts/benchmark_ocr_residency.py
    python -m scripts.benchmark_ocr_residency
    python -m scripts.benchmark_ocr_residency --warm --expect-sha256 BASELINE_TEXT_SHA256

Times include lazy imports and inference, excluding fixture creation and remote review.
"""

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from statistics import median
from threading import get_ident
from time import perf_counter
from unittest.mock import patch


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "urllib.Request"}:
        raise PermissionError("Network access disabled")
    if event == "os.remove" and str(args[0]).endswith(".tar"):
        raise PermissionError("Do not repair model archives during a benchmark")


def benchmark(mode, expected):
    sys.dont_write_bytecode = True
    sys.addaudithook(offline)
    os.environ.update(NO_ALBUMENTATIONS_UPDATE="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    from PIL import Image, ImageDraw, ImageFont
    from app.services import file_ocr_service as ocr

    settings = ocr.get_settings()
    cache = Path(ocr.__file__).resolve().parents[2] / ".runtime-cache" / "paddleocr"
    for kind in ("det", "cls", "rec"):
        folder = Path(getattr(settings, f"file_ocr_{kind}_model_dir").strip() or cache / kind).expanduser()
        if not all((folder / f"inference.{ext}").is_file() for ext in ("pdmodel", "pdiparams")):
            raise FileNotFoundError("Missing offline OCR weights")

    created, reads = [], []
    create, read = ocr.FileOCRService._create_engine, ocr.FileOCRService.read_image

    def observe_create(*args, **kwargs):
        engine = create(*args, **kwargs)
        created.append(get_ident())
        return engine

    def observe_read(*args, **kwargs):
        reads.append(get_ident())
        return read(*args, **kwargs)

    with (
        tempfile.TemporaryDirectory(prefix="ocr-bench-") as directory,
        patch.object(ocr.FileOCRService, "_create_engine", observe_create),
        patch.object(ocr.FileOCRService, "read_image", observe_read),
    ):
        path = Path(directory) / "sample.png"
        with Image.new("RGB", (800, 224), "white") as image:
            ImageDraw.Draw(image).multiline_text((40, 30), "PUBLIC SAMPLE\nINVOICE 24680", fill="black",
                                                 font=ImageFont.load_default(size=60), spacing=20)
            image_digest = hashlib.sha256(image.tobytes()).hexdigest()
            image.save(path)

        warmup = 0.0
        if mode == "warm":
            start = perf_counter()
            ocr.warmup_ocr()
            warmup = (perf_counter() - start) * 1000
        samples, times = [], []
        for index in range(4):
            start = perf_counter()
            if mode == "baseline":
                if index == 0:
                    service = ocr.FileOCRService()
                text = service.read_image(path)
            else:
                text = ocr.submit_ocr(path).result()
            times.append(round((perf_counter() - start) * 1000, 2))
            samples.append(text)

    digest = hashlib.sha256(samples[0].encode()).hexdigest()
    same = bool(samples[0].strip()) and len(set(samples)) == 1 and (not expected or digest == expected)
    threads = len(set(created + reads))
    return dict(mode=mode, pixels_sha256=image_digest, text_sha256=digest, chars=len(samples[0]),
                warmup_ms=round(warmup, 2), first_ms=times[0], repeat_ms=times[1:], median_repeat_ms=median(times[1:]),
                engine_creations=len(created), ocr_threads=threads, reads=len(reads), consistent=same,
                ok=same and len(created) == threads == 1 and len(reads) == 4 + (mode == "warm"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--baseline", dest="mode", action="store_const", const="baseline")
    modes.add_argument("--warm", dest="mode", action="store_const", const="warm")
    parser.add_argument("--expect-sha256")
    args = parser.parse_args()
    # Native libraries also write paths and diagnostics directly to the process descriptors.
    with os.fdopen(os.dup(1), "w", encoding="utf-8") as output, open(os.devnull, "w") as sink:
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
        try:
            result = benchmark(args.mode or "cold", args.expect_sha256)
        except Exception as exc:
            result = {"ok": False, "error": type(exc).__name__}
        print(json.dumps(result, separators=(",", ":")), file=output, flush=True)
    raise SystemExit(0 if result["ok"] else 1)
