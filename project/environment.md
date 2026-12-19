# 安装、核对与修复环境

在 Windows x64 上安装 64 位 CPython 3.11，包含 Windows 启动器、venv 和 pip。进入含 `main.py` 的程序目录，打开 PowerShell。下列命令都从该目录运行。

## 默认安装

```powershell
py -3.11 -I -B -c "import sys, struct; print(sys.version, struct.calcsize('P') * 8)"
.\Install.cmd
py -3.11 -I -B install.py --check
.\DatasetBuilder.cmd --demo
```

首行应显示 3.11 和 64。每一步成功后再继续。安装器在当前账户的 `%LOCALAPPDATA%\DatasetBuilder\env-public-py311` 创建专用环境，从 Python 包索引下载版本和文件摘要均匹配的二进制包。请保留安装器生成的环境标记。没有 `py` 时，可以用已确认的 64 位 Python 3.11 可执行文件替换 `py -3.11`，直接运行 `-I -B install.py`。

## 离线安装

在联网且架构和解释器版本相同的电脑上，使用同一份程序和依赖锁准备一个新目录。

```powershell
py -3.11 -I -B -m pip download --only-binary=:all: --require-hashes -r requirements/base-win-py311.txt -d .\wheels
```

把完整的 `wheels` 文件夹复制到目标电脑的程序目录。离线电脑仍需具备上述 Python 环境。

```powershell
py -3.11 -I -B install.py --wheels .\wheels
py -3.11 -I -B install.py --check
```

## 单独安装另一版本

为另一版本使用空闲的新路径。示例中的 `env-trial` 用于试装，若已被占用请更换名称。

```powershell
$trial = Join-Path $env:LOCALAPPDATA "DatasetBuilder\env-trial"
py -3.11 -I -B install.py --env "$trial"
py -3.11 -I -B install.py --env "$trial" --check
& "$trial\Scripts\python.exe" -I -B main.py --demo
```

`DatasetBuilder.cmd` 固定使用默认环境。自定义环境请使用安装器打印的命令，或按上例指定解释器。验证时也要选用同一个解释器。

## 修复

先退出 DB 并核对所选环境。仅当 `--check` 报告包缺失或版本不符，或专用环境创建中断时，再运行 `py -3.11 -I -B install.py --repair`。自定义环境追加 `--env "$trial"`，离线修复追加 `--wheels .\wheels`。修复会重装锁定包，完成后再做 `--check` 和[快速验证](../docs/verification.md)。

遇到目录占用、环境标记异常或文件摘要不符时，保留原目录，核对版本、来源和写入权限。不要删除标记、跳过摘要核验或覆盖系统 Python。
