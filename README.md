# 基于 YOLO 的居家老人跌倒检测与呼救响应系统

毕业设计项目，实现居家场景下的人体姿态检测、跌倒事件判定、语音确认、分级告警与处置工单闭环。

本项目以课程提供的 **ODPlatform 0.2.0** 为底座进行扩展：底座的职责与自研部分见
[ODPlatform 对接说明](docs/odplatform-alignment.md)。论文和答辩中必须如实说明底座来源。

## 核心思路

姿态模型只负责检测人体框和关键点，**跌倒由连续多帧的规则判定**，不把“跌倒”当作单帧类别。这样能区分跌倒与弯腰、下蹲、坐下、躺床等相似动作。

```text
视频文件/摄像头 → YOLO-Pose 姿态检测 → 多帧跌倒判定
→ 语音确认 → 分级告警 → 处置工单 → 回放复核与统计
```

## 项目文档

| 文档 | 内容 |
|---|---|
| [需求分析与项目范围](docs/requirements-analysis.md) | 用户、场景、功能范围、业务流程、验收标准 |
| [系统架构与模块接口设计](docs/system-design.md) | 技术选型、模块划分、状态机、REST 接口 |
| [数据库设计](docs/database-design.md) | 当前 15 张实现表、关系、约束与统计口径（system_configs 待实现） |
| [数据集方案与标注规范](docs/dataset-plan.md) | 数据来源、COCO-17 标注规则、划分与质检 |
| [ODPlatform 对接说明](docs/odplatform-alignment.md) | 平台底座边界、当前扩展与后续实现分工 |
| [姿态检测基线记录](docs/pose-baseline.md) | 预训练 YOLO-Pose 全量 70 段视频的检出率与阶段统计 |
| [跌倒规则原型与事件级评估](docs/fall-rule-eval.md) | 头部骤降、横向姿态、持续确认规则、阈值对比与探索性结果 |
| [后端告警处置闭环原型](docs/backend-prototype.md) | SQLite 表、事件/告警/工单状态机、后台超时调度、REST 接口与测试结果 |
| [检测工作进程与后端联动](docs/detection-worker.md) | 视频检测 → 报警截图 → HTTP 创建事件，以及使用参数 |
| [实时摄像头/RTSP 流检测与事件去重](docs/realtime-stream.md) | 流式输入、滚动缓冲、冷却、重连、幂等键与验证结果 |
| [真实摄像头短时实测记录](docs/real-camera-test.md) | 本机 Integrated Camera 采集、推理、会话心跳和状态切换实测 |
| [摄像头点位、监护关系与数据级权限](docs/cameras-and-permissions.md) | 摄像头档案、老人-家属绑定、角色数据范围与管理接口 |
| [检测会话、心跳与异常状态恢复](docs/detection-sessions.md) | 检测会话生命周期、心跳、超时恢复、工作进程指标与接口 |
| [前端控制摄像头检测的启动与停止](docs/frontend-camera-control.md) | 管理员页面启停摄像头、子进程管理、状态判断与真实联调 |
| [实时摄像头画面与本机语音确认](docs/live-preview-and-voice.md) | 管理员实时画面、Windows 中文语音询问/识别与验证 |
| [本地 Webhook 告警通知](docs/webhook-notifications.md) | 通知发件箱、Webhook 投递、失败重试、本地接收器与验证 |
| [账号、老人档案与紧急联系人管理](docs/profile-management.md) | 管理员创建/停用账号、老人建档、联系人配置及数据范围衔接 |
| [本地操作界面与登录鉴权](docs/local-ui-auth.md) | JWT 登录、角色权限、单页界面功能与运行验证 |
| [实验记录与系统验证汇总](docs/experiment-summary.md) | 论文可引用的数据、指标、测试结果和表述边界 |
| [答辩演示与验收指南](docs/defense-demo-guide.md) | 演示前检查、分步演示脚本、答辩问答和故障排查 |

