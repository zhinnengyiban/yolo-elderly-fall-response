# 检测工作进程：离线视频与后端事件联动

## 1. 作用

[detection_worker.py](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/scripts/detection_worker.py>) 把“视频检测 → 跌倒规则 → 证据截图 → 后端事件”串起来。支持三种运行方式：

- `--video`：离线视频文件，整段读取后分析；本文默认介绍该模式；
- `--stream-source`：摄像头、RTSP/HTTP 流或本地视频模拟流，持续处理并带冷却和幂等；见 [实时摄像头/RTSP 流检测与事件去重](realtime-stream.md)。
- `--camera-id` + `--api-url`（流式模式）：从后端摄像头档案自动读取所属老人和视频源，并通过检测会话心跳同步摄像头在线状态。
- 管理员也可以在本地页面“档案管理 → 摄像头与监护”中点击“启动检测 / 停止检测”，由后端在后台启动/停止本文件对应的工作进程；详见 [前端控制摄像头检测的启动与停止](frontend-camera-control.md)。

```text
视频文件
  → 右侧 RGB 裁剪
  → YOLO-Pose 逐帧检测（每 3 帧取 1 帧，约 10fps）
  → fall_rule 多目标跟踪 + 多帧规则
  → 触发报警后保存报警时刻截图
  → 调用 POST /api/v1/events 创建事件（AWAITING_RESPONSE）
```

规则参数与离线评估保持一致：姿态置信度 0.15、头部骤降 0.30、触发横向比 1.20、持续 0.8 秒、记忆窗口 0.4 秒。

## 2. 使用方式

先启动后端并准备演示数据：

```powershell
.venv\Scripts\python.exe scripts\seed_backend_demo.py
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010
```

另一个终端执行：

```powershell
.venv\Scripts\python.exe scripts\detection_worker.py `
  --video ..\ODPlatform\data\raw\urfall\fall-01-cam0.mp4 `
  --elder-id 1 --camera-id 1 `
  --api-url http://127.0.0.1:8010 `
  --api-username admin1 --api-password admin123
```

按摄像头档案运行（流式模式推荐，命令中不再重复填写老人和流地址）：

```powershell
.venv\Scripts\python.exe scripts\detection_worker.py `
  --camera-id 1 --crop full `
  --api-url http://127.0.0.1:8010 `
  --api-username admin1 --api-password admin123
```

流式模式下同时提供 `--camera-id` 和 `--api-url` 时，工作进程会登录后端读取摄像头档案：

- 所属 `elder_id` 由摄像头档案提供；如果同时传入 `--elder-id` 且与档案不一致，进程拒绝启动；
- 档案中 `stream_url` 作为视频源；如果显式传入 `--stream-source`，命令行视频源优先，方便本地调试；
- 停用（`DISABLED`）或未配置视频源的摄像头档案会拒绝启动；
- 打开视频源后登记检测会话（状态 `RUNNING`，摄像头变为 `ONLINE`），按 `--heartbeat-interval-seconds` 周期发送心跳；
- 流结束或收到中断时以 `STOPPED` 结束会话并恢复摄像头离线，未捕获异常时以 `FAILED` 结束并上报错误；
- 如果同一摄像头还有其他活动会话，停止当前会话不会把摄像头误下线；心跳超时由后端调度器恢复。

没有提供 `--api-url` 时，`--camera-id` 只作为事件关联元数据，此时仍必须显式提供 `--elder-id` 和 `--stream-source`。旧的离线命令和显式流式命令保持兼容。

后端前端控制模式会通过环境变量 `FALL_DETECTION_API_TOKEN` 传入工作进程 JWT，用它代替管理员账号密码；通过 `FALL_DETECTION_STOP_FILE` 传入停止标记文件，工作进程检测到文件后优雅退出并以 `STOPPED` 结束会话。手动运行时仍可使用 `--api-username/--api-password`，环境变量方式主要供后端子进程使用。

页面启动的后端检测进程还会设置 `FALL_DETECTION_PREVIEW_ENABLED=1` 和 `FALL_DETECTION_PREVIEW_INTERVAL_SECONDS`，工作进程按间隔把最新摄像头画面压缩为 JPEG 上传到 `POST /api/v1/cameras/{id}/preview-frame`，管理员页面再从 `GET /api/v1/cameras/{id}/preview-frame` 读取。画面只保存在后端内存中并定期过期，不写入磁盘；详见 [实时摄像头画面与本机语音确认](live-preview-and-voice.md)。

可用参数：

| 参数 | 说明 |
|---|---|
| `--video` | 离线输入视频文件（整段分析） |
| `--stream-source` | 流式输入：摄像头编号、RTSP/HTTP 地址或本地视频（与 `--video` 二选一）；用摄像头档案时可省略 |
| `--elder-id` | 事件关联的老人档案 ID；离线必填，流式可由摄像头档案解析 |
| `--camera-id` | 摄像头档案 ID；流式模式有 `--api-url` 时解析所属老人/视频源并同步在线状态 |
| `--weights` | YOLO-Pose 权重，默认 `models/pretrained/yolo11n-pose.pt` |
| `--stride` | 每多少帧处理一次，默认 3 |
| `--conf` | 姿态检测置信度，默认 0.15 |
| `--crop` | `right-half`（UR Fall 默认）或 `full` |
| `--api-url` | 后端地址；不提供时只检测，不创建事件 |
| `--cooldown-seconds` | 流式模式报警后的冷却秒数，默认 60 |
| `--reconnect-seconds` | 流式实时源读取失败后的重连间隔，默认 3 |
| `--heartbeat-interval-seconds` | 检测会话心跳间隔，默认 10 秒；应小于后端心跳超时（默认 30 秒） |
| `--duration-seconds` | 流式模式运行指定秒数后正常结束；用于真实摄像头短时测试和演示 |
| `--evidence-dir` | 报警截图目录，默认 `backend/data/evidence` |
| `--save-jsonl` | 可选：仅离线模式保存本次逐帧姿态 JSONL |
| `--no-snapshot` | 不保存报警截图 |

## 3. 验证结果

对 `fall-01-cam0.mp4` 实际运行：

- 处理 54 个采样帧，跟踪 2 条轨迹；
- 在视频内 **4.50 秒** 触发跌倒报警，轨迹 0；
- 保存 320×240 报警截图；
- 调用真实后端 `POST /api/v1/events` 成功，创建事件 id=1，初始状态 `AWAITING_RESPONSE`。

随后通过真实 HTTP 完成处置闭环：

```text
事件 AWAITING_RESPONSE
  → 语音 HELP → ALARMING，告警 NOTIFIED
  → 家属接警 → ACKNOWLEDGED，自动生成 PENDING 工单
  → 接单/到场/开始处置/完成
  → 事件 CLOSED、告警 CLOSED、工单 COMPLETED
