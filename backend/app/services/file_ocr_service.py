from __future__ import annotations

import logging
import tarfile
import tempfile
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from threading import local

from ..core.config import get_settings
from ..core.local_model_device import resolve_local_model_device

logger = logging.getLogger(__name__)
_worker = local()


def _start_ocr_thread() -> None:
    _worker.owner = True


# All document and image paths use this thread, including startup warmup.
# Only paths and OCR text cross the boundary, never a predictor or DB session.
_ocr_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="image-ocr", initializer=_start_ocr_thread)


def _read_on_worker(path: str | Path, verify_empty: bool) -> str:
    service = getattr(_worker, "service", None)
    if service is None or service.settings is not get_settings() or service._load_error is not None:
        _worker.service = service = FileOCRService()
    return service.read_image(path, verify_empty=verify_empty)


def submit_ocr(path: str | Path, *, verify_empty: bool = False) -> Future[str]:
    """Keep the input file alive until the returned future has finished."""
    if getattr(_worker, "owner", False):
        raise RuntimeError("A PaddleOCR worker cannot queue another OCR request on itself.")
    return _ocr_executor.submit(_read_on_worker, path, verify_empty)


def warmup_ocr() -> None:
    """Exercise detection, orientation and recognition on a synthetic line of text."""
    from PIL import Image, ImageDraw, ImageFont

    with tempfile.TemporaryDirectory(prefix="gateway-ocr-warmup-") as directory:
        path = Path(directory) / "sample.png"
        with Image.new("RGB", (480, 128), "white") as sample:
            ImageDraw.Draw(sample).text((32, 24), "OCR 12345", fill="black", font=ImageFont.load_default(size=64))
            sample.save(path)
        if not submit_ocr(path).result().strip():
            raise RuntimeError("PaddleOCR could not read its warmup sample.")


