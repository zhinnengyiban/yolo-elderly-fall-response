# 答辩演示与验收指南

> 适用版本：当前原型。演示前请先阅读第 1 节的环境检查和第 6 节的注意事项。
> 本指南中的演示使用本地 SQLite、本机后端和本地视频模拟流，**不需要真实摄像头也可以完成完整业务流程**。本机 Integrated Camera 的真实采集/推理/会话链路短测记录见 [真实摄像头短时实测记录](real-camera-test.md)。

## 1. 演示前检查

在项目根目录执行：

```powershell
cd yolo-elderly-fall-response

# 1. 后端自动化测试（应为 20 passed）
.venv\Scripts\python.exe -m pytest backend\tests -q

# 2. 规则、流式和工作进程配置测试（应为 28 passed）
.venv\Scripts\python.exe -m unittest discover -s tests

# 3. 前端脚本语法检查（仅当 PATH 中有 Node 时；非运行系统必需）
node --check backend\app\static\app.js
```

确认 `models/pretrained/yolo11n-pose.pt` 存在；如果需要演示检测工作进程，还应确认 `..\ODPlatform\data\raw\urfall\fall-01-cam0.mp4` 存在。

清空演示数据（可选，**会丢失现有事件和账号修改**）：

```powershell
# 仅在确认不需要旧数据时执行，执行前先停止后端服务
Remove-Item backend\data\fall_system.db, backend\data\fall_system.db-wal, backend\data\fall_system.db-shm -ErrorAction SilentlyContinue
```

## 2. 启动本地服务

### 2.1 启动 Webhook 接收器（可选，用于展示通知）

打开终端 A：

```powershell
.venv\Scripts\python.exe scripts\local_webhook_receiver.py --port 8765
```

看到“本地 Webhook 接收器已启动”即可。通知会在该终端以 JSON 形式打印。

### 2.2 设置环境并启动后端

打开终端 B：

```powershell
$env:FALL_NOTIFY_WEBHOOK_URL = "http://127.0.0.1:8765/hook"
$env:FALL_SCHEDULER_INTERVAL_SECONDS = "0.5"  # 可选，演示时加快心跳/通知/超时扫描

.venv\Scripts\python.exe scripts\seed_backend_demo.py
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010
```

浏览器打开：

```text
http://127.0.0.1:8010/
```

如果不需要演示 Webhook，可以不设置 `FALL_NOTIFY_WEBHOOK_URL`，其余流程不受影响。

### 2.3 演示账号

| 账号 | 密码 | 角色 | 默认数据范围 |
|---|---|---|---|
| `admin1` | `admin123` | 管理员 | 全部 |
| `family1` | `family123` | 家属一 | 仅演示老人（id=1） |
| `family2` | `family123` | 家属二 | 仅演示老人二（id=2） |
| `community1` | `community123` | 社区人员 | 全部老人数据 |

页面使用 `sessionStorage` 保存登录令牌，**不同浏览器标签页可以登录不同账号**，适合同时演示管理员、家属和社区协作。

## 3. 推荐演示流程（约 8～10 分钟）

### 第 1 步：管理员登录

登录 `admin1 / admin123`。

- 展示顶部当前用户和角色；
- 展示统计卡片和事件列表；
- 展示“档案管理”入口。

### 第 2 步：创建模拟跌倒事件并主动呼救

1. 在“跌倒事件”面板选择“演示老人”，点击“模拟检测报警”；
2. 事件初始状态为“等待语音确认”；
3. 打开事件详情，管理员点击“主动呼救”；
4. 事件变为“告警中”，告警为“待接警（家属）”；
5. 如果 Webhook 已配置，终端 A 应打印 `ALERT_CREATED` JSON。

这一步展示了：事件产生 → 语音确认 → 分级告警 → 外部通知。

### 第 3 步：家属只看到自己的数据并接警

在新的标签页登录 `family1 / family123`：

