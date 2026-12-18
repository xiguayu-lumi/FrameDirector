"""TokenDance PKCE OAuth routes for a local, single-operator instance."""

from __future__ import annotations

import html
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from backend.llm_client import (
    LLMConfigurationError,
    LLMRequestError,
    build_tokenpay_authorization_url,
    exchange_tokenpay_code,
)
from backend.storage.db import (
    consume_oauth_pending,
    expire_oauth_pending,
    load_tokenpay_credentials,
    save_tokenpay_credentials,
    store_oauth_pending,
)

router = APIRouter(prefix="/api/tokenpay", tags=["TokenPay"])

PENDING_TTL_SECONDS = 600


class OAuthStartRequest(BaseModel):
    key_name: str = "FrameDirector"


@router.post("/oauth/start")
async def oauth_start(body: OAuthStartRequest, request: Request) -> dict[str, str]:
    app_url = os.getenv("TOKENDANCE_APP_URL", "").strip()
    callback_url = os.getenv(
        "TOKENDANCE_CALLBACK_URL",
        "http://127.0.0.1:8000/api/tokenpay/callback",
    ).strip()
    if not app_url:
        raise HTTPException(
            status_code=503,
            detail="TOKENDANCE_APP_URL is not configured.",
        )
    try:
        authorization_url, state, verifier = build_tokenpay_authorization_url(
            callback_url=callback_url,
            app_url=app_url,
            key_name=body.key_name,
        )
    except LLMConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    expire_oauth_pending()
    expires_at = (
        datetime.now(timezone.utc) + timedelta(seconds=PENDING_TTL_SECONDS)
    ).isoformat()
    store_oauth_pending(state, verifier, app_url, expires_at)
    return {"authorization_url": authorization_url, "state": state}


@router.get("/callback", response_class=HTMLResponse)
async def oauth_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> HTMLResponse:
    if error == "access_denied":
        if state:
            consume_oauth_pending(state)
        return _callback_page("TokenPay 授权已取消。", status_code=400)
    if not code or not state:
        return _callback_page("授权回调缺少 code 或 state，请重新发起授权。", status_code=400)

    pending = consume_oauth_pending(state)
    if pending is None or pending["expires_at"] <= datetime.now(timezone.utc).isoformat():
        return _callback_page("授权已过期或 state 无效，请重新发起授权。", status_code=400)

    try:
        key = await exchange_tokenpay_code(code, pending["code_verifier"])
    except (LLMRequestError, ValueError) as exc:
        return _callback_page(f"TokenPay 换取 API Key 失败：{exc}", status_code=502)

    save_tokenpay_credentials(key, pending["app_url"])
    return _callback_page("TokenPay 已连接。可以回到帧导继续操作。")


@router.get("/status")
async def oauth_status() -> dict[str, Any]:
    credentials = load_tokenpay_credentials()
    return {
        "connected": credentials is not None
        or bool(os.getenv("TOKENDANCE_API_KEY", "").strip()),
        "storage": "sqlite-wal" if credentials else "environment",
    }


@router.get("/balance")
async def tokenpay_balance() -> dict[str, Any]:
    api_key = get_active_api_key()
    if not api_key:
        raise HTTPException(status_code=401, detail="TokenPay is not connected.")
    endpoint = os.getenv(
        "TOKENDANCE_BALANCE_URL",
        "https://tokendance.space/portal/api/v1/user/balance",
    )
    async with httpx.AsyncClient(timeout=20) as client:
        try:
            response = await client.get(
                endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
            )
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"TokenPay balance request failed: {type(exc).__name__}",
            ) from exc
    try:
        body = response.json()
    except ValueError:
        body = {"message": response.text[:500]}
    if not response.is_success:
        raise HTTPException(
            status_code=response.status_code,
            detail=body.get("error", body) if isinstance(body, dict) else body,
        )
    return body if isinstance(body, dict) else {"data": body}


def get_active_api_key() -> str | None:
    """Return the persisted OAuth key without exposing it to API responses."""
    credentials = load_tokenpay_credentials()
    return (
        credentials["api_key"]
        if credentials
        else os.getenv("TOKENDANCE_API_KEY", "").strip() or None
    )


def _callback_page(message: str, *, status_code: int = 200) -> HTMLResponse:
    safe_message = html.escape(message)
    return HTMLResponse(
        content=(
            "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>帧导 · TokenPay</title>"
            "<body style='font:16px system-ui;background:#171715;color:#f4f1e9;"
            "max-width:38rem;margin:15vh auto;padding:2rem'>"
            f"<h1 style='font-size:1.4rem'>{safe_message}</h1>"
            "<p>此窗口不显示或传递 API Key。</p></body></html>"
        ),
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )
