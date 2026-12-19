# DATASET BUILDER 项目指南

首次使用从[安装环境](environment.md)和[模拟录制](../docs/walkthrough.md)开始。开发前先读[协作规则](../AGENTS.md)，按目标选择下列参考内容。

| 问题 | 阅读位置 |
|---|---|
| 程序如何启动和保存数据 | [架构](architecture.md) · [项目与迁移](../docs/projects.md) |
| 哪些依赖必须安装 | [依赖管理](dependencies.md) · [录像压缩](../docs/video.md) |
| 扩展如何测试 | [安全约束](safety.md) · [通用接口](../docs/extensions.md) · [开发规范](development.md) |
| 如何核对结果和恢复 | [验证与复算](../docs/verification.md) · [故障恢复](recovery.md) · [数据保护](data-protection.md) |

## 协作角色

按目标选择[操作指导](agents/operator.md)、[开发实现](agents/developer.md)或[独立复核](agents/reviewer.md)。角色用于说明交付要求，实际权限以用户本次授权为准。

## 可直接复制的提示词

打开一个题目，复制整段文本并填写方括号中的内容。路径只在可信的本地环境提供，外部讨论改用脱敏代号。缺少决定性输入时先做只读核对，明确授权后再执行相应操作。

| 序号 | 场景 | 重点 |
|---|---|---|
| 01 | [首次部署](prompts/01-first-install.md) | 建立独立安装环境并启动演示 |
| 02 | [环境修复](prompts/02-repair.md) | 定位解释器或包版本问题 |
| 03 | [模拟实验](prompts/03-simulation.md) | 从准备到提交一个模拟点 |
| 04 | [项目创建与迁移](prompts/04-projects.md) | 复制后核对标记与外部引用 |
| 05 | [压力模板](prompts/05-pressure-template.md) | 另存并预览模拟步骤 |
| 06 | [通用图像扩展](prompts/06-image-extension.md) | 用合成帧检查缓冲区归属 |
| 07 | [通用压力扩展](prompts/07-pressure-extension.md) | 用虚拟通道检查异常处理 |
| 08 | [传统算法开发](prompts/08-traditional-algorithm.md) | 新建配方并逐事件验证 |
| 09 | [自定义模型](prompts/09-custom-model.md) | 检查模型来源、接口和失败条件 |
| 10 | [离线分析](prompts/10-offline.md) | 从 RAW 输入得到独立结果 |
| 11 | [故障诊断](prompts/11-diagnostics.md) | 只读分析与报告预览 |
| 12 | [视频压缩配置](prompts/12-video.md) | 保留原片试压一段 UI 录像 |
| 13 | [升级回退](prompts/13-upgrade.md) | 并行保留新旧环境 |
| 14 | [回归测试](prompts/14-regression.md) | 选择一级软件检查 |
| 15 | [科研复算](prompts/15-recompute.md) | 固定输入条件并定位首个差异 |
| 16 | [存储空间管理](prompts/16-storage.md) | 按存储卷估算空间 |

使用提示词时，先填写方括号内的选项，再说明本次允许的读写位置。升级或回退时同时记录环境路径和产品版本。
