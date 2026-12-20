"""Static container verification. Does not claim a Docker build."""
from pathlib import Path
import json,shutil
import yaml
from dockerfile_parse import DockerfileParser
from packaging.requirements import Requirement
from importlib.metadata import version

root=Path(__file__).resolve().parents[1]
deploy=root/"deploy"
df=DockerfileParser(path=str(deploy))
steps=df.structure
assert len([s for s in steps if s["instruction"]=="FROM"])==2
assert json.loads(steps[-1]["value"])[0]=="sh"
assert any(x["instruction"]=="HEALTHCHECK" and "/api/health" in x["value"] for x in steps)
for x in steps:
    if x["instruction"]=="COPY":
        assert (root/x["value"].split()[0]).exists()
assert (root/"models/face_landmarker.task").stat().st_size>1000000
cfg=yaml.safe_load((deploy/"docker-compose.yml").read_text())
assert "storage:/app/data" in cfg["services"]["director"]["volumes"]
assert cfg["services"]["caddy"]["profiles"]==["https"]
assert "reverse_proxy director:8000" in (deploy/"Caddyfile").read_text()
reqs=[Requirement(x) for x in (root/"requirements.txt").read_text().splitlines() if x and not x.startswith("#")]
for dep in reqs:
    assert version(dep.name) in dep.specifier,dep
print("PASS",len(steps),"Dockerfile instructions, two stages, JSON CMD, health, COPY, compose, Caddy upstream,",len(reqs),"installed dependencies")
print("Docker CLI:",shutil.which("docker") or "not installed; build and container probe unverified")
