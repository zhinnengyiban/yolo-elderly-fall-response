# 后端告警处置闭环原型

后端服务启动后会同时运行一个进程内后台调度器，处理语音超时无应答、家属接警超时升级、检测会话心跳超时恢复和 Webhook 通知投递，不需要管理员手动触发。

## 1. 当前实现范围

已完成 SQLite + SQLAlchemy + FastAPI 的核心业务闭环：

```text
疑似跌倒事件
  → 语音确认（报平安/手动取消 → 降级；主动呼救/超时无应答 → 告警）
  → 家属告警（超时可升级社区）
  → 接警并自动生成处置工单
  → 接单 → 到场 → 开始处置 → 完成
  → 人工复核（真跌倒/误报）
  → 统计看板
```

代码位置：[backend](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/backend>)

### 已实现的数据表

当前 15 张核心表：

| 表 | 说明 |
|---|---|
| `users` | 家属、社区人员、管理员账号，含 PBKDF2 密码哈希；已接入 JWT 登录 |
| `elders` | 老人档案（核心字段） |
| `fall_events` | 跌倒事件、模型/规则证据、状态和人工复核缓存 |
| `voice_confirmations` | 语音询问截止时间、回答类型和文本 |
| `alerts` | 告警等级、状态、接警人、升级时间和截止时间 |
| `alert_logs` | 告警通知/接警/升级日志 |
| `work_orders` | 处置工单、接单人、到场/处置/完成时间和耗时 |
| `work_order_logs` | 每次状态变化和操作人 |
| `event_reviews` | 人工复核记录，只追加 |
| `event_idempotency_keys` | 检测端幂等键到事件的映射，保证同一报警的网络重试不重复建事件 |
| `cameras` | 摄像头点位、所属老人、房间类型、视频源和状态 |
| `detection_sessions` | 检测工作进程会话、心跳、运行状态、帧率和推理耗时 |
| `elder_guardians` | 老人-家属监护关系，作为家属数据范围依据 |
| `contacts` | 紧急联系人、电话、关系、优先级和通知渠道配置（尚未接入真实通知） |
| `notification_outbox` | Webhook 通知发件箱、重试次数、下一次尝试时间和投递结果 |

数据库设计中仍待实现的是 `system_configs`。

## 2. 状态规则

### 事件

```text
AWAITING_RESPONSE
  ├─ SAFE / MANUAL_CANCEL → DOWNGRADED
  └─ HELP / NO_RESPONSE → ALARMING → 工单完成后 CLOSED
```

### 告警

```text
NOTIFIED（家属）
  ├─ 接警 → ACKNOWLEDGED
  └─ 超时或手动升级 → ESCALATED（社区）
        └─ 社区接警 → ACKNOWLEDGED
工单完成 → CLOSED
```

`NO_RESPONSE` 只有在超过语音确认截止时间后才允许提交；`SAFE`、`MANUAL_CANCEL` 和 `HELP` 可以在等待时间内提交。

### 工单

```text
PENDING → ACCEPTED → ARRIVED → IN_PROGRESS → COMPLETED
PENDING/ACCEPTED → CANCELLED（必须填写原因）
```

- 只能按顺序推进，跳步返回 409；
- 完成必须填写处置结果；
- 完成工单时自动把关联事件、告警置为 `CLOSED`；
- 每次状态变化追加一条 `work_order_logs`；
- 接警时若事件还没有工单，自动生成一张 `PENDING` 工单。

## 3. 接口清单

