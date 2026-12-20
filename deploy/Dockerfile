FROM python:3.11-slim-bookworm AS wheels
WORKDIR /build
COPY requirements.txt .
RUN python -m pip wheel --no-cache-dir --only-binary=:all: -r requirements.txt -w /wheels

FROM python:3.11-slim-bookworm AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 HOME=/tmp OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
    FRAMEDIRECTOR_DB=/app/data/director.sqlite3 FRAMEDIRECTOR_WORK_DIR=/app/data/photos \
    FRAMEDIRECTOR_INCOMING_DIR=/app/data/incoming FRAMEDIRECTOR_MEMORY_PATH=/app/data/memory/ASTUDIO_INIT.md
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 libgl1 libgomp1 libportaudio2 libsm6 libxext6 libxrender1 \
    && rm -rf /var/lib/apt/lists/* && useradd -u 10001 -M director \
    && mkdir data && chown director data && ln -s data/memory memory && ln -s data/operations operations
COPY requirements.txt .
RUN --mount=type=bind,from=wheels,source=/wheels,target=/wheels python -m pip install --no-cache-dir --no-index --find-links=/wheels -r requirements.txt
COPY backend/ backend/
COPY frontend/ frontend/
COPY skills/ skills/
COPY models/face_landmarker.task models/face_landmarker.task
COPY scripts/launch.py scripts/demo.py scripts/generate_test_photos.py scripts/
USER director
RUN python -c "import cv2,pillow_heif,mediapipe; from backend.pipeline.core import warm_face_landmarker; assert warm_face_landmarker()=='available'"
EXPOSE 8000
HEALTHCHECK --interval=20s --timeout=5s --start-period=40s --retries=3 CMD python -c "import urllib.request,json; assert json.load(urllib.request.urlopen('http://127.0.0.1:8000/api/health',timeout=4))['mediapipe']['status']=='available'"
CMD ["sh","-ec","test -n \"$DIRECTOR_ACCESS_KEY\" || { echo 'DIRECTOR_ACCESS_KEY required' >&2; exit 1; }; mkdir -p data/memory data/operations; exec python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 --no-access-log --forwarded-allow-ips='*'"]
