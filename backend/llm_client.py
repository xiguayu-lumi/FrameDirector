"""OpenAI-compatible model gateway with TokenDance attribution and recovery."""

from __future__ import annotations

import base64
import copy
import hashlib
import os
import secrets
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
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

        base_url = (os.getenv("TOKENDANCE_BASE_URL","https://tokendance.space/gateway/v1") if provider=="tokendance"
                    else os.getenv("ASTUDIO_BASE_URL") or os.getenv("LLM_BASE_URL","")).strip().rstrip("/")
        astudio_model = (os.getenv("ASTUDIO_MODEL") or os.getenv("LLM_MODEL","")).strip()
        tokendance_model = os.getenv("TOKENDANCE_MODEL", "").strip()
        model = tokendance_model if provider == "tokendance" else astudio_model
        if provider == "tokendance" and not model:
            raise LLMConfigurationError(
                "TOKENDANCE_MODEL must name a model supported by the TokenDance "
                "gateway. ASTUDIO_MODEL is a separate direct-model setting."
            )
        env_key = (
            os.getenv("TOKENDANCE_API_KEY", "").strip()
            if provider == "tokendance"
            else ""
        )
        stored_credentials = None
        if provider == "tokendance":
            from .storage.db import load_tokenpay_credentials

            stored_credentials = load_tokenpay_credentials()
        app_url=os.getenv("TOKENDANCE_APP_URL","").strip() or None
        if stored_credentials and stored_credentials["app_url"]!=app_url:
            raise LLMConfigurationError("归因地址与授权记录不一致，请重新连接。")
        api_key = api_key_override or ((stored_credentials or {}).get("api_key") or env_key if provider=="tokendance"
                                      else os.getenv("ASTUDIO_API_KEY") or os.getenv("LLM_API_KEY")) or None
        if not model:
            raise LLMConfigurationError("模型未配置")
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
        self.photo_id = None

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
        selected_model = (
            self.settings.model
            if self.settings.provider == "tokendance"
            else model or self.settings.model
        )
        payload: dict[str, Any] = {
            "model": selected_model,
            "messages": copy.deepcopy(messages),
            "temperature": temperature,
        }
        if response_format is not None:
            payload["response_format"] = copy.deepcopy(response_format)
        if extra:
            payload.update(copy.deepcopy(extra))
            payload["model"]=selected_model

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
        before = None
        reconcile = settings.provider=="tokendance" and self._transport is None
        if reconcile and _env_bool("TOKENDANCE_BALANCE_CHECK",default=False):
            before = await _balance(headers)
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
            message = _error_message(body, response.status_code)
            recovery_action = _classify_recovery_action(
                response.status_code,
                response.headers.get(TOKEN_DANCE_RECOVERY_HEADER),
                body,
            )
            if settings.provider!="tokendance":
                recovery_action=None
            if recovery_action == "top_up_balance":
                raise InsufficientBalanceError(
                    message,
                    status_code=response.status_code,
                    recovery_action="top_up_balance",
                    request_payload=payload,
                    response_body=body,
                )
            raise LLMRequestError(
                message,
                status_code=response.status_code,
                recovery_action=recovery_action,
                request_payload=payload,
                response_body=body,
            )

        usage = body.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        input_tokens = _token_count(
            usage.get("prompt_tokens", usage.get("input_tokens"))
        )
        output_tokens = _token_count(
            usage.get("completion_tokens", usage.get("output_tokens"))
        )
        amount, currency = _billing_receipt(body)
        trace = body.get("trace_id") or response.headers.get("x-trace-id")
        if reconcile and amount is None and trace:
            amount,currency=await _usage(headers,trace)
        delta=matched=None
        if before is not None:
            after=await _balance(headers)
            if after is not None:
                delta=before-after
                # Account-wide changes can include concurrent charges. Never price from this alone.
                if currency=="CNY":
                    matched=Decimal(amount)*1000000==delta
        request_id = (
            str(body.get("id") or response.headers.get("x-request-id") or "").strip()
            or str(uuid.uuid4())
        )
        try:
            from .storage.db import record_cost

            record_cost(
                request_id=request_id,photo_id=self.photo_id,trace_id=trace,delta=delta,matched=matched,
                provider=settings.provider,
                model=str(body.get("model") or payload["model"]),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                amount=amount,
                currency=currency,
                pricing_source="provider_receipt" if amount is not None else "unpriced",
            )
        except Exception as exc:
            raise LLMRequestError(
                "The model request succeeded, but its cost record could not be saved.",
                status_code=500,
                request_payload=payload,
                response_body={"request_id": request_id, "error": str(exc)},
            ) from exc
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMRequestError(
                "Model response did not contain choices[0].message.content.",
                status_code=502,
                request_payload=payload,
                response_body=body,
            ) from exc
        if not isinstance(content, str):
            raise LLMRequestError(
                "Model response content is not text.",
                status_code=502,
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
    if (not parsed_callback.hostname or parsed_callback.username is not None or parsed_callback.fragment
        or not (parsed_callback.scheme=="https" or (parsed_callback.scheme=="http" and parsed_callback.hostname in {"127.0.0.1","localhost","::1"}))):
        raise LLMConfigurationError("公网回调必须使用 HTTPS，且不能包含用户信息或片段。")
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
    key = next((body[k].strip() for k in ("key","api_key","access_token") if isinstance(body.get(k),str) and body[k].strip()),None)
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


def _classify_recovery_action(
    status_code: int,
    header_action: str | None,
    body: dict[str, Any],
) -> str | None:
    """Strictly separate ``top_up_balance`` from ``reauthorize_api_key``.

    An explicit recovery header always wins. Otherwise HTTP 402 or balance
    markers mean a balance top-up, and API-key auth/quota markers mean the key
    must be reauthorized (never routed into the balance flow).
    """
    if header_action in {"top_up_balance", "reauthorize_api_key","api_key_quota"}:
        return header_action
    if "api_key_quota" in str(body).lower():
        return "api_key_quota"
    if _is_reauthorization_error(status_code,body) or (status_code==402 and any(x in str(body).lower() for x in ("invalid api key","key expired","reauthorize_api_key","密钥过期","密钥失效"))):
        return "reauthorize_api_key"
    if _is_balance_error(status_code, header_action, body):
        return "top_up_balance"
    return None


def _is_balance_error(
    status_code: int,
    recovery_action: str | None,
    body: dict[str, Any],
) -> bool:
    if recovery_action is not None:
        return recovery_action == "top_up_balance"
    if status_code == 402:
        return True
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


def _is_reauthorization_error(status_code: int, body: dict[str, Any]) -> bool:
    if status_code == 401:
        return True
    text = _error_message(body, status_code).lower()
    return status_code == 403 and any(
        marker in text
        for marker in (
            "reauthorize",
            "api key",
            "apikey",
            "invalid key",
            "key expired",
            "expired",
            "unauthorized",
            "quota exceeded",
            "api_key_quota",
            "授权",
            "密钥",
        )
    )


def _token_count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        count = value
    elif isinstance(value, str) and value.isdecimal():
        count = int(value)
    else:
        return None
    return count if count >= 0 else None


def _billing_receipt(body: dict[str, Any]) -> tuple[str | None, str | None]:
    usage = body.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    candidates = [
        (
            {"amount": body["cost_usd"], "currency": "USD"}
            if body.get("cost_usd") is not None
            else None
        ),
        body.get("billing"),
        body.get("cost"),
        body.get("charge"),
        body.get("total_cost"),
        usage.get("pricing_receipt"),
        usage.get("billing"),
        usage.get("cost"),
        usage.get("charge"),
        (
            {"amount": usage["cost_usd"], "currency": "USD"}
            if usage.get("cost_usd") is not None
            else None
        ),
        usage.get("total_cost"),
    ]
    for candidate in candidates:
        if isinstance(candidate, dict):
            amount_value = next(
                (
                    candidate[key]
                    for key in ("amount", "total_amount", "total_cost", "total", "value")
                    if candidate.get(key) is not None
                ),
                None,
            )
            currency_value = candidate.get("currency") or candidate.get("unit")
        elif candidate is not None:
            amount_value = candidate
            currency_value = body.get("currency") or usage.get("currency")
        else:
            continue
        if isinstance(candidate, str) and candidate.endswith("_usd"):
            currency_value = currency_value or "USD"
        if not isinstance(currency_value, str) or not currency_value.strip():
            continue
        try:
            amount = Decimal(str(amount_value))
        except (InvalidOperation, TypeError, ValueError):
            continue
        if not amount.is_finite() or amount < 0:
            continue
        return format(amount, "f"), currency_value.strip().upper()
    return None, None


async def _portal(headers,path):
    import logging
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            res=await client.get("https://tokendance.space/portal/api/v1/"+path,headers=headers)
            res.raise_for_status()
            return _response_json(res)
    except httpx.HTTPError as exc:
        logging.warning("TokenDance 对账失败 %s",type(exc).__name__)
        return {}

async def _balance(headers):
    value=(await _portal(headers,"user/balance")).get("balance")
    return _token_count(value.get("balance")) if isinstance(value,dict) else None

async def _usage(headers,trace):
    data=await _portal(headers,"usage?window=7d&limit=50")
    for item in data.get("items",[]) or []:
        if isinstance(item,dict) and item.get("trace_id")==trace and _token_count(item.get("cost")) is not None:
            return format(Decimal(str(item["cost"]))/1000000,"f"),"CNY"
    return None,None
