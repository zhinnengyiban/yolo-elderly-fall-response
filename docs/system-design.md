# 系统架构与模块接口设计

> 说明（2026-12-29）：本文是初步架构草案。项目按课程提供的 **ODPlatform** 底座调整，底座与自研部分的边界以 [ODPlatform 对接说明](odplatform-alignment.md) 为准。当前提供的底座只包含数据模块（D0～D2），训练、推理和桌面/Web 模块不在压缩包内，不能当作已有能力。

## 1. 设计原则

系统采用“单体业务后端 + 独立检测工作进程 + 前端页面”的结构。视频推理与业务接口分开运行，避免检测任务阻塞告警、工单等接口；但不拆分微服务，降低毕业设计的部署和调试成本。

第一版默认单人、单摄像头，优先本地运行。视频文件、实时摄像头使用同一套检测流程，数据库只保存业务和事件信息，图片及视频证据保存在受控文件目录中。

## 2. 技术选型

| 部分 | 选型 | 用途 |
|---|---|---|
| 检测框架 | Ultralytics YOLO-Pose | 人体框、姿态关键点及置信度检测 |
| 视频处理 | OpenCV | 视频文件/摄像头读取、画面绘制、事件片段保存 |
| 跌倒判定 | Python 多帧规则与状态机 | 躯干倾角、头部高度变化、倒地静止时长及误报抑制 |
| 业务后端 | Python 3.11+、FastAPI、Pydantic | 档案、事件、告警、复核、工单和统计接口 |
| 数据访问 | SQLAlchemy | 统一数据库访问和事务处理 |
| 数据库 | SQLite（第一版），保留迁移 MySQL 的可能 | 保存业务数据；启用 WAL 和外键约束 |
| 前端 | Vue 3、TypeScript、Element Plus | 实时监控、档案、事件、工单及统计页面 |
| 实时消息 | MJPEG + WebSocket | MJPEG 展示视频，WebSocket 推送检测状态和告警 |
| 身份认证 | JWT + Bcrypt | 登录认证和密码安全存储 |
| 测试 | Pytest、Vue 测试工具及场景测试脚本 | 接口、规则和业务状态测试 |

## 3. 总体架构

```mermaid
flowchart LR
    subgraph Input[视频来源]
        V1[视频文件]
        V2[本地摄像头]
    end

    subgraph Detection[检测工作进程]
        Reader[视频读取]
        Pose[YOLO-Pose 姿态估计]
        Judge[多帧跌倒判定]
        Reader --> Pose --> Judge
    end

    subgraph Backend[FastAPI 业务后端]
        Event[事件服务]
        Voice[语音确认服务]
        Alert[告警服务]
        Order[工单服务]
        Archive[档案与权限服务]
        Review[复核与统计服务]
    end

    subgraph Data[数据与文件]
        DB[(SQLite 数据库)]
        Files[受控事件图片及视频目录]
    end

    subgraph UI[Vue 3 前端]
        Monitor[实时监控]
        AlarmUI[告警与工单]
        Stats[回放与统计]
        Admin[档案管理]
    end

    Input --> Reader
    Judge -->|疑似跌倒证据| Event
    Event --> Voice --> Alert --> Order
    Event --> Files
    Event --> DB
    Voice --> DB
    Alert --> DB
    Order --> DB
    Review --> DB
    Backend -->|REST / WebSocket| UI
    Reader -->|MJPEG| Monitor
```

## 4. 模块职责与边界

| 模块 | 主要职责 | 不负责的职责 |
|---|---|---|
| 视频接入 | 打开、暂停和关闭视频源，读取帧，报告断流 | 不直接判断跌倒，不操作工单 |
| 姿态估计 | 输出人体框、关键点、置信度和时间戳 | 不保存告警，不决定通知对象 |
| 目标跟踪 | 为同一人体分配连续 track_id，处理短时遮挡 | 第一版不处理跨摄像头身份 |
| 跌倒判定 | 根据连续姿态生成疑似跌倒证据 | 不直接发送通知或修改数据库 |
| 事件服务 | 创建事件、保存证据、管理事件生命周期 | 不执行模型推理 |
| 语音确认 | 发起询问，接收报平安、呼救、无应答和手动取消 | 不修改原始模型结果 |
| 告警服务 | 告警分级、接收、超时升级、通知记录 | 不修改姿态和检测阈值 |
| 工单服务 | 接单、到场、处置、完成和取消，保存状态历史 | 不直接删除事件 |
| 复核统计 | 保存人工复核，计算事件数、误报数和响应时长 | 不覆盖原始模型判断 |
| 档案权限 | 老人、联系人、摄像头、用户和角色权限 | 不处理模型推理；实时预览只保留内存中的最新帧且不落盘 |

## 5. 核心数据结构

