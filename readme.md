场地上有一个额外的需求，想要通过摄像头判断传送带上有没有滞留药品，比如在任务未开始前拍一张，任务完成后再拍一张，做对比，这种一般有哪些实现方式？


我会把这个需求理解成一个**“任务前后传送带状态一致性 / 残留检测”**问题，而不是一开始就做复杂的“药品识别”。

你们之前的视觉探索里已经考虑过 普通 USB Camera + YOLO 做药盒检测，以及固定相机下利用预定义区域做视觉判断，这个思路和现在这个场景其实很接近。

常见实现路径
方案	核心做法	开发量	鲁棒性	我对这个场景的建议① 图像差分	Before / After 两张图直接比较	⭐	⭐⭐	适合快速 PoC
② ROI + 前景/变化检测	只检查传送带关键区域	⭐⭐	⭐⭐⭐	最推荐作为第一版
③ YOLO 目标检测	检测传送带上是否存在药盒/药袋	⭐⭐⭐	⭐⭐⭐⭐	第二阶段
④ 异常检测模型	学习“正常空传送带”，发现任何异常物	⭐⭐⭐⭐	⭐⭐⭐⭐	药品形态很多时有价值
⑤ 视觉 + 传感器	Camera + 光电/接近传感器	⭐⭐⭐	⭐⭐⭐⭐⭐	产品化最稳妥
1. 最简单：Before / After 图像差分

场地提出的思路实际上就可以直接实现：

Task Start
    ↓
Capture Before
    ↓
执行传送任务
    ↓
Capture After
    ↓
图像对齐 / 预处理
    ↓
Before vs After
    ↓
差异区域超过阈值？
   ↙            ↘
 Yes             No
 ↓               ↓
疑似药品滞留      正常


比如固定 Camera：

任务前：

┌──────────────────────────┐
│       Conveyor ROI       │
│                          │
│       [Medicine]         │
│                          │
└──────────────────────────┘


任务后：

┌──────────────────────────┐
│       Conveyor ROI       │
│                          │
│       [Medicine]         │
│                          │
└──────────────────────────┘
              ↑
        位置仍然有物体


OpenCV 就能够实现：

cv2.absdiff()
灰度化
Gaussian Blur
Threshold
Morphology
Connected Components / Contours
计算变化区域面积

例如可以定义：

ROI 中变化区域面积 > 2,000 px，持续 3 帧以上 → Suspicious Residual

具体阈值需要到现场采样后标定。

但是有一个关键问题

不要简单比较整张 Before 和 After。

否则：

光线变化
Camera Auto Exposure
人经过
传送带本身移动
阴影
相机轻微震动

都会造成 Pixel Difference。

所以至少应该：

固定 Camera + 固定曝光/白平衡 + ROI + 图像配准 + Difference Threshold

2. 我更推荐：检测“任务结束后传送带是否为空”

实际上，我觉得场地说的：

Before 拍一张 + After 拍一张做对比

需求可以进一步抽象。

真正业务需求不是：

两张图片是否一样？

而是：

任务完成以后，传送带指定区域是否仍然存在物体？

这两个问题不完全一样。

例如 Before：

药品 A    药品 B


After：

          药品 B


Difference 很大，因为 A 消失了。

但业务真正关心的是：

After 中还有药品 B
→ Residual detected


所以第一版我反而建议：

任务完成
   ↓
传送带停止
   ↓
等待 300~1000 ms 稳定
   ↓
连续 Capture 3~5 Frames
   ↓
检查固定 ROI
   ↓
ROI 是否为空？
 ↙       ↘
No       Yes
↓         ↓
Alarm    Complete


这样逻辑简单很多。

3. ROI + Background Subtraction

如果 Camera 固定，甚至不一定需要 AI。

先在空传送带情况下拍一张 Reference Background：

Reference
┌───────────────────────────┐
│                           │
│      Empty Conveyor       │
│                           │
└───────────────────────────┘


