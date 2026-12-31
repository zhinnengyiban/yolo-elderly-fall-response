# 本地 Webhook 告警通知

## 1. 作用

系统原本只把通知记录写入站内告警日志。本轮实现一个可本地验证的外部通知通道：

```text
告警创建（主动呼救 / 超时无应答）
  → 写入通知发件箱（Webhook）
  → 后台调度器周期投递到配置的 HTTP 地址
  → 本地接收器打印 JSON 并返回 200
  → 通知状态改为 SENT，写入 WEBHOOK 告警日志

告警升级为社区告警
  → 再生成一条 ALERT_ESCALATED 通知
```

该通道可在没有真实短信、微信或电话网关的情况下完成端到端演示，也为后续对接真实通知服务保留统一格式。

## 2. 配置

启动后端前设置 Webhook 地址：

```powershell
$env:FALL_NOTIFY_WEBHOOK_URL = "http://127.0.0.1:8765/hook"
```

支持的可选环境变量：

| 环境变量 | 默认值 | 说明 |
|---|---:|---|
| `FALL_NOTIFY_WEBHOOK_URL` | 空 | Webhook 地址；为空时不生成 Webhook 通知 |
| `FALL_NOTIFY_WEBHOOK_TIMEOUT_SECONDS` | 5 | 单次 HTTP 投递超时秒数 |
| `FALL_NOTIFY_MAX_ATTEMPTS` | 3 | 最大投递次数 |
| `FALL_NOTIFY_RETRY_SECONDS` | 10 | 失败后的退避基数，按 `基数 × 已尝试次数` 递增 |
| `FALL_NOTIFY_BATCH_SIZE` | 20 | 每轮调度最多处理的待投递条数 |

地址必须在创建告警时配置，系统才会把该告警写入发件箱。之后修改地址只影响新生成的告警，已经入队但未投递的条目仍使用入队时的地址。

## 3. 通知载荷

每条通知都是 JSON，包含：

| 字段 | 说明 |
|---|---|
| `kind` | `ALERT_CREATED` 或 `ALERT_ESCALATED` |
| `alert_id` | 告警 ID |
| `event_id` | 事件 ID |
| `elder_id`、`elder_name` | 老人 ID 和姓名 |
| `camera_id` | 摄像头 ID（可为空） |
| `alert_level` | `FAMILY` 或 `COMMUNITY` |
| `alert_status` | `NOTIFIED`、`ESCALATED` 等 |
| `event_status` | 事件状态 |
| `message` | 中文通知说明 |
| `occurred_at` | 通知生成时间（UTC） |

示例：

```json
{
  "kind": "ALERT_CREATED",
  "alert_id": 1,
  "event_id": 1,
  "elder_id": 1,
  "elder_name": "演示老人",
  "camera_id": null,
  "alert_level": "FAMILY",
  "alert_status": "NOTIFIED",
  "event_status": "ALARMING",
  "message": "检测到疑似跌倒并已发出告警，请及时确认老人状态。",
  "occurred_at": "2026-12-30T10:49:12.471496"
}
```

## 4. 发件箱与重试

表 `notification_outbox` 字段：

| 字段 | 说明 |
|---|---|
| `id` | 主键 |
| `alert_id` | 关联告警 |
| `event_id` | 关联事件 |
| `channel` | 当前为 `WEBHOOK` |
| `kind` | `ALERT_CREATED` / `ALERT_ESCALATED` |
| `target` | 投递地址（不在查询接口中返回） |
| `payload` | 入队时生成的 JSON 载荷 |
| `status` | `PENDING` / `SENT` / `FAILED` |
| `attempts` | 已尝试次数 |
| `last_error` | 最近一次失败原因 |
| `next_attempt_at` | 下次允许尝试的时间 |
| `created_at`、`sent_at` | 入队和成功投递时间 |

投递规则：

