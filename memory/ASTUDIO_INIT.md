# 帧导 · FrameDirector 项目记忆（/init 规范）

本项目正式项目记忆，用于 HackFlows × 讯飞 AStudio 开放选题 + TokenPay 专项。后续所有规划、代码读取、Skill 调用与测试都必须遵守本规范。项目进度与里程碑以根目录 [TEAM_PLAN.md](../TEAM_PLAN.md) 为准，接口契约以 [backend/API_CONTRACT.md](../backend/API_CONTRACT.md) 为准，操作与验收约束以根目录 [AGENTS.md](../AGENTS.md) 为准。

## 1. 项目定位与边界

- 定位：纯软件「活动照片直播 AI 导播 Agent」，帮助活动摄影师完成「场前筹备与冲突自检 → 场中静默接图 / 闭眼快报 / 快慢双车道分拣 → 缺口自动暗房救片与 Critic 复评 → 突发变更局部重排 → 人工审批上杂志画廊与 XMP / 复盘交付」。
- 目标用户：活动摄影师（零构建暗色导播台）与现场观众（手机访问暖白独立摄影画册风 `/live` 画廊）。
- 硬性边界（禁止引入）：不使用 0–100 黑盒总分；不改写摄影师原图（救片仅输出独立预览副本）；不做自动拉直、多滤镜、WebSocket、React 或 Vite 构建流、用户登录、多活动、真相机 SDK 或 FTP、RAW 解码；禁止安装需编译或 GPU 的重库（如 dlib、face_recognition、insightface、PyTorch、rawpy）。

## 2. 仓库约定与 4 个标准 Skills

- 项目根目录：`E:/for hacksflow`。
- 4 个独立 Skill，同时支持终端参数与 `--json-stdin`，输出结构化 JSON：

  1. `skills/event-planner/`（`SKILL.md` + `run.py`）：场前读取杂乱议程 / 约束 / 器材信息，生成带「Agent 自动辅助 / 建议+人执行 / 纯靠人」边界的拍摄计划、`audit_conflicts()` 冲突检查结果与必拍清单。
  2. `skills/photo-triager/`（`SKILL.md` + `run.py`）：负责本地 CV 客观指标、主体清晰度、闭眼检测、连拍折叠与阶段 / 原因标签判定，禁止编造分数。
  3. `skills/photo-rescuer/`（`SKILL.md` + `run.py`）：参数约定 `--stage` 表示**活动阶段**，`--mode` 表示修图操作。仅处理待救片预览副本，使用限幅 LAB L 通道 CLAHE 与条件白平衡（高饱和舞台灯跳过白平衡），附 Critic 一次数值闸门复评，未达提升标准自动回滚原图并发补拍预警。
  4. `skills/gallery-publisher/`（`SKILL.md` + `run.py`）：人工审批闸门与 `/live` 发布（仅接受 `APPROVED` 状态）及相关交付导出。

- 后端约定：FastAPI + SQLite（WAL、外键、FULL synchronous），由 `backend/storage/state_machine.py` 串行校验状态转移并追加不可变 `events` 日志；SSE 的 `id` 对齐 `events.id`，支持 `Last-Event-ID` 或 `?after_id=` 恢复。

## 3. 状态机、分类标签与记忆闭环

- `photos.state` 表示处理生命周期，`photos.classification` 表示业务档位，二者严格分离，不得混用。
- 状态链：`RECEIVED -> STABLE -> NORMALIZED -> FAST_SCORED -> GROUPED -> VLM_SCORED -> {KEEP | RESCUE | REJECT | UNKNOWN} -> RESCUED -> {CRITIC_PASS | CRITIC_FAIL} -> PENDING_REVIEW -> APPROVED -> PUBLISHED`。任意节点异常转入 `FAILED(reason)`，显式重试才允许 `FAILED -> RECEIVED`。

- 业务档位：`精选 / 待救 / 补拍 / 淘汰 / 议程外 (AGENDA_OUT) / OFF_TOPIC`；原因标签使用明确人话（如 `闭眼`、`主体脱焦`、`手挡脸`、`欠曝`、`舞台高饱和光`、`重复连拍`）。`AGENDA_OUT` 与 `OFF_TOPIC` 不计阶段配额且不触发救片。
- 入库防崩：SHA-1 去重、1 秒文件稳定性检查、`exif_transpose`、HEIC 兼容（缺依赖时需显式标注降级）、缩至长边 1600px 工作副本；坏图拒收入库并记录原因。
- 双向记忆闭环：
  - 摄影师「通过 / 驳回（带原因）」必须写入 SQLite 结构化规则与 `/init` 可读记忆镜像，后续分拣读取，并在事件日志中记录读写的规则 ID / 摘要（严禁写入 API Key 或隐私秘密）。
  - 连续进图内容与议程时间冲突时，允许修正当前活动阶段指针并记录事件。
  - 现场突发变更仅做下游局部重排（保留已拍照片与已完成配额）；场后复盘笔记可选写回长期 `/init` 记忆。
- 快报与交付：合影闭眼走本地快车道（MediaPipe Tasks `FaceLandmarker` blendshapes 离线模型或显式降级），输出带闭眼框选的缩略图与下一个可补拍时间点；支持导出 Lightroom 兼容 XMP 边车文件；成本统计页无平台计费凭证时如实显示「未定价」，禁止造数。

## 4. 模型与 TokenPay 铁律

- AStudio 工作台验收模型：使用客户端已配置的 `Spark-X2.6`。
- 代码内模型网关保持模型 ID 可配置：AStudio 与 TokenDance 网关的可用模型 ID 可能不同，未通过真实接口核验前禁止擅自替换模型 ID，也禁止硬编码任何假演示结果。
- TokenPay 专项 3 项必做：OAuth Authorization Code + S256 PKCE 换 Key（`POST https://tokendance.space/portal/api/v1/auth/keys`）；每次模型请求携带与后台绑定完全一致的 `X-App-URL` 头；识别 `TokenDance-Recovery-Action: top_up_balance` 后引导充值并无缝重试原请求。
- 安全红线：严禁将 API Key、OAuth verifier 或真实秘密写入仓库、记忆文件或 SSE 事件流。

## 5. 工作习惯与诚实汇报规则

- 操作前先检查仓库真实文件与接口现状（特别是 `TEAM_PLAN.md`、`backend/API_CONTRACT.md` 和 `scripts/`），不要假设尚未落盘的接口已经存在。
- 涉及文件改动或测试时，只报告实际执行过的命令与真实输出；依赖缺失或未接入真实密钥的环节一律标注 `SKIP`、`PENDING` 或「降级模式」。
- 关键提交节点提醒：2026-12-19 18:30 硬截止锁库（建议 17:30 先提交保底版），需保留 AStudio `/init` 记录、原生执行轨迹与 1–3 分钟无剪辑实机录屏。

## 与现有文档的一致性

本规范与 `TEAM_PLAN.md`（v2 定稿、里程碑与 TokenPay 约束）、`backend/API_CONTRACT.md`（生命周期 / 分类 / SSE 与路由）、`AGENTS.md`（CLI、FastAPI 与领域约束）保持一致。冲突时以本规范和用户直接确认的 v2 要求为准，并保留冲突说明。
