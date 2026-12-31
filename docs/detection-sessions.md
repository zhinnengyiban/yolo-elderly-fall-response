# 检测会话、心跳与异常状态恢复

## 1. 作用

检测工作进程运行时，后端需要知道：

- 哪个摄像头正在检测；
- 视频源类型和来源；
- 进程是否还活着；
- 当前处理帧率、平均推理耗时；
- 进程正常结束还是异常中断。

因此新增 `detection_sessions` 表和一组检测会话接口，由流式工作进程登记会话、发送心跳、正常结束；如果进程被强制终止或网络断开，后端调度器在一段时间收不到心跳后，会把会话标记为失败，并把没有其他活动会话的摄像头恢复为 `OFFLINE`。

管理员现在可以在本地页面直接启停由后端管理的摄像头工作进程；后端会创建检测会话对应的子进程，并在停止后收尾遗留会话。接口和限制见 [前端控制摄像头检测的启动与停止](frontend-camera-control.md)。

```text
流式工作进程打开视频源
  → POST /api/v1/detection-sessions（摄像头状态变为 ONLINE）
  → 每 10 秒左右发送 heartbeat（fps、avg_inference_ms）
  → 正常结束 / 收到中断：POST .../stop（状态 STOPPED）
  → 未捕获异常：POST .../stop（状态 FAILED，附错误说明）

后端调度器
  → 周期扫描 RUNNING/STARTING 且心跳超时的会话
  → 标记为 FAILED
  → 同一摄像头没有其他活动会话时恢复 OFFLINE
```

## 2. 数据表 `detection_sessions`

| 字段 | 说明 |
|---|---|
| `id` | 主键 |
| `camera_id` | 摄像头 ID |
| `source_type` | `CAMERA` 或 `VIDEO_FILE` |
| `source_path` | 本地视频路径或经过清洗的摄像机来源标签 |
| `status` | `STARTING` / `RUNNING` / `STOPPED` / `FAILED` |
| `fps` | 最近一次上报的有效处理帧率 |
| `avg_inference_ms` | 最近一次上报的平均 YOLO 推理耗时（毫秒） |
| `started_at` | 会话开始时间 |
| `heartbeat_at` | 最近一次心跳时间 |
| `stopped_at` | 结束时间 |
| `error_message` | 失败原因（如心跳超时或工作进程异常） |

当前工作进程创建的会话状态为 `RUNNING`；`STARTING` 预留给后续的启动中状态。`fall_events.session_id` 目前是逻辑关联字段，尚未加数据库外键。

## 3. 接口

以下接口都只允许 ADMIN 调用，工作进程使用管理员账号调用：

| 方法与路径 | 用途 |
|---|---|
| `GET /api/v1/detection-sessions` | 查询会话，可按 `camera_id`、`status` 过滤 |
| `POST /api/v1/detection-sessions` | 登记会话；成功登记后摄像头变为 `ONLINE` |
| `POST /api/v1/detection-sessions/{id}/heartbeat` | 更新心跳时间，并可上报 `fps`、`avg_inference_ms` |
| `POST /api/v1/detection-sessions/{id}/stop` | 结束会话，状态为 `STOPPED` 或 `FAILED` |

规则：

1. 摄像头状态为 `DISABLED` 时不能创建会话；
2. 会话停止后不再接受心跳或再次停止，返回 409；
3. 停止一个会话时，如果该摄像头没有其他 `RUNNING/STARTING` 会话，摄像头从 `ONLINE` 恢复为 `OFFLINE`；如果还有其他活动会话，摄像头保持在线；
4. 会话查询只允许管理员，家属和社区账号不能访问；
5. 心跳接口可只更新时间和指标，也可以只更新时间。

## 4. 工作进程行为

仅当流式模式同时使用 `--camera-id` 和 `--api-url`（即摄像头档案模式）时登记检测会话；离线视频或没有摄像头档案的流式命令不会创建会话。

- 打开视频源成功后创建会话；
- 每处理一个采样帧更新推理指标，并按 `--heartbeat-interval-seconds` 发送心跳，默认 10 秒；
- 正常读到流结束或收到 KeyboardInterrupt 时以 `STOPPED` 结束；
- 捕获到未处理异常时以 `FAILED` 结束并上报错误信息；
- 实时源重连等待期间也会按间隔发送心跳，避免重连等待被误判为进程死亡；
- 创建事件时把当前 `session_id` 写入事件；
- 如果会话登记失败，工作进程仍会尽量直接同步摄像头在线状态，不影响继续检测。

相关参数：