```text
PoseResult
- frame_id: int
- timestamp: datetime
- track_id: int
- person_box: [x1, y1, x2, y2]
- keypoints: [{name, x, y, confidence}]
- inference_ms: float

FallEvidence
- track_id: int
- detected_at: datetime
- torso_angle: float
- head_drop_ratio: float
- still_duration_ms: int
- model_confidence: float
- snapshot_path: string | null
- clip_path: string | null
- rule_version: string

VoiceResponse
- response_type: SAFE | HELP | NO_RESPONSE | MANUAL_CANCEL
- responded_at: datetime | null
- transcript: string | null
```

原始 `PoseResult`、`FallEvidence` 与人工复核结果必须分开保存，人工复核不能反向修改原始置信度和规则参数记录。

## 6. 内部模块接口

| 接口 | 输入 | 输出 | 说明 |
|---|---|---|---|
| `PoseEstimator.infer()` | 视频帧、frame_id、时间戳 | `PoseResult[]` | 完成人体和关键点推理 |
| `FallJudge.update()` | track_id、连续 `PoseResult` | `FallEvidence | null` | 满足多帧条件时生成疑似事件 |
| `EventService.create_suspected()` | `FallEvidence`、camera_id | event_id | 保存事件及证据，进入语音确认 |
| `VoiceService.submit_response()` | event_id、`VoiceResponse` | 更新后的事件 | 报平安降级，呼救或无应答触发告警 |
| `AlertService.acknowledge()` | alert_id、user_id | 更新后的告警 | 记录家属或社区人员接警 |
| `OrderService.change_status()` | order_id、目标状态、操作人、备注 | 工单及状态日志 | 按状态机执行，不允许非法跳转 |
| `ReviewService.review()` | event_id、TRUE_FALL/FALSE_ALARM、备注 | 复核记录 | 保存人工判断并用于统计 |

## 7. 事件、告警和工单状态

### 7.1 事件状态

```mermaid
stateDiagram-v2
    [*] --> SUSPECTED: 多帧规则触发
    SUSPECTED --> AWAITING_RESPONSE: 保存证据并语音询问
    AWAITING_RESPONSE --> DOWNGRADED: 报平安或手动取消
    AWAITING_RESPONSE --> ALARMING: 主动呼救或超时无应答
    ALARMING --> CLOSED: 关联工单完成
    DOWNGRADED --> CLOSED: 完成复核
```

人工复核字段单独使用 `TRUE_FALL` 或 `FALSE_ALARM`，不使用 `FALSE_ALARM` 替代上述事件状态。

### 7.2 告警状态

```text
PENDING（待通知）
  → NOTIFIED（已通知）
  → ACKNOWLEDGED（已接警）
  → CLOSED（已关闭）

NOTIFIED 超时 → ESCALATED（已升级）→ NOTIFIED（通知下一级）
误报或取消 → CANCELLED（已取消，必须填写原因）
```

### 7.3 工单状态

```text
PENDING → ACCEPTED → ARRIVED → IN_PROGRESS → COMPLETED
```

只有待接单或已接单状态允许取消，取消必须记录原因和操作人。所有状态变化追加日志，不直接删除历史。

## 8. REST API 设计

统一前缀为 `/api/v1`，需要登录的接口使用 `Authorization: Bearer <token>`。

| 模块 | 方法与路径 | 用途 |
|---|---|---|
| 认证 | `POST /auth/login` | 登录并获取 JWT |
| 认证 | `GET /auth/me` | 获取当前用户及角色 |
| 老人 | `GET/POST /elders` | 查询或新增老人档案 |
| 老人 | `GET/PATCH /elders/{id}` | 查看或修改老人档案 |
| 联系人 | `GET/POST /elders/{id}/contacts` | 查询或新增紧急联系人 |
| 摄像头 | `GET/POST /cameras` | 查询或登记摄像头 |
| 摄像头 | `PATCH /cameras/{id}` | 修改点位、区域或启停状态 |
| 检测 | `POST /detection/sessions` | 用视频文件或摄像头启动检测 |
| 检测 | `GET /detection/sessions/{id}` | 查询检测运行状态和帧率 |
| 检测 | `DELETE /detection/sessions/{id}` | 停止检测并释放资源 |
| 视频 | `GET /detection/sessions/{id}/stream.mjpeg` | 查看实时画面 |
| 事件 | `GET /events` | 按老人、时间、状态筛选事件 |
| 事件 | `GET /events/{id}` | 查看事件、证据、告警和工单详情 |
| 事件 | `POST /events/{id}/voice-response` | 提交报平安、呼救或无应答处理 |
| 事件 | `POST /events/{id}/review` | 新增人工复核记录 |
| 事件媒体 | `GET /events/{id}/media` | 经权限校验后读取图片或片段 |
| 告警 | `GET /alerts` | 查询告警列表 |
| 告警 | `POST /alerts/{id}/acknowledge` | 接警并记录时间 |
| 告警 | `POST /alerts/{id}/escalate` | 手动或自动升级告警 |
| 工单 | `GET /work-orders` | 查询工单列表 |
| 工单 | `POST /work-orders/{id}/accept` | 接单 |
| 工单 | `POST /work-orders/{id}/arrive` | 确认到场 |
| 工单 | `POST /work-orders/{id}/start` | 开始处置 |
| 工单 | `POST /work-orders/{id}/complete` | 完成处置并填写结果 |
| 工单 | `POST /work-orders/{id}/cancel` | 按规则取消工单 |
| 统计 | `GET /dashboard/summary` | 事件数、误报数、平均响应时长等 |
| 实时消息 | `GET /ws/events` | WebSocket 推送事件和告警变化 |