- 统计卡片和事件列表只包含演示老人一的数据；
- 事件列表副标题显示“仅显示当前账号关联老人的事件”；
- 点击刚才的事件，点击“接警并生成工单”；
- 告警变为“已接警”，工单状态为“待接单”。

可以在管理员标签页对照：管理员能看到全部事件，但不能看到不存在的“其他老人”数据（演示库只有两位绑定家属的老人）。

### 第 4 步：社区人员完成处置工单

在新的标签页登录 `community1 / community123`：

- 能看到全部事件，包括刚才的事件；
- 依次点击“接单 → 确认到场 → 开始处置 → 完成处置”；
- 完成时填写处置结果；
- 完成后：工单“已完成”，事件和告警变为“已关闭”。

这一步展示了社区人员与家属的协作处置闭环。

### 第 5 步：人工复核与统计

在事件详情中点击“确认真跌倒”或“标记误报”。返回看板可以观察复核数量和误报率变化。复核结果只追加保存，不覆盖模型原始证据。

### 第 6 步：管理页面

管理员进入“档案管理”：

- “摄像头与监护”：展示演示摄像头和 family1/family2 的监护关系；
- “账号与老人”：展示账号、老人档案、紧急联系人；
- 可现场新增一个联系人，或把 `family2` 临时添加为演示老人一的监护人，再退出并登录 `family2` 观察数据范围变化。

> 演示数据范围时，操作后记得恢复：在“摄像头与监护”页移除多余的监护关系。

### 第 7 步（可选）：检测工作进程 + 检测会话

如果已经启动后端，在终端 C 执行：

```powershell
.venv\Scripts\python.exe scripts\detection_worker.py `
  --camera-id 1 --stream-source ..\ODPlatform\data\raw\urfall\fall-01-cam0.mp4 `
  --no-snapshot --cooldown-seconds 60 `
  --api-url http://127.0.0.1:8010 `
  --api-username admin1 --api-password admin123
