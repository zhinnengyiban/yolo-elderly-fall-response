# 数据来源登记

记录本项目实际使用的数据集、来源地址、许可与引用方式。论文中必须按此引用，不得声称数据为自制。

## 已下载

### UR Fall Detection Dataset（URFD）

| 项目 | 内容 |
|---|---|
| 提供方 | University of Rzeszów，Michał Kępski |
| 主页 | https://fenix.ur.edu.pl/~mkepski/ds/uf.html |
| 内容 | 70 段序列：30 段跌倒 + 40 段日常活动（ADL） |
| 设备 | 2 台 Microsoft Kinect（cam0 正对、cam1 顶装），含深度图与加速度数据 |
| 本仓库已用 | 下载 `cam0` 的 mp4 视频（`fall-01..30-cam0.mp4`、`adl-01..40-cam0.mp4`） |
| 存放位置 | `datasets/raw/urfall/`（已被 `.gitignore` 排除） |
| 许可 | CC BY-NC-SA 4.0，仅限非商业学术用途 |
| 引用 | Bogdan Kwolek, Michal Kepski, *Human fall detection on embedded platform using depth maps and wireless accelerometer*, Computer Methods and Programs in Biomedicine, 117(3), 2014, pp. 489–501. |

**已下载并校验（2026-12-29）：**

```text
文件数：70（fall-01~30-cam0.mp4、adl-01~40-cam0.mp4）
总大小：96,963,523 字节（约 92.5 MB）
单文件：393,784 ~ 3,306,896 字节
文件头：70/70 均为合法 mp4（ftyp）
失败：0
```

校验只确认了文件完整和格式合法，**尚未验证每段视频能否正常解码、时长和对应用例是否与官方说明一致**。

**实际抽帧核对（2026-12-29）：** 70 段视频均可正常解码，分辨率均为 640×240、30 fps。`cam0` 的 mp4 画面是**左侧深度图与右侧彩色 RGB 画面并排**，不是纯 RGB 画面；后续做姿态检测需要先裁出右侧 RGB 区域（约 `x=320..640`），不能直接把整帧当作彩色图输入。

## 官方逐帧标签（用于事件时刻的初值）

UR Fall 页面还提供两份由深度图特征提取得到的逐帧标签表，已下载到 `ODPlatform/data/raw/urfall/labels/`：

- `urfall-cam0-falls.csv`
- `urfall-cam0-adls.csv`

无表头，列依次为：序列名、帧号、姿态标签、若干深度特征。姿态标签含义：

| 标签 | 含义 |
| --- | --- |
| -1 | 未倒地 |
| 0 | 正在跌倒的过渡姿态 |
| 1 | 倒地 |

核对结果（2026-12-29）：

- 30 段 fall 视频的标签行数与视频帧数全部一致；
- fall 标签分布：`-1` 1192 帧、`0` 900 帧、`1` 903 帧，30 段均至少出现一次 `1`；
- **40 段 ADL 中有 16 段出现 `0` 或 `1`**，且部分 ADL 的标签行数少于视频帧数；
- 抽查 `adl-10` 为走向床并躺下，`adl-31` 为下到地面后起身等动作。

因此不能把全部 ADL 当作“非跌倒负样本”：其中 16 段包含躺卧/下地等困难负样本，必须结合预览图逐段确认，再标为 `LIE_DOWN` 等类别。`fall` 序列可先用 `0` 的起始帧和首个 `1` 帧作为跌倒开始/倒地时刻的候选初值，但标签来自深度特征自动计算，仍需人工抽查确认后才能作为最终真值写入 `manifest.csv`。

## 事件清单初稿（2026-12-29）

`odp fall manifest urfall` 生成：

```text
runs/urfall/manifest/20261229-195804-a445/manifest.draft.csv
```

