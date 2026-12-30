# 数据库设计

## 1. 设计说明

第一版使用 SQLite，开启外键约束和 WAL 模式，便于本地部署和备份。表结构不依赖 SQLite 独有语法，后续可迁移到 MySQL。

> 实现说明（当前原型）：已实现 `users`、`elders`、`fall_events`、`voice_confirmations`、`alerts`、`alert_logs`、`work_orders`、`work_order_logs`、`event_reviews`、检测端幂等表 `event_idempotency_keys`、`cameras`、`detection_sessions`、`elder_guardians`、`contacts` 和通知发件箱 `notification_outbox`；`system_configs` 仍未实现。`fall_events.camera_id`、`session_id` 在当前 SQLite 原型中仍是整数逻辑关联，没有建数据库外键。本文其余内容保留为完整设计目标。

总体约定：

- 主键统一使用自增整数 `id`；
- 时间字段统一使用 UTC 存储，前端按本地时区展示；
- 状态字段使用大写英文枚举字符串，不使用含义不明的数字；
- 业务表禁止物理删除，使用 `is_active` 或状态字段停用；
- 状态变化、告警通知、工单操作均单独留存日志，日志只追加不修改；
- 原始模型判断、语音确认、人工复核三类数据分开保存。

## 2. 实体关系

```mermaid
erDiagram
    USERS ||--o{ ELDER_GUARDIANS : "监护"
    ELDERS ||--o{ ELDER_GUARDIANS : "被监护"
    ELDERS ||--o{ CONTACTS : "拥有"
    ELDERS ||--o{ CAMERAS : "布置"
    CAMERAS ||--o{ DETECTION_SESSIONS : "启动"
    ELDERS ||--o{ FALL_EVENTS : "发生"
    CAMERAS ||--o{ FALL_EVENTS : "拍摄"
    FALL_EVENTS ||--o| VOICE_CONFIRMATIONS : "确认"
    FALL_EVENTS ||--o{ ALERTS : "触发"
    FALL_EVENTS ||--o| WORK_ORDERS : "关联"
    FALL_EVENTS ||--o{ EVENT_REVIEWS : "复核"
    ALERTS ||--o{ ALERT_LOGS : "通知记录"
    WORK_ORDERS ||--o{ WORK_ORDER_LOGS : "状态日志"
    USERS ||--o{ ALERTS : "接警"
    USERS ||--o{ WORK_ORDERS : "处理"
    FALL_EVENTS ||--o| EVENT_IDEMPOTENCY_KEYS : "幂等键"
```

## 3. 表结构

### 3.1 users 用户表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| username | TEXT | NOT NULL, UNIQUE | 登录名 |
| password_hash | TEXT | NOT NULL | 密码哈希（当前实现为 PBKDF2-HMAC-SHA256；早期设计曾使用 Bcrypt） |
| display_name | TEXT | NOT NULL | 显示名称 |
| role | TEXT | NOT NULL | ADMIN/FAMILY/COMMUNITY |
| phone | TEXT | NULL | 联系电话 |
| is_active | INTEGER | NOT NULL, DEFAULT 1 | 是否启用 |
| created_at | DATETIME | NOT NULL | 创建时间 |
| updated_at | DATETIME | NOT NULL | 更新时间 |

### 3.2 elders 老人档案表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| name | TEXT | NOT NULL | 姓名 |
| gender | TEXT | NULL | MALE/FEMALE/UNKNOWN |
| birth_date | DATE | NULL | 出生日期 |
| address | TEXT | NULL | 居住地址 |
| medical_notes | TEXT | NULL | 既往病史（敏感信息） |
| living_type | TEXT | NULL | ALONE/FAMILY/COMMUNITY |
| is_active | INTEGER | NOT NULL, DEFAULT 1 | 是否在管 |
| created_at | DATETIME | NOT NULL | 创建时间 |
| updated_at | DATETIME | NOT NULL | 更新时间 |

### 3.3 elder_guardians 监护关系表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| elder_id | INTEGER | NOT NULL, FK elders(id) | 老人 |
| user_id | INTEGER | NOT NULL, FK users(id) | 家属或监护人账号 |
| relation | TEXT | NULL | 关系，如儿子、女儿 |
| is_primary | INTEGER | NOT NULL, DEFAULT 0 | 是否第一联系人 |
| created_at | DATETIME | NOT NULL | 创建时间 |

唯一约束：`(elder_id, user_id)`，避免重复绑定。