| 参数/环境变量 | 默认值 | 说明 |
|---|---:|---|
| `--heartbeat-interval-seconds` | 10 | 工作进程发送会话心跳的间隔 |
| `FALL_SESSION_HEARTBEAT_TIMEOUT_SECONDS` | 30 | 后端调度器判断会话心跳超时的秒数 |
| `FALL_SCHEDULER_INTERVAL_SECONDS` | 2 | 后台扫描间隔，检测会话恢复也使用该周期 |
| `FALL_SCHEDULER_ENABLED` | 1 | 设为 0 时不会自动恢复超时会话，仅能手动调用停止接口 |

心跳间隔应小于后端心跳超时。例如默认每 10 秒心跳、后端 30 秒判超时，可以容忍两次短暂网络波动。

## 5. 验证结果

- 后端接口测试：**24 项通过**，其中检测会话相关：
  - 会话创建使摄像头变为 `ONLINE`；
  - 心跳更新指标，停止后摄像头恢复 `OFFLINE`；
  - 同一摄像头两个活动会话时，停止其中一个不会误下线；
  - 已停止会话再次心跳返回 409；
  - 家属不能查看或创建会话；
  - 停用摄像头不能创建会话；
  - 心跳可延长存活时间；同一摄像头仍有活动会话时，超时会话不会把摄像头下线；
  - 事件可通过 `session_id` 关联到检测会话。
- 规则、流式跟踪与工作进程配置测试：**28 项通过**。
- 真实 HTTP 集成验证（临时数据库，`FALL_SESSION_HEARTBEAT_TIMEOUT_SECONDS=5`，心跳间隔 0.5 秒）：
  - 工作进程只传 `--camera-id 1`，自动登记检测会话 1；
  - 运行期间摄像头状态观察为 `OFFLINE → ONLINE → OFFLINE`；
  - 会话状态观察为 `RUNNING → STOPPED`，期间记录到 5 次不同心跳时间；
  - 结束时 `fps` 和 `avg_inference_ms` 均有值，事件 1 的 `session_id=1`；
  - 随后手动创建一个无心跳的会话 2，约 5 秒后被调度器标记为 `FAILED`，错误说明包含“心跳超时”，摄像头 2 从 `ONLINE` 恢复为 `OFFLINE`；
  - 验证结束后临时服务、数据库、视频和脚本已清理。
- 本机 Integrated Camera 真实摄像头实测：
  - 摄像头档案 `stream_url="0"`，`--crop full --duration-seconds 20 --heartbeat-interval-seconds 2`；
  - 会话 `source_type=CAMERA`、`source_path=camera-0`，状态 `RUNNING → STOPPED`；
  - 运行期间记录到 10 次不同心跳，摄像头 `OFFLINE → ONLINE → OFFLINE`；
  - 101 个采样帧全部检出人体，0 次报警，平均推理 16.6 ms/帧，无截图/录像保存。
- 前端启停接口真实联调（临时数据库、临时端口 8024）：通过 `POST /api/v1/cameras/1/detection/start` 启动后，工作进程自动登记会话 1，状态从 `STARTING` 进入 `RUNNING/ONLINE`；调用 `stop` 后会话变为 `STOPPED`、摄像头恢复 `OFFLINE`，记录到有效帧率 3.873 帧/秒、平均推理 29.526 ms/帧，无残留工作进程。
- 实时画面真实联调（临时端口 8024、测试视频）：会话运行期间工作进程上传 JPEG 帧，后端接口读取到 480×360 画面且 0.8 秒后帧内容变化；停止后画面接口不可用。

## 6. 当前限制

1. **会话管理界面不完整**：前端已能显示当前摄像头检测状态、会话编号和启停按钮，但仍没有会话历史列表、心跳明细和指标图表，主要通过 API 或日志观察详细指标；
2. **只保存最新指标**：会话只保存最近一次 `fps` 和平均推理耗时，没有时序历史、图表和长期统计；
3. **超时恢复依赖调度器**：关闭调度器或后端停机时，残留的 `RUNNING` 会话不会自动恢复；
4. **没有自动重启**：会话失败后只更新状态和摄像头离线，不会自动重启工作进程；
5. **单工作进程单摄像头**：一个工作进程只处理一个视频源；后端现在可以按摄像头分别启动/停止多个工作进程，但没有统一资源限额、自动重启和跨后端进程编排；
6. **心跳异常只告警不中止检测**：心跳或结束请求因网络失败时，工作进程继续检测，后端可能先把会话判超时；后续停止请求可能返回 409；
7. **网络抖动与超时配置有关**：心跳间隔、超时秒数和调度间隔需要按部署环境调整，当前没有自适应心跳。