之后任务结束拍：

Current
┌───────────────────────────┐
│             █████         │
│             Medicine      │
│                           │
└───────────────────────────┘


计算：

Current
   -
Reference
   ↓
Difference Mask
   ↓
Contour / Area


例如：

foreground_ratio =
changed_pixels / ROI_pixels


然后定义类似：

foreground_ratio < 1%
→ Empty

1% ~ 3%
→ Uncertain

> 3%
→ Residual suspected


这里的 1%、3% 只是初始 PoC 参数示例，不应该直接作为正式阈值。

这种方案对于你们这种设备固定、Camera 固定、Conveyor 固定的环境其实非常适合。

4. YOLO：直接识别“药品还在不在”

再进一步就可以做 Object Detection。

你们之前已经考虑过：

USB Camera → YOLO → 药盒 Bounding Box。

这里完全可以复用类似思路：

Camera
   ↓
ROI Crop
   ↓
YOLO
   ↓
┌──────────────────────┐
│   ┌───────────┐      │
│   │ Medicine  │ 0.94 │
│   └───────────┘      │
└──────────────────────┘
   ↓
存在 Medicine?
   ↓
Residual detected


模型不一定要识别：

Aspirin
Ceftriaxone
xxx 10 mg

只需要类别：

medicine_box
medicine_bag
bottle
unknown_object


甚至第一版只有：

medicine


一个 Class 都可以。

优点

对：

光照变化
Conveyor 表面变化
小阴影
轻微 Camera Offset

通常会比纯 Pixel Difference 更稳。

缺点

最大的问题是训练数据。

尤其医院里药品：

大盒
小盒
药袋
瓶子
西林瓶
铝塑包装
透明包装

形态很多。

你们相关机器人调研里其实也已经发现，不规则药品摆放、掉落物、小包装、遮挡等 long-tail 场景会持续影响视觉/操作成功率。

所以不能认为：

YOLO = 一劳永逸。

5. 还有一个我觉得非常适合这个需求的方案：Anomaly Detection

如果场地真正要求的是：

传送带理论上应该什么都没有，只要出现异常物体就报警。

那么它本质上非常适合做 Visual Anomaly Detection。

训练数据反而简单：

收集大量：

正常的空传送带图片

然后模型学习：

Normal Conveyor


运行过程中：

Camera
    ↓
Anomaly Detection
    ↓
Anomaly Heatmap

┌────────────────────────┐
│                        │
│       🔴🔴🔴           │
│       🔴药盒🔴         │
│       🔴🔴🔴           │
│                        │
└────────────────────────┘


可以考虑：

PatchCore
PaDiM
EfficientAD
Anomalib

它的优势是：

不需要把医院所有药品都标注一遍。

这点对于 Pharmacy 场景很有意义。

6. 真正产品化，我会建议 Camera + Sensor

如果这个功能以后会被定义成类似：

防止药品遗留 / 漏发

甚至涉及 patient safety，那我不会建议只依赖 AI Camera。

更合理的是：

                 ┌──── Camera Vision
                 │
Conveyor ────────┤
                 │
                 └──── Photoelectric Sensor
                           ↓
                    Decision Fusion
                           ↓
                   Residual / Clear


比如：

光电传感器

检测传送带末端有没有物体经过。

可以得到：

Expected medicine = 5
Sensor count      = 4
Camera residual   = Yes

→ High confidence residual


反过来：

Expected = 5
Passed   = 5
Camera residual = Maybe

→ 再拍 3 帧确认


这会比单独让 AI 承担 safety decision 更合理。

如果让我给你们这个场景做方案

我不会第一步就上 YOLO。

我会做成三个阶段：

Phase 1：快速 PoC

USB Camera + OpenCV + ROI

Camera
   ↓
固定 Conveyor ROI
   ↓
Background / After 对比
   ↓
