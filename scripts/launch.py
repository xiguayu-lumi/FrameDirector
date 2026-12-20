"""Bootstrap the local environment, then serve one FrameDirector session."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MODEL_SHA = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"


def bootstrap():
    env = ROOT / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    marker = env / ".framedirector-requirements"
    digest = hashlib.sha256(Path("requirements.txt").read_bytes()).hexdigest()
    if not python.exists():
        subprocess.run([sys.executable, "-m", "venv", str(env)], check=True)
    if not marker.exists() or marker.read_text() != digest:
        uv = shutil.which("uv")
        installer = ([uv, "pip", "install", "--python", str(python)] if uv else
                     [str(python), "-m", "pip", "install", "--disable-pip-version-check", "--no-compile"])
        subprocess.run([*installer, "-r", "requirements.txt"], check=True)
        marker.write_text(digest)
    if Path(sys.prefix).resolve() != env.resolve():
        sys.exit(subprocess.call([str(python), "scripts/launch.py", *sys.argv[1:]]))


def serve(args, folder=None):
    if folder:
        root = Path(folder)
        os.environ.update(
            FRAMEDIRECTOR_DB=str(root / "demo.sqlite3"),
            FRAMEDIRECTOR_WORK_DIR=str(root / "photos"),
            FRAMEDIRECTOR_INCOMING_DIR=str(root / "incoming"),
            FRAMEDIRECTOR_MEMORY_PATH=str(root / "memory.md"),
            PYTHON_DOTENV_DISABLED="1", LLM_PROVIDER="tokendance",
            TOKENDANCE_MODEL="", TOKENDANCE_API_KEY="", ASTUDIO_API_KEY="", LLM_API_KEY="",
        )
    import uvicorn
    from backend.main import app
    if folder:
        from contextlib import asynccontextmanager
        from demo import seed
        original = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(application):
            async with original(application):
                await seed(application)
                yield

        app.router.lifespan_context = lifespan
    host = "0.0.0.0" if args.container else "127.0.0.1"
    port = int(os.getenv("PORT", "8000"))
    print(f"Director http://127.0.0.1:{port}/   Gallery http://127.0.0.1:{port}/live", flush=True)
    uvicorn.run(app, host=host, port=port, access_log=False)


if __name__ == "__main__":
    if sys.version_info < (3, 11):
        sys.exit("FrameDirector requires Python 3.11 or later.")
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--container", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    model = Path("models/face_landmarker.task")
    if not model.is_file() or hashlib.sha256(model.read_bytes()).hexdigest() != MODEL_SHA:
        sys.exit("Missing or damaged face model. Run: git restore -- models/face_landmarker.task")
    if not options.container:
        bootstrap()
    if options.demo:
        with tempfile.TemporaryDirectory(prefix="framedirector-") as folder:
            serve(options, folder)
    else:
        serve(options)