```

验证使用临时 SQLite 数据库，验证后临时服务已停止；本地默认演示数据库未被该集成测试污染。

按摄像头档案运行的真实后端验证：

- 将摄像头 1 的 `stream_url` 指向 `fall-01` 三遍拼接的模拟流，命令只传 `--camera-id 1` 和管理员登录信息；
- 工作进程读取到所属老人 1 和档案视频源，状态从 `OFFLINE` 变为 `ONLINE`，结束后回到 `OFFLINE`；
- 生成 160 个采样帧，4.50 秒触发 1 次报警，冷却期内抑制另外两次循环报警，最终创建事件 1，`elder_id=1`、`camera_id=1`；
- 传入与档案不一致的 `--elder-id 2` 返回错误并拒绝启动；将摄像头 2 设为 `DISABLED` 后也拒绝启动。
- 本次使用检测会话后，运行中观察到状态 `OFFLINE → ONLINE → OFFLINE` 和会话 `RUNNING → STOPPED`，记录到 5 次心跳；事件关联 `session_id=1`；无心跳会话约 5 秒后被恢复为 `FAILED`。
- 本机 **Integrated Camera** 真实摄像头短时实测：20.8 秒内处理 101 个采样帧，101 帧检出人体，0 次报警，平均推理 16.6 ms/帧；观察到摄像头 `OFFLINE → ONLINE → OFFLINE`、会话 `RUNNING → STOPPED`、10 次心跳；测试未保存截图或录像。详见 [真实摄像头短时实测记录](real-camera-test.md)。
- 前端启停接口真实联调：工作进程使用后端签发的 `FALL_DETECTION_API_TOKEN` 完成档案读取、会话登记和心跳；点击停止后收到 `FALL_DETECTION_STOP_FILE` 停止标记，按 `STOPPED` 结束会话并退出，无残留工作进程。详见 [前端控制摄像头检测的启动与停止](frontend-camera-control.md)。
- 实时画面真实联调：公开 UR Fall 测试视频作为摄像头源时，工作进程进入 `RUNNING/ONLINE` 后上传带检测标注的 JPEG 帧，管理员接口读取到 320×240 画面并绘制检测框/关键点；停止检测后画面接口返回 404。详见 [实时摄像头画面与本机语音确认](live-preview-and-voice.md)。

## 4. 当前限制

1. 离线模式重复运行同一段视频会再次创建事件；每次运行只对本次报警的 HTTP 重试使用幂等键，没有跨运行去重。流式模式的冷却和幂等见 [实时流检测文档](realtime-stream.md)。
2. 流式模式已用本地视频模拟流和本机 Integrated Camera 实测，但**尚未用 RTSP/网络摄像头实测，也未验证真实跌倒动作的检出率/误报率**；工作进程重启后冷却计时也会清零。
3. 报警截图保存的是裁剪后的 RGB 原图，未绘制目标框/关键点；页面实时预览已使用 `result.plot()` 绘制检测框/关键点，但证据截图尚未叠加标注，也没有保存前后短视频。
4. `detected_at` 使用创建事件时的当前时间；事件在视频内的报警时刻只用于日志输出，尚未保存到数据库字段（`still_duration_ms` 目前固定为 800）。
5. 实时语音确认已由后端事件流程接入：后端启动后新建的事件会自动触发本机 Windows 中文语音询问和固定短语识别，管理员也可手动重试；工作进程本身不负责语音交互，也不支持远程老人设备外呼；详见 [实时摄像头画面与本机语音确认](live-preview-and-voice.md)。
6. 工作进程支持管理员账号密码登录，也支持后端通过环境变量传入管理员签发的 JWT；正式部署应改为最小权限专用系统账号、令牌续期、HTTPS 或独立内部微服务身份，不要长期共用管理员账号。
7. 摄像头状态通过检测会话心跳维护，异常退出后要等待心跳超时（默认 30 秒）才会恢复离线；页面支持后端管理的启停，但仍没有检测会话历史列表、长期指标历史、自动重启和多摄像头统一编排。

## 5. 下一步

1. 继续用 RTSP/网络摄像头和受控真实跌倒场景验证流式模式，并记录长期运行的延迟、内存和重连表现；
2. 设计跨进程的冷却状态持久化和多摄像头调度；
3. 保存报警前后视频片段，并在截图中绘制目标框/关键点；
4. 完善语音交互（自动触发、更多中文短语或自由对话）并接入短信、微信或电话通知；
5. 为检测会话和通知记录增加管理页面，并评估工作进程自动重启。
