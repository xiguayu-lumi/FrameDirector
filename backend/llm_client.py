"""OpenAI-compatible model gateway with TokenDance attribution and recovery."""

from __future__ import annotations

import base64
import copy
import hashlib
import os
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


TOKEN_DANCE_RECOVERY_HEADER = "TokenDance-Recovery-Action"


class LLMConfigurationError(RuntimeError):
    """Raised when a real request is not configured safely."""


class LLMRequestError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        recovery_action: str | None = None,
        request_payload: dict[str, Any] | None = None,
        response_body: Any = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.recovery_action = recovery_action
        self.request_payload = copy.deepcopy(request_payload)
        self.response_body = response_body

    @property
    def needs_top_up(self) -> bool:
        return self.recovery_action == "top_up_balance"

    @property
    def needs_reauthorization(self) -> bool:
        return self.recovery_action == "reauthorize_api_key"


class InsufficientBalanceError(LLMRequestError):
    """A request failed for low balance and can be retried with the same payload."""


@dataclass(frozen=True)
class LLMSettings:
    provider: str
    base_url: str
    model: str
    api_key: str | None
    app_url: str | None
    timeout_seconds: float
    dev_fallback: bool

    @classmethod
    def from_env(cls, *, api_key_override: str | None = None) -> "LLMSettings":
        provider = os.getenv("LLM_PROVIDER", "tokendance").strip().lower()
        if provider not in {"tokendance", "openai_compatible", "local"}:
            raise LLMConfigurationError(
                "LLM_PROVIDER must be tokendance, openai_compatible, or local."
            )

        base_url = os.getenv(
            "LLM_BASE_URL",
            "https://tokendance.space/gateway/v1"
            if provider == "tokendance"
            else "",
        ).strip().rstrip("/")
        model = os.getenv("LLM_MODEL", "spark-x2.6").strip()
        env_key = (
            os.getenv("TOKENDANCE_API_KEY", "").strip()
            if provider == "tokendance"
            else ""
        )
        stored_credentials = None
        if provider == "tokendance":
            from .storage.db import load_tokenpay_credentials

            stored_credentials = load_tokenpay_credentials()
        api_key = (
            api_key_override
            or (stored_credentials or {}).get("api_key")
            or env_key
            or os.getenv("LLM_API_KEY", "").strip()
            or None
        )
        app_url = (
            (stored_credentials or {}).get("app_url")
            or os.getenv("TOKENDANCE_APP_URL", "").strip()
            or None
        )
        try:
            timeout_seconds = float(os.getenv("LLM_TIMEOUT_SECONDS", "60"))
        except ValueError as exc:
            raise LLMConfigurationError("LLM_TIMEOUT_SECONDS must be numeric.") from exc

        return cls(
            provider=provider,
            base_url=base_url,
            model=model,
            api_key=api_key,
            app_url=app_url,
            timeout_seconds=timeout_seconds,
            dev_fallback=_env_bool("DEV_FALLBACK", default=False),
        )


@dataclass(frozen=True)
class LLMResult:
    content: str
    model: str
    raw: dict[str, Any]
    is_fallback: bool = False