| 方法与路径 | 用途 |
|---|---|
| `GET /` | 本地单页操作界面 |
| `GET /health` | 健康检查 |
| `POST /api/v1/auth/login` | 用户名密码登录，返回 JWT |
| `GET /api/v1/auth/me` | 获取当前登录用户和角色 |
| `GET /api/v1/elders` | 老人列表；家属只返回已绑定老人（登录后） |
| `GET /api/v1/elders/{id}` | 老人档案核心字段，受数据范围限制 |
| `GET /api/v1/users` | 账号列表（仅管理员） |
| `POST /api/v1/users` | 创建账号（仅管理员） |
| `PATCH /api/v1/users/{id}` | 修改显示名称、角色、电话、密码和启用状态（仅管理员） |
| `POST /api/v1/elders` | 创建老人档案（仅管理员） |
| `PATCH /api/v1/elders/{id}` | 修改老人档案或停用（仅管理员） |
| `GET /api/v1/cameras` | 摄像头点位列表，按数据范围过滤，支持 `elder_id` |
| `POST /api/v1/cameras` | 新建摄像头点位（仅管理员） |
| `PATCH /api/v1/cameras/{id}` | 修改摄像头名称、房间、视频源、状态等（仅管理员） |
| `POST /api/v1/cameras/{id}/detection/start` | 由后端启动该摄像头的检测工作进程（仅管理员，本机原型） |
| `POST /api/v1/cameras/{id}/detection/stop` | 停止由后端启动的检测工作进程并收尾会话（仅管理员） |
| `GET /api/v1/cameras/{id}/preview-frame` | 读取当前检测进程上传的实时画面帧（仅管理员） |
| `POST /api/v1/cameras/{id}/preview-frame` | 检测工作进程上传 JPEG 画面帧（仅管理员） |
| `GET /api/v1/detection-sessions` | 查询检测会话，可按摄像头和状态过滤（仅管理员） |
| `POST /api/v1/detection-sessions` | 登记检测会话并令摄像头在线（仅管理员） |
| `POST /api/v1/detection-sessions/{id}/heartbeat` | 更新会话心跳和运行指标（仅管理员） |
| `POST /api/v1/detection-sessions/{id}/stop` | 结束会话并恢复摄像头状态（仅管理员） |
| `GET /api/v1/notifications` | 查询 Webhook 通知发件箱，可按状态过滤（仅管理员） |
| `GET /api/v1/elders/{id}/guardians` | 查看老人监护关系（仅管理员） |
| `POST /api/v1/elders/{id}/guardians` | 新增或更新监护关系（仅管理员） |
| `DELETE /api/v1/elders/{id}/guardians/{user_id}` | 移除监护关系（仅管理员） |
| `GET /api/v1/elders/{id}/contacts` | 紧急联系人列表（仅管理员） |
| `POST /api/v1/elders/{id}/contacts` | 新增紧急联系人（仅管理员） |
| `PATCH /api/v1/contacts/{id}` | 修改联系人、优先级或停用（仅管理员） |
| `POST /api/v1/events` | 检测规则报警后创建疑似事件，同时创建 15 秒语音确认计时；可带 `idempotency_key` 防止重试重复创建 |
| `GET /api/v1/events` | 按状态/老人筛选事件 |
| `GET /api/v1/events/{id}` | 查看事件、语音确认、告警、工单、复核详情 |
| `GET /api/v1/events/{id}/snapshot` | 读取事件报警截图（登录后） |
| `POST /api/v1/events/{id}/voice-response` | 提交 `SAFE`/`HELP`/`NO_RESPONSE`/`MANUAL_CANCEL` |
| `POST /api/v1/events/{id}/voice-confirm` | 播报本机中文询问、识别麦克风短语并自动提交求助或报平安（仅管理员） |
| `GET /api/v1/updates/version` | 读取当前账号可见事件/告警/工单/复核数据的轻量版本摘要（登录后可用） |
| `POST /api/v1/alerts/{id}/acknowledge` | 接警并自动生成工单；角色需匹配告警等级 |
| `POST /api/v1/alerts/{id}/escalate` | 管理员手动升级家属告警 |
| `POST /api/v1/alerts/escalate-overdue` | 扫描并升级超时未接警的家属告警 |
| `GET /api/v1/work-orders` | 工单列表 |
| `POST /api/v1/work-orders/{id}/accept` | 接单 |
| `POST /api/v1/work-orders/{id}/arrive` | 确认到场 |
| `POST /api/v1/work-orders/{id}/start` | 开始处置 |
| `POST /api/v1/work-orders/{id}/complete` | 完成处置 |
| `POST /api/v1/work-orders/{id}/cancel` | 取消待接单/已接单工单 |
| `POST /api/v1/events/{id}/review` | 人工复核 `TRUE_FALL`/`FALSE_ALARM` |
| `GET /api/v1/dashboard/summary` | 事件、告警、工单状态和耗时统计 |

