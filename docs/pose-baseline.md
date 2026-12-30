# 姿态检测基线记录

## 1. 目的与边界

本记录只验证“右侧 RGB 裁剪 + 预训练 YOLO-Pose 离线推理”这条入口是否可用，并统计采样帧的人体检出情况。

- 模型：`yolo11n-pose.pt`（Ultralytics 8.4.264，预训练 COCO 姿态权重，未在本项目重新训练）
- 权重 SHA-256：`869e83fcdffdc7371fa4e34cd8e51c838cc729571d1635e5141e3075e9319dc0`
- 输入：UR Fall `cam0` 视频右半边 RGB（原帧 640×240 → 裁剪后 320×240）
- 推理帧率：每 3 帧取 1 帧，近似 10 fps
- 人体检测置信度阈值：0.25
- 设备：NVIDIA GeForce RTX 4060 Laptop GPU，CUDA 12.6
- 运行日期：2026-12-30

配置环境（在项目目录的 `.venv` 中）：

```powershell
# PyTorch CUDA 版
uv pip install --python .venv\Scripts\python.exe `
  --index-url https://download.pytorch.org/whl/cu126 torch torchvision
# 视频处理与 YOLO
uv pip install --python .venv\Scripts\python.exe `
  --index-url https://mirrors.aliyun.com/pypi/simple/ opencv-python-headless ultralytics
```

实际导入版本：`torch 2.14.1+cu126`、`torchvision 0.29.1+cu126`、`ultralytics 8.4.264`、`opencv-python 5.1.0`、`numpy 2.5.5`。

> 当前 ODPlatform 压缩包只到 D2 数据模块，没有训练/推理命令；本基线暂用项目独立虚拟环境运行，不把它算作平台底座已有能力。正式的模型/训练管理仍需按平台规则后续接入。

## 2. 单帧冒烟测试

取 `fall-01-cam0.mp4` 第 116 帧，裁剪右侧 RGB 后检测：

- 检出 1 人，17 个关键点；
- 人体置信度约 0.33；
- 画面中人体已躺地，关键点仍能定位到躯干和四肢。

说明右半边 RGB 裁剪和姿态输出格式正确，可以继续搭建规则。

## 3. 全量姿态基线

脚本：[run_pose_inference.py](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/scripts/run_pose_inference.py>)

运行结果：

| 指标 | 数值 |
|---|---|
| 视频数 | 70 |
| 采样帧数（stride=3） | 4004 |
| 有检出帧数 | 3373 |
| 整体检出帧比例 | 84.24% |
| 平均单帧推理耗时 | 8.56 ms/帧（RTX 4060，含预处理/后处理） |
| 推理总耗时 | 38.84 秒 |

结果文件（不进 Git）：

- `datasets/processed/urfall_pose/yolo11n-pose_stride3_conf025.jsonl`
- `datasets/processed/urfall_pose/yolo11n-pose_stride3_conf025.summary.json`

补充对比：将姿态阈值降到 0.15 后，可读帧仍为 4004，检出帧增加到 3539（88.39%），平均 9.19 ms/帧，总耗时 41.76 秒。后续跌倒规则采用 0.15 的阈值，事件级结果见 [跌倒规则原型与事件级评估](fall-rule-eval.md)。

## 4. 按事件阶段的检出情况

按 `manifest.draft.csv` 的初稿时间分段统计（帧级有人/无人）：

| 分组 | 阶段 | 采样帧 | 有检出 | 检出率 | 平均最大置信度 |
|---|---|---|---:|---:|---:|
| ADL | 通用日常活动 | 1489 | 1302 | 87.4% | 0.706 |
| FALL | 跌倒前（start 之前） | 404 | 404 | 100.0% | 0.914 |
| FALL | 跌倒过渡（start～fall_time） | 300 | 284 | 94.7% | 0.817 |
| FALL | 倒地后（fall_time 之后） | 307 | 249 | 81.1% | 0.534 |
| LIE_DOWN | 躺卧事件期间 | 763 | 477 | 62.5% | 0.434 |
| LIE_DOWN | 事件外 | 741 | 657 | 88.7% | 0.754 |

其他现象：

- 有 **90 个采样帧**出现超过 1 个人体检测，约 2.25%，后续需要选择主目标或做跟踪去重；
- 检出率最低的视频是 `adl-30`（54.5%）、`adl-22`（56.2%）、`adl-23`（56.8%），多出现在躺卧或身体被遮挡阶段；
- 部分 `fall` 序列倒地后检出率也只有约六成。

## 5. 对规则设计的直接影响

1. **不能用单帧关键点缺失就判定“没跌倒”**：先做短时跟踪/插值，再累计连续多帧的躯干倾角、头部高度变化和静止时长。
2. **躺地阶段置信度低**：FALL 倒地后平均最大置信度 0.534，LIE_DOWN 事件期间只有 0.434；需要测试更低阈值（如 0.15/0.20）或使用更强姿态模型，以召回率和误报代价做对比。
3. **多人检测需要主目标选择**：按人体框大小、轨迹连续性和区域规则选择老人主体，避免背景中重复框触发规则。
4. **UR Fall 的 LIE_DOWN 是重要困难负样本**：躺卧/下床动作的姿态与跌倒后相似，规则必须结合场景区域（床/沙发）和持续时间区分。
5. **当前没有关键点真值**：以上只是“人体是否检出”的统计，不能当作姿态关键点精度/mAP，也不能称为跌倒检测准确率。

## 6. 下一步

1. 在样本更清晰的验证片段上比较阈值 0.15、0.20、0.25 和模型 `n/s` 的检出率与速度；
2. 实现简单跟踪与多帧特征（躯干倾角、头部高度、静止时长）；
3. 用事件级指标评估规则：跌倒召回率、误报事件数，而不是只看框或关键点；
4. 需要重新训练模型时，补充带关键点标注的数据集和独立的训练/测试划分。
