# 从合成录像到第一次离线分析

只使用软件生成的图像和模拟压力。准备一个新的可写输出目录，并为离线结果另留一个空目录。

## 录制一个模拟点

1. 在程序根目录运行 `.\DatasetBuilder.cmd --demo`。看到 **SIMULATION** 后，在 **Prepare** 确认内置合成图像和模拟压力。若出现其他来源或缺少演示标识，退出并核对启动参数。
2. 确认输出目录与剩余空间。在上述模拟模式内点击 **Discover** 获取合成预览。核对方向与分析区域，将 **Oil**、**Water** 分别绑定到模拟通道 0、1。按提示完成 **Review** 和 **Confirm**。
3. 在 **Live → Calibration** 确认标定。在 **Current Data Point** 选择 **Capture**。示例在模拟压力就绪后计时 10 秒，记录 UI 与 RAW。等待当前点完成提交。
4. 如需练习调节步骤，在 **Run Preparation** 选择 **Preview Sequence**。核对示例步骤后选择 **Confirm and Start**。示例调节记录与手动测量点分开核对，不把调节步骤加入测量点计数。
5. 使用 **End Live Session**，按提示完成停止和退出观察。核对输出目录中的 `dataset_index_v2.csv`、对应点的 `point_metadata.json`、媒体文件和结束记录。确认 UI 与 RAW 都可以打开。任何写入未完成时先查[故障恢复](../project/recovery.md)。

## 用同一段 RAW 复算

退出当前窗口，再运行 `.\DatasetBuilder.cmd --offline`。单点使用 **Single Analysis**，多个输入使用 **Batch Analysis**。先从一个已完成的模拟点开始。

选择 RAW 录像，核对方向、通道信息、分析区域、标定、配方和时间基准。输出指定为新的结果目录。点击 **3. Start analysis**，等队列结束后逐项查看处理状态。保存分析参数与结果摘要，抽查首末帧、事件位置和计数。短片段若提示需要复核，保留该状态。

比较方法见[验证与复算](verification.md)。UI 中含有操作控件及叠加标记，适合回顾操作。计算以 RAW 和该点实际生效的参数为准。
