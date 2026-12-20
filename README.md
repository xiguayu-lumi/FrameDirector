# 帧导 · FrameDirector

活动摄影师把照片拖进导播台，帧导在本机检查清晰度、曝光和闭眼，摄影师审片放行后，观众就能在手机画廊里看到新照片。

<img src="docs/assets/director.jpg" width="100%" alt="桌面导播台，五阶段议程、十张样片和审片详情">

<p align="center">
  <img src="docs/assets/live.jpg" width="75%" alt="暖白观众画廊与分阶段索引">
  <img src="docs/assets/mobile.jpg" width="21.6%" alt="390 × 844 手机视口的画廊">
</p>

## 60 秒极速体验（Windows / macOS / Docker 三选一）

先拉取 v3 分支。需要 Git 和 Python 3.11（含 venv、pip），Docker 用户只需 Git 和 Docker。首次安装依赖或构建镜像可能超过 60 秒，之后可复用环境。

```sh
git clone --depth 1 --branch feat/v3-cloud-evolution https://github.com/xiguayu-lumi/FrameDirector.git
cd FrameDirector
```

**Windows · PowerShell**

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_framedirector.ps1 -Demo
# 普通启动时去掉 -Demo
# .\start_framedirector.ps1
```

已允许执行脚本时可直接运行 `.\start_framedirector.ps1 -Demo`。

**macOS / Linux**

```sh
./start.sh --demo
# 普通启动
# ./start.sh
```

**Docker · 本机体验**

```sh
docker build -f deploy/Dockerfile -t framedirector .
docker run --rm -p 127.0.0.1:8000:8000 framedirector python scripts/launch.py --container --demo
# 普通启动，用命名卷保存数据
# docker run --rm -p 127.0.0.1:8000:8000 -v framedirector-data:/app/data framedirector python scripts/launch.py --container
```

看到 `Application startup complete` 后打开 [导播台](http://127.0.0.1:8000/) 和 [观众画廊](http://127.0.0.1:8000/live)。在「待审批」中选一张，点「通过并发布」，看画廊从 5 张变成 6 张。另有 [大屏轮播](http://127.0.0.1:8000/live/kiosk) 和 [健康检查](http://127.0.0.1:8000/api/health)。

- **演示模式**每次新建临时活动。内置生成器绘制 10 张合成婚礼样片，按已知来源分到 5 个阶段。应用完成真实像素检测后，演示脚本审批并发布其中 5 张。正常退出后清理，别在这里保存正式活动。
- **普通模式**按 Ctrl+C 停止演示，再运行对应的普通命令。首次打开可录入议程，拖入照片或放进 `incoming_photos/`（Docker 内为 `/app/data/incoming`）。原图保留，处理副本与数据库写入 `data/`。
- **本机默认免密**。未配置大模型时，健康检查显示 `vlm: not_configured`，本地检测与审批照常工作，阶段不确定的实拍照片归入「未归属」。请勿把免密端口暴露到公网。

脚本自动创建 `.venv`、安装依赖并校验仓库内的 MediaPipe 模型。可用 `PYTHON` 指定解释器、`PORT` 改端口。模型缺失或损坏时运行 `git restore -- models/face_landmarker.task`。Linux 精简系统可能需要额外安装 OpenGL、GLib 和 PortAudio 运行库，可参照 [Dockerfile](deploy/Dockerfile)。

## 四个 AStudio Skills

FastAPI 同时提供导播台、画廊和 API。SQLite WAL 保存状态与事件，SSE 把进度送到浏览器。四个入口均支持命令行与 `--json-stdin`。

| 环节 | Skill | 主要工作 |
| --- | --- | --- |
| 场前 | [event-planner](skills/event-planner/SKILL.md) | 保留议程来源，检查时间与拍摄条件冲突 |
| 接图 | [photo-triager](skills/photo-triager/SKILL.md) | 计算像素指标，流水线再做闭眼检测与连拍分组 |
| 救片 | [photo-rescuer](skills/photo-rescuer/SKILL.md) | 仅调整副本，复评未通过就回滚 |
| 交付 | [gallery-publisher](skills/gallery-publisher/SKILL.md) | 记录明确的审批决定，服务端另行发布到画廊 |

## v3 本地实测

2026-12-20 的隔离验收中，端到端 **31/31 通过**，无跳过。单张从上传到首次像素快报 **0.22 秒**，同次闭眼复核用时 2.447 秒。40 线程登记和 20 线程并发上传测试中，SQLite **0 次锁报错**。测试未接入收费模型，结果随硬件、分辨率和负载变化。

[查看验收脚本](scripts/verify_e2e.py) · [69 张现场照片压测报告](docs/V3_BENCHMARK_REPORT.md) · [赛事原始快照](https://github.com/xiguayu-lumi/FrameDirector/tree/v2.1-hackflows-s1)

## 进阶接入与部署

- [TokenDance 与 AStudio 真实 VLM](docs/TOKENDANCE_INTEGRATION.md) · [环境变量模板](.env.example)。普通模式可按需配置凭证，启用前请确认照片允许发送给服务商。
- [云端部署与 HTTPS](docs/CLOUD_DEPLOY.md)。使用独立的 `DIRECTOR_ACCESS_KEY` 保护导播台，观众无需登录。
- [API 契约](backend/API_CONTRACT.md) · [完整验收入口](scripts/verify_v3_suite.py)。完整复测另需 `requirements-qa.txt`、Chromium 与未随仓库分发的现场样片。