### 3.4 contacts 紧急联系人表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| elder_id | INTEGER | NOT NULL, FK elders(id) | 所属老人 |
| name | TEXT | NOT NULL | 联系人姓名 |
| phone | TEXT | NOT NULL | 联系电话（敏感信息） |
| relation | TEXT | NULL | 与老人关系 |
| priority | INTEGER | NOT NULL, DEFAULT 1 | 通知顺序，数字越小越优先 |
| notify_channel | TEXT | NOT NULL, DEFAULT 'IN_APP' | IN_APP/SMS/PHONE |
| is_active | INTEGER | NOT NULL, DEFAULT 1 | 是否启用 |
| created_at | DATETIME | NOT NULL | 创建时间 |

### 3.5 cameras 摄像头表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| elder_id | INTEGER | NOT NULL, FK elders(id) | 所属老人 |
| name | TEXT | NOT NULL | 点位名称，如客厅 |
| room_type | TEXT | NULL | LIVING_ROOM/BEDROOM/OTHER |
| stream_url | TEXT | NULL | 视频源地址或设备索引 |
| privacy_masked | INTEGER | NOT NULL, DEFAULT 0 | 是否启用隐私遮挡 |
| risk_zones | TEXT | NULL | 易跌倒区域坐标，JSON 字符串 |
| status | TEXT | NOT NULL, DEFAULT 'OFFLINE' | ONLINE/OFFLINE/DISABLED |
| created_at | DATETIME | NOT NULL | 创建时间 |
| updated_at | DATETIME | NOT NULL | 更新时间 |

`stream_url` 如含账号密码，写入前需脱敏展示，禁止上传公开仓库。

### 3.6 detection_sessions 检测会话表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| camera_id | INTEGER | NOT NULL, FK cameras(id) | 摄像头 |
| source_type | TEXT | NOT NULL | VIDEO_FILE/CAMERA |
| source_path | TEXT | NULL | 视频文件路径 |
| status | TEXT | NOT NULL | STARTING/RUNNING/STOPPED/FAILED |
| fps | REAL | NULL | 最近统计帧率 |
| avg_inference_ms | REAL | NULL | 平均推理耗时 |
| started_at | DATETIME | NOT NULL | 启动时间 |
| heartbeat_at | DATETIME | NULL | 最近一次工作进程心跳时间 |
| stopped_at | DATETIME | NULL | 停止时间 |
| error_message | TEXT | NULL | 异常信息 |

### 3.7 fall_events 跌倒事件表

保存原始模型与规则结果，人工复核不写入本表。

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| elder_id | INTEGER | NOT NULL, FK elders(id) | 老人 |
| camera_id | INTEGER | NOT NULL, FK cameras(id) | 摄像头 |
| session_id | INTEGER | NULL, FK detection_sessions(id) | 检测会话 |
| status | TEXT | NOT NULL | SUSPECTED/AWAITING_RESPONSE/DOWNGRADED/ALARMING/CLOSED |
| detected_at | DATETIME | NOT NULL | 判定时间 |
| track_id | INTEGER | NULL | 跟踪编号 |
| torso_angle | REAL | NULL | 躯干倾角 |
| head_drop_ratio | REAL | NULL | 头部下降比例 |
| still_duration_ms | INTEGER | NULL | 倒地静止时长 |
| model_confidence | REAL | NULL | 模型及规则综合置信度 |
| rule_version | TEXT | NULL | 判定规则版本 |
| snapshot_path | TEXT | NULL | 事件截图相对路径 |
| clip_path | TEXT | NULL | 事件片段相对路径 |
| is_true_fall | INTEGER | NULL | 人工复核：1 真跌倒，0 误报，NULL 未复核 |
| created_at | DATETIME | NOT NULL | 创建时间 |
| updated_at | DATETIME | NOT NULL | 更新时间 |

索引建议：`(elder_id, detected_at)`、`(status, detected_at)`。

说明：`is_true_fall` 只是最新复核结果的缓存镜像，用于列表快速筛选；唯一数据来源是 `event_reviews`。新增复核记录时由服务端在同一事务内更新该字段，禁止前端直接写入。

### 3.8 voice_confirmations 语音确认表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| event_id | INTEGER | NOT NULL, UNIQUE, FK fall_events(id) | 对应事件 |
| asked_at | DATETIME | NOT NULL | 发起询问时间 |
| deadline_at | DATETIME | NOT NULL | 应答截止时间 |
| response_type | TEXT | NULL | SAFE/HELP/NO_RESPONSE/MANUAL_CANCEL |
| responded_at | DATETIME | NULL | 应答时间 |
| transcript | TEXT | NULL | 语音识别文本 |
| created_at | DATETIME | NOT NULL | 创建时间 |

一个事件只保留一条确认记录，重复提交按最新结果更新并写入业务日志。