Contour Area
   ↓
Residual Score


现场收集：

50~100 张 Empty
50~100 张 Residual
不同光线
不同位置
大/小药盒
药袋

很快就能知道纯 CV 是否足够。

Phase 2：提升鲁棒性

如果发现：

光照 / Conveyor / 小包装导致误判很多

再增加：

YOLO / Anomaly Detection

形成：

             ┌─ CV Difference ─────┐
Camera ──────┤                      ├─ Decision
             └─ Object/Anomaly ────┘


例如：

Difference = 0.72
Object confidence = 0.91

→ Residual

Phase 3：产品化

再考虑：

Task Context
     +
Camera
     +
Photoelectric Sensor
     ↓
Residual Detection
     ↓
MDIS / Equipment Alarm
     ↓
人工确认


并且保留任务前/任务后图片，关联 Task ID：

TaskID
StartTime
EndTime
Before.jpg
After.jpg
DetectionResult
Confidence
ManualConfirmation


这样以后如果现场反馈“为什么这次报警”，是可以追溯的。

所以我个人最建议你现在跟场地讨论的方案

不要一开始承诺“AI识别药品”。

先把需求定义成：

任务完成后，通过固定摄像头判断传送带指定区域是否存在疑似残留物。

第一阶段技术路线：

固定 Camera + ROI + Empty Conveyor Reference + Image Difference / Foreground Detection + 连续多帧确认。

如果 PoC 证明传统 CV 不够稳定，再进入：

YOLO Object Detection / Visual Anomaly Detection。

这条路线的开发成本和风险都比较可控，而且你们之前已经有普通 USB Camera + YOLO 药盒检测的探索，可以作为第二阶段的技术储备。

如果这个需求准备进入正式 PRD，我会特别把**检测对象、检测区域、最小药品尺寸、允许误报率、漏检率、光照条件、人工复核流程以及“检测失败是否阻止下一任务”**先定义清楚，因为这些最终会决定是 OpenCV 就够了，还是必须上模型。




各个方案中的名字概念解释也给我一下

可以。这个需求里容易把很多名字混在一起。核心区别其实是：

Image Difference：两张图“像不像”
Background Subtraction：当前画面相对“空传送带”多了什么
Object Detection / YOLO：画面里“有没有药品”
Anomaly Detection：画面里“有没有不正常的东西”
Sensor Fusion：视觉和传感器一起判断

下面我把前面提到的概念逐个拆开。

1. ROI（Region of Interest，感兴趣区域）
是什么

就是：

画面里真正需要检查的区域。

例如摄像头能看到整个设备，但真正需要判断的是传送带中间这一块：

Camera Image
┌───────────────────────────────────┐
│                                   │
│    ┌────────────────────────┐     │
│    │         ROI            │     │
│    │       Conveyor         │     │
│    │          📦            │     │
│    └────────────────────────┘     │
│                                   │
└───────────────────────────────────┘


我们把其他区域全部忽略。

为什么需要 ROI

如果整张图参与检测：

工作人员走过
旁边设备移动
指示灯亮灭
门打开
阴影变化

都有可能影响判断。

所以这个项目里 ROI 基本属于必做项。

2. Image Difference / Image Differencing，图像差分

这是最容易理解的一种方案。

原理

假设：

任务前：

┌────────────────────┐
│                    │
│        📦          │
│                    │
└────────────────────┘


任务后：

┌────────────────────┐
│                    │
│        📦          │
│                    │
└────────────────────┘


计算：

Before Image - After Image

如果两个位置像素非常接近，就认为物体可能仍然在那里。

常见实现会用 OpenCV absdiff() 做逐像素差异计算。

3. Pixel Difference，像素差异

它是 Image Difference 最基础的数学概念。

一张图片可以简单理解为很多像素：

Pixel A Before:
R=120 G=130 B=140

Pixel A After:
R=122 G=129 B=141


变化很小。

