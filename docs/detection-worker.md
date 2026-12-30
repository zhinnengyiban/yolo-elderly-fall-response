# 检测工作进程：离线视频与后端事件联动

## 1. 作用

[detection_worker.py](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/scripts/detection_worker.py>) 把“视频检测 → 跌倒规则 → 证据截图 → 后端事件”串起来。支持两种输入：

- `--video`：离线视频文件，整段读取后分析；本文默认介绍该模式；
- `--stream-source`：摄像头、RTSP/HTTP 流或本地视频模拟流，持续处理并带冷却和幂等；见 [实时摄像头/RTSP 流检测与事件去重](realtime-stream.md)。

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

可用参数：

| 参数 | 说明 |
|---|---|
| `--video` | 离线输入视频文件（整段分析） |
| `--stream-source` | 流式输入：摄像头编号、RTSP/HTTP 地址或本地视频（与 `--video` 二选一） |
| `--elder-id` | 事件关联的老人档案 ID |
| `--camera-id` | 摄像头 ID（可选） |
| `--weights` | YOLO-Pose 权重，默认 `models/pretrained/yolo11n-pose.pt` |
| `--stride` | 每多少帧处理一次，默认 3 |
| `--conf` | 姿态检测置信度，默认 0.15 |
| `--crop` | `right-half`（UR Fall 默认）或 `full` |
| `--api-url` | 后端地址；不提供时只检测，不创建事件 |
| `--cooldown-seconds` | 流式模式报警后的冷却秒数，默认 60 |
| `--reconnect-seconds` | 流式实时源读取失败后的重连间隔，默认 3 |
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

## 4. 当前限制

1. 离线模式重复运行同一段视频会再次创建事件；每次运行只对本次报警的 HTTP 重试使用幂等键，没有跨运行去重。流式模式的冷却和幂等见 [实时流检测文档](realtime-stream.md)。
2. 流式模式已实现，但目前只用本地视频模拟流验证，**尚未用真实摄像头或 RTSP 设备验证**；工作进程重启后冷却计时也会清零。
3. 报警截图保存的是裁剪后的 RGB 原图，未绘制目标框/关键点；后续可以让界面显示标注图或保存前后短视频。
4. `detected_at` 使用创建事件时的当前时间；事件在视频内的报警时刻只用于日志输出，尚未保存到数据库字段（`still_duration_ms` 目前固定为 800）。
5. 当前没有实时语音询问，事件创建后仍需由前端/设备提交 `voice-response`。
6. 工作进程使用管理员账号登录后调用接口；正式部署应使用专用系统账号并通过环境变量提供凭据，同时启用 HTTPS。

## 5. 下一步

1. 用真实摄像头/RTSP 设备验证流式模式，并记录长期运行的延迟、内存和重连表现；
2. 设计跨进程的冷却状态持久化和摄像头-老人绑定；
3. 保存报警前后视频片段，并在截图中绘制目标框/关键点；
4. 接入真实语音询问/识别和短信、微信或电话通知；
5. 让工作进程读取摄像头点位档案，并实现摄像头、监护关系和联系人管理界面。
