# AStudio 项目约定

本项目面向 AStudio 活动照片直播导播 Agent。项目事实、当前里程碑和未配置项见 [TEAM_PLAN.md](TEAM_PLAN.md)；首次接手时同时读取 [memory/ASTUDIO_INIT.md](memory/ASTUDIO_INIT.md)。

## 工作范围

- 以当前任务指定的目录和文件为准。共享工作区可能包含其他成员的并行改动；先检查实际内容，不重置、不覆盖范围外文件。
- 本轮四个 Skill 的实现位于 `skills/<skill-name>/SKILL.md` 和 `skills/<skill-name>/run.py`。跨 Skill 的新共享模块、依赖清单、FastAPI 服务由项目主助手协调。
- 不在 Skill 脚本中调用占位 LLM/API、联网服务或模拟模型。模型不可用时如实返回 `not_configured` 或 `failed`，并附错误信息。

## CLI 与 FastAPI 契约

- 从项目根目录用 `python skills/<skill-name>/run.py ...` 运行；每个入口也支持 `--json-stdin`，读取一个 JSON 对象并向 stdout 写一个 JSON 对象。
- 机器接口使用 UTF-8 JSON。成功响应含 `ok: true`；失败响应含 `ok: false` 和结构化 `error`，并返回非零退出码。stdout 不输出进度、日志或 traceback；诊断信息放在 JSON 错误字段或 stderr。
- FastAPI 通过参数数组启动当前 Python 解释器对应的子进程，不经 shell 拼接命令。向 stdin 传 JSON，读取 stdout、stderr 和退出码；不要把用户输入解释成命令行代码。
- CLI 和 JSON 字段以对应 Skill 文档为准。相对输入、输出路径以进程当前工作目录（项目根目录）解析。

## 领域约束

- `event-planner` 保留议程来源行和摘要哈希。只抽取原文明确给出的事项与时间；不补写人物、地点、流程或事件事实。解析不确定时返回待复核状态。
- `photo-triager` 报告从实际图像像素计算的原始指标，不伪造质量分数或模型结论。图像库不可用、文件不可解码时，清楚报告失败。
- `photo-rescuer` 不改写输入图像；输出副本和可追溯处理日志。输出路径冲突时默认失败，只有显式允许覆盖时才覆盖输出。
- `gallery-publisher` 每次状态变更都必须带有明确的 `approve` 或 `reject`。记录审批不等于上传或发布；未接入发布器时不得把图片标记为已发布。

## 验收

按任务要求验证实际交付物。检查成功与失败 JSON、退出码、路径冲突处理以及真实图片的读写行为；报告未验证的外部依赖或模型能力，不用固定样例分数代替实际计算。
