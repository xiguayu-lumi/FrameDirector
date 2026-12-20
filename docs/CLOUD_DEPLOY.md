# 帧导 v3 公网部署

按单机、单进程、单活动部署。准备好指向服务器的域名、Linux x86-64、Docker Engine 和 Compose v2。预留 4 核 8 GB 和本地 SSD 作为起点。三分钟指已有镜像和域名时的操作时间，首次拉取依赖、构建、DNS 生效和签证书另计。

## 腾讯云、UCloud 或其他云服务器

1. 在域名服务中添加 A 记录，指向 CVM、轻量服务器或 UHost 的公网 IP。安全组和主机防火墙放行 TCP 80、443。仅向管理地址开放 SSH。8000 仅绑定回环。若存在 AAAA 记录，确保 IPv6 也能访问服务器。
2. 将当前 v3 源码目录复制到服务器。确保包含隐藏文件 `.dockerignore`、`deploy/`、`models/face_landmarker.task` 和新增的后端模块。无需复制本地照片、数据库、`.env` 或虚拟环境。从仓库根目录执行。

```sh
umask 077
test -e .env || cp .env.example .env
openssl rand -hex 32
vi .env
```

3. 把上一步生成的随机值存入密码管理器并填入 `DIRECTOR_ACCESS_KEY`。填写下表其他两项，保留示例中的 `LLM_PROVIDER=tokendance` 和 `TOKENDANCE_MODEL=qwen3-vl-plus`。

| 变量 | 填写内容 |
| --- | --- |
| DIRECTOR_ACCESS_KEY | 只供导播使用的随机口令，不可与平台密钥相同 |
| PUBLIC_BASE_URL | 形如 `https://photos.example.com` 的真实域名，无末尾斜杠、路径或查询串 |
| TOKENDANCE_APP_URL | 从 TokenDance 应用管理复制的原值，完整保留路径、大小写和末尾斜杠 |

4. 启动并检查。不要将 `docker compose config` 的完整输出贴到公开位置。

```sh
docker compose --env-file .env -f deploy/docker-compose.yml --profile https config --quiet
docker compose --env-file .env -f deploy/docker-compose.yml --profile https up -d --build --wait
curl -fsS http://127.0.0.1:8000/api/health
base=$(sed -n 's/^PUBLIC_BASE_URL=//p' .env)
curl -fsS "$base/api/live"
curl -s -o /dev/null -w '%{http_code}\n' "$base/api/session"
```

最后一项应为 401。用浏览器打开域名根路径，输入导播口令，在「运行状态」选择「发起授权」。回调地址由公网域名和 `/api/tokenpay/callback` 组成，须在解锁的同一浏览器完成。检查归因和余额。上传一张允许发送给模型的照片，审批并发布，再用未登录窗口打开 `/live` 和 `/live/kiosk`。模型调用将产生实际费用，核验方法见 [TokenDance 接入](TOKENDANCE_INTEGRATION.md)。

## Docker PaaS 或自有反代

构建上下文用仓库根，Dockerfile 选 `deploy/Dockerfile`，容器端口 8000，健康路径 `/api/health`。仅运行一个副本。给 UID 10001 可写的持久卷挂到 `/app/data`。在平台密钥面板设上述三项，另设 `TOKENDANCE_MODEL=qwen3-vl-plus`。平台负责 HTTPS，开启长连接和 SSE，关闭代理缓冲，保留 Cookie 和转发头。负载均衡器应覆盖客户端伪造的转发头，仅让可信代理接触容器。若平台不支持持久磁盘或强制多副本，使用云主机方案。

自有反代可省略 `--profile https`，代理到 `127.0.0.1:8000`。对上传设置约 52 MB 的请求体上限，照片本身限 50 MiB。避免记录 OAuth 回调查询串。不要缓存导播或 API 响应。

## 数据与恢复

- 容器内数据库、授权密钥文件、原始上传、预览、缩略图和长期记忆位于数据卷。数据库中的 OAuth 密钥由 Fernet 加密，同卷保存解密材料。限制卷访问，开启磁盘和备份加密。停服后备份整个卷，恢复时一并恢复密钥文件。原图不改写。公开图允许缓存一年，发布前核对公开许可。
- 重启后导播需要重新解锁。充值恢复请求限 30 分钟。等待恢复的后台视觉任务依赖当前进程，升级前先处理完队列。变更归因地址后重新授权。不要运行多个 Uvicorn worker。
- 只体验离线流程时省略平台配置，模型会显示未配置。已配置的导播可以执行本机 Skill，口令仅交给可信操作者。关闭服务用 `docker compose --env-file .env -f deploy/docker-compose.yml --profile https down`，保留数据卷。
- 本地演示用 `python scripts/verify_v3_ui.py --demo`。仅监听回环，在临时目录使用本机样片并执行演示审批，关闭进程后清理。默认样片目录为 `data/hackflows_live/raw`，缺失时尝试本地测试集。它不会连接生产数据或发起模型消费。
