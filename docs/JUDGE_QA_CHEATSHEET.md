# 帧导 · FrameDirector 周日路演全绿进攻卡（1 页版）

> 口径：只念「口播」，用窗口 1/3 刚实测的铁证数据正面回答评委 5 个拷问；「模块依据」为答辩备查锚点。所有数字来自真实运行，不拿合成图、未定价或未配模型硬撑。铁证可回放目录：`docs/evidence/framedirector-evidence-20261219-202949/`。

## 拷问 1：云相册也能多端看图、按活动分组，你的不可替代性在哪？

**口播**：云相册解决的是“能不能看”，我们解决的是“现场能不能不崩、不毁、可追溯”。本地快车道先于模型出结果，`FAST_SCORED` 单张 0.657s 落库；闭眼预警不等模型；原图只读，暗房救片只出独立副本；审批留痕，Lightroom 标准 XMP 边车可直接进交付。它是相册，我们是现场导播和交付管线。

**模块依据**：快慢车道与本地快报 `backend/pipeline/service.py:229-424`；非破坏救片 `backend/pipeline/core.py:297-374`；XMP `xmp:Label` 标准边车 `backend/pipeline/core.py:377-410`；审批闸门 `skills/gallery-publisher/SKILL.md:8-10`；状态机不可变事件 `backend/storage/state_machine.py:179-190`。

## 拷问 2：MediaPipe 闭眼是头条，盲测集里为什么没有一张真人脸？

**口播**：已用真实公开归档样本补上真人脸铁证。`HF_059.jpg` 全分辨率分块检测从 0 到 14 人、含 5 处闭眼，并输出标注红框缩略图；`HF_065.jpg` 误报清零、0 人 / 0 闭眼。这是真实人脸样本，不是合成 0 脸的空口承诺。

**模块依据**：闭眼检测核心 `backend/pipeline/core.py:180-238`；升级后分块检测基准 `scripts/benchmark_face_detect.py`；真实样本证据 `docs/evidence/framedirector-evidence-20261219-202949/02_blink_alert/benchmark-face-detect.json` 与 `blink-thumbnail.jpg`。

## 拷问 3：VLM 没配密钥，语义分类和阶段判定怎么证明不是空壳？

**口播**：无密钥不等于没做。黑屏、坏图、截图有确定性本地规则直接判 OFF_TOPIC 或拒收；语义分类是 VLM 慢车道，已做 Pydantic 校验、一次重试和显式降级。未配置就如实返回 `not_configured`，绝不拿假分类充数；接上真实模型即可激活，代码路径已经留好，且快车道不依赖它。

**模块依据**：本地确定性判定 `backend/pipeline/core.py:252-290`；坏图拒收 `backend/pipeline/core.py:43-59`；VLM 校验与降级 `backend/pipeline/service.py:620-646`；未配置显式报错 `backend/llm_client.py:194-201`、`backend/llm_client.py:174-182`。

## 拷问 4：TokenPay 真实记账没有，`X-App-URL` 不可变归因又凭什么成立？

**口播**：记账不估算，`cost_records` 已落库；没有真实凭证时如实标 `unpriced`，绝不造数。归因上，`X-App-URL` 每次请求前校验注入，值在 OAuth 时固化进 SQLite，后续改环境变量也换不掉；没配置直接拒绝，绝不静默发错归因。

**模块依据**：成本只按凭证汇总 `backend/main.py:301-371`；`unpriced` 枚举 `backend/storage/schema.sql:121-135`；`X-App-URL` 注入与拒绝 `backend/llm_client.py:206-213`；OAuth 绑定持久化 `backend/storage/db.py:91-106`；模型成功路径 `backend/llm_client.py:250-270`；余额错误分类 `backend/llm_client.py:402-422`；记账实据 `docs/evidence/framedirector-evidence-20261219-202949/05_memory_writeback/costs-after-publish.json`。

## 拷问 5：这 4 个 Skill 是 AStudio 原生调度，还是脚本包一层？`/init` 记忆真的改变下次决策了吗？

**口播**：四个 Skill 都有 SKILL.md、run.py、`--json-stdin`，FastAPI 白名单调度，不是手拼 shell。审批写回双写 SQLite 规则与 `/init` Markdown 镜像，下次 VLM 评分注入 `memory_trace`，详情页能看 `rule_id` 与 `revision` 读写轨迹。7 节点 AStudio 原生实据已一键归档，路径可回放。

**模块依据**：白名单调度 `backend/skill_runner.py:13-22`、`backend/skill_runner.py:52-79`；记忆双写 `backend/pipeline/service.py:149-207`；记忆注入 `backend/pipeline/service.py:598-612`；Skill 契约 `skills/*/SKILL.md` 与 `skills/*/run.py`；原生实据 `docs/evidence/framedirector-evidence-20261219-202949/`。

## 使用提醒

- 每个铁证都有可回放证据：`verify_e2e.py` 25/25 零失败、0.657s 快车道、HF_059 14 人 / 5 闭眼、HF_065 0/0、XMP `xmp:Label`、`cost_records` 与 `unpriced`、7 节点实据。
- 被追问时先给“已实测铁证 + 证据路径”，再补实现锚点；不拿合成图、未定价或未配模型硬撑。
