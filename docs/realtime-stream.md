# 实时摄像头/RTSP 流检测与事件去重

## 1. 实现范围

[detection_worker.py](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/scripts/detection_worker.py>) 在保留离线 `--video` 模式的同时，新增 `--stream-source` 流式模式。视频源可以是：

- 本地摄像头编号，例如 `0`、`1`；
- RTSP / HTTP 网络视频流；
- 本地视频文件（按流式方式逐帧处理，用于没有摄像头时的功能验证）。

流式模式复用离线模式的预训练 YOLO-Pose、右侧/全幅裁剪、10fps 采样和 `fall_rule` 判据，并在工作进程内增加：

- 最近 15 秒姿态观测的滚动缓冲；
- 新报警确认后的冷却期（默认 60 秒）；
- 报警截图、后端登录、事件创建和 HTTP 重试；
- 实时源读取失败后的自动重连。

纯逻辑部分抽到 [stream_rule.py](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/scripts/stream_rule.py>)，不依赖 OpenCV 或 YOLO，便于单元测试。

```text
摄像头 / RTSP / 模拟视频文件
  → 读取帧，每 3 帧取 1 帧
  → YOLO-Pose 人体框和关键点
  → StreamAlarmTracker
       ├─ 最近 15 秒观测缓冲
       ├─ 复用 fall_rule 跟踪与多帧判定
       ├─ 规则确认时间必须已经真实到达
       ├─ 确认后清空缓冲并进入冷却
       └─ 冷却期内抑制重复跌倒，冷却结束后重新允许报警
  → 保存当前帧截图
  → 生成唯一幂等键，登录后端并创建事件
  → 网络失败时用同一个幂等键最多重试 3 次
```

## 2. 流式规则与冷却细节

### 2.1 增量缓冲

`StreamAlarmTracker.add_record()` 每次接收一个采样帧的姿态记录：

1. 检查 `time_s` 不倒退；
2. 保留 `[当前时间 - 15 秒, 当前时间]` 内的观测；
3. 对缓冲重新运行既有的多帧规则；
4. 只有规则给出的确认时间不晚于当前流时间时，才视为报警。

第 4 点很重要：离线规则读取不完整的尾部时，可能返回一个“未来才会满足持续时间”的报警时间。流式模式必须等真实时间到达该时刻，否则提前 0.8 秒就会误报。

### 2.2 冷却

- 报警确认后立即清空缓冲，避免同一次持续倒地反复触发；
- `--cooldown-seconds` 默认 60 秒；
- 冷却期内再次识别到跌倒，会清空缓冲并输出“冷却期内忽略重复跌倒报警”；
- 冷却结束后，下一次新跌倒可以再次报警。

冷却只存在工作进程内存中，**工作进程重启或再次运行同一视频后会重新计时**。这不是后端全局去重机制，论文中应如实说明。

### 2.3 时间戳

- 实时源（摄像头/RTSP/HTTP）：使用进程启动后的单调时间差，网络重连的时间间隔也被计入；
- 本地视频模拟流：使用 `帧号 / fps`，与离线评估的时间轴一致。

## 3. 事件幂等

### 3.1 后端

`POST /api/v1/events` 支持可选字段：

```json
{
  "elder_id": 1,
  "camera_id": 1,
  "idempotency_key": "e2f1c0c1d6f34c7e8b2d0ae1c9d8a7b6"
}
```

- 幂等键最长 128 个字符，由调用方生成；
- 表 `event_idempotency_keys` 保存键与事件的对应关系；
- 相同键重复提交时返回已经创建的事件，不新增事件、语音确认或幂等记录；
- 该字段是可选的，不带幂等键的旧调用方式保持可用。

### 3.2 工作进程

每次确认一次新报警时生成一个 UUID 作为幂等键：

- HTTP 重试（最多 3 次）复用同一个键；
- 如果后端已经创建事件但响应丢失，重试会取回同一个事件；
- 下一次新的报警会生成新键，不会复用。

它解决的是“同一次报警的网络重试重复创建”问题，不是跨进程、跨摄像头的全局跌倒去重。

## 4. 使用方式

先启动本地后端并准备演示数据：

```powershell
.venv\Scripts\python.exe scripts\seed_backend_demo.py
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010
```

### 4.1 本地视频模拟流

```powershell
.venv\Scripts\python.exe scripts\detection_worker.py `
  --stream-source ..\ODPlatform\data\raw\urfall\fall-01-cam0.mp4 `
  --elder-id 1 --camera-id 1 --cooldown-seconds 60 `
  --api-url http://127.0.0.1:8010 `
  --api-username admin1 --api-password admin123