### 3.9 alerts 告警表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| event_id | INTEGER | NOT NULL, FK fall_events(id) | 关联事件 |
| level | TEXT | NOT NULL | FAMILY/COMMUNITY |
| status | TEXT | NOT NULL | PENDING/NOTIFIED/ACKNOWLEDGED/ESCALATED/CLOSED/CANCELLED |
| notified_at | DATETIME | NULL | 首次通知时间 |
| acknowledged_at | DATETIME | NULL | 接警时间 |
| acknowledged_by | INTEGER | NULL, FK users(id) | 接警人 |
| escalated_at | DATETIME | NULL | 升级时间 |
| escalate_deadline | DATETIME | NULL | 计划升级时间 |
| closed_at | DATETIME | NULL | 关闭时间 |
| cancel_reason | TEXT | NULL | 取消原因，取消时必填 |
| created_at | DATETIME | NOT NULL | 创建时间 |
| updated_at | DATETIME | NOT NULL | 更新时间 |

索引建议：`(status, escalate_deadline)`，用于扫描超时升级。

### 3.10 alert_logs 告警通知日志表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| alert_id | INTEGER | NOT NULL, FK alerts(id) | 告警 |
| channel | TEXT | NOT NULL | IN_APP/SMS/PHONE/EMAIL |
| target | TEXT | NULL | 脱敏后的接收对象 |
| result | TEXT | NOT NULL | SENT/FAILED/SKIPPED |
| detail | TEXT | NULL | 失败原因或返回信息 |
| created_at | DATETIME | NOT NULL | 创建时间 |

### 3.11 work_orders 处置工单表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| order_no | TEXT | NOT NULL, UNIQUE | 业务单号 |
| event_id | INTEGER | NOT NULL, FK fall_events(id) | 关联事件 |
| elder_id | INTEGER | NOT NULL, FK elders(id) | 老人 |
| assignee_id | INTEGER | NULL, FK users(id) | 当前处理人 |
| status | TEXT | NOT NULL | PENDING/ACCEPTED/ARRIVED/IN_PROGRESS/COMPLETED/CANCELLED |
| accepted_at | DATETIME | NULL | 接单时间 |
| arrived_at | DATETIME | NULL | 到场时间 |
| started_at | DATETIME | NULL | 开始处置时间 |
| completed_at | DATETIME | NULL | 完成时间 |
| result_note | TEXT | NULL | 处置结果 |
| cancel_reason | TEXT | NULL | 取消原因 |
| response_seconds | INTEGER | NULL | 从告警到接单时长 |
| created_at | DATETIME | NOT NULL | 创建时间 |
| updated_at | DATETIME | NOT NULL | 更新时间 |

索引建议：`(status, created_at)`、`(assignee_id, status)`。

### 3.12 work_order_logs 工单状态日志表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| order_id | INTEGER | NOT NULL, FK work_orders(id) | 工单 |
| from_status | TEXT | NULL | 变更前状态 |
| to_status | TEXT | NOT NULL | 变更后状态 |
| operator_id | INTEGER | NULL, FK users(id) | 操作人 |
| note | TEXT | NULL | 备注 |
| created_at | DATETIME | NOT NULL | 操作时间 |

### 3.13 event_reviews 人工复核表

只追加，不修改 `fall_events` 中的原始模型字段。

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| event_id | INTEGER | NOT NULL, FK fall_events(id) | 事件 |
| reviewer_id | INTEGER | NOT NULL, FK users(id) | 复核人 |
| verdict | TEXT | NOT NULL | TRUE_FALL/FALSE_ALARM |
| note | TEXT | NULL | 复核说明 |
| reviewed_at | DATETIME | NOT NULL | 复核时间 |

同一事件保留多条复核记录，统计以最新一条为准。

### 3.14 system_configs 系统配置表

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| config_key | TEXT | NOT NULL, UNIQUE | 配置项名称 |
| config_value | TEXT | NOT NULL | 配置值 |
| description | TEXT | NULL | 说明 |
| updated_at | DATETIME | NOT NULL | 更新时间 |

建议初始配置项：

```text
fall.torso_angle_threshold      躯干倾角阈值
fall.head_drop_threshold        头部下降阈值
fall.still_duration_ms          倒地静止判定时长
fall.confirm_frames             连续确认帧数
voice.response_timeout_seconds  语音应答等待时间
alert.family_ack_timeout_seconds 家属接警超时时间
media.clip_before_seconds       事件前保留时长
media.clip_after_seconds        事件后保留时长
media.retention_days            媒体保存天数
```

阈值以配置表为准，修改需记录操作人和修改前后值。

### 3.15 event_idempotency_keys 事件幂等表（原型新增）

用于检测端创建事件时的网络重试去重。

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| key | TEXT | PK | 检测端生成的幂等键，最长 128 字符 |
| event_id | INTEGER | NOT NULL, UNIQUE, FK fall_events(id) | 对应事件 |
| created_at | DATETIME | NOT NULL | 创建时间 |