未完成语音确认的事件、未接警的告警或非法工单状态都会返回明确的错误码和中文提示。
除 `GET /health`、`POST /api/v1/auth/login` 和静态页面外，接口都需要 `Authorization: Bearer <token>`；具体角色限制见 [本地操作界面与登录鉴权](local-ui-auth.md)。

事件创建支持可选幂等键：相同 `idempotency_key` 的重复请求返回同一个事件，不新增语音确认或事件记录；不带该字段的旧请求行为不变。检测工作进程在每次报警时生成 UUID，并在 HTTP 重试时复用。详见 [实时摄像头/RTSP 流检测与事件去重](realtime-stream.md)。

家属账号只能访问 `elder_guardians` 中绑定的老人数据；管理员和社区人员仍可查看全部数据。摄像头 RTSP 地址仅管理员接口返回。详见 [摄像头点位、监护关系与数据级权限](cameras-and-permissions.md)。

账号、老人档案和紧急联系人的管理接口见 [账号、老人档案与紧急联系人管理](profile-management.md)。新创建的 FAMILY 账号需要绑定监护关系后才有老人数据访问权限。

检测会话、心跳和超时恢复见 [检测会话、心跳与异常状态恢复](detection-sessions.md)。

摄像头检测的前端启停、子进程身份令牌和停止机制见 [前端控制摄像头检测的启动与停止](frontend-camera-control.md)。

实时画面和真实语音确认的接口、环境变量和验证记录见 [实时摄像头画面与本机语音确认](live-preview-and-voice.md)。

告警创建和升级可通过 Webhook 推送到外部接收器，支持失败退避重试和投递记录，见 [本地 Webhook 告警通知](webhook-notifications.md)。

## 4. 运行方式

```powershell
# 准备演示用户和老人档案
.venv\Scripts\python.exe scripts\seed_backend_demo.py

# 启动本地接口
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010
```

接口文档：http://127.0.0.1:8010/docs  
健康检查：http://127.0.0.1:8010/health

演示数据库在 `backend/data/fall_system.db`，已被 `.gitignore` 排除。

## 5. 验证结果

