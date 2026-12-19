# 程序如何处理一段录像

从根目录的 `main.py` 启动。它先解析项目参数，再装入运行模块。项目选择会影响设置和输出位置，在导入应用模块后临时更改环境变量可能无法切换状态目录。变更后请重新启动。

| 源码位置 | 负责内容 | 排查时先看 |
|---|---|---|
| `app/db_projects.py`、`app/config/application_paths.py` | 校验项目标记、选择设置与输出目录 | 项目是否完整，输出是否另有指定 |
| `app/ui_module/`、`app/application_module/` | 采集准备、计划、运行、离线分析与应用组装 | 当前模式、确认步骤、活动作业 |
| `app/contracts_module/`、`app/runtime_module/` | 定义通用输入格式，协调运行与后处理 | 超时、帧归属、来源可用性 |
| `app/vision_module/`、`app/measurement_module/` | 算法配方、逐帧分析、跟踪、事件与物理量估计 | 配方标识、有效参数、标定与单位 |
| `app/recording_module/`、`app/data_module/` | 录像和数据点写入 | 文件终结、提交状态与索引一致性 |
| `app/ui_module/video_manager.py`、`app/runtime_module/deferred_ui_video_compressor.py` | 选择已结束的 UI 录像，转码并核验时间轴 | 队列状态、工具版本、原片位置 |

## 一次模拟采集

Prepare 确定来源、方向和分析区域。Live 中确认标定后启动一个数据点。程序将帧送往分析与录制，分析结果可叠加显示。RAW 保留输入画面，UI 记录操作界面。界面刷新、帧到达和事件生成有各自的时间基准，不能用屏幕刷新次数代替源帧数。

结束数据点时，待写入完成再核对索引、元数据、媒体与会话结束记录。看到可播放的文件仍需确认该点是否已提交。离线分析从已保存的输入逐帧处理，另存结果。复算时保留原配方和标定，按[验证指南](../docs/verification.md)逐事件对照。

项目还包含预留的导出与运行记录目录。具体文件的归属以当次输出路径、索引和元数据为准。
