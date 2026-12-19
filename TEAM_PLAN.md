# FrameDirector Team Plan

项目：帧导 · FrameDirector
目标：30 小时内交付可运行的活动照片直播 AI 导播 Agent，参加 HackFlows × 讯飞 AStudio Agent 开放赛题，并完成 TokenPay 专项接入。当前产品规范为 v2，以本计划的“v2 定稿”章节替代早期描述。
当前日期：2026-12-18
本轮执行：Milestone 2 与 v2.1 已通过全量 E2E；Milestone 3 零构建导播台与 `/live` 已接入 FastAPI 单端口并完成浏览器验收。

| Step 2 子任务 | 状态 | 备注 |
| --- | --- | --- |
| `cv_pipeline` | 已完成 | 快车道含规范化、SHA-1、主体锐度、MediaPipe 闭眼与连拍分组；VLM 独立异步补全；巡检救片、XMP、HEIC 已实测 |
| `qa_delivery` | 已完成 | 30 张怪图、40 并发、重复上传、冲突拦截、局部重排、复盘写回和路由闭环均纳入 E2E；19 PASS、0 FAIL、0 SKIP |
| `ui_director` | 已完成 | 仅交付 `frontend/`；依据根目录 `framedirectorUI.md` 定稿规范实现，FastAPI `/` 与 `/live` 页面及 `/assets`、`/media` 已验收 |
| Agent 模型路由 | 已调整 | 仓库配置保留指定模型 ID；本执行环境仅提供 `gpt-6.2-astra`，两个已启动 Agent 使用该模型，分别采用 high/medium reasoning |

## 四人分工

| 角色 | 负责人范围 | 验收 |
| --- | --- | --- |
| Tech Lead / AStudio 规范官 | 项目结构、环境配置、`backend/llm_client.py`、TokenPay OAuth 与归因契约、接口集成 | 真实配置时只发真实模型请求；每次请求携带固定 `X-App-URL`；余额不足可识别并保留重试上下文 |
| CV & Pipeline 子 Agent | 本地 CV、监听、规范化、阶段状态、记忆闭环、闭眼快报、暗房救片与 XMP；限 `backend/pipeline/`、`skills/`、`models/` | 输入怪图不致崩溃；快车道先于 VLM；所有决策可追溯 |
| UI Director 子 Agent | 暂缓；收到 `UI_DESIGN_SPEC.md` 后实现零构建静态导播台 | 仅修改 `frontend/`，不引入 Node/Vite |
| QA Delivery 子 Agent | 30 张盲测集、E2E 验收、启动脚本和案例卡；限指定交付文件 | 覆盖黑屏、截图、无主体、HEIC、EXIF、重复及并发等怪图 |

## 里程碑

### Milestone 1 - 项目骨架与联调基础

- [x] 建立本计划并确认赛题及 TokenPay 官方接入约束
- [x] 创建 AStudio 项目指引、`/init` 项目记忆和四个独立 Skill
- [x] 每个 Skill 提供 `skills/<name>/SKILL.md` 与可执行 `run.py`；CLI 参数可供终端直接使用，并支持统一 JSON stdin 供 FastAPI 调用
- [x] 创建 FastAPI 基础服务与健康检查
- [x] FastAPI 将 Skill 调用分发到对应 `run.py`，保留 stdout/stderr 和退出码
- [x] 创建统一 LLM 客户端、TokenPay PKCE 授权/换 Key、`X-App-URL` 归因及余额错误分类
- [x] 创建可重复生成的现场模拟照片脚本
- [x] 配置示例、依赖清单
- [x] 安装依赖并完成基础冒烟验证

### Milestone 2 - v2 本地管线与闭环

- [x] Watchfiles 监听、1 秒文件稳定检测、SHA-1 去重、HEIC 支持、EXIF 方向纠正和 1600px 工作副本
- [x] FAST_SCORED 本地快车道：画质、闭眼、重复连拍分组，目标 2 秒内推送；VLM 慢车道异步补全并做 Pydantic 校验、一次重试、本地降级
- [x] 明确档位与原因标签；阶段/议程外判定、缺口巡检、OFF_TOPIC 拦截，不使用 0–100 总分
- [x] 反馈写入 SQLite 与 `/init` 结构化记忆，后续评分读取并展示记忆读写轨迹；议程时间冲突可修正阶段指针并记事件
- [x] 合影闭眼 10 秒本地快报、议程计算的补拍时间；FaceLandmarker 模型离线存放并支持显式降级
- [x] 非破坏性预览救片：限幅 L 通道 CLAHE 与条件白平衡；高饱和舞台灯跳过白平衡；Critic 一次复评与数值回滚闸门
- [x] XMP sidecar 导出；真实调用、用量、成本和单张成本接口，不对未知费用造数
- [x] 提供 FastAPI 上传入口：格式校验、SHA-1 入库/去重、`photo_id` 返回，后台触发本地管线；加入 `watchfiles` 运行依赖
- [x] 上传与热文件夹共用后台异步调度；快车道事件先于 VLM 事件，服务启动时预热 FaceLandmarker 以满足 2 秒目标

### v2.1 导播三件套

