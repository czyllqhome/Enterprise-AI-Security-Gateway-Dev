from __future__ import annotations

from pathlib import Path
import argparse

import tiktoken

from app.core.model_cache import configure_local_model_cache


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pii-engine", choices=["presidio", "privacy_filter", "all"], default="presidio")
    args = parser.parse_args()
    cache_root = configure_local_model_cache()
    encoding = tiktoken.get_encoding("o200k_base")
    encoding.encode("Enterprise AI security scanner asset check.")
    print(f"Scanner tokenizer assets are ready under {Path(cache_root) / 'tiktoken'}")
    if args.pii_engine in {"presidio", "all"}:
        from app.services.guardrails.presidio_scanner import PresidioScanner, model_versions
        PresidioScanner().warmup()
        print(f"Presidio local models ready: {model_versions()}")
    if args.pii_engine in {"privacy_filter", "all"}:
        from app.services.guardrails.privacy_filter_scanner import PrivacyFilterScanner
        scanner = PrivacyFilterScanner()
        scanner.auto_download = False
        scanner.warmup()
        print("Privacy Filter local checkpoint ready.")


if __name__ == "__main__":
    main()
