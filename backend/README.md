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

输出会列出家属、社区人员、管理员和老人的 ID；登录后由令牌识别操作人，创建事件时使用 `elder_id`。
演示账号：`admin1/admin123`、`family1/family123`、`community1/community123`。

## 启动接口

```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010
```

打开接口文档：http://127.0.0.1:8010/docs
健康检查：http://127.0.0.1:8010/health
本地操作界面：http://127.0.0.1:8010/

> 当前已有登录和 JWT 角色鉴权，但仍只适合本机演示；正式部署必须设置 `FALL_JWT_SECRET`，并补充数据级权限与 HTTPS。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest backend\tests -q
```

## 核心闭环

先调用 `POST /api/v1/auth/login` 获取令牌；除健康检查和登录外，下面的请求都要带 `Authorization: Bearer <token>`。

```text
POST /api/v1/events                     创建疑似事件，进入 AWAITING_RESPONSE
POST /api/v1/events/{id}/voice-response 报平安→DOWNGRADED；主动呼救/超时→ALARMING + 告警
POST /api/v1/alerts/{id}/acknowledge    接警并自动生成 PENDING 工单
POST /api/v1/work-orders/{id}/accept    接单
POST /api/v1/work-orders/{id}/arrive    到场
POST /api/v1/work-orders/{id}/start     开始处置
POST /api/v1/work-orders/{id}/complete  完成处置，事件/告警自动关闭
POST /api/v1/events/{id}/review         人工复核 TRUE_FALL/FALSE_ALARM
GET  /api/v1/dashboard/summary          统计看板
```

超时检查：`POST /api/v1/alerts/escalate-overdue` 可手动触发扫描；正式运行时后续接入后台定时任务。

视频检测工作进程在项目根目录运行：

```powershell
.venv\Scripts\python.exe scripts\detection_worker.py `
  --video ..\ODPlatform\data\raw\urfall\fall-01-cam0.mp4 `
  --elder-id 1 --camera-id 1 --api-url http://127.0.0.1:8010 `
  --api-username admin1 --api-password admin123
```

详见 [检测工作进程与后端事件联动](../docs/detection-worker.md)。
界面与鉴权说明见 [本地操作界面与登录鉴权](../docs/local-ui-auth.md)。
