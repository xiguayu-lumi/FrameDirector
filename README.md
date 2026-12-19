# FrameDirector · 活动照片直播 AI 导播 Agent

FrameDirector 是面向活动摄影师的**本地活动照片直播导播 Agent**：场前排程与冲突自检 → 场中静默接图、闭眼快报、快慢双车道分拣 → 缺口自动暗房救片与 Critic 复评 → 突发变更局部重排 → 人工审批上杂志画廊与 XMP / 复盘交付。四个标准 Skill 可由 AStudio Agent 直接触发，也可经 FastAPI 白名单分发。

## 核心实测指标

| 指标 | 实测结果 |
| --- | --- |
| 分项 E2E 验收 | 25 PASS / 0 FAIL / 0 SKIP |
| 本地快车道落库 | `FAST_SCORED` 0.657s |
| 真实人脸闭眼 | `HF_059` 14 人 / 5 闭眼；`HF_065` 0 人 / 0 闭眼（误报清零） |
| Lightroom 交付 | 标准 `xmp:Label` XMP 边车 |
| 记账边界 | `cost_records` 落库，无凭证时诚实标 `unpriced` |
| 原生实据 | 7 节点一键归档于 `docs/evidence/` |

## 四 Skill 架构

```text
议程 -> event-planner -> 拍摄计划 + 确定性冲突自检
照片 -> photo-triager -> photo-rescuer -> gallery-publisher
                      \-> SQLite WAL 照片状态 + 不可变 events
AStudio Agent / CLI ----------------^
FastAPI 白名单分发 + /live 脱敏画廊 + /api/costs 记账
```

- `skills/event-planner/`：议程→可追溯拍摄计划，`audit_conflicts()` 拦截禁闪+暗场、单人跨会场撞车、大合影零缓冲、LED/彩光，并出 `backlight` 预警。
- `skills/photo-triager/`：本地 CV 原始指标（亮度、裁剪计数、Laplacian 方差），不编质量分数。
- `skills/photo-rescuer/`：原图只读，LAB L 通道 CLAHE + 条件白平衡，Critic 数值闸门，未达标自动回滚。
- `skills/gallery-publisher/`：人工 `approve/reject` 闸门，双写 SQLite 规则与 `/init` 镜像，只记状态、不上传发布。

## 一键启动

要求 Python 3.11+。首次准备虚拟环境：

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

Windows 一键启动（自动用 `.venv` 起服务并打印局域网地址）：

```powershell
.\scripts\start_framedirector.ps1
```

启动后：

- 导播台（本机）：`http://127.0.0.1:8000/`
- 观众画廊（局域网）：`http://<本机局域网IP>:8000/live`
- 服务默认监听 `0.0.0.0:8000`；可用 `HOST`、`PORT` 环境变量覆盖。`FRAMEDIRECTOR_DB` 指定 SQLite 文件位置。

## Skill 直调

四个 Skill 均支持终端参数与 `--json-stdin`（另支持 `--json-file`，规避 PowerShell 中文管道乱码）：

```powershell
python skills/event-planner/run.py --help
python skills/photo-triager/run.py --help
python skills/photo-rescuer/run.py --help
python skills/gallery-publisher/run.py --help
```

HTTP 分发入口：`POST /api/skills/{skill_name}/run`（仅允许仓库 allowlist 内的 Skill）。

## 验收与实据

- 生成 30 个确定性合成盲测样本：`python scripts/generate_adversarial_set.py`（输出 `tests/fixtures/adversarial/`）。
- 分项验收：`python scripts/verify_e2e.py`（当前 25/25 全绿）。
- 一键 7 节点实据采集：按 `docs/ASTUDIO_EVIDENCE.md` 执行，产物落盘 `docs/evidence/framedirector-evidence-<时间戳>/`。

## 交付导航

- 案例卡（全绿进攻版）：[docs/CASE_CARD.md](CASE_CARD.md)
- 路演反杀口径：[docs/JUDGE_QA_CHEATSHEET.md](docs/JUDGE_QA_CHEATSHEET.md)
- 实据采集清单：[docs/ASTUDIO_EVIDENCE.md](docs/ASTUDIO_EVIDENCE.md)
- 原生实据目录：[docs/evidence/](docs/evidence/)

## 诚实边界

- VLM 语义分类在无真实密钥时显式降级为 `not_configured`，不拿假分类充数；真实密钥接入后即可激活。
- `cost_records` 无平台计费凭证时显示 `unpriced`，不造数；真实记账需唯一 `TOKENDANCE_APP_URL` 与用户授权。
- 不要提交密钥：`.env`、`data/` 与临时数据库已被 `.gitignore` 拦截。
