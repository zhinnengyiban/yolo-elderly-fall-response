# 跌倒规则原型与事件级评估

## 1. 这一步做了什么

在已有姿态 JSONL 和事件清单初稿的基础上，实现多帧跌倒判定规则，并逐段评估“是否报警”。

- 输入：`scripts/run_pose_inference.py` 输出的逐帧姿态 JSONL
- 事件真值来源：`manifest.draft.csv`（由官方深度标签自动生成的初稿）
- 姿态模型：`yolo11n-pose.pt`（预训练权重，未重新训练）
- 采样：每 3 帧取 1 帧（约 10 fps）
- 裁剪：UR Fall `cam0` 右半边 RGB（320×240）

规则代码：

- [fall_rule.py](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/scripts/fall_rule.py>)
- [evaluate_fall_rule.py](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/scripts/evaluate_fall_rule.py>)
- 单元测试：[test_fall_rule.py](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/tests/test_fall_rule.py>)

## 2. 规则流程

### 2.1 检测清理与跟踪

1. 去掉被更大的人体框包含、面积小于大框 60% 的局部重复框；
2. 用 IoU 和中心点距离做简单多目标跟踪，每个人单独维护一条轨迹；
3. 观测间隔不超过 1 秒的轨迹才参与关联，支持画面中存在旁观者；
4. 每个轨迹独立运行规则，任意轨迹报警即视为该视频报警。

### 2.2 特征

- **头部高度**：鼻、双眼、双耳中可见关键点的置信度加权平均 y 坐标，除以画面高度；站立时约 0.2，倒地时约 0.8；
- **头部下降速度**：当前头部高度减去过去 1.2 秒内的最低头部高度；
- **人体框宽高比**：宽 / 高；站立约 0.35～0.6，躺地约 1.3～2.5；
- **躯干倾角**：肩中点到髋中点的连线与竖直方向夹角，作为辅助证据。

躺地时左右关键点容易翻转，躯干倾角会出现不稳定跳变，因此没有把躯干倾角作为唯一硬条件，而是结合头部骤降、框宽高比和持续低姿态判断。

### 2.3 状态机

```text
正常
  → 头部在 1.2 秒内上升 ≥ 0.30（记录骤降）
  → 0.4 秒内出现横向倒地姿态（宽高比 ≥ 1.20 且头部处于低位）
  → 候选事件
  → 0.8 秒持续窗口内，至少 60% 的观测（至少 2 帧）仍为倒地姿态
  → 确认跌倒报警
```

持续阶段的倒地判定允许两类补充证据：

- 头部关键点缺失时，需要更强的横向证据（宽高比 ≥ 1.20）；
- 头部仍可检测且躯干倾角 ≥ 60°、宽高比 ≥ 0.9 时可作为辅助躺地证据。

候选事件若在持续窗口内不满足条件则撤销，并继续向后搜索。

## 3. 参数

| 参数 | 默认值 | 含义 |
|---|---:|---|
| `head_threshold` | 0.30 | 1.2 秒内头部归一化高度的最小上升量 |
| `head_window` | 1.2 s | 头部骤降回看窗口 |
| `trigger_aspect` | 1.20 | 触发候选的最小人体框宽高比 |
| `sustain_aspect` | 1.05 | 持续确认允许的最小宽高比 |
| `head_min` | 0.55 | 低位头部归一化高度阈值 |
| `sustain` | 0.8 s | 触发后持续确认时长 |
| `memory` | 0.4 s | 头部骤降后可关联倒地姿态的时间 |
| `frame_height` | 240 px | 头部高度归一化的画面高度 |

## 4. 评估方法

事件级指标按每段视频是否报警统计：

- FALL：报警即算召回；
- LIE_DOWN（16 段）和 ADL（24 段）：报警即算误报事件；
- 报警延迟：报警时间减去事件清单中的 `fall_time_s`（首个倒地帧）。

同一姿态 JSONL 上对比两组姿态检测置信度阈值（规则参数相同）：

| 姿态阈值 | 姿态检出帧 | FALL 检出 | 负样本误报 | 平均延迟 | 延迟范围 |
|---|---:|---:|---:|---:|---:|
| 0.25 | 84.24% | 26/30（86.7%） | 0/40 | 0.69 s | 0.40～1.03 s |
| 0.15 | 88.39% | **29/30（96.7%）** | **0/40** | 0.70 s | 0.40～1.60 s |

