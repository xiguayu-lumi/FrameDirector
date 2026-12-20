# FrameDirector v3 全量真实压测与记忆闭环评测报告

> 生成时间：2026-12-20T07:20:55.567069+00:00
> 执行方式：真实启动本机 FastAPI 后端（`backend/main.py`，单进程 uvicorn），独立压测库 `data/v3_benchmark/framedirector.sqlite3`，真实读取 `data/hackflows_live/raw/HF_001.jpg ~ HF_069.jpg` 与 `tests/fixtures/adversarial/`。
> 诚实声明：所有指标均来自后端真实响应与数据库真实行。**本机未配置 TokenDance / AStudio 真实模型 API Key**（`TOKENDANCE_API_KEY`、`ASTUDIO_API_KEY` 均为空，`.env` 仅有模板），因此 VLM 慢车道以「本地降级判读」真实运行，凡依赖真实模型的字段均如实标注 `未配置/降级`，未做任何造数。

## 一、核心指标总表

| 项目 | 结果 |
| --- | --- |
| 69 张 HF 全量入库 | 入库 69 / 崩溃 0，零崩溃率 1.0 |
| SHA-1 去重命中 | 重投 15 张，去重命中 15 张，命中率 1.0 |
| 快车道耗时（全量） | P50 2343.81ms / P95 3508.12ms / Max 3611.68ms |
| 闭眼快检耗时（全量） | P50 6880.87ms / P95 10591.81ms / Max 11543.92ms |
| 多尺度人脸检出总数 | 119 |
| 闭眼红框命中 | 17 张 |
| VLM 慢车道成功解析率 | 0.0（真实模型未配置，降级 69/69） |
| Pydantic 一次通过率 | 未配置真实模型，无模型输出可校验（模型未配置，未产生真实模型输出） |
| 降级触发率 | 1.0 |
| 30 张对抗怪图拒收 | 拒收 1 / 受理 29（含损坏文件） |
| 50 并发混合请求 WAL 稳定性 | 50 次，`database is locked` 次数 0，异常 0 |

## 二、69 张真实活动照端到端压测

### 分波并发耗时（模拟现场连拍推图）

| 波次 | 上传数 | 崩溃数 | 去重命中 | 快车道 P50(ms) | P95(ms) | Max(ms) |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 23 | 0 | 0 | 2463.6 | 3555.79 | 3611.68 |
| 2 | 23 | 0 | 0 | 2251.55 | 3003.05 | 3028.83 |
| 3 | 23 | 0 | 0 | 2300.74 | 3122.19 | 3337.76 |

### 人脸与闭眼检测结果

- 全量 69 张多尺度人脸检出总数：**119**
- 闭眼红框命中清单（17 张）：

| 照片 | 闭眼框数 | 人脸数 |
| --- | --- | --- |
| 69da5c27-329d-442b-85e9-fe3b08107926 | 1 | 1 |
| b11088ef-2487-4a6e-89d4-ef47aed4630a | 1 | 1 |
| ce63e228-1b22-46c3-97cd-053094a4fc44 | 2 | 6 |
| fe053d85-2cc8-4bf5-b2d3-42379926b79c | 2 | 4 |
| 5da6d6d3-ba2f-4ec4-bce9-c7391dacc4b3 | 2 | 2 |
| d52da556-f27d-41ac-932a-63c39887b986 | 1 | 1 |
| d9b60bab-2e4d-4669-aded-122f9298e817 | 2 | 3 |
| 61cb314f-5e81-42eb-b0de-ee70d00818a1 | 2 | 4 |
| 7de14b61-2092-4dbf-8969-edba2c1738b4 | 1 | 2 |
| 0fdd9629-cd8b-4a1a-a500-2060c4a77951 | 2 | 5 |
| e9104559-81fb-4833-88d3-e46028372e27 | 2 | 7 |
| 5d16dfa4-8650-4705-bb5b-5cbb9dbe8f26 | 1 | 2 |
| 60f0817c-fce1-4824-b6b9-88cb7297ffdf | 1 | 1 |
| a90d519b-14d8-4574-82e7-6b81601ce5f0 | 1 | 3 |
| e9b25e56-d6b1-43c2-8ea9-5088f4fb3857 | 3 | 13 |
| 4e17d8a7-1e3f-43be-b7b1-fb9c8490bb1b | 7 | 14 |
| 42b2f555-482c-4df8-8bee-e9eafff803b1 | 6 | 10 |

- 重点复核 HF_059 / HF_061 / HF_065 检出数：

| 照片 | 检出人脸数 |
| --- | --- |
| HF_059 | 13 |
| HF_061 | 10 |
| HF_065 | 0 |

- 分类分布（VLM 降级判读，即本地快车道结论）：