- [x] 补丁 A：脏输入抽取、来源行保留、Agent/人执行边界、确定性冲突卡与模型交叉审计状态
- [x] 补丁 B：`POST /api/plan/patch` 局部 Diff、事件轨迹和 SSE 回放；不清空照片与已完成配额
- [x] 补丁 C：`POST /api/event/wrap-up` 读取事件、冲突、突发变更、闭眼预警、救片结果和审批偏好，并支持写回长期记忆

### Milestone 3 - v2 静态导播台与发布

- [x] 零构建静态 HTML、原生 JavaScript 与本地静态资源；暗色影像工作站
- [x] 阶段配额、照片队列、原因/记忆轨迹、闭眼快报和 Before/After 预览
- [x] SSE 事件游标、人工审批与 `/live`；发布只接受 APPROVED 状态
- [x] TokenPay 授权、额度恢复与原请求重试 UI；SQLite 持久化 OAuth Key 和重试上下文
- [x] 本场调用/费用/单张成本展示；费用缺少平台凭证时显示未定价，不推算实际消费
- [x] FastAPI 单端口页面、静态资源与照片媒体路由通过本地端到端浏览器验收

### Milestone 4 - 盲测和参赛交付

- [ ] 30 张怪图与 40 张并发、重复上传 10 次、损坏图等 `verify_e2e.py` 全链路验收
- [ ] `start.sh` / `start.bat` 一键启动及异机复现说明
- [ ] `README.md`、`CASE_CARD.md`、盲测演示剧本和残余风险记录

## v2 定稿：数据模型、状态机与 API

- SQLite 使用 WAL、外键、FULL synchronous 和短事务。单活动设置、照片、TokenPay 凭据、待重试请求、记忆规则、成本记录和事件日志落库；不接 Redis 或多活动账户。
- `photos.state` 表示处理生命周期；`photos.classification` 表示精选、待救、补拍、淘汰、议程外或 OFF_TOPIC。二者不混用。照片 SHA-1 唯一，重复输入追加去重事件，不重复运行处理链。
- 状态转移由 `backend/storage/state_machine.py` 串行化并以一次 SQLite 事务完成：检查当前状态和合法边、更新照片、追加不可变 `events`。调用方传 `expected_state`；冲突拒绝而不覆盖。任意状态发生运行异常可转 `FAILED` 并记录 `reason`；显式重试才允许 `FAILED -> RECEIVED`。
- SSE 的 `id` 等于 `events.id`；客户端用 `Last-Event-ID` 或 `?after_id=` 恢复。SSE 只广播已提交的事件，不广播凭据、OAuth verifier 或原始秘密。
- API 路径、JSON、状态码、错误格式和 SSE event 名称以 `backend/API_CONTRACT.md` 为准。当前阶段定义契约与数据库，路由按 Milestone 2/3 分批接入。
- `/init` 偏好同时保存 SQLite 结构化规则与 Markdown 可读镜像。反馈事件只写规则 ID/摘要，不写密钥或完整私人内容。
- 记忆中的阶段自修正、审美偏好与分类档位均可审计。议程置信度不足为 AGENDA_OUT，明显非正题为 OFF_TOPIC；二者不计阶段配额且不触发救片。
- 旧版 0–100 分、自动拉直、多滤镜、WebSocket、React/Vite 构建、RAW、真实 FTP、登录与多活动均取消。原图只读；救片只生成独立预览副本。

## 已核对的外部约束

- TokenPay OAuth 使用 Authorization Code + S256 PKCE；交换端点为 `POST https://tokendance.space/portal/api/v1/auth/keys`。
- TokenPay 模型调用归因头为 `X-App-URL`，必须与创建应用及 OAuth `app_url` 中的唯一地址完全一致。
- TokenPay 余额恢复可通过响应头 `TokenDance-Recovery-Action: top_up_balance` 识别。
- 赛方 PDF 标注的代码提交截止时间为 2026-12-19 18:30。
- 截至 2026-12-18 查询 TokenDance 实时模型目录，仅列出 Spark-X2.5 1.7B/4B；未列出 Spark-X2.6。模型 ID 保持可配置，未确认前不自动替换。
- Skill CLI 契约：`python skills/<skill-name>/run.py --json-stdin` 从 stdin 读取一个 JSON 对象并向 stdout 写回 JSON；Skill 专属参数同时可供 AStudio Agent 直接调用。`photo-rescuer --stage` 表示活动阶段，修图操作由 `--mode` 指定。
- SQLite WAL 已初始化并作为当前 TokenPay OAuth 凭据、OAuth pending verifier、待重试请求和照片事件的持久化底座；其余照片管线/记忆/成本写入由 v2 实现接续。
- M1 冒烟记录：四个 CLI 均以终端参数和 JSON stdin 执行；合成图真实读写、救片源图保护、审批记录、FastAPI 健康/分发/allowlist 均通过。OAuth code exchange 和模型网关由 mock 驱动，未使用真实密钥或发起付费请求。
- v2 红队定稿依据根目录《帧导 · FrameDirector 红队圆桌会纪要与 v2 升级采纳清单.md》。附件作为设计记录；执行约束以用户本轮直接确认的 v2 规范和本计划为准。

## 待配置

- TokenDance OAuth / 模型调用：无需把密钥写入仓库；授权后在本机环境中保存 API Key。
- 唯一 TokenPay App URL：申请后填入 `TOKENDANCE_APP_URL`，并在 OAuth 授权时传入相同值。
- Spark-X2.6 的实际模型 ID 与可用 API 地址：需赛方或平台确认。