```

UR Fall 的 `cam0` 左半边是深度图，所以该数据仍使用默认 `--crop right-half`。

### 4.2 普通摄像头

```powershell
.venv\Scripts\python.exe scripts\detection_worker.py `
  --stream-source 0 --crop full `
  --elder-id 1 --camera-id 1 --cooldown-seconds 60 `
  --api-url http://127.0.0.1:8010 `
  --api-username admin1 --api-password admin123
```

### 4.3 RTSP 网络流

建议不要直接把带口令的地址写进脚本或提交到仓库，可以放在当前终端的环境变量中：

```powershell
$env:FALL_RTSP_URL = "rtsp://<用户名>:<密码>@192.168.1.20:554/<路径>"
.venv\Scripts\python.exe scripts\detection_worker.py `
  --stream-source $env:FALL_RTSP_URL --crop full --reconnect-seconds 3 `
  --elder-id 1 --camera-id 1 `
  --api-url http://127.0.0.1:8010 `
  --api-username admin1 --api-password admin123
```

日志和截图文件名只使用清洗后的来源标签，不会包含 URL 中的用户名和口令；但命令行参数本身仍可能出现在进程列表中，正式部署应使用服务账号和环境变量注入。

### 4.4 按摄像头档案运行

管理员已经在摄像头档案中维护好所属老人和视频源时，流式模式只需指定摄像头 ID：

```powershell
.venv\Scripts\python.exe scripts\detection_worker.py `
  --camera-id 1 --crop full `
  --api-url http://127.0.0.1:8010 `
  --api-username admin1 --api-password admin123
