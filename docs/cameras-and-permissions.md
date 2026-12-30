# 摄像头点位、监护关系与数据级权限

## 1. 本次范围

在已有事件、告警、工单和登录角色基础上，新增两块基础档案能力：

- `cameras`：摄像头点位，记录所属老人、房间类型、视频源和状态；
- `elder_guardians`：老人-家属监护关系。

同时把“角色能不能操作”扩展为“家属能不能看到这位老人的数据”：

```text
FAMILY 账号
  → 查询 elder_guardians
  → 只允许访问已绑定老人的老人档案、事件、截图、告警、工单、复核和统计
  → 未绑定老人直接访问时返回 403 FORBIDDEN_DATA
```

管理员和社区人员当前不受老人范围限制，可以查看全部数据；社区人员按辖区分组尚未实现。

## 2. 数据模型

### 2.1 摄像头点位 `cameras`

| 字段 | 说明 |
|---|---|
| `id` | 主键 |
| `elder_id` | 所属老人 |
| `name` | 点位名称，如“客厅摄像头” |
| `room_type` | `LIVING_ROOM` / `BEDROOM` / `OTHER`，可为空 |
| `stream_url` | 视频源地址或设备索引；非管理员接口返回空值 |
| `privacy_masked` | 是否启用隐私遮挡，0/1；当前仅保存配置 |
| `risk_zones` | 易跌倒区域 JSON 字符串，可为空；当前仅保存配置 |
| `status` | `ONLINE` / `OFFLINE` / `DISABLED` |
| `created_at`、`updated_at` | 创建/更新时间 |

> 当前 `status` 是人工维护字段，没有设备心跳或自动上下线判定；`privacy_masked` 和 `risk_zones` 也尚未参与检测逻辑。

### 2.2 监护关系 `elder_guardians`

| 字段 | 说明 |
|---|---|
| `id` | 主键 |
| `elder_id` | 老人 |
| `user_id` | 家属账号（数据库层只保存关系，服务层要求 FAMILY 角色） |
| `relation` | 关系，如“子女”“其他亲属” |
| `is_primary` | 是否主要联系人 |
| `created_at` | 创建时间 |

唯一约束为 `(elder_id, user_id)`，同一家属与同一老人只保留一条关系。同一老人可以有多个家属；同一家属也可以关联多位老人。

`fall_events.camera_id` 目前仍是整数逻辑关联，没有新增数据库外键；摄像头工作进程也仍通过命令行参数指定老人、摄像头和流地址，尚未自动读取点位表。

## 3. 数据级权限规则

### 3.1 角色与数据范围

| 角色 | 数据范围 |
|---|---|
| `ADMIN` | 全部老人和数据；可管理摄像头、监护关系、事件流程 |
| `COMMUNITY` | 全部老人和数据；可接社区级告警、处理工单、人工复核 |
| `FAMILY` | 仅 `elder_guardians` 中绑定的老人；未绑定老人数据不可见 |

家属账号没有绑定任何老人时，可以登录，但老人、事件、摄像头、工单和统计列表为空，直接访问他人事件返回 403。

### 3.2 受数据范围影响的接口

- `GET /api/v1/elders`、`GET /api/v1/elders/{id}`；
- `GET /api/v1/events`、`GET /api/v1/events/{id}`、`GET /api/v1/events/{id}/snapshot`；
- `POST /api/v1/alerts/{id}/acknowledge`（家属只能接自己老人的家属级告警）；
- `GET /api/v1/work-orders` 及工单的接单、到场、开始、完成、取消；
- `POST /api/v1/events/{id}/review`；
- `GET /api/v1/dashboard/summary`（统计只包含可访问老人）；
- `GET /api/v1/cameras`（按老人范围过滤）。

列表接口采用过滤方式；按 ID 直接访问未授权老人或事件时返回：

```json
{"code": "FORBIDDEN_DATA", "message": "当前账号无权访问该老人的数据"}
```

### 3.3 敏感字段

- `cameras.stream_url` 可能包含 RTSP 账号口令：
  - 管理员请求可以看到原始值；
  - 家属和社区人员的响应中该字段固定为 `null`；
- `GET /api/v1/users` 仅管理员可用，返回账号基本信息和角色，不返回密码哈希；
- 当前 `stream_url` 在 SQLite 中仍以明文保存，正式部署需要加密存储或使用密钥管理。

## 4. 新增接口