```

预期：

- 终端打印摄像头档案信息、检测会话已登记；
- 约 4.50 秒触发跌倒报警并创建事件；
- 摄像头档案可从后端接口观察状态 `ONLINE → OFFLINE`；
- 检测会话最终为 `STOPPED`。

使用 `/docs` 页面查看需要管理员权限的接口：

1. 先调用 `/api/v1/auth/login` 获取 `access_token`；
2. 右上角 Authorize 填入令牌；
3. 调用 `GET /api/v1/detection-sessions` 查看会话、`GET /api/v1/notifications` 查看通知发件箱。

真实摄像头/RTSP 演示需要先准备视频源，才能使用仅 `--camera-id` 的命令。本机 Integrated Camera 已完成 20.8 秒短测（见[真实摄像头实测记录](real-camera-test.md)）：在档案中把摄像头 1 的 `stream_url` 设为 `"0"`，用 `--camera-id 1 --crop full --duration-seconds 20 --heartbeat-interval-seconds 2 --no-snapshot` 运行；该测试验证了真实采集、推理、心跳和状态切换，**没有安排真实跌倒动作，也没有验证 RTSP/网络摄像头**。

也可以不手动执行上面的命令，直接在管理员页面演示“前端控制摄像头检测”：重启后端加载新代码，登录 `admin1`，进入“档案管理 → 摄像头与监护”，对“客厅摄像头”点击“启动检测”，等待状态变为“检测中/在线”，再点击“停止检测”确认恢复为“已停止/离线”。关闭浏览器标签页不会停止检测；关闭后端会停止由其管理的检测进程。该功能的真实接口联调结果、环境变量和限制见 [前端控制摄像头检测的启动与停止](frontend-camera-control.md)。

### 第 8 步（可选）：短超时自动告警与升级

如果想演示“无人应答自动告警、家属超时未接警自动升级社区”，在启动后端前设置较短的超时（不要同时在低超时下启动检测工作进程，除非也缩短心跳间隔）：

```powershell
$env:FALL_VOICE_TIMEOUT_SECONDS = "5"
$env:FALL_FAMILY_ACK_TIMEOUT_SECONDS = "5"
$env:FALL_SCHEDULER_INTERVAL_SECONDS = "0.5"
```

然后只创建一个模拟事件且不进行语音确认，观察事件在约 5 秒后变为超时无应答并生成家属告警，再约 5 秒后自动升级为社区告警。此步骤会覆盖默认的 15 秒/60 秒配置，演示后需重新启动后端。

## 4. 最短演示路线（如果时间只有 3 分钟）

1. 管理员登录并创建一个模拟事件；
2. 管理员提交 `HELP`，展示事件/告警；
3. 家属账号接警，展示工单；
4. 社区账号完成工单，事件关闭；
5. 管理员打开“档案管理”，展示摄像头、监护、账号、老人、联系人。

如果 Webhook 已配置，在第 2 步展示终端 A 收到的 JSON 即可。

## 5. 常见答辩问题

**问：为什么用 YOLO-Pose + 规则，而不是端到端训练跌倒分类模型？**

答：UR Fall 没有关键点标注和受试者身份，70 段数据只能做一个 group，直接训练深度分类模型容易过拟合且难以说明泛化。当前采用预训练姿态检测 + 可解释的多帧规则，先把事件级评估和业务闭环做完整；后续有独立数据和关键点标注后再微调 YOLO-Pose。

**问：96.7% 是准确率吗？**

答：不是泛化准确率。那是在同一批 70 段 UR Fall 视频上、使用公开标签推算的初稿事件清单得到的探索性事件级结果。姿态阈值和事件清单都没有独立测试集，论文中应明确标注为探索性结果。

**问：怎么减少误报？**

答：规则要求头部快速下降、横向倒地姿态、持续 0.8 秒，并用躯干倾角和头部缺失时的更高宽高比作辅助；流式模式还有 60 秒冷却，事件创建后需要语音确认，事件可由人工复核。LIE_DOWN 负样本包含上床、下地等困难动作，当前在 UR Fall 初稿上为 0/16 误报，但不能据此推断真实场景零误报。

**问：系统如何保证事件和告警不重复/不丢失？**

答：检测端每次报警生成唯一 `idempotency_key`，HTTP 重试复用同一个键；流式模式对同一次报警有冷却；摄像头档案模式登记检测会话并周期心跳，异常退出后由后端超时恢复为失败/离线；Webhook 通知有发件箱、重试、投递日志。仍有局限：冷却只在工作进程内存中，Webhook 是“至少一次”语义，还没有死信重放。

**问：安全与隐私怎么处理？**

答：账号密码使用 PBKDF2 哈希，JWT 鉴权，管理员/家属/社区角色区分；家属只访问 `elder_guardians` 绑定的老人；摄像头 RTSP 地址只对管理员返回，截图接口限制在证据目录内。当前仍缺 HTTPS、登录失败锁定、审计、敏感字段加密和社区辖区权限，不能直接当生产系统使用。

**问：检测速度和实时性如何？**

答：在 RTX 4060 Laptop 上，UR Fall 离线推理在 640×240 裁剪图上平均约 9 ms/帧（每 3 帧取 1 帧，约 10 fps）。本机 Integrated Camera 实测原始采集约 14.7 fps，默认 stride 3 时有效采样约 4.9 次/秒，平均推理 16.6 ms/帧（640×480 全幅）；20.8 秒内没有触发报警。真实跌倒、RTSP/网络摄像头、长期延迟、内存和丢线测试尚未完成。

**问：真实摄像头测到了什么程度？**

答：只用本机 Integrated Camera 做了 20.8 秒采集/推理链路短测：101 个采样帧都检出了人体，摄像头和检测会话状态、心跳切换正常，0 次报警。没有做真实跌倒动作、不同光照/遮挡、RTSP、长时间运行和准确率评估，因此不能把这次测试当作真实跌倒识别性能验证。

**问：底座 ODPlatform 做了什么，你自己做了什么？**

答：ODPlatform 0.2.0 是课程提供的底座；本项目在底座之外实现跌倒规则、检测工作进程、实时流/冷却/幂等、后端业务闭环、本地界面、检测会话、通知发件箱等。论文和答辩必须按 [ODPlatform 对接说明](odplatform-alignment.md) 明确边界。

**问：为什么数据库里没有全部设计和联系人通知？**

答：`system_configs` 仍未实现；联系人表和渠道字段已建立，但短信/电话/微信网关还没有接入，当前只用可本地验证的 Webhook 通道。相关边界在 [数据库设计](database-design.md)、[账号、老人档案与紧急联系人管理](profile-management.md) 和 [Webhook 通知文档](webhook-notifications.md) 中均有说明。

## 6. 演示故障排查

| 现象 | 处理 |
|---|---|
| 端口 8010 被占用 | 换端口启动，例如 8011，并同步修改 worker 的 `--api-url` |
| 登录后看不到事件 | 确认事件属于当前账号绑定的老人；管理员可在监护关系页检查绑定 |
| 家庭成员界面仍显示旧登录 | 页面使用 `sessionStorage`，每个标签页独立；重新刷新或重新登录 |
| Webhook 终端没有输出 | 确认接收器端口、`FALL_NOTIFY_WEBHOOK_URL` 在后端启动前设置，且告警是在设置之后创建的 |
| `/api/v1/notifications` 为空 | 检查是否配置了 Webhook；没有配置时不会产生发件箱条目 |
| 检测工作进程没有创建会话 | 需要 `--camera-id` 和 `--api-url`，并且是流式模式；离线 `--video` 不自动创建检测会话 |
| 摄像头无法解析视频源 | 在“摄像头与监护”页维护 `stream_url`，或用 `--stream-source` 覆盖 |
| 截图接口返回 404 | 确认 `--evidence-dir` 位于 `backend/data/evidence` 下，或使用默认目录 |
| 工作进程报老人冲突 | `--elder-id` 与摄像头档案所属老人不一致；删除冲突参数或修改档案 |
| 页面样式/脚本异常 | 运行 `node --check backend\app\static\app.js`，查看浏览器控制台和后端 `/health` |
| 页面看不到“启动检测/停止检测”按钮 | 旧的后端进程还没有加载新代码，需要停止后端后重新启动；确认使用管理员登录并进入“档案管理 → 摄像头与监护” |
| 启动检测失败 | 查看摄像头列表中的失败原因和 `backend/data/logs/detection-camera-{id}.log`；确认视频源已配置、未被其他程序占用，且 `FALL_DETECTION_API_URL` 与实际后端端口一致 |

## 7. 验收清单

- [ ] 后端 20 项测试通过；
- [ ] 规则/流式/工作进程配置 28 项测试通过；
- [ ] 如本机有 Node，`node --check backend/app/static/app.js` 通过；
- [ ] 管理员、家属、社区三种账号可以登录；
- [ ] 事件 → 语音确认 → 告警 → 接警 → 工单 → 完成 → 复核闭环可演示；
- [ ] 家属数据范围正确，管理页面可用；
- [ ] 摄像头档案模式可以读取所属老人/视频源，并登记检测会话；
- [ ] 管理员可在页面“档案管理 → 摄像头与监护”启动/停止检测，并看到状态变化；
- [ ] 如本机摄像头可用，真实采集、推理、会话心跳和状态切换链路已验证；
- [ ] Webhook 通知可以在本地接收器看到；
- [ ] 论文/答辩引用数据以 [实验记录与系统验证汇总](experiment-summary.md) 为准；
- [ ] 已明确说明 ODPlatform 底座边界、探索性结果和当前限制。

## 8. 相关资料

- [实验记录与系统验证汇总](experiment-summary.md)
- [需求分析与项目范围](requirements-analysis.md)
- [系统架构与模块接口设计](system-design.md)
- [数据库设计](database-design.md)
- [后端服务说明](../backend/README.md)
- [本地操作界面与登录鉴权](local-ui-auth.md)
- [前端控制摄像头检测的启动与停止](frontend-camera-control.md)
