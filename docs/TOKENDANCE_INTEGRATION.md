# TokenDance 接入核对记录

2026-12-20 读取[应用文档索引](https://tokendance.space/application/docs/ai-integration.md)，继续核对[模型接入](https://tokendance.space/application/docs/integration.md)、[授权与恢复](https://tokendance.space/docs/api-key-oauth.md)、[开放平台 API](https://tokendance.space/docs/open-api.md) 和[实时模型目录](https://tokendance.space/gateway/v1/models)。

| 官方契约 | 帧导实现 | 核验方式 |
| --- | --- | --- |
| 授权 https://tokendance.space/auth | S256，每次新 verifier。state 写入 callback_url 的查询串。公网 HTTPS，本地允许 HTTP 回环 | M1 与 v3 协议测试 |
| 回调 code 或 error=access_denied | 10 分钟有效。拒绝或明确无效时消费，临时网络失败允许刷新，换钥存储与删除 pending 同事务 | M1 先失败再成功，重复回调拒绝 |
| POST /portal/api/v1/auth/keys | JSON 发送 code、code_verifier、code_challenge_method。官方字段 key，额外兼容 api_key 与 access_token | 三种 HTTP 测试响应、加密落盘 |
| app_url 和 X-App-URL | 创建授权和模型请求共用 TOKENDANCE_APP_URL。存量授权不一致拒绝发送。PUBLIC_BASE_URL 单独构造回调 | 请求头唯一性检查，尚需应用调用明细核验 |
| top_up_balance | 保留原密钥和原请求。余额增长自动重放，手动入口可补救首次轮询前已充值的情况 | 模拟网关，原请求逐字节相同 |
| reauthorize_api_key | 包括上游 402 的重授权指令，导播提示重新连接，授权记录更新时间变化后恢复 | M1 验证分流 |
| api_key_quota | 周期额度耗尽，引导等待重置后重试或重新授权 | v3 协议测试 |
| 余额与用量 | /portal/api/v1/user/balance 的 balance.balance 和 /portal/api/v1/usage 的 items[].cost 单位均为微元。用量仅匹配相同 trace_id，不使用 reference_cost | 17 微元回执及余额差测试 |
| 视觉对话 | /gateway/v1/chat/completions，目录确认 qwen3-vl-plus 支持图像理解和 OpenAI 对话协议。ASTUDIO_* 与 TOKENDANCE_* 分开 | 上传真实图片搭配协议测试，未执行真实视觉推理 |

先读取有金额和币种的模型回执。缺失时按 trace_id 核对最近 50 条用量。无法匹配、明细延迟或缺少凭证保持 unpriced。开启 TOKENDANCE_BALANCE_CHECK=true 将增加调用前后两次余额查询，差额和核对结果写入 cost_reconciliation，供 /api/costs 查询。账户可能同时充值或被其他客户端使用，余额差不单独定价。混合已定价和未定价时只展示已核实部分。周期额度与充值均以官方恢复头优先。

## 上线后实账确认

用自己的应用配置完成授权。确认授权窗口和运行状态显示同一归因。上传一张许可照片，查看具体阶段、必拍项、理由及采用规则。到[调用明细](https://tokendance.space/application/calls)按应用和时间定位请求，再与导播费用及 /api/costs 比对。成功响应丢失可能意味着单次授权码已被平台消费，此时需要重新授权并删除旧密钥。应用定价资格单独按[定价文档](https://tokendance.space/application/docs/pricing.md)确认。
