"""Short, non-persistent checks. Never forward an upstream body or exception to the UI."""

import json
import time

import httpx

from ..core.config import get_settings
from ..models.provider_credential import ProviderCredential
from ..schemas.providers import ProviderConnectionResult
from .llm.bedrock_client import BedrockClient
from .local_ollama_warmup import detector_keep_alive


_TEST_PROMPT = "Reply only with OK."
_TIMEOUT_SECONDS = 12
_MAX_BYTES = 128 * 1024
_INVALID_RESPONSE = "平台未返回有效的对话结果，请检查接口协议和默认模型。"


def _test_http(draft: ProviderCredential) -> str | None:
    local = draft.provider == "ollama"
    headers = {"Accept-Encoding": "identity"}
    body = {"model": draft.default_model, "messages": [{"role": "user", "content": _TEST_PROMPT}], "stream": False}
    if local:
        path = "/api/chat"
        body.update(detector_keep_alive(draft.base_url, draft.default_model))
        body.update({"think": False, "options": {"num_predict": 8}})
    else:
        path = "/chat/completions"
        if draft.api_key:
            headers["Authorization"] = f"Bearer {draft.api_key}"
        body["max_completion_tokens" if draft.provider == "openai" else "max_tokens"] = 8
    with httpx.Client(follow_redirects=False, timeout=_TIMEOUT_SECONDS,
                      trust_env=not draft.base_url.lower().startswith("http://")) as client:
        with client.stream("POST", draft.base_url + path, json=body, headers=headers) as response:
            if response.is_redirect:
                return "平台返回了重定向，请直接填写最终接口地址。"
            if response.status_code in (401, 403):
                return "认证或授权失败，请检查 API 密钥及模型访问权限。"
            if response.status_code in (400, 404, 422):
                return "请求被拒绝，请检查接口地址、默认模型和接口协议。"
            if response.status_code == 429:
                return "平台限流或额度不足，请稍后重试或检查余额。"
            if not response.is_success:
                return f"平台返回 HTTP {response.status_code}，请检查服务状态。"
            raw = bytearray()
            for chunk in response.iter_bytes():
                raw.extend(chunk)
                if len(raw) > _MAX_BYTES:
                    return _INVALID_RESPONSE
    try:
        data = json.loads(raw)
        choice = data if local else data["choices"][0]
        message = choice["message"]
        if isinstance(message["content"], str) and message["content"].strip():
            return None
        # A reasoning model can spend the entire probe allowance before emitting text.
        if message.get("role") == "assistant" and choice.get("finish_reason") == "length":
            return None
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, RecursionError):
        pass
    return _INVALID_RESPONSE


def _test_bedrock(model: str) -> str | None:
    client = BedrockClient(region_name=get_settings().bedrock_region, timeout_seconds=_TIMEOUT_SECONDS).client
    try:
        result = client.converse(
            modelId=model, messages=[{"role": "user", "content": [{"text": _TEST_PROMPT}]}],
            inferenceConfig={"maxTokens": 8},
        )
        return None if result.get("output", {}).get("message", {}).get("content") else _INVALID_RESPONSE
    finally:
        client.close()


def check_provider_connection(draft: ProviderCredential) -> ProviderConnectionResult:
    # The service has already checked whether this platform needs a key.
    started = time.monotonic()
    try:
        error = _test_bedrock(draft.default_model) if draft.provider == "bedrock" else _test_http(draft)
    except httpx.TimeoutException:
        error = "连接超时，请检查平台状态和网关网络。"
    except (httpx.HTTPError, httpx.InvalidURL):
        error = "无法连接平台，请检查接口地址、网络和 TLS 证书。"
    except Exception:
        # The Bedrock SDK and third-party providers may include credential details in errors.
        error = ("无法调用 Bedrock，请检查 AWS 凭据、区域及模型权限。" if draft.provider == "bedrock"
                 else "连接失败，请检查平台配置。")
    return ProviderConnectionResult(
        success=not error,
        message=error or "连接成功，默认模型已响应。",
        latency_ms=round((time.monotonic() - started) * 1000),
    )
