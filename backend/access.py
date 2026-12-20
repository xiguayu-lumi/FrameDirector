"""Single director, same-origin cookies. Public endpoints are an explicit allowlist."""
import os
import secrets
import time
from collections import OrderedDict
from fastapi import Request, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

class Unlock(BaseModel):
    key: str

def install(app):
    sessions = {}
    buckets = OrderedDict()

    def allowed(request):
        key = os.getenv("DIRECTOR_ACCESS_KEY","")
        if not key:
            return True
        if secrets.compare_digest(request.headers.get("x-director-key","").encode(), key.encode()):
            return True
        token = request.cookies.get("fd_session")
        return sessions.get(token,0) > time.monotonic()

    @app.get("/api/access")
    async def access(request: Request):
        return {"protected":bool(os.getenv("DIRECTOR_ACCESS_KEY")), "authorized":allowed(request)}

    @app.post("/api/access")
    async def unlock(body: Unlock, request: Request):
        if not body.key or not secrets.compare_digest(body.key.encode(),os.getenv("DIRECTOR_ACCESS_KEY","").encode()):
            raise HTTPException(401,"口令错误")
        token = secrets.token_urlsafe(32)
        if len(sessions)>=128:
            sessions.pop(next(iter(sessions)))
        sessions[token] = time.monotonic()+43200
        response = JSONResponse({"authorized":True})
        response.set_cookie("fd_session",token,httponly=True,samesite="lax",max_age=43200,
                            secure=request.url.scheme=="https" or os.getenv("PUBLIC_BASE_URL","").startswith("https://"))
        return response

    @app.middleware("http")
    async def protect(request: Request, call_next):
        path = request.scope["path"]
        static = path.startswith("/assets/") or path in {"/app.js","/live.js","/app.css","/live.css","/tokens.css"}
        public = static or path in {"/","/live","/live/kiosk","/api/live","/api/live/qr","/api/events/stream","/api/access","/api/health","/favicon.ico"} or path.startswith("/media/public/")
        if path=="/api/events/stream" and request.query_params.get("director")=="1":
            public = False
        if path.startswith("/api/"):
            login = path=="/api/access" and request.method=="POST"
            bucket = (request.client.host if request.client else "-", "login" if login else "public" if public else "private")
            now = time.monotonic()
            count,until = buckets.get(bucket,(0,now+60))
            if now>=until:
                count,until=0,now+60
            if count >= (10 if login else 1200 if public else 600):
                return JSONResponse({"detail":"请求过于频繁"},429,headers={"Retry-After":str(int(until-now)+1)})
            buckets[bucket]=(count+1,until)
            buckets.move_to_end(bucket)
            if len(buckets)>8192:
                buckets.popitem(last=False)
        if not public and not allowed(request):
            return JSONResponse({"error":{"code":"director_locked","message":"请先解锁导播台"}},401)
        if request.method not in ("GET","HEAD","OPTIONS") and request.headers.get("sec-fetch-site")=="cross-site":
            return JSONResponse({"detail":"拒绝跨站操作"},403)
        response = await call_next(request)
        response.headers["Referrer-Policy"]="no-referrer"
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["X-Frame-Options"]="DENY"
        if static:
            response.headers["Cache-Control"]="public, max-age=300, must-revalidate"
        elif not path.startswith("/media/public/"):
            response.headers["Cache-Control"]="private, no-store"
        return response
