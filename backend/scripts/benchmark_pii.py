"""Compare local PII model adapters on the same synthetic labelled corpus.

Measures model adapters only; shared custom regex is not included in these scores.
Run each engine in a separate process for comparable process RSS measurements.
"""
import argparse
import json
import time
from pathlib import Path

from app.schemas.pii import PiiConfig
from app.core.model_cache import configure_local_model_cache
from app.services.guardrails.presidio_scanner import PresidioScanner, model_versions
from app.services.guardrails.privacy_filter_scanner import PrivacyFilterScanner
from scripts.benchmark_scanners import process_rss_mb, summarize


def main():
    configure_local_model_cache()
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", choices=["presidio", "privacy_filter"], default="presidio")
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--dataset", type=Path, default=Path(__file__).with_name("pii_eval_samples.json"))
    args = parser.parse_args()
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    scanner = PresidioScanner() if args.engine == "presidio" else PrivacyFilterScanner()
    if args.engine == "privacy_filter":
        scanner.auto_download = False
    started = time.perf_counter()
    scanner.warmup()
    warmup_ms = (time.perf_counter() - started) * 1000
    config = PiiConfig()
    durations, true_positive, predicted, expected = [], 0, 0, 0
    for iteration in range(max(args.samples, 1)):
        for sample in dataset:
            started = time.perf_counter()
            hits = scanner.scan(sample["text"], config) if args.engine == "presidio" else scanner.scan(sample["text"])
            durations.append((time.perf_counter() - started) * 1000)
            if iteration == 0:
                actual = {(hit["start"], hit["end"], hit["type"]) for hit in hits}
                labels = {(label["start"], label["end"], label["type"]) for label in sample["entities"]}
                true_positive += len(actual & labels)
                predicted += len(actual)
                expected += len(labels)
    precision = true_positive / predicted if predicted else 0
    recall = true_positive / expected if expected else 0
    print(json.dumps({"engine": args.engine, "scope": "model adapter only, synthetic smoke corpus",
                      "models": model_versions() if args.engine == "presidio" else {"model": "openai/privacy-filter"},
                      "samples": len(durations), "warmup_ms": round(warmup_ms, 3),
                      "process_rss_mb": process_rss_mb(), "precision": precision, "recall": recall,
                      "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0,
                      "requests_per_second": 1000 * len(durations) / sum(durations),
                      **summarize(durations)}, indent=2))


if __name__ == "__main__":
    main()
