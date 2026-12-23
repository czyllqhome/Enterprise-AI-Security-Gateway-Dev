import logging


def _omit_classifier_input(logger, method_name, event_dict):
    # llm-guard's BanCode writes the message to structlog, including at WARNING.
    if event_dict.get("event") in ("Detected code in the text", "No code detected in the text"):
        event_dict.pop("text", None)
    return event_dict


class AuthQueryFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn access records: address, method, full_path, version, status.
        if isinstance(record.args, tuple) and len(record.args) == 5:
            args = list(record.args)
            if isinstance(args[2], str) and args[2].startswith("/api/auth/"):
                args[2] = args[2].split("?", 1)[0]
                record.args = tuple(args)
        return True


def configure_logging() -> None:
    try:
        import structlog
    except ImportError:
        pass  # The heuristic-only fallback works without llm-guard.
    else:
        processors = structlog.get_config()["processors"]
        if _omit_classifier_input not in processors:
            structlog.configure(processors=[_omit_classifier_input, *processors])
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, AuthQueryFilter) for item in access.filters):
        access.addFilter(AuthQueryFilter())
    # Identity library debug output may contain authorization payloads.
    logging.getLogger("msal").setLevel(logging.CRITICAL)
    # Paddle changes the root logger to WARNING at import time. Keep our
    # startup completion and worker lifecycle messages visible afterwards.
    logging.getLogger("app").setLevel(logging.INFO)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
