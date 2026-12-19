# FrameDirector · 一页案例卡（全绿进攻版）

**赛道**：HackFlows × 讯飞 AStudio Agent 开放赛道 / TokenPay 专项接入

**问题**：现场照片需要迅速筛选、按议程组织并交给摄影师确认。错过合影闭眼、错误归档和不可追溯的自动处理都会影响观众端直播。

**方案**：四个标准 Skill 分别负责议程规划、图像诊断、非破坏性预览处理和人工审批记录。Python CLI 可由 AStudio Agent 直接触发，也可由 FastAPI 白名单安全分发。SQLite WAL 为照片状态、去重和决策事件提供本地持久化基础；真实公开样本已跑通全链路。

## 核心实测指标

| 指标 | 实测结果 | 证据锚点 |
| --- | --- | --- |
| 分项 E2E 验收 | 25 PASS / 0 FAIL / 0 SKIP | `scripts/verify_e2e.py` |
| 本地快车道落库 | `FAST_SCORED` 0.657s | 事件轨迹 / 快慢车道 |
| 真实人脸闭眼 | `HF_059` 0→14 人、含 5 闭眼 | `02_blink_alert/benchmark-face-detect.json` |
| 误报清零 | `HF_065` 0 人 / 0 闭眼 | 同上基准脚本 |
| Lightroom 交付 | 标准 `xmp:Label` 边车 | `06_xmp_wrapup/xmp-response.json` |
| 记账诚实边界 | `cost_records` 落库，无凭证标 `unpriced` | `05_memory_writeback/costs-after-publish.json` |
| AStudio 原生实据 | 7 节点一键归档 | `docs/evidence/framedirector-evidence-20261219-202949/` |

## 四 Skill 架构

```text
议程 -> event-planner -> 拍摄计划 + 确定性冲突自检
照片 -> photo-triager -> photo-rescuer -> gallery-publisher
                      \-> SQLite WAL 照片状态 + 不可变 events
AStudio Agent / CLI ----------------^
FastAPI 白名单分发 + /live 脱敏画廊 + /api/costs 记账
```

- `event-planner`：议程→可追溯拍摄计划，`audit_conflicts()` 拦截禁闪+暗场、单人跨会场撞车、大合影零缓冲、LED/彩光，并出 `backlight` 预警；存在 blocker 时 `locked=false`。
- `photo-triager`：本地 CV 原始指标（亮度、裁剪计数、Laplacian 方差），不编质量分数。
- `photo-rescuer`：原图只读，LAB L 通道 CLAHE + 条件白平衡，Critic 一次数值闸门，未达标自动回滚。
- `gallery-publisher`：人工 `approve/reject` 闸门，双写 SQLite 规则与 `/init` 镜像，只记状态、不上传发布。

## 可复核亮点

- 30 个确定性合成盲测样本，清单保留每张图的生成器标签、像素操作、SHA-1 与 VLM 未运行标记；真实人脸另用公开归档样本 `HF_059/HF_065` 补测。
- 状态边由 SQLite 状态机校验，状态更新与事件记录同事务提交；相同 SHA-1 只建一条照片记录。
- E2E 工具直接调用 Skill CLI 和 storage 实现，`verify_e2e.py` 已跑出 25/25 全绿。
- TokenPay 请求使用 PKCE 授权与 `X-App-URL` 归因设计；无真实凭据时如实标 `unpriced`，不宣称发生实际计费。

## 盲测演示剧本

1. 执行 `python scripts/generate_adversarial_set.py`，打开 `tests/fixtures/adversarial/manifest.json`，确认标签来自合成器、`vlm_result` 为空且 `vlm_status` 为 `not_run`。
2. 执行 `python scripts/verify_e2e.py`，现场查看 25/25 全绿、有效图像素诊断、坏 JPEG 结构化拒绝、十次同图去重、40 线程 ingest 与状态事件轨迹。
3. 执行一键实据采集（`docs/ASTUDIO_EVIDENCE.md`），在 `docs/evidence/framedirector-evidence-<时间戳>/` 回放 7 节点：原生 Skill 直调、冲突排雷、闭眼快报、突发重排、暗房救片、审批写回 `/init`、XMP 与复盘导出。
4. 打开 `docs/evidence/framedirector-evidence-20261219-202949/02_blink_alert/benchmark-face-detect.json`，确认 `HF_059` 14 人 / 5 闭眼、`HF_065` 0/0 误报清零。

## 证据索引

- 一键采集清单与命令：`docs/ASTUDIO_EVIDENCE.md`
- 路演反杀口径：`docs/JUDGE_QA_CHEATSHEET.md`
- 实据目录：`docs/evidence/framedirector-evidence-20261219-202949/`（`00_astudio_skill_native` 至 `06_xmp_wrapup`）

## 当前边界（诚实说明）

- VLM 语义分类在无真实密钥时显式降级为 `not_configured`，不拿假分类充数；真实密钥接入后即可激活，代码路径已留好。
- `cost_records` 无平台计费凭证时显示 `unpriced`，不造数；真实记账需唯一 `TOKENDANCE_APP_URL` 与用户授权。
- 详细里程碑与接口契约以 `TEAM_PLAN.md`、`backend/API_CONTRACT.md` 为准。