- 后端接口测试：26 项全部通过（`backend/tests/`）
- 真实 Uvicorn 启动验证：`/health` 返回正常，`/api/v1/dashboard/summary` 返回空库统计
- 测试覆盖：
  1. 主动呼救 → 家属接警 → 工单四步 → 复核真跌倒 → 事件/告警/工单全部关闭；
  2. 报平安 → 事件降级、不产生告警；
  3. 超时无应答前提交被拒绝 → 超时后生成告警 → 超时未接警升级社区 → 社区接警生成工单；
  4. 工单跳步被拒绝、重复接警被拒绝、复核误报后 `is_true_fall=0`。
  5. 未登录 401、错误密码 401、家属创建事件 403、管理员访问老人列表；
  6. 首页和静态前端脚本可访问；
  7. 后台扫描：超过语音截止时间自动生成超时无应答和家属告警，家属继续超时未接警自动升级社区，已处理事件不重复生成告警；
  8. 同一幂等键重复创建事件返回同一事件 id，不新增事件和语音确认；不同幂等键会创建不同事件；
  9. 管理员创建摄像头和监护关系，家属只看到已绑定老人的点位和事件，且拿不到 RTSP 地址；
  10. 家属跨老人访问事件/截图/告警/工单/复核返回 403，事件列表、工单列表和看板统计按数据范围过滤。
  11. 管理员创建账号、修改密码/电话、停用账号；管理员不能停用自己或修改自己的角色；非管理员创建账号被拒绝。
  12. 创建和修改老人、创建联系人、按优先级排序、电话长度校验和联系人越权拒绝；新家属绑定新老人后只能看到对应事件。
  13. 检测会话创建/心跳/停止、摄像头状态切换、多会话保活、停用摄像头拒绝和角色限制。
  14. 心跳超时会话自动标记 `FAILED`、摄像头恢复 `OFFLINE`，事件关联检测会话。
  15. Webhook 通知在告警创建和升级时入队，本地 HTTP 接收器收到 JSON，查询接口不向家属开放。
  16. Webhook 首次返回 HTTP 500 时按退避进入重试，第二次成功；失败和成功均写入告警日志。
  17. 前端启停接口：启动子进程并登记会话、重复启动拒绝、外部会话拦截、停止后会话与摄像头状态恢复、启动失败原因展示和超时强制结束。
  18. 实时画面：上传权限、JPEG 校验、读取内容、停止后清理、家属拒绝访问；语音确认：短语映射、自动呼救/报平安、未识别与低置信度保持等待、权限和重复提交拒绝。
  19. 自动语音任务：只处理启动后新建的待确认事件、自动提交、无语音时保持等待、同一事件不重复自动询问；快速版本接口按账号数据范围响应事件变化。
- 真实服务调度验证：缩短为语音 2 秒、家属接警 3 秒后，不进行人工操作，事件自动在约 2.3 秒生成家属告警、约 5.4 秒升级为社区告警。
- 管理界面运行时验证：jsdom 执行真实 `app.js` 并连接真实后端，管理员完成摄像头新增/编辑、监护关系新增/移除、账号创建/编辑/停用、老人创建/编辑、联系人创建/编辑和标签切换，family1 登录后管理标签隐藏。
- 摄像头档案联动验证：流式工作进程只传 `--camera-id 1` 即解析到所属老人 1 和档案视频源，状态观察到 `OFFLINE → ONLINE → OFFLINE`，并创建 `elder_id=1`、`camera_id=1` 的事件；老人冲突和停用摄像头被拒绝。
- 档案管理真实 HTTP 验证：创建新账号（初始无老人）、新老人和两个联系人，绑定监护关系后新账号只能看到新老人及其事件；联系人修改、老人地址修改和账号停用/登录被拒绝均通过。
- 检测会话真实 HTTP 验证：工作进程登记会话并多次心跳，正常结束后状态 `STOPPED`、摄像头 `OFFLINE`、事件 `session_id=1`；无心跳会话约 5 秒后被调度器标记 `FAILED` 并恢复摄像头离线。
- Webhook 真实 HTTP 验证：本地接收器收到 `ALERT_CREATED` 和 `ALERT_ESCALATED` 两条 JSON；查询接口显示 2 条 `SENT` 通知，各尝试 1 次。
- 本机 Integrated Camera 真实摄像头验证：`--duration-seconds 20` 实测 20.8 秒，处理 101 个采样帧、101 帧检出人体、0 次报警，观察到摄像头在线/离线切换和 10 次会话心跳；未保存画面。
- 前端摄像头启停真实 HTTP 验证：临时数据库和端口 8024 上通过接口启动本机摄像头，状态 `STARTING → RUNNING`、摄像头 `ONLINE`、会话 1 登记；停止接口返回 `STOPPED/OFFLINE`，会话 `STOPPED`，工作进程退出且无残留，未保存画面。
- 实时画面真实 HTTP 验证：用公开 UR Fall 测试视频作为摄像头源（端口 8024），检测运行期间读取到带检测标注的 320×240 JPEG；停止检测后预览接口返回 404。单独验证 `result.plot()` 检测到 1 人且标注图与原始帧有像素差异。
- 自动语音任务和事件页版本接口由后端自动化测试覆盖；事件新提示在无头 Chrome 真实前端中实测约 475ms 内出现（详见 [实时摄像头画面与本机语音确认](live-preview-and-voice.md)）。
- 本机语音确认验证：Windows 中文语音引擎对合成语音“救命”“我没事”的识别置信度约为 0.98/0.99，正式识别脚本和短语映射返回 `HELP/SAFE`；真实麦克风的完整语音流程未自动化测试，留给用户实际说话确认。

