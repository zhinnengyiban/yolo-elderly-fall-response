# 后端服务（告警处置闭环原型）

当前实现登录鉴权、本地单页界面，以及事件、语音确认、告警、工单和复核的 SQLite + FastAPI 原型。

## 环境

后端依赖安装在项目 `.venv`：

```powershell
uv pip install --python .venv\Scripts\python.exe `
  --default-index https://mirrors.aliyun.com/pypi/simple/ `
  fastapi sqlalchemy pytest httpx uvicorn
```

登录认证还需要 PyJWT：

```powershell
uv pip install --python .venv\Scripts\python.exe `
  --default-index https://mirrors.aliyun.com/pypi/simple/ PyJWT
```

## 准备演示数据

在项目根目录执行：

```powershell
.venv\Scripts\python.exe scripts\seed_backend_demo.py
```

输出会列出账号、老人、监护关系和摄像头点位的 ID；登录后由令牌识别操作人，创建事件时使用 `elder_id`。
演示账号：`admin1/admin123`、`family1/family123`、`family2/family123`、`community1/community123`。

## 启动接口

```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010
```

打开接口文档：http://127.0.0.1:8010/docs
健康检查：http://127.0.0.1:8010/health
本地操作界面：http://127.0.0.1:8010/

管理员登录后可在顶部“档案管理”页的“摄像头与监护”和“账号与老人”两个子页维护摄像头、监护关系、账号、老人档案和紧急联系人；家属和社区账号不显示该页。

“摄像头与监护”列表中的“启动检测 / 停止检测”会由后端管理检测工作进程，不需要在终端手动运行；列表顶部会显示该进程上传并叠加检测框/关键点的实时画面。事件创建后，后台会用本机 Windows 中文语音自动询问、采集麦克风并提交回答，管理员也可在事件详情点击“开始语音确认”重试。这些功能需要重启后端才能加载；如果后端改用非 8010 端口，启动前先设置 `FALL_DETECTION_API_URL`。详见 [前端控制摄像头检测的启动与停止](../docs/frontend-camera-control.md) 和 [实时摄像头画面与本机语音确认](../docs/live-preview-and-voice.md)。