除登录接口外，老人数据、事件媒体和工单操作都需要角色及数据权限校验。创建、修改、接警、复核和工单状态变化必须记录服务端时间。

> 上表是设计目标接口；当前已实现的接口和差异以 [后端原型](backend-prototype.md) 为准。当前实时画面的实际接口是 `GET/POST /api/v1/cameras/{id}/preview-frame`，本机语音对话入口是 `POST /api/v1/events/{id}/voice-confirm`。

## 9. 典型接口示例

### 9.1 启动检测

```http
POST /api/v1/detection/sessions
Content-Type: application/json

{
  "camera_id": 1,
  "source_type": "VIDEO_FILE",
  "source_path": "D:/demo/fall-01.mp4"
}
```

```json
{
  "session_id": 18,
  "status": "STARTING",
  "stream_url": "/api/v1/detection/sessions/18/stream.mjpeg"
}
```

### 9.2 提交语音确认结果

```http
POST /api/v1/events/106/voice-response
Content-Type: application/json

{
  "response_type": "SAFE",
  "transcript": "我没事，刚才只是坐下了"
}
```

`SAFE` 和 `MANUAL_CANCEL` 使事件降级；`HELP` 或超时产生的 `NO_RESPONSE` 触发告警和工单。服务端负责判定，不信任前端传入的下一状态。

### 9.3 工单状态操作

```http
POST /api/v1/work-orders/35/complete
Content-Type: application/json

{
  "note": "已到场确认老人无明显外伤，家属陪同观察"
}
```

### 9.4 统一错误格式

```json
{
  "code": "INVALID_STATUS_TRANSITION",
  "message": "当前工单状态不能执行业务操作",
  "details": {
    "current": "PENDING",
    "requested": "COMPLETE"
  },
  "request_id": "req-20261229-0001"
}
```

## 10. 权限与数据安全

| 角色 | 主要权限 |
|---|---|
| ADMIN | 管理用户、老人、联系人、摄像头、规则和全部业务数据 |
| FAMILY | 查看关联老人和事件，接收告警，处理关联工单，提交复核 |
| COMMUNITY | 接收升级告警，处理被分配工单，查看必要事件信息 |

- 密码只保存哈希，不保存明文；
- 摄像头账号和流密码放在本地配置或环境变量中，不提交 Git；
- 事件媒体必须经过登录及关联关系校验，不使用公开静态目录直接暴露；
- 原始模型记录只追加，不允许通过人工复核修改；
- 真实视频、联系方式及密钥不得上传到公开仓库。

## 11. 推荐项目结构

```text
yolo-elderly-fall-response/
├── backend/
│   ├── app/
│   │   ├── api/              # REST 与 WebSocket 路由
│   │   ├── core/             # 配置、安全、日志
│   │   ├── models/           # SQLAlchemy 数据表
│   │   ├── schemas/          # Pydantic 请求与响应
│   │   ├── repositories/     # 数据访问
│   │   ├── services/         # 事件、告警、工单、复核
│   │   ├── detection/        # 视频、YOLO-Pose、跟踪、跌倒判定
│   │   └── main.py
│   └── tests/
├── frontend/
│   └── src/
│       ├── api/
│       ├── views/
│       ├── components/
│       └── stores/
├── configs/
│   └── settings.example.yaml
├── docs/
├── scripts/
├── storage/                  # 本地事件证据，不提交真实数据
└── README.md
```

## 12. 与六个功能模块的对应关系

| 需求模块 | 架构模块 | 主要数据表 | 主要接口 |
|---|---|---|---|
| 老人与家庭档案 | 档案权限 | users、elders、contacts、cameras | `/elders`、`/cameras`、`/auth` |
| 视频接入与姿态检测 | 视频接入、姿态估计、目标跟踪 | detection_sessions | `/detection/sessions`、MJPEG |
| 跌倒判定与误报抑制 | 多帧判定、事件服务 | fall_events、system_configs | `/events`、检测内部接口 |
| 语音确认与分级告警 | 语音确认、告警服务 | voice_confirmations、alerts、alert_logs | `/voice-response`、`/alerts` |
| 呼救联动与处置工单 | 工单服务 | work_orders、work_order_logs | `/work-orders` |
| 事件回放与统计看板 | 媒体、复核、统计服务 | event_reviews、fall_events | `/events/{id}/media`、`/review`、`/dashboard` |
