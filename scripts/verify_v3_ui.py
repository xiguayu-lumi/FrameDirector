"""Run a disposable local demo or capture the six browser views."""
import json,os,secrets,socket,sys,tempfile,time
from pathlib import Path
import httpx
from verify_ui_live import LEAK_RE,UUID_RE,RAW_DIR,PROJECT_ROOT

OUT=PROJECT_ROOT/"operations/qa_v3"
DEMO="--demo" in sys.argv

def seed(client):
    result=client.post("/api/session/initialize",json={"event_name":"青岛 · 活动影像现场","agenda":{"stages":[{"id":"opening","name":"开场分享","start":"09:00","end":"10:00"},{"id":"talk","name":"主题演讲","start":"10:00","end":"11:00"}]}})
    result.raise_for_status()
    paths=[RAW_DIR/f"HF_{i:03d}.jpg" for i in (20,53,52,32,17,45,38,24,5,11)]
    if not any(p.is_file() for p in paths):
        paths=sorted((PROJECT_ROOT/"tests/fixtures/adversarial").glob("*ordinary*.jpg"))
    ids=[]
    for path in paths:
        if path.is_file():
            r=client.post("/api/photos/upload",files={"file":(path.name,path.read_bytes(),"image/jpeg")})
            r.raise_for_status()
            ids.append(r.json()["photo_id"])
    assert ids,"需要本地样片"
    for _ in range(240):
        rows=client.get("/api/photos").json()["items"]
        if all(x["state"] in ("REJECT","PENDING_REVIEW","FAILED") for x in rows): break
        time.sleep(.25)
    h=client.get("/api/health").json()
    assert h["processed"]==len(ids) and h["avg_blink_ms"] is not None and h["mediapipe"]["status"]=="available"
    print("Photo timings",h)
    ready=[x for x in rows if x["state"]=="PENDING_REVIEW"]
    assert ready and not any(x["state"]=="FAILED" for x in rows),[(x["classification"],x["state"]) for x in rows]
    for x in ready[:max(1,len(ready)//2)]:
        path="/api/photos/"+x["id"]
        client.post(path+"/decision",json={"decision":"approve","reason":"隔离演示审批"}).raise_for_status()
        client.post(path+"/publish",json={"expected_state":"APPROVED"}).raise_for_status()
    print("沙盒样片",len(ids),"已发布",len(client.get("/api/live").json()["items"]))

def verify(base,key):
    from playwright.sync_api import sync_playwright
    OUT.mkdir(parents=True,exist_ok=True)
    report=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,channel="chromium")
        for device,w,h in [("desktop",1440,900),("mobile",390,844)]:
            for name,path in [("director","/"),("live","/live"),("kiosk","/live/kiosk")]:
                context=browser.new_context(viewport={"width":w,"height":h},is_mobile=w<500,has_touch=w<500)
                page=context.new_page()
                errors=[]
                page.on("console",lambda m:errors.append(m.text) if m.type=="error" else None)
                page.on("pageerror",lambda e:errors.append(str(e)))
                page.on("response",lambda r:errors.append(str(r.status)+" "+r.url) if r.status>=400 else None)
                page.goto(base+path)
                if name=="director":
                    page.wait_for_selector("#gate[open]")
                    page.screenshot(animations="disabled",path=OUT/f"{device}_lock.png")
                    page.fill("#directorKey",key)
                    page.click("#loginForm button")
                    page.wait_for_selector("#liveStateText")
                    page.wait_for_function("document.querySelector('#sessionName').textContent.includes('青岛')")
                    page.click('[data-filter=""]')
                    page.wait_for_selector("#photoGrid img")
                else:
                    page.wait_for_selector("#coverImage" if name=="live" else ".kiosk-slide.on img")
                page.wait_for_timeout(1500)
                if name=="director":
                    for close in page.locator(".blink-close").all():
                        if close.is_visible():close.click(timeout=2000)
                    page.wait_for_timeout(350)
                body=page.locator("body").inner_text()
                leaks=LEAK_RE.findall(body)+UUID_RE.findall(body)
                if page.evaluate("document.documentElement.scrollWidth>innerWidth+1"): errors.append("页面横向溢出")
                if not page.evaluate("Array.from(document.images).some(i=>i.naturalWidth && i.getClientRects().length)"):errors.append("无已解码图片")
                page.screenshot(animations="disabled",path=OUT/f"{device}_{name}.png")
                if name=="kiosk":
                    page.wait_for_function("document.querySelector('#galleryQr').naturalWidth>0")
                if name=="live":
                    assert not page.evaluate("performance.getEntriesByType('resource').some(e=>e.name.endsWith('.jpg'))")
                    page.locator(".photo").first.click(timeout=5000)
                    page.wait_for_function("document.querySelector('#lbImage').naturalWidth>0 && document.querySelector('#lbImage').src.endsWith('.jpg')")
                if name=="director":
                    page.click("#tokenBtn")
                    page.wait_for_function("document.querySelector('#runtime').innerText.includes('人脸检测')")
                    page.screenshot(animations="disabled",path=OUT/f"{device}_status.png")
                print(device,name,errors,leaks,body[:230])
                report.append(dict(device=device,width=w,height=h,path=path,errors=errors,leaks=leaks))
                context.close()
        browser.close()
    (OUT/"browser.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
    assert not any(r["errors"] or r["leaks"] for r in report)

def main():
    with tempfile.TemporaryDirectory() as folder,socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        sock.close()
        base=f"http://127.0.0.1:{port}"
        key="" if DEMO else secrets.token_urlsafe(32)
        env=dict(os.environ,FRAMEDIRECTOR_DB=folder+"/qa.db",FRAMEDIRECTOR_WORK_DIR=folder+"/work",
                 FRAMEDIRECTOR_INCOMING_DIR=folder+"/incoming",FRAMEDIRECTOR_MEMORY_PATH=folder+"/memory.md",
                 DIRECTOR_ACCESS_KEY=key,PUBLIC_BASE_URL="",TOKENDANCE_MODEL="",TOKENDANCE_API_KEY="",LLM_PROVIDER="tokendance",PYTHON_DOTENV_DISABLED="1")
        import threading,uvicorn
        os.environ.update(env)
        sys.path.insert(0,str(PROJECT_ROOT))
        server=uvicorn.Server(uvicorn.Config("backend.main:app",host="127.0.0.1",port=port,access_log=False,timeout_graceful_shutdown=3))
        thread=threading.Thread(target=server.run,daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=base,headers={"X-Director-Key":key},timeout=30,trust_env=False) as client:
                for _ in range(150):
                    try:
                        if client.get("/api/health").is_success:break
                    except httpx.ConnectError:pass
                    time.sleep(.2)
                seed(client)
                if not DEMO:
                    from concurrent.futures import ThreadPoolExecutor
                    from statistics import median
                    def read_live(_):
                        start=time.monotonic()
                        response=client.get("/api/live",headers={"X-Director-Key":""})
                        assert response.status_code==200 and response.json()["items"]
                        return round((time.monotonic()-start)*1000,1)
                    start=time.monotonic()
                    with ThreadPoolExecutor(20) as pool:
                        timings=sorted(pool.map(read_live,range(100)))
                    metrics=dict(requests=100,workers=20,seconds=round(time.monotonic()-start,3),p50_ms=median(timings),p95_ms=timings[94],max_ms=max(timings))
                    print("Public API",metrics)
                    OUT.mkdir(parents=True,exist_ok=True)
                    (OUT/"public_load.json").write_text(json.dumps(metrics,indent=2),encoding="utf8")
                if DEMO:
                    import webbrowser
                    print("仅限本机演示，关闭后清除。",base)
                    webbrowser.open(base)
                    thread.join()
                else: verify(base,key)
        finally:
            server.should_exit=True
            thread.join(timeout=12)
            assert not thread.is_alive()

if __name__=="__main__":main()