但是如果变成：

Before:
120,130,140

After:
230,50,40


说明这里发生了比较明显的变化。

把整张 ROI 所有变化较大的 Pixel 找出来，就得到：

Difference Mask

┌─────────────────────┐
│                     │
│       ███████       │
│       ███████       │
│                     │
└─────────────────────┘


白色区域就是“发生变化的地方”。

4. Threshold，阈值

做视觉算法时会经常遇到这个词。

简单理解就是：

超过多少，我才认为是真的变化。

例如像素只变化：

3

可能只是摄像头噪声。

变化：

80

才认为确实变了。

于是可以设置：

Pixel Difference < 30
→ Ignore

Pixel Difference >= 30
→ Changed


30 就是 Threshold。

实际 Threshold 必须通过现场图片标定，不建议直接把某个固定数值写成最终规则。

5. Background Reference，背景参考图

这个概念对你这个项目非常重要。

我们先拍一张：

完全没有药品的传送带

作为标准照片：

Background Reference

┌───────────────────────┐
│                       │
│    Empty Conveyor     │
│                       │
└───────────────────────┘


以后每次任务结束：

Current Image

┌───────────────────────┐
│                       │
│          📦           │
│                       │
└───────────────────────┘


拿 Current 与 Background Reference 比。

这其实比：

Task Before vs Task After

更加符合你们的业务要求，因为你真正想知道的是：

现在是不是恢复到了“空传送带”的正常状态。

6. Background Subtraction，背景减除 / 背景差分

这个概念和上面有关，但稍微更泛化一点。

它要解决：

什么是背景，什么是前景。

例如：

Background
──────────────────
传送带

Current
────────📦────────
传送带 + 药盒

Subtract
        ███
        ███


算法把固定的传送带去掉，留下：

Foreground（前景）

如果前景面积足够大，就认为：

这里有东西。

对于固定 Camera + 固定 Conveyor 的场景特别适合。

7. Foreground，前景

Foreground 不是特指药品。

它的意思是：

相对于背景，新出现的东西。

因此：

药盒       → Foreground
药袋       → Foreground
人的手     → Foreground
纸片       → Foreground
异物       → Foreground


这既是优点也是缺点。

优点：

不用认识药品，也能知道“这里有东西”。

缺点：

人手伸进来，也可能认为存在残留。

所以需要结合业务状态，例如只有设备停止且任务完成后才启动检测。

8. Morphological Operations，形态学处理

做传统 OpenCV 的时候会经常看到：

Erosion
Dilation
Opening
Closing

听起来比较复杂，其实目的非常简单：

把 Difference Mask 里面乱七八糟的小噪点处理掉。

例如原始结果：

. .     .
   ████
.  ████   .
       .


. 是 Camera Noise。

经过 Morphology 后：

   ████
   ████


干净很多。

对于背景差分来说基本属于标准处理流程。

9. Contour，轮廓

得到 Foreground Mask 后，上面可能有一个白色区域。

OpenCV 可以寻找它的外部边界：

      ┌────────┐
      │ 药盒   │
      └────────┘
          ↑
       Contour


然后就能计算：

Width
 Height
 Area
 Position

比如：

Area = 8,300 pixels


而一个小噪点：

Area = 35 pixels


于是可以设置：

Area < Threshold
→ Ignore

Area > Threshold
→ Suspicious Object

10. Object Detection，目标检测

这个就是开始进入 AI / Deep Learning 了。

它回答的问题不是：

画面变了吗？

而是：

这张图里面有什么？在哪里？

例如：

┌─────────────────────────────┐
│                             │
│      ┌────────────┐         │
│      │ Medicine   │         │
│      │ 0.94       │         │
│      └────────────┘         │
│                             │
└─────────────────────────────┘


输出可能包括：

Class: Medicine
Confidence: 0.94
Bounding Box: x, y, width, height

11. YOLO

