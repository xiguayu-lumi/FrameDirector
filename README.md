# FrameDirector

FrameDirector 是面向活动照片直播的本地导播工作台原型。当前仓库包含四个可独立运行的 Python Skill CLI、FastAPI Skill 分发、SQLite WAL 照片状态/事件底座，以及 v2 合成盲测集和分项 E2E 验收脚本。

## 环境与启动

要求 Python 3.11 或更新版本。首次运行安装项目依赖：

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

Windows 使用：

```powershell
start.bat
```

macOS/Linux 使用：

```sh
python -m pip install -r requirements.txt
sh start.sh
```

服务默认监听 `http://127.0.0.1:8000`。设置 `FRAMEDIRECTOR_DB` 可指定 SQLite 文件位置。`TOKENDANCE_APP_URL` 和模型密钥仅在配置真实 TokenPay/模型调用时需要；不要提交密钥。

## Skills

从项目根目录直接运行，每个 Skill 也接受 `--json-stdin`：

```powershell
python skills/event-planner/run.py --help
python skills/photo-triager/run.py --help
python skills/photo-rescuer/run.py --help
python skills/gallery-publisher/run.py --help
```

可用 HTTP 分发入口为 `POST /api/skills/{skill_name}/run`。该入口只允许运行仓库 allowlist 中的 Skill。

## 合成盲测与验收

生成 30 个确定性合成样本及来源清单：

```powershell
python scripts/generate_adversarial_set.py
```

默认输出到 `tests/fixtures/adversarial/`。目录非空时生成器默认拒绝覆盖。若目录只包含生成器产物，可传入 `--overwrite-generated` 重建；目录里有其他文件时仍会拒绝。`manifest.json` 中的 `synthetic_ground_truth` 描述像素生成操作，不代表 VLM 识别结果。重复上传 10 次与 40 路并发是 storage ingest 场景配方；HEIC 需要单独的编码样本和 `pillow-heif`，当前清单会将其标为未执行。

运行分项验收：

```powershell
python scripts/verify_e2e.py
```

报告将分别标记 `PASS`、`FAIL` 和 `SKIP`。当前照片上传、照片查询/事件/决策/发布、Session、`/live`、XMP 和成本路由尚未完整接入；已接入的 SSE 事件回放会单独核验。HEIC 和 MediaPipe 闭眼检测在缺依赖或处理入口时会明确跳过。脚本退出码为 1 表示存在失败项；跳过项会列出未实现接口或外部依赖。

## 当前交付边界

SQLite WAL 已提供照片 SHA-1 去重、状态转移和事务事件记录；四个 Skill CLI 可单独执行。Milestone 2/3 的图像摄取管线、HEIC 规范化、异步 VLM、MediaPipe 闭眼检测、偏好记忆闭环、XMP/成本 API 及静态导播前端仍以 `TEAM_PLAN.md` 和 `backend/API_CONTRACT.md` 的实现状态为准。

真实 TokenPay 调用还需要唯一 `TOKENDANCE_APP_URL` 和用户授权；当前模型目录尚未确认 `spark-x2.6` 可用，因此不要将未配置的本地验收描述为真实模型盲测。