答辩准备建议先看[实验记录与系统验证汇总](docs/experiment-summary.md)确认可引用结论，再按[答辩演示与验收指南](docs/defense-demo-guide.md)彩排。

## 目录结构

```text
backend/      FastAPI 业务后端、SQLite 与原生单页操作界面
configs/      配置模板
scripts/      数据集校验、推理评估、检测工作进程和本地演示脚本
docs/         设计文档
datasets/     原始数据与训练数据（不提交仓库）
```

## 脚本

```bash
# 校验 YOLO-Pose 数据集
python scripts/check_dataset.py pose ../datasets/pose

# 校验事件清单
python scripts/check_dataset.py events ../datasets/events/manifest.csv \
    --clips-dir ../datasets/events/clips

# 按 subject+scene 分组划分，防止数据泄漏
python scripts/split_dataset.py ../datasets/events/manifest.csv \
    --out-dir ../datasets/splits --seed 42

# 用预训练 YOLO-Pose 对 UR Fall 右侧 RGB 做离线姿态推理
python scripts/run_pose_inference.py \
    --videos-dir ../ODPlatform/data/raw/urfall \
    --output ../datasets/processed/urfall_pose/pose.jsonl \
    --weights models/pretrained/yolo11n-pose.pt --stride 3 --conf 0.25

# 事件级跌倒规则评估
python scripts/evaluate_fall_rule.py \
    --pose-jsonl ../datasets/processed/urfall_pose/yolo11n-pose_stride3_conf015.jsonl \
    --manifest ../ODPlatform/runs/urfall/manifest/20261229-195804-a445/manifest.draft.csv \
    --output-dir ../datasets/processed/urfall_rule/rule_conf015

# 视频检测并创建后端事件（需先启动后端）
python scripts/detection_worker.py \
    --video ../ODPlatform/data/raw/urfall/fall-01-cam0.mp4 \
    --elder-id 1 --camera-id 1 --api-url http://127.0.0.1:8010 \
    --api-username admin1 --api-password admin123

# 流式检测（本地视频模拟流；摄像头/RTSP 用法见 docs/realtime-stream.md）
python scripts/detection_worker.py \
    --stream-source ../ODPlatform/data/raw/urfall/fall-01-cam0.mp4 \
    --elder-id 1 --camera-id 1 --cooldown-seconds 60 \
    --api-url http://127.0.0.1:8010 \
    --api-username admin1 --api-password admin123

# 按摄像头档案运行（自动解析所属老人和视频源，并同步在线状态）
python scripts/detection_worker.py \
    --camera-id 1 --api-url http://127.0.0.1:8010 \
    --api-username admin1 --api-password admin123

# 初始化后端演示数据并运行接口测试
python scripts/seed_backend_demo.py
python -m pytest backend/tests -q

# 启动本地 Webhook 接收器（验证告警通知；启动后端前设置 FALL_NOTIFY_WEBHOOK_URL）
python scripts/local_webhook_receiver.py --port 8765
```

后端服务启动方式见 [backend/README.md](backend/README.md)，接口文档在本地启动后的 `/docs`。

数据校验与划分脚本只依赖 Python 标准库；姿态推理、规则评估和检测工作进程依赖项目 `.venv` 中的 ultralytics、opencv、httpx 等。

## 技术路线

- 检测框架：YOLO-Pose（Ultralytics）
- 视频处理：OpenCV
- 后端：Python 3.11+ / FastAPI / SQLAlchemy
- 前端：当前为 FastAPI 托管的原生 HTML/CSS/JS 单页；Vue 3 是早期设计预案，尚未实现
- 数据库：SQLite（第一版），保留迁移 MySQL 的可能

## 隐私与安全

本项目面向毕业设计与科研原型，不替代专业医疗或紧急救援服务。

- 自采视频须取得被拍摄者同意，真实老人画面不得上传公开仓库；
- 公开展示时不得上传隐私视频、个人联系方式、账号密码或访问令牌；
- `datasets/`、`data/`、`*.mp4` 已被 `.gitignore` 排除。