YOLO = You Only Look Once

它不是“摄像头算法”的统称，而是一系列非常流行的 Object Detection Model。

你可以理解：

Object Detection
      │
      ├── YOLO
      ├── Faster R-CNN
      ├── SSD
      └── 其他模型


所以：

YOLO 是实现 Object Detection 的一种模型路线。

你们之前的视觉探索已经考虑过 USB Camera → YOLO → 药盒 Bounding Box 的方案。

在现在这个需求里，可以训练模型只认识：

Medicine


而没必要认识具体药品名称。

12. Bounding Box

就是 YOLO 在物品外面画的那个框：

┌────────────────────────┐
│                        │
│    ┌─────────────┐     │
│    │             │     │
│    │   药盒      │     │
│    │             │     │
│    └─────────────┘     │
│                        │
└────────────────────────┘


通常用：

x
y
width
height


或者：

x1, y1
x2, y2


描述。

13. Confidence，置信度

YOLO 检测到一个东西后，会给一个分数。

例如：

Medicine
Confidence = 0.94


简单理解：

模型认为这个 Detection 是目标的可信程度比较高。

它不能严格理解成“94% 概率一定是药品”，更适合作为模型输出的判断分数。

可以设置 Confidence Threshold，例如：

Confidence < 0.5
→ Ignore

Confidence >= 0.5
→ Potential Medicine


正式值需要利用现场 Validation Dataset 来找合适的 operating point。

14. Anomaly Detection，异常检测

这个概念跟 YOLO 非常不一样。

YOLO 是教 AI：

这是药盒。

Anomaly Detection 则是教 AI：

这是正常状态。

例如给 AI 看大量：

空传送带
空传送带
空传送带
空传送带
空传送带


模型逐渐学习什么叫：

Normal Conveyor

以后出现：

────────📦────────


即使没告诉 AI：

📦 是什么药

它也知道：

这个东西跟平时的正常传送带不一样。

于是给出：

Anomaly

15. Anomaly Score，异常分数

异常检测模型通常可以输出：

Anomaly Score = 0.87


简单理解：

越接近 Normal
↓
0 ------------------- 1
                     ↑
                  越异常


但 Score 的具体含义和范围取决于模型实现，不能假设所有模型都是严格的 0~1。

16. Anomaly Heatmap，异常热力图

这个特别适合后续给现场人员解释。

模型不仅告诉你：

有异常。

还可以显示：

哪里异常。

例如：

┌────────────────────────┐
│                        │
│       🔴🔴🔴           │
│       🔴📦🔴           │
│       🔴🔴🔴           │
│                        │
└────────────────────────┘


红色区域：

模型认为异常最明显的位置。

这样现场人员很容易理解为什么触发报警。

17. PatchCore / PaDiM / EfficientAD / Anomalib

这几个名字也解释一下。

PatchCore

一种视觉异常检测方法。

核心思想可以简单理解成：

记录正常图片局部区域的视觉特征，以后发现跟这些正常特征明显不一样的区域。

比较适合工业视觉中的：

缺陷 / 异物检测。

PaDiM

也是异常检测方法。

它学习：

正常图片不同区域的 Feature Distribution。

当前图片明显偏离正常分布时，就认为存在异常。

EfficientAD

也是针对视觉异常检测优化的方法，重点之一就是：

比较高效地完成工业异常检测。

如果以后需要在现场 PC 上实时运行，这类模型值得评估。

Anomalib

这里要特别区分一下。

Anomalib 不是一个具体的异常检测算法。

它是一个用于 Visual Anomaly Detection 的开源 Library / Framework。

里面集成多种模型，例如：

Anomalib
   │
   ├── PatchCore
   ├── PaDiM
   ├── EfficientAD
   └── ...


所以做 PoC 时，用 Anomalib 会比自己从零建立整个异常检测 Training Pipeline 更方便。

18. Image Registration，图像配准