```

行为如下：

1. 使用管理员账号登录，读取 `/api/v1/cameras` 并找到指定摄像头；
2. 从档案取 `elder_id` 和 `stream_url`，不需要再显式传 `--elder-id`、`--stream-source`；
3. 如果同时传了 `--stream-source`，命令行视频源优先于档案，便于本地模拟调试；
4. 如果显式 `--elder-id` 与档案所属老人不一致，进程拒绝启动，避免把事件归到错误的老人；
5. 档案状态为 `DISABLED` 或没有可用的视频源时拒绝启动；
6. 打开视频源后把摄像头状态更新为 `ONLINE`，流结束或收到中断时更新为 `OFFLINE`。

该模式只用于流式运行；离线 `--video` 仍要求显式 `--elder-id`。没有 `--api-url` 时，`--camera-id` 只作为事件元数据，仍需显式提供老人和流地址。摄像头档案模式会登记检测会话、周期性发送心跳；进程被强制终止后，后端心跳超时恢复会将其标记为 `FAILED` 并把摄像头恢复为离线。详见 [检测会话、心跳与异常状态恢复](detection-sessions.md)。

### 4.5 新增参数

| 参数 | 默认值 | 说明 |
|---|---:|---|
| `--stream-source` | 与 `--video` 二选一 | 摄像头编号、RTSP/HTTP 地址或本地视频文件；使用摄像头档案时可省略 |
| `--camera-id` | 无 | 摄像头档案 ID；流式模式提供 `--api-url` 时读取老人/视频源并同步在线状态 |
| `--cooldown-seconds` | 60 | 报警确认后的冷却秒数 |
| `--reconnect-seconds` | 3 | 实时源读取失败后的重连等待秒数 |
| `--duration-seconds` | 不限制 | 运行指定秒数后正常结束，便于真实摄像头短时测试 |
| `--crop` | `right-half` | 普通摄像头/RTSP 建议显式指定 `full` |

公共参数（`--elder-id`、`--weights`、`--stride`、`--conf`、`--api-url`、`--api-username`、`--api-password`、`--evidence-dir`、`--no-snapshot`）含义见 [检测工作进程与后端事件联动](detection-worker.md)。`--save-jsonl` 只支持离线 `--video` 模式。

截图必须保存在后端证据根目录内才能通过界面读取：默认路径是 `backend/data/evidence`，如果自定义 `--evidence-dir`，应放在该目录下，例如 `backend/data/evidence/camera-1`。

## 5. 验证结果

本次实际运行结果：

| 验证 | 结果 |
|---|---|
| 规则、流式跟踪与工作进程配置单元测试 | **28 项通过**（原规则 7 项 + 流式冷却 6 项 + 工作进程参数/档案解析/令牌 15 项） |
| 后端接口测试 | **26 项通过**（含幂等键、档案管理、权限、摄像头启停、实时画面、真实语音确认、检测会话和 Webhook 通知测试） |
| 流式处理 `fall-01`（模拟流，不调用接口） | 54 个采样帧，4.50 秒触发 1 次报警，保存 320×240 截图 |
| 流式模式 + 真实后端 | 报警后创建事件 id=1，状态 `AWAITING_RESPONSE`，截图接口返回 200 / `image/jpeg` |
| 幂等接口 | 同一个幂等键提交两次返回同一事件 id，事件总数不增加 |
| 冷却行为（把 `fall-01` 拼接三遍，冷却 10 秒） | 160 个采样帧；4.50 秒报警，9.80 秒识别到跌倒但被冷却抑制，15.10 秒冷却结束后再次报警，共 2 次 |
| 按摄像头档案运行（只传 `--camera-id 1` 和管理员登录信息） | 自动读取所属老人 1 和模拟流视频源；观察到状态 `OFFLINE → ONLINE → OFFLINE`；160 个采样帧、1 次报警、创建事件 1（`elder_id=1, camera_id=1`） |
| 摄像头档案异常 | `--elder-id 2` 与档案所属老人 1 不一致时拒绝启动；摄像头状态为 `DISABLED` 时拒绝启动 |
| 检测会话心跳（摄像头档案模式） | 观察 `OFFLINE → ONLINE → OFFLINE`、会话 `RUNNING → STOPPED`，运行期间多次心跳；无心跳会话约 5 秒后被标记 `FAILED` 并恢复摄像头离线 |
| Webhook 告警通知 | 本地接收器收到 `ALERT_CREATED` 和 `ALERT_ESCALATED` 两条 JSON，管理员查询通知状态均为 `SENT` |
| 本机 Integrated Camera 实测 | `--duration-seconds 20`、`--crop full`；20.8 秒处理 101 个采样帧、101 帧检出人体、平均推理 16.6 ms/帧、0 次报警、10 次心跳；摄像头和会话状态切换正常 |
| 前端启停接口真实联调 | 临时端口 8024：`start` 返回 `STARTING`，真实工作进程登记会话并进入 `RUNNING/ONLINE`；`stop` 后 `STOPPED/OFFLINE`，会话 `STOPPED`，无残留进程 |

验证使用临时 SQLite 数据库，验证后临时服务已停止；默认演示数据库只用于初始化账号和老人档案，没有加入验证事件。

## 6. 当前限制（答辩/论文中要如实说明）

1. **真实设备验证仍不完整**：已用本机 Integrated Camera（640×480，DirectShow）完成 20.8 秒采集/推理/会话实测，但没有验证真实跌倒动作、RTSP/网络摄像头、断线重连、不同光照和遮挡场景；真实设备原始采集约 14.7 fps，默认 stride=3 时有效采样约 4.9 次/秒，低于离线规则评估的约 10 次/秒。详见 [真实摄像头短时实测记录](real-camera-test.md)。
2. **冷却状态未持久化**：工作进程重启后冷却计时清零；重复运行同一视频会重新创建事件。后端只对相同幂等键去重，不提供全局按摄像头/老人的时间窗去重。
3. **流式判定是反复重算小窗口**：15 秒缓冲约 150 条采样记录，每个采样帧重新运行规则；在 RTX 4060 Laptop 上推理仍是主要耗时，但没有做长期运行和内存/延迟基准测试。
4. **仍使用离线规则参数**：规则参数来自 UR Fall 探索性评估，没有对实时摄像头、不同视角、光照和遮挡重新调参或评估。
5. **单摄像头单进程**：一个工作进程对应一个视频源和一个老人；已能按摄像头档案自动解析所属老人和视频源，并通过检测会话心跳和超时恢复同步状态，目前可由后端页面分别启停多个工作进程，但没有资源调度、自动重启和统一异常恢复，异常退出后要等待心跳超时才恢复离线。
6. **截图是当前帧**：保存的是裁剪后的 RGB 原图，未绘制目标框/关键点，也未保存报警前后视频片段。
7. **凭据管理仍是原型**：手动示例仍通过命令行传入账号密码；前端启停由后端签发 JWT 并通过子进程环境变量传入（默认 24 小时有效），正式部署应改用最小权限服务账号、令牌续期、密钥管理并启用 HTTPS。详见 [前端控制摄像头检测的启动与停止](frontend-camera-control.md)。
8. **语音确认是本机固定短语原型**：后端启动后新建的跌倒事件会自动触发 Windows 中文语音询问和固定短语识别，管理员也可手动重试；但语音设备必须是运行后端的电脑，自动任务只处理启动后新建的事件，不支持自由对话或远程老人设备外呼；真实麦克风路径未做自动化验证。详见 [实时摄像头画面与本机语音确认](live-preview-and-voice.md)。