1. 只有 HTTP 2xx 才视为成功；成功后状态为 `SENT`；
2. HTTP 非 2xx、连接失败、超时或 JSON 解析异常都会记录失败原因；
3. 未达到最大次数时状态保持 `PENDING`，按 `FALL_NOTIFY_RETRY_SECONDS × attempts` 计算下次时间；
4. 达到最大次数后状态变为 `FAILED`，不再自动重试；
5. 每次尝试都会向 `alert_logs` 追加一条 `channel=WEBHOOK` 的记录，只保留目标主机和端口，不把 URL 中可能存在的 token 写入日志；
6. 通知处理与语音超时、家属接警超时、检测会话心跳超时共用后台调度器，默认每 2 秒扫描一次；
7. 投递是“至少一次”语义：如果 Webhook 已接收但后端在数据库提交前崩溃，重试可能重复发送，需要在接收端按 `alert_id + kind` 去重。

## 5. 本地验证步骤

### 5.1 启动接收器

```powershell
.venv\Scripts\python.exe scripts\local_webhook_receiver.py --port 8765
```

接收器只依赖 Python 标准库，收到 POST 后打印 JSON 并返回 200；`GET /health` 可用于存活检查。

### 5.2 设置地址并启动后端

```powershell
$env:FALL_NOTIFY_WEBHOOK_URL = "http://127.0.0.1:8765/hook"
$env:FALL_SCHEDULER_INTERVAL_SECONDS = "0.5"  # 可选，演示时加快扫描
.venv\Scripts\python.exe scripts\seed_backend_demo.py
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010
```

### 5.3 触发告警

登录管理员页面或调用接口：

1. 创建疑似事件；
2. 提交 `HELP` 语音确认（或等待语音超时）；
3. 通知发件箱生成 `ALERT_CREATED`，后台调度器自动投递；
4. 若家属未接警并触发升级，再生成 `ALERT_ESCALATED`。

查看通知状态：

```text
GET /api/v1/notifications?status=SENT
```

只有 ADMIN 可以查询；响应不包含发件地址 `target` 和请求体 `payload`。

## 6. 验证结果

- 后端接口测试：**20 项通过**，其中通知相关：
  - 配置 Webhook 后，主动呼救生成一条 `PENDING` 通知；
  - 处理发件箱后，本地 HTTP 接收器收到 `ALERT_CREATED` JSON，状态变为 `SENT`；
  - 告警升级后生成第二条 `ALERT_ESCALATED` 通知，载荷等级变为 `COMMUNITY`；
  - 第一次返回 HTTP 500 时进入退避重试，第二次返回 200 后成功，尝试次数为 2；
  - 失败和成功都写入 `WEBHOOK` 告警日志；
  - 家属账号不能查询通知。
- 规则、流式跟踪与工作进程配置测试：**28 项通过**。
- 真实 HTTP 端到端验证（临时数据库 + 本地接收器，调度间隔 0.5 秒）：
  - 创建事件并提交 `HELP` 后，接收器打印 `ALERT_CREATED`，包含 `alert_id=1`、`event_id=1`、`elder_id=1`、老人姓名、事件状态和中文提示；
  - 管理员将告警升级社区后，接收器收到 `ALERT_ESCALATED`，`alert_level=COMMUNITY`、`alert_status=ESCALATED`；
  - `GET /api/v1/notifications?status=SENT` 返回 2 条、各尝试 1 次；
  - 验证结束后临时服务、接收器、数据库和脚本已清理。

## 7. 当前限制

1. **只实现了 Webhook 通道**：短信、电话和微信仍未接入，联系人中的 `notify_channel` 目前只是配置；
2. **没有通知管理页面**：管理员目前通过 `/api/v1/notifications` 或本地接收器查看，页面未展示发件箱；
3. **没有签名和鉴权**：Webhook 请求未带 HMAC 签名或回调认证，接收端应只在受信网络中使用；
4. **地址可能含敏感信息**：`target` 保存在数据库但不在接口返回；投递日志只记录主机名，仍建议不要在 URL 中放置长期密钥；
5. **依赖轮询调度器**：关闭调度器时不会自动投递，需要切换回默认配置或重启；
6. **没有死信重放/手工重试接口**：达到最大次数后通知停留在 `FAILED`，需要人工排查；
7. **没有持久化重试队列的多实例锁**：当前适用于单进程后端，多实例部署需要加锁或改用消息队列。