> 当前已有登录、JWT 角色鉴权、家属按监护关系的数据范围和基础账号/老人/联系人接口，但仍只适合本机演示；正式部署必须设置 `FALL_JWT_SECRET` 并启用 HTTPS。社区辖区范围、登录安全增强和真实通知渠道尚未实现。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest backend\tests -q
```

## 核心闭环

先调用 `POST /api/v1/auth/login` 获取令牌；除健康检查和登录外，下面的请求都要带 `Authorization: Bearer <token>`。

```text
POST /api/v1/events                     创建疑似事件，进入 AWAITING_RESPONSE
POST /api/v1/events/{id}/voice-response 报平安→DOWNGRADED；主动呼救/超时→ALARMING + 告警
POST /api/v1/events/{id}/voice-confirm  播报中文询问、识别麦克风短语并提交帮助/报平安
POST /api/v1/alerts/{id}/acknowledge    接警并自动生成 PENDING 工单
POST /api/v1/work-orders/{id}/accept    接单
POST /api/v1/work-orders/{id}/arrive    到场
POST /api/v1/work-orders/{id}/start     开始处置
POST /api/v1/work-orders/{id}/complete  完成处置，事件/告警自动关闭
POST /api/v1/events/{id}/review         人工复核 TRUE_FALL/FALSE_ALARM
GET  /api/v1/dashboard/summary          统计看板
GET  /api/v1/updates/version            事件页轻量版本摘要（供前端快速告警）
```

`POST /api/v1/events` 可带可选的 `idempotency_key`（最长 128 字符）：相同键重复提交返回同一事件，用于检测端网络重试去重。

## 摄像头与数据范围

```text
GET    /api/v1/cameras                         按可访问老人列出摄像头
POST   /api/v1/cameras                         管理员新建摄像头点位
PATCH  /api/v1/cameras/{id}                    管理员修改摄像头
POST   /api/v1/cameras/{id}/detection/start    管理员启动摄像头检测（后端子进程）
POST   /api/v1/cameras/{id}/detection/stop     管理员停止摄像头检测
GET    /api/v1/cameras/{id}/preview-frame      管理员读取实时摄像头画面（JPEG）
POST   /api/v1/cameras/{id}/preview-frame      检测工作进程上传最新画面帧
GET    /api/v1/users                           管理员查看账号列表
GET    /api/v1/elders/{id}/guardians           管理员查看监护关系
POST   /api/v1/elders/{id}/guardians           管理员新增或更新监护关系
DELETE /api/v1/elders/{id}/guardians/{user_id} 管理员移除监护关系
```

家属账号只能访问 `elder_guardians` 中绑定的老人数据；事件、截图、告警接警、工单、复核和看板都会按该范围过滤。摄像头 `stream_url` 只对管理员返回。详见 [摄像头点位、监护关系与数据级权限](../docs/cameras-and-permissions.md)。

账号、老人和紧急联系人的基础管理接口（均仅 ADMIN）：

```text
POST   /api/v1/users                            创建账号
PATCH  /api/v1/users/{id}                       修改显示名称、角色、电话、密码、启用状态
POST   /api/v1/elders                           创建老人档案
PATCH  /api/v1/elders/{id}                      修改老人档案或停用
GET    /api/v1/elders/{id}/contacts             查看联系人
POST   /api/v1/elders/{id}/contacts             新增联系人
PATCH  /api/v1/contacts/{id}                    修改联系人、优先级或停用
```

新创建的 FAMILY 账号需要管理员通过监护关系绑定老人后才能访问数据；联系人目前只保存配置。详见 [账号、老人档案与紧急联系人管理](../docs/profile-management.md)。

检测会话接口（仅 ADMIN，供流式工作进程调用）：

```text
GET  /api/v1/detection-sessions                    查看检测会话
POST /api/v1/detection-sessions                    登记会话并令摄像头在线
POST /api/v1/detection-sessions/{id}/heartbeat     更新心跳与帧率/推理耗时
POST /api/v1/detection-sessions/{id}/stop          以 STOPPED/FAILED 结束会话
```

工作进程正常退出时结束会话；进程被强制终止后，后台调度器会把心跳超时的会话标记为 `FAILED` 并恢复摄像头离线。详见 [检测会话、心跳与异常状态恢复](../docs/detection-sessions.md)。

Webhook 告警通知：

```text
GET /api/v1/notifications             管理员查看通知发件箱，可按状态过滤
```

在启动后端前设置 `FALL_NOTIFY_WEBHOOK_URL` 后，告警创建和升级会写入发件箱并由调度器投递；失败按退避重试。可先运行 `scripts/local_webhook_receiver.py --port 8765` 作为本地接收器。详见 [本地 Webhook 告警通知](../docs/webhook-notifications.md)。

服务启动后会在进程内运行后台调度器：超过语音确认截止时间仍无应答时自动标记 `NO_RESPONSE` 并生成家属告警，家属超过接警时间仍未接警时自动升级社区。调度间隔和超时时间可用环境变量调整：

```powershell
$env:FALL_VOICE_TIMEOUT_SECONDS = "15"       # 语音确认等待秒数
$env:FALL_FAMILY_ACK_TIMEOUT_SECONDS = "60"  # 家属接警超时秒数
$env:FALL_SESSION_HEARTBEAT_TIMEOUT_SECONDS = "30"  # 检测会话心跳超时秒数
$env:FALL_NOTIFY_WEBHOOK_URL = "http://127.0.0.1:8765/hook"  # Webhook 地址，留空关闭
$env:FALL_NOTIFY_MAX_ATTEMPTS = "3"          # Webhook 最大投递次数
$env:FALL_SCHEDULER_INTERVAL_SECONDS = "2"   # 扫描间隔秒数
$env:FALL_SCHEDULER_ENABLED = "1"            # 设为 0 可关闭
$env:FALL_VOICE_CONFIRMATION_DEADLINE_SECONDS = "30"  # 语音对话后的新窗口（不缩短原截止时间）
$env:FALL_AUTO_VOICE_ENABLED = "1"           # 事件创建后自动语音询问；设为 0 关闭
$env:FALL_AUTO_VOICE_POLL_SECONDS = "0.25"   # 自动语音任务扫描间隔
$env:FALL_DETECTION_PREVIEW_ENABLED = "1"     # 设为 0 关闭实时画面
$env:FALL_DETECTION_PREVIEW_INTERVAL_SECONDS = "0.2"  # 实时画面上传间隔
$env:FALL_DETECTION_PREVIEW_TTL_SECONDS = "5" # 画面过期秒数
```

`POST /api/v1/alerts/escalate-overdue` 仍保留为管理员手动触发扫描的接口。

视频检测工作进程在项目根目录运行：

```powershell
.venv\Scripts\python.exe scripts\detection_worker.py `
  --video ..\ODPlatform\data\raw\urfall\fall-01-cam0.mp4 `
  --elder-id 1 --camera-id 1 --api-url http://127.0.0.1:8010 `
  --api-username admin1 --api-password admin123
```

流式检测可按摄像头档案自动解析所属老人和视频源，并通过检测会话心跳同步在线状态：

```powershell
.venv\Scripts\python.exe scripts\detection_worker.py `
  --camera-id 1 --crop full --api-url http://127.0.0.1:8010 `
  --api-username admin1 --api-password admin123
```

详见 [检测工作进程与后端事件联动](../docs/detection-worker.md)。
流式摄像头/RTSP 检测、冷却和幂等说明见 [实时摄像头/RTSP 流检测与事件去重](../docs/realtime-stream.md)。
本机 Integrated Camera 的短时实测结果见 [真实摄像头短时实测记录](../docs/real-camera-test.md)。
界面与鉴权说明见 [本地操作界面与登录鉴权](../docs/local-ui-auth.md)。
实时画面和真实语音确认见 [实时摄像头画面与本机语音确认](../docs/live-preview-and-voice.md)。