最终默认使用 **姿态阈值 0.15 + 规则参数**。0.15 阈值下 29 段跌倒均报警，16 段 LIE_DOWN 与 24 段 ADL 均未报警。

结果文件（不进 Git）：

- [conf015 逐视频结果](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/datasets/processed/urfall_rule/rule_conf015/rule_results.csv>)
- [conf015 指标](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/datasets/processed/urfall_rule/rule_conf015/rule_metrics.json>)
- [conf025 逐视频结果](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/datasets/processed/urfall_rule/rule_conf025/rule_results.csv>)
- [conf025 指标](<C:/Users/LENOVO/Documents/deepseek-harness/default-workspace/yolo-elderly-fall-response/datasets/processed/urfall_rule/rule_conf025/rule_metrics.json>)

## 5. 漏报与误报分析

### 漏报

唯一漏报是 `fall-21-cam0.mp4`：老人朝镜头方向倒下，1.4 秒后大部分身体已出画，后续检测只看到局部身体，置信度低或被漏检，无法满足完整头部骤降和横向框条件。这是当前单摄像头视野和姿态检测的共同边界，不是调参能可靠解决的。

### 误报

- LIE_DOWN 0/16：上床、下地等慢速躺卧没有触发；
- ADL 0/24：行走、弯腰、下蹲、坐下等没有触发。

在开发过程中，`adl-32`、`adl-39` 两段慢速到床/垫子边躺下的动作曾因“头部在 1.2 秒窗口内上升较大 + 后续横向框”产生误报；把头部骤降记忆窗口改为 0.4 秒、触发宽高比提高到 1.20 后消失。

## 6. 必须说明的局限

1. **探索性结果，不是泛化性能**：参数是在同一批 UR Fall 70 段上调试的，没有按人员独立的验证/测试划分，不能把 96.7% 当作最终准确率，更不能当作老人真实场景性能。
2. **事件清单是初稿**：起点/倒地时刻来自官方深度特征自动标签，尚未完成逐段人工复核。
3. **数据规模小且场景单一**：70 段视频，受试者身份未标出，不能拆分独立人员集。
4. **姿态模型未在本数据上训练/微调**：使用的是 COCO 预训练权重，没有关键点真值 mAP。
5. **规则准确率仅来自离线评估**：检测工作进程已支持摄像头/RTSP 流和冷却（见 [实时流检测](realtime-stream.md)），并完成了本机 Integrated Camera 20.8 秒的采集/推理链路短测（见 [真实摄像头实测记录](real-camera-test.md)，未安排真实跌倒动作）；但实时模式复用同一组离线参数，尚未用真实摄像头视角、低照度、遮挡和真正老年人动作重新评估，也没有 30 fps 下的独立精度结果。
6. **跟踪较简单**：只靠 IoU 和中心点，没有卡尔曼滤波、ReID 或长期丢失恢复。
7. **无场景区域约束**：床、沙发等区域规则尚未实现，本结果只是姿态规则的早期基线。

## 7. 复现

```powershell
# 1. 姿态推理（项目独立 .venv 中）
python scripts/run_pose_inference.py `
  --videos-dir ..\ODPlatform\data\raw\urfall `
  --manifest ..\ODPlatform\runs\urfall\manifest\20261229-195804-a445\manifest.draft.csv `
  --output datasets\processed\urfall_pose\yolo11n-pose_stride3_conf015.jsonl `
  --stride 3 --conf 0.15

# 2. 事件级评估（标准库即可）
python scripts/evaluate_fall_rule.py `
  --pose-jsonl datasets\processed\urfall_pose\yolo11n-pose_stride3_conf015.jsonl `
  --manifest ..\ODPlatform\runs\urfall\manifest\20261229-195804-a445\manifest.draft.csv `
  --output-dir datasets\processed\urfall_rule\rule_conf015

# 3. 单元测试
python -m unittest discover -s tests -v
```

## 8. 下一步

1. 人工复核事件清单初稿，形成最终事件真值；
2. 补充床、沙发等区域约束，减少不同房间场景的误报；
3. 用摄像头/RTSP 采集真实场景数据，复核流式检测的阈值、延迟和误报，并补充跨进程冷却；
4. 如果继续做模型训练，需要补充带关键点标注的数据和独立的验证/测试划分。