这个也是实际项目里经常忽略，但很重要的概念。

假如 Camera 被碰了一下：

Before：

────────────


After：

 ────────────


整体偏了几 Pixel。

Pixel Difference 会认为：

整个画面都变了。

Image Registration 就是：

先把两张照片空间位置对齐，再比较。

不过从设备设计角度，我更倾向优先：

Camera 固定安装 + Mechanical Fixture

不要完全依赖软件去修正严重的 Camera Offset。

19. Multi-frame Confirmation，多帧确认

不要看到一帧异常马上报警。

例如摄像头运行：

Frame 1 → Normal
Frame 2 → Object
Frame 3 → Object
Frame 4 → Object
Frame 5 → Object


要求：

连续 3 帧检测到 Residual

才报警。

这样可以过滤：

Camera Noise
人手快速经过
短暂反光
传送带还没有完全停止

对这个需求很实用。

20. Photoelectric Sensor，光电传感器

这个就不是 Camera 了。

基本原理：

Emitter  ─────────────→  Receiver
                     ↑
                    药盒


药盒经过时：

Emitter ───── 📦 ────X Receiver


光线被挡住，从而知道：

有物体经过。

优点：

简单
成本低
响应快
不需要 AI

但是它通常只能告诉你：

有 / 没有东西经过

不能很好地告诉你：

“现在传送带这个位置还有一个药盒。”

所以适合作为 Camera 的补充。

21. Sensor Fusion，多传感器融合

就是不要完全相信一种 Sensor。

例如同时使用：

             Camera
                ↓
        Residual Detection
                │
                ├───────┐
                │       ↓
                │   Decision
                │       ↑
                ├───────┘
                ↓
        Photoelectric
           Sensor


例如：

任务预计药品数：5

Sensor:
5 个物品已经通过

Camera:
After Image Empty

→ High confidence: 正常完成


另外一种：

Sensor:
只检测到 4 个通过

Camera:
检测到 Conveyor 上存在 Object

→ High confidence: 可能存在滞留


这就是 Sensor Fusion。

最后把几个方案放到一起就清楚了
技术	它实际在问什么	要不要训练 AI	适合当前需求Image Difference	前后两张图变没变？	❌	⭐⭐⭐
Background Subtraction	相比空传送带，多了东西吗？	❌	⭐⭐⭐⭐⭐
Object Detection / YOLO	这里是不是有药品？	✅	⭐⭐⭐⭐
Anomaly Detection	这里是不是出现了异常东西？	✅	⭐⭐⭐⭐⭐
Photoelectric Sensor	有没有物体经过/挡住？	❌	⭐⭐⭐
Sensor Fusion	多个证据是否共同证明有残留？	视方案而定	⭐⭐⭐⭐⭐
如果站在你们现在需求分析阶段，我会把路线收敛成这张图
                   Residual Drug Detection
                            │
              ┌─────────────┴─────────────┐
              │                           │
       Traditional CV                 AI Vision
              │                           │
      ┌───────┴────────┐          ┌───────┴─────────┐
      │                │          │                 │
Image Difference   Background    YOLO           Anomaly
                   Subtraction   Detection       Detection
      │                │          │                 │
比较前后照片      判断是否存在     判断是否有药品     判断是否存在
是否发生变化      Foreground      Object           非正常物体


针对你这个“传送带任务完成后有没有滞留药品”的场景，我会优先验证 ROI + Background Reference/Subtraction + Multi-frame Confirmation。 如果现场药品种类、包装形态非常多，我甚至会先评估 Anomaly Detection，再考虑 YOLO，因为业务真正关心的往往不是“这是什么药”，而是**“本来应该为空的传送带，现在为什么还有东西”**。

而如果这个检测结果将来要直接影响任务是否完成或产生安全类报警，则再加入 Photoelectric Sensor + Camera 的 Sensor Fusion，会比单一视觉判断更加适合产品化。