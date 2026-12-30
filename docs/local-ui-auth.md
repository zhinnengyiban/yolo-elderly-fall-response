# 本地操作界面与登录鉴权

## 1. 已实现功能

### 登录与角色

- `POST /api/v1/auth/login`：用户名密码登录，返回 JWT；
- `GET /api/v1/auth/me`：获取当前登录用户；
- 密码使用 PBKDF2-HMAC-SHA256 加盐哈希保存，不保存明文；
- 除登录和健康检查外，业务接口都要求：

```http
Authorization: Bearer <access_token>
```

角色权限：

| 操作 | 允许角色 |
|---|---|
| 创建事件、提交语音确认（设备模拟） | ADMIN |
| 查看事件/老人/统计 | ADMIN、FAMILY、COMMUNITY |
| 管理摄像头、监护关系，查看账号列表 | ADMIN |
| 家属级告警接警 | FAMILY、ADMIN |
| 社区级告警接警 | COMMUNITY、ADMIN |
| 手动升级告警、执行超时升级扫描 | ADMIN |
| 工单接单、到场、处置、完成、取消 | ADMIN、FAMILY、COMMUNITY |
| 人工复核真跌倒/误报 | ADMIN、FAMILY、COMMUNITY |

> 数据范围：家属账号只可访问通过 `elder_guardians` 绑定的老人数据；管理员和社区人员当前可访问全部老人数据。未绑定老人按 ID 访问时返回 403 `FORBIDDEN_DATA`。详见 [摄像头点位、监护关系与数据级权限](cameras-and-permissions.md)。

### 本地单页界面

后端直接托管 `backend/app/static/` 下的原生 HTML/CSS/JS，无需 Node 构建或外部 CDN，离线环境也能用。

访问：

```text
http://127.0.0.1:8010/
```

页面功能：

1. 登录/退出，顶部显示当前账号和角色；
2. 统计卡片：事件总数、待处理事件、告警数、待接单工单、真跌倒、误报、误报率、平均接警耗时；
3. 左侧事件列表，可按时间查看自动刷新；
4. 事件详情：
   - 报警截图（通过带鉴权的快照接口加载）；
   - 语音确认状态，管理员可模拟报平安、主动呼救、手动取消、超时无应答；超过截止时间仍无人应答时，后台自动标记超时；
   - 告警状态，家属/社区可接警并自动生成工单，管理员可升级社区；
   - 工单状态机按钮：接单、到场、开始处置、完成处置、取消工单；
   - 人工复核：确认真跌倒或标记误报；
5. 管理员可点击“模拟检测报警”创建演示事件；正式事件由检测工作进程创建。
6. 家属登录后只加载已绑定老人的事件、看板和工单，事件列表副标题会提示当前数据范围；管理员和社区人员不受此限制。
7. 管理员顶部提供“档案管理”标签：可新增和编辑摄像头点位，按老人查看、添加、更新或移除监护关系；家属和社区账号不显示该标签。

## 2. 启动方式

```powershell
# 初始化演示账号（同时设置已知密码）
.venv\Scripts\python.exe scripts\seed_backend_demo.py

# 启动服务
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010
```

打开 http://127.0.0.1:8010/

演示账号：

| 账号 | 密码 | 角色 |
|---|---|---|
| `admin1` | `admin123` | ADMIN |
| `family1` | `family123` | FAMILY（绑定演示老人） |
| `family2` | `family123` | FAMILY（绑定演示老人二） |
| `community1` | `community123` | COMMUNITY |

这些账号只用于本机演示，部署前必须修改密码和 JWT 密钥。

## 3. 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `FALL_JWT_SECRET` | 内置开发默认值 | JWT 签名密钥，正式使用必须设置随机长字符串 |
| `FALL_TOKEN_EXPIRE_MINUTES` | 480 | 令牌有效分钟数 |
| `FALL_VOICE_TIMEOUT_SECONDS` | 15 | 语音确认等待秒数 |
| `FALL_FAMILY_ACK_TIMEOUT_SECONDS` | 60 | 家属接警超时秒数 |
| `FALL_SCHEDULER_INTERVAL_SECONDS` | 2 | 后台超时扫描间隔秒数 |
| `FALL_SCHEDULER_ENABLED` | 1 | 是否启用后台超时调度；设为 `0` 关闭 |
| `FALL_DATABASE_URL` | `sqlite:///backend/data/fall_system.db` | 数据库地址 |

## 4. 检测工作进程调用

工作进程改为先登录管理员账号拿到令牌，再创建事件：

```powershell
.venv\Scripts\python.exe scripts\detection_worker.py `
  --video ..\ODPlatform\data\raw\urfall\fall-01-cam0.mp4 `
  --elder-id 1 --camera-id 1 `
  --api-url http://127.0.0.1:8010 `
  --api-username admin1 --api-password admin123
```

若摄像头档案已经维护所属老人和视频源，流式模式可直接用 `--camera-id 1` 代替 `--elder-id` 和 `--stream-source`，工作进程会通过此接口读取档案并同步在线状态；详见 [检测工作进程](detection-worker.md)。

## 5. 验证结果

- 后端测试：**10 项通过**（新增摄像头与监护关系管理、家属数据隔离测试）
- 真实 Uvicorn 启动验证：
  - `/health` 正常；
  - `/` 返回登录页；
  - `/api/v1/auth/login` 用 `admin1/admin123` 登录成功；
  - 带鉴权的检测工作进程处理 `fall-01`，报警后成功创建事件 id=1；
  - 管理员提交语音 `HELP`，事件进入 `ALARMING`；
  - 家属接警成功，告警 `ACKNOWLEDGED`，自动生成 `PENDING` 工单；
  - 带鉴权的截图接口返回 `image/jpeg`（21808 字节）。
- 后台调度真实服务验证：将语音超时设为 2 秒、家属接警超时设为 3 秒后，不进行任何人工操作，事件约 2.3 秒自动变为超时无应答并生成家属告警，约 5.4 秒自动升级为社区告警。
- 管理界面运行时验证：用 jsdom 执行真实页面脚本并连接真实后端，验证管理员登录、标签切换、摄像头新增/编辑、监护关系新增/移除，以及 family1 登录后管理标签隐藏。
- 前端脚本通过 Node 语法检查（`node --check`）。

浏览器自动化的界面截图验证因访问授权超时未完成；页面 HTML/JS/CSS 资源加载、JS 语法和所有业务接口已验证。

## 6. 当前限制

1. 没有前端框架工程和自动化 UI 测试，当前为原生单页原型；
2. JWT 默认密钥是开发值，正式使用必须通过环境变量替换；
3. 家属数据范围已实现，管理员已有摄像头/监护关系管理页面；但没有账号创建、密码重置、老人建档和联系人管理页面，社区人员没有辖区范围；
4. 语音确认仍由管理员在页面上模拟设备提交，没有真实语音识别；
5. 流式检测和事件冷却已实现，但只用本地视频模拟流验证，尚未用真实摄像头或 RTSP 设备实测；工作进程重启后冷却状态不保留；
6. 通知只是站内日志，没有接入短信/微信/电话；
7. 后台调度器运行在 FastAPI 进程内，当前只适合单进程演示；工单超时重派和工单超时提醒尚未实现。

## 7. 下一步

1. 用真实摄像头/RTSP 设备验证流式检测，并补跨进程冷却；
2. 补账号和老人的管理界面，以及联系人档案；
3. 增加真实通知渠道和工单超时调度；
4. 完善社区辖区数据范围、账号管理和前端交互测试。