class LLMClient:
    """Small async client that preserves the original request for retry."""

    def __init__(
        self,
        settings: LLMSettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings or LLMSettings.from_env()
        self._transport = transport

    @classmethod
    def from_env(
        cls,
        *,
        api_key_override: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> "LLMClient":
        return cls(
            LLMSettings.from_env(api_key_override=api_key_override),
            transport=transport,
        )

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float = 0.2,
        response_format: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> LLMResult:
        payload: dict[str, Any] = {
            "model": model or self.settings.model,
            "messages": copy.deepcopy(messages),
            "temperature": temperature,
        }
        if response_format is not None:
            payload["response_format"] = copy.deepcopy(response_format)
        if extra:
            payload.update(copy.deepcopy(extra))

        if self.settings.dev_fallback and not self.settings.api_key:
            return LLMResult(
                content="[DEV_FALLBACK] 未调用模型；请配置真实 API Key 后再运行 AI 分析。",
                model=payload["model"],
                raw={"dev_fallback": True, "model_call_skipped": True},
                is_fallback=True,
            )

        return await self._send(payload)

    async def retry(self, previous_error: LLMRequestError) -> LLMResult:
        """Retry the exact failed payload after the user completes recovery."""
        if previous_error.request_payload is None:
            raise ValueError("This error does not contain a retryable request.")
        if self.settings.dev_fallback and not self.settings.api_key:
            raise LLMConfigurationError(
                "A real TokenDance API Key is required to retry a paid request."
            )
        return await self._send(copy.deepcopy(previous_error.request_payload))

    async def _send(self, payload: dict[str, Any]) -> LLMResult:
        settings = self.settings
        if not settings.base_url:
            raise LLMConfigurationError("LLM_BASE_URL is required.")
        if settings.provider != "local" and not settings.api_key:
            raise LLMConfigurationError(
                "LLM_API_KEY is missing. Authorize TokenDance or configure a real API key."
            )

        headers = {"Content-Type": "application/json"}
        if settings.api_key:
            headers["Authorization"] = f"Bearer {settings.api_key}"
        if settings.provider == "tokendance":
            app_url = settings.app_url
            if not app_url:
                raise LLMConfigurationError(
                    "TOKENDANCE_APP_URL is required; refusing an unattributed request."
                )
            _validate_app_url(app_url)
            headers["X-App-URL"] = app_url

        url = f"{settings.base_url}/chat/completions"
        async with httpx.AsyncClient(
            timeout=settings.timeout_seconds,
            transport=self._transport,
        ) as client:
            try:
                response = await client.post(url, headers=headers, json=payload)
            except httpx.HTTPError as exc:
                raise LLMRequestError(
                    f"Model gateway request failed: {type(exc).__name__}",
                    request_payload=payload,
                ) from exc

        body = _response_json(response)
        if not response.is_success:
            recovery_action = response.headers.get(TOKEN_DANCE_RECOVERY_HEADER)
            message = _error_message(body, response.status_code)
            if _is_balance_error(response.status_code, recovery_action, body):
                raise InsufficientBalanceError(
                    message,
                    status_code=response.status_code,
                    recovery_action="top_up_balance",
                    request_payload=payload,
                    response_body=body,
                )
            if recovery_action is None and _is_api_key_quota_error(body):
                recovery_action = "api_key_quota"
            raise LLMRequestError(
                message,
                status_code=response.status_code,
                recovery_action=recovery_action,
                request_payload=payload,
                response_body=body,
            )

        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMRequestError(
                "Model response did not contain choices[0].message.content.",
                status_code=response.status_code,
                request_payload=payload,
                response_body=body,
            ) from exc
        if not isinstance(content, str):
            raise LLMRequestError(
                "Model response content is not text.",
                status_code=response.status_code,
                request_payload=payload,
                response_body=body,
            )
        return LLMResult(
            content=content,
            model=str(body.get("model", payload["model"])),
            raw=body,
        )


def build_tokenpay_authorization_url(
    *,
    callback_url: str,
    app_url: str,
    key_name: str = "FrameDirector",
    auth_url: str | None = None,
) -> tuple[str, str, str]:
    """Return (authorization URL, state, PKCE verifier) for TokenDance OAuth."""
    if not callback_url.strip() or not app_url.strip():
        raise LLMConfigurationError(
            "TOKENDANCE_CALLBACK_URL and TOKENDANCE_APP_URL are required for OAuth."
        )
    _validate_app_url(app_url)
    verifier = _base64url(secrets.token_bytes(64))
    challenge = _base64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = secrets.token_urlsafe(32)
    parsed_callback = urlsplit(callback_url)
    callback_query = dict(_parse_query(parsed_callback.query))
    callback_query["state"] = state
    callback = parsed_callback._replace(
        query=urlencode(callback_query),
        fragment="",
    ).geturl()
    query = urlencode(
        {
            "callback_url": callback,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "key_name": key_name,
            "app_url": app_url,
        }
    )
    base = auth_url or os.getenv(
        "TOKENDANCE_AUTH_URL", "https://tokendance.space/auth"
    )
    return f"{base}?{query}", state, verifier


async def exchange_tokenpay_code(
    code: str,
    code_verifier: str,
    *,
    endpoint: str | None = None,
    timeout_seconds: float = 30,
) -> str:
    """Exchange one TokenDance OAuth authorization code for an API key."""
    if not code or not code_verifier:
        raise ValueError("Both code and code_verifier are required.")
    endpoint = endpoint or os.getenv(
        "TOKENDANCE_KEY_EXCHANGE_URL",
        "https://tokendance.space/portal/api/v1/auth/keys",
    )
    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        try:
            response = await client.post(
                endpoint,
                json={
                    "code": code,
                    "code_verifier": code_verifier,
                    "code_challenge_method": "S256",
                },
            )
        except httpx.HTTPError as exc:
            raise LLMRequestError(
                f"TokenDance OAuth exchange failed: {type(exc).__name__}"
            ) from exc
    body = _response_json(response)
    if not response.is_success:
        raise LLMRequestError(
            _error_message(body, response.status_code),
            status_code=response.status_code,
            response_body=body,
        )
    key = body.get("key") if isinstance(body, dict) else None
    if not isinstance(key, str) or not key.strip():
        raise LLMRequestError(
            "TokenDance key exchange response did not contain a key.",
            status_code=response.status_code,
            response_body=body,
        )
    return key


def _env_bool(name: str, *, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _validate_app_url(value: str) -> None:
    parsed = urlsplit(value)
    if parsed.scheme not in {"https", "http", "app"}:
        raise LLMConfigurationError(
            "TOKENDANCE_APP_URL must be the exact bound URL or an app:// identifier."
        )
    if parsed.scheme in {"https", "http"} and not parsed.netloc:
        raise LLMConfigurationError("TOKENDANCE_APP_URL must include a host.")
    if parsed.scheme == "app" and not parsed.netloc:
        raise LLMConfigurationError("TOKENDANCE_APP_URL app:// value must include an id.")


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _parse_query(query: str) -> list[tuple[str, str]]:
    from urllib.parse import parse_qsl

    return parse_qsl(query, keep_blank_values=True)


def _response_json(response: httpx.Response) -> dict[str, Any]:
    try:
        value = response.json()
    except ValueError:
        return {"message": response.text[:1000]}
    return value if isinstance(value, dict) else {"data": value}


def _error_message(body: dict[str, Any], status_code: int) -> str:
    error = body.get("error", body)
    if isinstance(error, dict):
        message = error.get("message") or error.get("detail") or error.get("code")
    else:
        message = error
    return str(message or f"Model gateway returned HTTP {status_code}.")


def _is_balance_error(
    status_code: int,
    recovery_action: str | None,
    body: dict[str, Any],
) -> bool:
    if recovery_action == "top_up_balance" or status_code == 402:
        return True
    if recovery_action is not None:
        return False
    text = _error_message(body, status_code).lower()
    return status_code in {400, 403, 429} and any(
        marker in text
        for marker in (
            "insufficient balance",
            "balance insufficient",
            "余额不足",
            "额度不足",
        )
    )


def _is_api_key_quota_error(body: dict[str, Any]) -> bool:
    text = _error_message(body, 0).lower()
    return any(marker in text for marker in ("quota exceeded", "api_key_quota"))
