"""Local-only Presidio adapter. Models are installed before the API starts."""
import re
import threading
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version

from ...schemas.pii import PiiConfig


MODELS = {"en": "en_core_web_sm", "zh": "zh_core_web_sm"}
ENTITIES = ["PERSON", "LOCATION", "EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IP_ADDRESS"]


@lru_cache(maxsize=1)
def _installed_versions() -> dict[str, str]:
    result = {}
    for name in ["presidio-analyzer", *MODELS.values()]:
        try:
            result[name] = version(name)
        except PackageNotFoundError:
            result[name] = "unavailable"
    return result


def model_versions() -> dict[str, str]:
    # Models are installed before startup. Avoid repeated distribution lookups
    # for every single row of a spreadsheet.
    return _installed_versions().copy()


def text_windows(text: str, size: int = 2000, overlap: int = 128):
    """Keep offsets and extend boundaries through continuous identifiers."""
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        while end < len(text) and re.match(r"[A-Za-z0-9_@.+/=-]", text[end - 1]) and re.match(r"[A-Za-z0-9_@.+/=-]", text[end]):
            end += 1
        yield start, text[start:end]
        if end == len(text):
            break
        start = max(start + 1, end - overlap)


class PresidioScanner:
    def __init__(self):
        self._analyzer = None
        self._lock = threading.RLock()
        self.error: str | None = None

    def warmup(self):
        with self._lock:
            if self._analyzer is not None:
                return
            try:
                import spacy
                from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
                from presidio_analyzer.nlp_engine import SpacyNlpEngine
                from presidio_analyzer.predefined_recognizers import EmailRecognizer, PhoneRecognizer, CreditCardRecognizer, IpRecognizer, SpacyRecognizer
                from tldextract import TLDExtract

                suffixes = TLDExtract(suffix_list_urls=(), cache_dir=None)

                class OfflineEmailRecognizer(EmailRecognizer):
                    def validate_result(self, pattern_text):
                        return suffixes(pattern_text).fqdn != ""

                # Pre-load explicitly: SpacyNlpEngine.load() otherwise downloads missing models.
                nlp = SpacyNlpEngine(models=[{"lang_code": lang, "model_name": name} for lang, name in MODELS.items()])
                nlp.nlp = {lang: spacy.load(name) for lang, name in MODELS.items()}
                registry = RecognizerRegistry(supported_languages=["en", "zh"])
                for language in ["en", "zh"]:
                    for recognizer in [
                        SpacyRecognizer(supported_language=language),
                        OfflineEmailRecognizer(supported_language=language, context=["email", "邮箱", "邮件"]),
                        PhoneRecognizer(supported_language=language, supported_regions=["CN", "US", "GB"], context=["phone", "电话", "手机", "联系"]),
                        CreditCardRecognizer(supported_language=language, context=["card", "银行卡", "卡号"]),
                        IpRecognizer(supported_language=language, context=["address", "地址", "IP"]),
                    ]:
                        registry.add_recognizer(recognizer)
                analyzer = AnalyzerEngine(nlp_engine=nlp, registry=registry, supported_languages=["en", "zh"])
                for language, sample in [("en", "My name is Jane Smith."), ("zh", "姓名：张三")]:
                    analyzer.analyze(text=sample, language=language, entities=ENTITIES)
                self._analyzer = analyzer
                self.error = None
            except Exception as exc:
                self.error = type(exc).__name__
                raise RuntimeError("Presidio local models are unavailable; install en_core_web_sm and zh_core_web_sm before use.") from exc

    def scan(self, text: str, config: PiiConfig) -> list[dict]:
        self.warmup()
        matches = {}
        with self._lock:
            for offset, chunk in text_windows(text):
                languages = ["zh", "en"] if re.search(r"[\u3400-\u9fff]", chunk) else ["en"]
                for language in languages:
                    for hit in self._analyzer.analyze(text=chunk, language=language, entities=ENTITIES, score_threshold=config.threshold):
                        if not 0 <= hit.start < hit.end <= len(chunk):
                            raise ValueError("Presidio returned invalid entity offsets.")
                        start, end = offset + hit.start, offset + hit.end
                        has_chinese = bool(re.search(r"[\u3400-\u9fff]", text[start:end]))
                        # Each NER model owns its script; the other model can assign
                        # very broad false-positive spans to unfamiliar tokens.
                        if hit.entity_type in {"PERSON", "LOCATION"} and (
                            (language == "zh" and not has_chinese) or (language == "en" and has_chinese)
                        ):
                            continue
                        # Generic wayfinding nouns alone name no physical address.
                        # Do not discard a larger span containing any place name.
                        if (hit.entity_type == "LOCATION" and text[start:end] in {"入口处", "出口处", "出入口处"}
                                and text[:start].endswith(("请在", "请到", "请前往"))):
                            continue
                        kind = "BANK_CARD" if hit.entity_type == "CREDIT_CARD" else hit.entity_type
                        key = (start, end, kind)
                        value = {"type": kind, "original": text[start:end], "start": start, "end": end,
                                 "source": "presidio", "score": hit.score}
                        if key not in matches or hit.score > matches[key]["score"]:
                            matches[key] = value
        return list(matches.values())