| 方法与路径 | 权限 | 用途 |
|---|---|---|
| `GET /api/v1/elders/{id}` | 登录且具有该老人数据范围 | 查看老人档案核心字段 |
| `GET /api/v1/cameras` | 登录 | 按数据范围列出摄像头，支持 `elder_id` 过滤 |
| `POST /api/v1/cameras` | ADMIN | 新建摄像头点位 |
| `PATCH /api/v1/cameras/{id}` | ADMIN | 修改名称、房间、视频源、状态等 |
| `GET /api/v1/users` | ADMIN | 查看账号列表，便于选择监护人用户 ID |
| `GET /api/v1/elders/{id}/guardians` | ADMIN | 查看某老人的监护关系 |
| `POST /api/v1/elders/{id}/guardians` | ADMIN | 新增或更新监护关系 |
| `DELETE /api/v1/elders/{id}/guardians/{user_id}` | ADMIN | 移除监护关系 |

摄像头的新增和修改请求体示例：

```json
{
  "elder_id": 1,
  "name": "客厅摄像头",
  "room_type": "LIVING_ROOM",
  "stream_url": "rtsp://<账号>:<口令>@192.168.1.20:554/stream1",
  "privacy_masked": 0,
  "risk_zones": null,
  "status": "OFFLINE"
}
```

监护关系请求体示例：

```json
{"user_id": 4, "relation": "子女", "is_primary": false}
```

`POST` 对已存在的关系执行更新；当 `is_primary=true` 时，同一老人的其他监护关系会自动取消主要联系人标记。移除最后一个监护关系目前不会被阻止，该家属会立即失去该老人的数据访问权限。

## 5. 启动与演示数据

```powershell
.venv\Scripts\python.exe scripts\seed_backend_demo.py
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010
```

初始化脚本可重复执行，当前会准备：

| 内容 | 当前脚本输出（以实际输出为准） |
|---|---|
| `family1 / family123` | 家属一，绑定“演示老人”（id=1） |
| `family2 / family123` | 家属二，绑定“演示老人二”（id=2） |
| `community1 / community123` | 社区人员，不按老人限制数据 |
| `admin1 / admin123` | 管理员 |
| 摄像头 | 客厅摄像头（老人 id=1）、卧室摄像头（老人 id=2） |

启动后可打开 http://127.0.0.1:8010/docs 试用接口；本地页面登录 `family1` 时只显示老人一的事件，登录 `family2` 时只显示老人二的事件。

## 6. 验证结果

- 后端接口测试：**10 项通过**，其中新增：
  - 摄像头创建、管理员修改、家属只读且看不到 RTSP 地址；
  - 监护关系新增/移除后，家属数据范围立即变化；
  - 两位老人的事件、截图、告警接警、工单、复核和看板隔离；
  - 管理员/社区查看全部数据，跨老人操作返回 403。
- 规则与流式跟踪单元测试：**13 项通过**。
- 真实 HTTP 集成验证（临时数据库）：
  - 管理员创建带 RTSP 地址的摄像头，`family1` 只看到老人一的点位且 `stream_url` 为 `null`，`family2` 只看到老人二的点位；
  - 管理员为两位老人分别创建事件并提交呼救后，`family1` 的事件、告警接警、工单和看板统计都只包含老人一；
  - `family1` 直接查看老人二事件、接老人二告警、处理老人二工单均返回 403；
  - 将 `family2` 增加为老人一的监护人后，`family2` 立即看到老人一的事件和摄像头；移除后权限恢复；
  - 验证结束后临时服务已停止并清理临时数据库。

## 7. 当前限制

1. **暂时没有摄像头/监护关系的管理界面**：目前通过 Swagger 接口管理，本地单页只增加了家属数据范围提示和 `family2` 演示账号。
2. **没有账号创建、密码重置、老人建档接口**：账号和老人仍由初始化脚本或数据库维护；`GET /api/v1/users` 只提供查看。
3. **社区人员没有辖区/网格范围**：所有社区账号都能访问全部老人数据。
4. **摄像头档案尚未自动接入检测工作进程**：`stream_url`，以及所属老人和摄像头 ID 的绑定，还没有被工作进程自动读取；`status` 也尚未由程序自动更新。
5. **没有操作审计**：摄像头和监护关系的增删改目前未写独立审计日志。
6. **移除监护关系是物理删除**：当前不保留被移除关系的历史；如果需要可追溯，应改为停用标记并记录操作日志。
7. **其余设计表仍未实现**：`contacts`、`detection_sessions`、`system_configs` 仍是数据库设计中的后续目标。
8. **数据权限在应用层实现**：数据库仍保存全部数据，靠服务层和接口层过滤，不能替代数据库账号隔离和网络安全措施。