## 6. 当前限制（答辩/论文中要如实说明）

1. **认证和家属数据范围已实现，但账号安全仍需加强**：已实现 JWT 登录、角色检查、按 `elder_guardians` 的家属数据范围，以及管理员账号/老人/联系人接口和对应管理页面；但社区人员没有辖区范围，没有登录失败锁定、双因素认证和操作审计，默认 JWT 密钥仅供本机演示，不能直接暴露到公网。详见 [摄像头点位、监护关系与数据级权限](cameras-and-permissions.md) 和 [账号、老人档案与紧急联系人管理](profile-management.md)。
2. **语音确认是本机固定短语原型**：新事件会由后台自动触发 Windows 中文语音提示与固定短语识别，并保留手动重试按钮和 `voice-response` 接口；自动任务只处理后端启动后新建的事件，每个事件自动询问一次，不支持自由对话、远程老人设备外呼，真实麦克风路径未做自动化验证。
3. **通知渠道仍有限**：已实现可配置的 Webhook 通知发件箱、本地接收器、失败重试和查询接口，但尚未接入短信、微信或电话；Webhook 没有签名鉴权，也没有管理页面和死信重放。
4. **后台调度器较简单**：FastAPI 启动时会运行进程内定时扫描（默认每 2 秒），实现语音超时自动告警和家属接警超时自动升级；假设单进程运行，没有多实例抢占锁和工单超时重派。
5. **前端为本地单页原型**：已实现登录、事件、语音确认（自动本机中文语音/管理员重试）、告警、工单、复核、看板，以及管理员档案管理页（摄像头、叠加检测标注的实时画面、监护、账号、老人、联系人）；没有真实浏览器视觉回归测试，管理界面主流程用 jsdom 验证，实时画面、自动语音和新事件提示未做浏览器自动点击回归。见 [本地操作界面与登录鉴权](local-ui-auth.md)。
6. **真实设备验证仍不完整**：已用本机 Integrated Camera 完成 20.8 秒采集/推理/会话实测，但尚未验证真实跌倒动作、RTSP/网络摄像头和长期稳定性；默认 stride=3 下真实摄像头有效采样约 4.9 次/秒，低于规则离线评估的约 10 次/秒。见 [真实摄像头短时实测记录](real-camera-test.md)。
7. **业务范围**：一个事件目前最多一次语音确认和一张工单；取消工单不会自动关闭事件，后续需要补充重派或人工关闭规则。
8. **数据表与界面仍不完整**：`system_configs` 待后续实现；摄像头检测已有启停按钮，但检测会话历史和通知发件箱没有管理页面，工单超时重派、通知签名鉴权和 Webhook 配置页面也尚未实现。
9. **去重范围有限**：幂等键只覆盖同一次报警的 HTTP 重试；冷却只在流式工作进程内存中，不是后端按摄像头/老人的全局去重。
10. **摄像头启停为单机内存管理**：检测子进程由单个后端进程启动并保存在内存中，后端重启不会自动恢复之前运行的摄像头；手动终端进程会显示为外部会话，不能从页面停止。仅适合本机演示。

## 7. 下一步

1. 继续用 RTSP/网络摄像头和受控真实跌倒场景验证流式检测；
2. 增加检测会话/通知发件箱管理页面、Webhook 签名鉴权和登录安全增强；
3. 增加社区辖区/网格数据范围、摄像头心跳和配置变更审计；
4. 增加工单超时提醒/重派和真实通知渠道；
5. 完善自由对话/更多短语，并接入短信、微信或电话通知。
