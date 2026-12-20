"""Run acceptance against isolated databases, fail on any nonzero exit."""
import os,sys,subprocess,json
from pathlib import Path
root=Path(__file__).resolve().parents[1]
qa=root/"operations/qa_v3"
qa.mkdir(parents=True,exist_ok=True)
for name in ["smoke_m1","verify_e2e","verify_tokenpay_v3","verify_v3_ui","verify_cloud"]:
    print("Running",name,flush=True)
    run=subprocess.run([sys.executable,"scripts/"+name+".py"],cwd=root,
        env=dict(os.environ,PYTHONUTF8="1",PYTHON_DOTENV_DISABLED="1"),stdout=subprocess.PIPE,encoding="utf8")
    print(run.stdout,flush=True)
    run.check_returncode()
    if name=="verify_e2e":
        results=json.loads(run.stdout[run.stdout.index('{\n  "summary"'):])
        assert results["summary"]["skips"]==results["summary"]["failures"]==0
        (qa/"e2e.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf8")
    elif name!="verify_v3_ui":
        (qa/(name+".txt")).write_text(run.stdout,encoding="utf8")
print("Suite passed")
