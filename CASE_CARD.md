# FrameDirector · 一页案例卡

**赛道**：HackFlows × 讯飞 AStudio Agent 开放赛道 / TokenPay 专项接入

**问题**：现场照片需要迅速筛选、按议程组织并交给摄影师确认。错过合影闭眼、错误归档和不可追溯的自动处理都会影响观众端直播。

**方案**：四个标准 Skill 分别负责议程规划、图像诊断、非破坏性预览处理和人工审批记录。Python CLI 可由 AStudio Agent 直接触发，也可由 FastAPI 安全分发。SQLite WAL 为照片状态、去重和决策事件提供本地持久化基础。

```text
议程 -> event-planner -> 拍摄计划
照片 -> photo-triager -> photo-rescuer -> gallery-publisher
                     \-> SQLite 照片状态 + events
AStudio Agent / CLI ----------------^
FastAPI 当前提供健康、Skill 分发、TokenPay 与基础 SSE
```

**可复核亮点**

- 30 个确定性合成盲测样本，清单保留每张图的生成器标签来源、像素操作、SHA-1 与 VLM 未运行标记。
- 状态边由 SQLite 状态机校验，状态更新与事件记录在同一事务提交；相同 SHA-1 只建立一条照片记录。
- E2E 工具直接调用 Skill CLI 和 storage 实现；缺失 API 会报告 `SKIP`，错误响应会报告 `FAIL`。
- TokenPay 请求使用 PKCE 授权与 `X-App-URL` 归因设计；无真实凭据时不会宣称发生实际计费。

**盲测演示剧本**

1. 执行 `python scripts/generate_adversarial_set.py`，打开 `tests/fixtures/adversarial/manifest.json`，确认标签来自合成器，`vlm_result` 为空且 `vlm_status` 为 `not_run`。
2. 执行 `python scripts/verify_e2e.py`，现场查看有效图的像素诊断、坏 JPEG 的结构化拒绝、十次同图入库去重、40 线程 storage ingest 和状态事件轨迹。
3. 观察未接入的照片上传/查询/决策、`/live`、XMP、成本和 Session 路由为 `SKIP`，并确认已接入的 SSE 回放返回带 SQLite ID 的提交事件；不将分项通过包装成端到端全链路通过。

**当前限制**：合成图不能证明真实人脸/闭眼或 VLM 语义识别能力。`models/face_landmarker.task` 已存在，但当前环境缺 `mediapipe` wheel；`pillow-heif` 与真实 HEIC fixture 也缺失。照片摄取、记忆写回、MediaPipe、异步 VLM、XMP、成本和完整静态前端仍待实现。验收范围和状态以 `TEAM_PLAN.md`、`backend/API_CONTRACT.md` 及最新运行报告为准。