- 70 段：FALL 30、LIE_DOWN 16、ADL 24；
- 已通过 `scripts/check_dataset.py events` 校验；
- 抽查 `fall-01`：初稿跌倒开始 2.733 s、倒地时刻 3.733 s，预览中 3.4 s 仍为跪姿、3.9 s 已倒地，基本吻合；
- 抽查 `adl-10`：初稿 5.633～10.0 s 为 LIE_DOWN，预览显示从坐地/上床到躺下；
- 抽查 `adl-31`：初稿 3.133～8.333 s 为 LIE_DOWN，预览显示下到地面、躺地后起身；
- 受试者身份未在数据页给出，初稿统一为同一分组；**不能据此拆出人员独立的训练/测试集**。

**为什么选它：**
- 视频是真实室内场景、固定机位，和本项目“居家固定摄像头”设定接近；
- 跌倒与 ADL 分开，天然适合做事件级测试集；
- cam0 正对视角与家庭摄像头安装方式相似；
- 体积小（约 90 MB），本地可完整复现。

**局限：**
- 受试者为年轻成年人，非真实老人，动作幅度与老人不同；
- 场景单一（同一房间），光照条件变化少；
- 分辨率较低，远景小目标检测难度有限；
- 不含弯腰、下蹲等本项目最关心的易混负样本，需要自采补齐。

## 已确认但未下载

### Multiple Cameras Fall Dataset（MCF）

| 项目 | 内容 |
|---|---|
| 提供方 | DIRO, Université de Montréal |
| 主页 | https://www.iro.umontreal.ca/~labimage/Dataset/ |
| 内容 | 24 个场景 × 8 台 IP 摄像机，前 22 个含跌倒与干扰事件 |
| 完整包 | `dataset.zip`，约 3.78 GB |
| 单场景包 | `chute-zip/chute01.zip` 等，单场景约 180 MB |
| 许可 | 需按技术报告引用；使用前确认学术用途 |
| 引用 | E. Auvinet, C. Rougier, J. Meunier, A. St-Arnaud, J. Rousseau, *Multiple cameras fall dataset*, Technical report 1350, DIRO – Université de Montréal, July 2010. |

**暂不下载原因：** 体积大，且 8 路视角对第一版单摄像头目标收益有限。后续需要多视角对比实验时，可按场景单独下载 2~3 个。

### 其他候选（未核实可用性）

以下数据集在论文中常被引用，但本次**未访问验证**，使用前需自行确认链接与许可：

- Le2i Fall Detection Dataset（原 CNRS 页面可能已下线，存在第三方镜像）；
- CAUCAFall（Mendeley Data / Kaggle）；
- UP-Fall Detection Dataset（含摄像头与可穿戴数据）；
- SisFall、FallAllD：仅加速度计数据，**不能用于视觉方案**。

## 数据使用原则

1. `datasets/` 整个目录不进 Git，已确认被 `.gitignore` 排除；
2. 不在仓库、论文附件或演示视频中分发原始视频；
3. 论文中写明数据集名称、版本、许可和引用；
4. 自采数据须单独登记同意书与拍摄日期；
5. 第三方数据不得用于商业用途。

## 待补数据

| 缺口 | 原因 | 建议做法 |
|---|---|---|
| 弯腰、下蹲、蹲坐、缓慢坐下 | URFD 的 ADL 不含这些本项目最易误报的动作 | 自采，每人每动作 3~5 次 |
| 躺床、盖被子 | 老人真实高发场景，URFD 缺失 | 自采，注意隐私与同意 |
| 老人体型与缓慢动作 | URFD 受试者为年轻人 | 尽量找年长亲属在同意前提下模拟，或明确在论文中声明局限 |
| 低照度、逆光 | URFD 光照条件单一 | 自采，或作为已知边界写入论文 |
| 姿态训练用逐帧标注 | 当前只有视频，没有关键点标注 | 用预训练模型半自动标注后人工修正 |

## 下一步

1. 视频下载完成后运行完整性检查（文件大小、mp4 文件头）；
2. 抽取帧并人工确认每段视频的跌倒起始与触地时刻，填写 `events/manifest.csv`；
3. 用 `scripts/check_dataset.py events` 校验清单；
4. 需要补充的负样本按上表自采。