相同 `key` 再次提交时返回已经关联的事件；该表不改变事件状态机，也不替代按摄像头/老人的时间窗去重。

### 3.16 notification_outbox 通知发件箱（原型扩展）

用于 Webhook 通知的可靠投递和失败重试。

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | 主键 |
| alert_id | INTEGER | NOT NULL, FK alerts(id) | 关联告警 |
| event_id | INTEGER | NOT NULL, FK fall_events(id) | 关联事件 |
| channel | TEXT | NOT NULL, DEFAULT 'WEBHOOK' | 通知通道 |
| kind | TEXT | NOT NULL | ALERT_CREATED/ALERT_ESCALATED |
| target | TEXT | NOT NULL | 当前投递地址（不在查询接口返回） |
| payload | TEXT | NOT NULL | 入队时生成的 JSON 载荷 |
| status | TEXT | NOT NULL, DEFAULT 'PENDING' | PENDING/SENT/FAILED |
| attempts | INTEGER | NOT NULL, DEFAULT 0 | 已尝试次数 |
| last_error | TEXT | NULL | 最近一次投递失败原因 |
| next_attempt_at | DATETIME | NULL | 下次允许尝试时间 |
| created_at | DATETIME | NOT NULL | 入队时间 |
| sent_at | DATETIME | NULL | 成功投递时间 |

`payload` 保存发送时的通知快照；成功和失败尝试都追加到 `alert_logs`，日志只记录目标主机而不记录完整 URL。

## 4. 关键约束

1. `fall_events.status` 只能按状态机流转，不能出现 `DOWNGRADED` 后再次进入 `ALARMING`。
2. `alerts` 只有在 `NOTIFIED` 或 `ESCALATED` 超时后才允许再次升级，已 `CLOSED` 或 `CANCELLED` 的告警不可升级。
3. `work_orders.status` 只允许 `PENDING→ACCEPTED→ARRIVED→IN_PROGRESS→COMPLETED` 顺序推进；取消只允许发生在 `PENDING` 或 `ACCEPTED`，且必须填写原因。
4. `voice_confirmations` 的 `response_type` 写入后，事件状态的后续变化必须由服务端依据规则计算。
5. 事件、告警、工单的删除均改为停用或取消，不执行物理删除。
6. `medical_notes`、`phone`、`stream_url` 等敏感字段在接口返回时需要按角色控制，日志中禁止输出完整值。

## 5. 统计口径

| 指标 | 计算方式 |
|---|---|
| 事件总数 | 指定时间范围内 `fall_events` 记录数 |
| 真跌倒数 | 最新复核结果为 `TRUE_FALL` 的事件数 |
| 误报数 | 最新复核结果为 `FALSE_ALARM` 的事件数 |
| 误报率 | 误报数 ÷ 已完成复核的事件数 |
| 平均接单时长 | `work_orders.accepted_at - alerts.notified_at` 的平均值 |
| 平均完成时长 | `work_orders.completed_at - alerts.notified_at` 的平均值 |
| 升级率 | 发生过 `ESCALATED` 的告警数 ÷ 告警总数 |

未复核事件不计入误报率分母，避免把“未判定”当成“正确”。

## 6. 索引与外键

```text
users(username)                        UNIQUE
elder_guardians(elder_id, user_id)     UNIQUE
fall_events(elder_id, detected_at)
fall_events(status, detected_at)
alerts(status, escalate_deadline)
work_orders(status, created_at)
work_orders(assignee_id, status)
voice_confirmations(event_id)          UNIQUE
system_configs(config_key)             UNIQUE
work_orders(order_no)                  UNIQUE
event_idempotency_keys(event_id)       UNIQUE
```

所有外键开启 `ON DELETE RESTRICT`，防止误删老人或事件导致历史数据断链。

## 7. 数据类型说明

| 场景 | 类型 | 原因 |
|---|---|---|
| 布尔值 | INTEGER（0/1） | SQLite 无原生布尔类型，便于迁移 |
| 枚举状态 | TEXT | 可读、便于排查，避免数字含义丢失 |
| 坐标与区域 | TEXT（JSON） | 结构简单，避免过早引入空间数据库 |
| 时间 | DATETIME（UTC） | 统一口径，前端转换本地时间 |
| 金额类 | 不使用 | 本系统不涉及支付 |

## 8. 后续迁移注意事项

如果后期迁移到 MySQL，需要注意：

- SQLite 的 `DATETIME` 文本表示需统一转换；
- `INTEGER` 自增改为 `AUTO_INCREMENT`；
- 开启严格模式，避免超长文本被截断；
- 唯一约束与索引需在建表脚本中显式重建；
- 迁移前必须备份数据库与事件媒体目录。
