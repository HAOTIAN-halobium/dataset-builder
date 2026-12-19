# 用合成输入检查扩展接口

公开版只提供通用契约与模拟示例。下面的检查可在进程内使用固定数组和模拟状态完成。演示模式限定内置模拟来源，自定义扩展应在独立测试中验证。

## 图像与压力

契约见 `app/contracts_module/hardware_backend_contract.py`。共同接口由 `describe_device()`、`apply_setting(request)` 与 `close()` 组成。声明中写清参数类型、单位、范围和可应用阶段。通过 `validate_setting_request` 检查请求，再分别记录请求值、实际值与拒绝原因。

| 方向 | 接口及重点 | 最小合成测试 |
|---|---|---|
| 图像 | `CameraFramePacketBackend.read_frame_packet(timeout_s)` 返回 `FrameReadResult`。有效帧附 `FramePacket`，注明尺寸、颜色顺序、帧号、接收与发布时间、缓冲区归属 | 生成三帧移动圆形，穿插一次超时。超时不得重复上一帧，借用的缓冲区按契约释放一次 |
| 压力 | `PumpCapabilityBackend.describe_channels()`、`describe_safety_capabilities()` 描述通道和安全能力。未知状态保持未知 | 使用虚拟通道测试越界、单位不符和失联。分别记录主进程退出、传输中断及供电中断时的模拟状态。恢复后禁止自动重放 |

用 `validate_camera_backend_contract`、`validate_frame_read_result`、`validate_pump_backend_contract` 核对结构，另外检查时序、错误和资源释放。只通过结构校验仍需做行为测试。

## 桌面应用实际调用的接口

契约测试通过后，还要验证桌面工厂返回值。图像来源须满足 `app/hardware_source/frame_source.py` 中的 `FrameSource`，即 `start`、`get_frame`、`get_frame_size`、`get_info` 和 `close`。帧包描述本身无法代替这个接口。以 `app/runtime_module/simulation.py` 的两个工厂为最小示例。压力侧参考 `app/hardware_module/simulated_controller.py` 的通道描述、分配、范围检查、读写、软归零、紧急停止和关闭。逐个注入失败并核对资源释放，避免在构造或重连时重放历史指令。

## 声明与信任

抽象声明示例位于 `app/config/hardware_adapter_manifests.json`。独立扩展用 `hardware_adapter.json` 声明新的唯一标识，工厂使用 `factory.file` 指向声明目录内的相对 Python 文件，`factory.callable` 指定创建函数。内置示例的 `factory.module` 只用于程序内置对象。外部代码运行前应审查完整目录及其依赖。

`DB_EXTENSION_PATHS` 用于查找扩展声明，`DB_TRUSTED_EXTENSIONS` 用于限定已审核的可信目录。默认练习无需配置这两个变量。能读取声明不授予执行权限。请勿信任整盘、用户主目录或下载目录。路径失效、声明被改动、来源不明或目录越界时停止使用。授权范围见[安全约束](../project/safety.md)。

## 传统算法与自定义模型

参考 `app/vision_module/core/plugin_base.py` 的 `VisionPluginBase`。实现 `analyze_frame(frame, calibrator, frame_id, timestamp)`，输出 `VisionResult`。在初始化与重置时隔离不同序列的跟踪状态。使用新配方标识并记录版本、参数、帧时间、标定与结果单位，分别检查实时和离线入口。

公开版默认使用传统算法。计划使用自定义模型时，另行准备经审核的实现、运行环境、输入输出定义和权重摘要。`DB_MODEL_ROOT` 仅用于在环境信息中显示模型目录，设置它不会加载或校验模型。缺少配方、依赖或权重时明确报错并停止该项，不自动下载或改用其他算法。