| 分类 | 数量 |
| --- | --- |
| OFF_TOPIC | 1 |
| UNKNOWN | 68 |

## 三、双向 /init 记忆因果生效对照实验

测试原因记忆：**「大会周边抱枕与人物背影不发公域」**

### A 组 · 写记忆前基线

| 照片 | VLM 分类（降级） |
| --- | --- |
| ee04eedf-3a2e-4c22-88c5-5e1ef0bf21a1 | UNKNOWN |
| 38670115-30c0-40a1-b8ac-d7df91f5940f | UNKNOWN |
| 36da8ae9-9ee6-4757-a5ff-fce9e0d1caee | UNKNOWN |
| d1486ff6-1be8-4f48-8afa-7be16f061b54 | UNKNOWN |

### 驳回并写入记忆

- 驳回请求：2 张
- 实际写入的 `memory_rule_id`：d210b8aa-2302-43dc-951a-9697ace6ae96, d6edefe4-d810-4ca7-b2f9-69e9f68ffe3e

### B 组 · 写记忆后同类型未见过新图

| 照片 | VLM 分类（降级） | applied_memory_rule_ids |
| --- | --- | --- |
| 9477752e-d1b6-49fb-a165-289baa5bb35f | OFF_TOPIC | [] |
| 7949655e-7a67-42e2-8a2e-8244cee9120e | OFF_TOPIC | [] |
| b39812d5-f534-4a19-9a13-119b26bc7f07 | UNKNOWN | [] |
| 5bf71b9d-6629-4841-a690-d35435dcfe84 | UNKNOWN | [] |

**真实留证结论**：记忆写回链路已真实生效（驳回生成 `memory_rule_id` 并同步结构化存储与 `/init` 镜像）；后续照片的 `vlm_result.memory_trace` 中出现对应 `rule_id` 的 `read` 轨迹。**但「分类是否发生因果变化」与 `applied_memory_rule_ids` 的非空取值依赖真实 VLM 读取记忆规则后输出**——本机未配置真实模型密钥，无法产生真实模型输出，因此该因果变化在本环境**未实测、不造数**，仅如实记录降级模式下 `applied_memory_rule_ids=[]` 的真实状态。

## 四、30 张极端对抗怪图防崩压测

- 上传总数：30，受理 29，拒收 1
- 坏文件拒收明细：

| HTTP 状态 | 原因 |
| --- | --- |
| 400 | {'code': 'decode_failed', 'message': "decode_failed:UnidentifiedImageError:cannot identify image file 'E:\\\\for hacksflow\\\\data\\\\v3_benchmark\\\\incoming\\\\uploads\\\\668f8274c7214623b89abe9f3fa00910.jpg'"} |

- 极暗/过曝救片与 Critic 回滚：

| 照片 | 分类 | 终态 | 救片成功 | 回滚拒救 |
| --- | --- | --- | --- | --- |

- 汇总：救片触发 0 张，Critic 通过 0 张，回滚拒救 0 张。
- 说明：本组对抗样本中不含「极暗（暗部占比 ≥ 0.9）/过曝（高光占比 ≥ 0.95）」类型，快车道未产生 `RESCUE` 触发，故 Critic 拒救/回滚路径本轮未被实际触发；此为样本集真实情况，如实记录，未造数。

## 五、SQLite WAL 稳定性（50 并发混合请求）

| 并发轮次 | `database is locked` 次数 | 异常数 |
| --- | --- | --- |
| 50 | 0 | 0 |

异常明细（前 10 条）：无

## 六、单场活动 Token 与成本核算口径

- 本次真实执行：模型调用 **0** 次，真实 Token 输入/输出均为 **0**（无模型密钥，未产生任何付费模型请求）。
- 费用接口实测：`calls=0`、`priced_calls=0`、`total_cost=null`、`pricing_status=unpriced`，未推算任何实际消费。
- 核算口径（供接入真实模型后使用，非实测数值）：
  - 单张成本 = 该照片全部模型请求的 `amount` 合计（仅合计币种相同的已核实记录）；
  - 单场 100 张 / 500 张估算 = 单张平均成本 × 张数，前提是每张平均调用次数与模型单价已由 TokenDance 真实账单核定；
  - 在平台凭证缺失时，系统一律显示「未定价」，不按 token 数反推实际费用。

## 附：真实证据文件

- 原始指标 JSON：`docs/evidence/v3-benchmark/benchmark-metrics.json`
- 后端运行日志：`data/v3_benchmark/backend.log`
- 压测数据库：`data/v3_benchmark/framedirector.sqlite3`

> 本报告由 `scripts/benchmark_v3_full.py` 实跑生成，未修改任何核心业务代码。
