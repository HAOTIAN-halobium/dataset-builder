# DATASET BUILDER

版本 v0.9.0-alpha.2 · Windows x64 预发布版

[English quick start and recording fields](docs/research-workflow.md) · [压力程序示例](examples/simulation.json) · [贡献指南](CONTRIBUTING.md)

DATASET BUILDER（DB）将图像采集、压力序列、逐帧测量、事件计数与录像回放放在同一桌面应用中。第一次使用可以先录制一段合成视频，再用同一段原始画面练习离线分析。公开版提供模拟输入和传统图像算法。

## 从模拟开始

使用 Windows x64 和 64 位 CPython 3.11，安装 Python 时保留 Windows 启动器、Tcl/Tk、venv 和 pip。在解压后的程序根目录打开 PowerShell，依次运行下列命令。第一条会联网安装锁定的依赖，安装成功后再运行第二条。

```powershell
.\Install.cmd
.\DatasetBuilder.cmd --demo
```

确认页头显示 **SIMULATION**，检查输出位置，按[模拟录制与离线分析](docs/walkthrough.md)完成首个数据点。RAW 保存原始帧，UI 保存带界面的操作画面。复算时使用 RAW。

## 选择入口

| 想做的事 | 在程序根目录执行 |
|---|---|
| 新建项目、打开项目或从最近列表选择 | `.\DatasetBuilder.cmd --projects` |
| 用已知项目打开准备页 | `.\DatasetBuilder.cmd --project "项目文件夹的绝对路径"` |
| 在指定项目中分析录像 | `.\DatasetBuilder.cmd --project "项目文件夹的绝对路径" --offline` |
| 使用当前配置打开准备页 | `.\DatasetBuilder.cmd --lab` |
| 选择本地录像进行分析 | `.\DatasetBuilder.cmd --offline` |
| 单独运行合成演示 | `.\DatasetBuilder.cmd --demo` |

引号中的文字需换成已有项目文件夹的完整路径。演示独立启动，不能与项目参数合用。进入准备页不会授予任何外部操作权限。请将项目和程序分开存放，升级前保留项目副本。

## 遇到问题时

先用以下两行核对默认环境和基础功能。查看终端中首条错误，按[故障恢复](project/recovery.md)处理。需要反馈时使用 **Settings → Project → Preview public diagnostic report…** 检查并保存精简报告。

```powershell
py -3.11 -I -B install.py --check
& "$env:LOCALAPPDATA\DatasetBuilder\env-public-py311\Scripts\python.exe" -I -B verify.py --quick
```

## 使用与扩展

- [环境安装与离线修复](project/environment.md) · [依赖与可选工具](project/dependencies.md)
- [项目、模板与迁移](docs/projects.md) · [录像压缩与空间管理](docs/video.md)
- [模拟扩展接口](docs/extensions.md) · [验证与复算](docs/verification.md)
- [项目指南及 16 份可复制提示词](project/README.md) · [协作规则](AGENTS.md)
- [版本记录](CHANGELOG.md) · [第三方组件说明](THIRD_PARTY_NOTICES.md) · [软件引用](CITATION.cff)

实验使用的开发构建带有实验室设备适配器。本版可用于压力程序设计、模拟和离线分析，不含实验室硬件适配器和厂商软件。示例是缩短时长的模拟程序。

## 检查交付文件

安装前确认根目录有 Install.cmd、DatasetBuilder.cmd、verify.py 和 verification/reference.json。若缺件，请重新取得完整版本。命令窗口停在要求按键的位置时，先阅读上一行检查结果，再按键返回。使用自选环境时，用该环境的 Python 启动 main.py，快捷脚本使用默认专用环境。

## 许可与引用 · Licence and citation

本仓库的自有代码与文档采用 [MITNC 1.0](LICENSE)。第 2 节列明了被排除的主体及适用范围。另行安装的依赖遵循[各自的许可](THIRD_PARTY_NOTICES.md)。引用时请注明实际使用的版本，见 [CITATION.cff](CITATION.cff)。

Dataset Builder is distributed under [MITNC 1.0](LICENSE). Section 2 excludes specified parties from the licence grant. See [CITATION.cff](CITATION.cff) to cite this version and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for separately installed dependencies.

## Repository access

[No Claude access requested](CLAUDE.md).