class FileOCRService:
    def __init__(self) -> None:
        self._ocr_engine = None
        self._load_error: Exception | None = None
        self.settings = get_settings()
        self.device = self._resolve_device(resolve_local_model_device(
            self.settings.local_model_device,
            self.settings.file_ocr_device,
            setting_name="FILE_OCR_DEVICE",
        ))

    def image_to_text(self, image_path: str | Path) -> str:
        try:
            return self.read_image(image_path)
        except Exception as exc:
            logger.warning("PaddleOCR failed for image %s: %s", image_path, exc)
            return ""

    def read_image(self, image_path: str | Path, *, verify_empty: bool = False) -> str:
        engine = self._get_engine()
        if engine is None:
            raise RuntimeError("PaddleOCR is unavailable.")
        result = engine.ocr(str(image_path), cls=True)
        lines: list[str] = []
        for block in result or []:
            for item in block or []:
                if not item or len(item) < 2:
                    continue
                text_payload = item[1]
                if not text_payload:
                    continue
                text = str(text_payload[0] or "").strip()
                if text:
                    lines.append(text)
        if verify_empty and not lines:
            # Recognition may discard illegible boxes. Distinguish that case from a photo
            # with no detected text before allowing an external visual review.
            detected = engine.ocr(str(image_path), rec=False, cls=False)
            if not isinstance(detected, list) or len(detected) != 1:
                raise ValueError("Local text detection was incomplete.")
            if detected[0] is not None and len(detected[0]):
                raise ValueError("Local OCR detected text it could not transcribe.")
        return "\n".join(lines)

    def _get_engine(self):
        if self._ocr_engine is not None:
            return self._ocr_engine
        if self._load_error is not None:
            return None
        try:
            cache_root = Path(__file__).resolve().parents[2] / ".runtime-cache"
            # PaddleOCR pulls in albumentations, which imports torch via
            # albumentations.pytorch. Preloading torch keeps its Windows DLL
            # initialization stable before PaddleOCR loads additional native deps.
            import torch  # noqa: F401
            from paddleocr import PaddleOCR

            model_cache = cache_root / "paddleocr"
            det_model_dir = self._resolve_model_dir(
                self.settings.file_ocr_det_model_dir,
                model_cache / "det",
            )
            rec_model_dir = self._resolve_model_dir(
                self.settings.file_ocr_rec_model_dir,
                model_cache / "rec",
            )
            cls_model_dir = self._resolve_model_dir(
                self.settings.file_ocr_cls_model_dir,
                model_cache / "cls",
            )

            model_dirs = (det_model_dir, rec_model_dir, cls_model_dir)
            for model_dir in model_dirs:
                Path(model_dir).mkdir(parents=True, exist_ok=True)
                self._discard_corrupt_archives(Path(model_dir))
            logger.info(
                "Using PaddleOCR model directories: det=%s rec=%s cls=%s",
                det_model_dir,
                rec_model_dir,
                cls_model_dir,
            )

            try:
                self._ocr_engine = self._create_engine(
                    PaddleOCR, det_model_dir, rec_model_dir, cls_model_dir,
                )
            except Exception as exc:
                if not self._is_corrupt_archive_error(exc):
                    raise
                removed = sum(
                    self._discard_download_archives(Path(model_dir))
                    for model_dir in model_dirs
                )
                if not removed:
                    raise
                logger.warning(
                    "Discarded %s incomplete PaddleOCR download(s); retrying once.",
                    removed,
                )
                self._ocr_engine = self._create_engine(
                    PaddleOCR, det_model_dir, rec_model_dir, cls_model_dir,
                )
            return self._ocr_engine
        except Exception as exc:
            self._load_error = exc
            logger.warning("PaddleOCR initialization failed. error=%s", type(exc).__name__)
            return None

    def _create_engine(self, paddle_ocr, det_model_dir: str, rec_model_dir: str, cls_model_dir: str):
        return paddle_ocr(
            show_log=False,
            use_angle_cls=True,
            use_gpu=self.device == "cuda",
            lang="ch",
            det_model_dir=det_model_dir,
            rec_model_dir=rec_model_dir,
            cls_model_dir=cls_model_dir,
        )

    @staticmethod
    def _resolve_device(value: str) -> str:
        normalized = (value or "auto").strip().lower()
        if normalized != "cuda":
            # PaddleOCR remains on CPU in auto mode so a CPU-only paddlepaddle
            # package can coexist with a CUDA-enabled PyTorch installation.
            return "cpu"
        try:
            import paddle
        except Exception as exc:
            raise RuntimeError("File OCR requires a CUDA-capable PaddlePaddle runtime.") from exc
        if not paddle.is_compiled_with_cuda():
            raise RuntimeError("File OCR requires CUDA but PaddlePaddle was built without CUDA support.")
        return "cuda"

    def _resolve_model_dir(self, raw_value: str, fallback: Path) -> str:
        candidate = (raw_value or "").strip()
        if not candidate:
            return str(fallback.resolve())
        path = Path(candidate).expanduser().resolve()
        if path.exists() and not path.is_dir():
            raise ValueError(f"Configured PaddleOCR model path is not a directory: {path}")
        if not path.exists():
            logger.info("PaddleOCR model directory will be initialized: %s", path)
        return str(path)

    def _discard_corrupt_archives(self, model_dir: Path) -> int:
        removed = 0
        for archive in model_dir.glob("*.tar"):
            try:
                with tarfile.open(archive, "r") as handle:
                    # Reading every member forces tarfile to detect a truncated payload.
                    for member in handle:
                        if member.isfile():
                            extracted = handle.extractfile(member)
                            if extracted is not None:
                                while extracted.read(1024 * 1024):
                                    pass
            except (tarfile.TarError, EOFError, OSError):
                archive.unlink(missing_ok=True)
                removed += 1
                logger.warning("Removed corrupt PaddleOCR model archive: %s", archive)
        return removed

    def _discard_download_archives(self, model_dir: Path) -> int:
        removed = 0
        for archive in model_dir.glob("*.tar"):
            archive.unlink(missing_ok=True)
            removed += 1
        return removed

    def _is_corrupt_archive_error(self, exc: Exception) -> bool:
        message = str(exc).lower()
        return isinstance(exc, (tarfile.TarError, EOFError)) or any(
            marker in message
            for marker in ("unexpected end of data", "truncated", "unexpected end of file")
        )
