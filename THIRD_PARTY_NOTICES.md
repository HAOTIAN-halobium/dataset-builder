# 第三方组件说明

本页按安装来源列出运行依赖，供核对开发环境和准备分发审查。准确的包名、版本及安装包摘要见[基础依赖锁](requirements/base-win-py311.txt)。

| 来源 | 组件 | 用途 |
|---|---|---|
| 用户提供的运行环境 | CPython 3.11、venv、pip、tkinter 与 Tcl/Tk | 运行应用、创建环境及安装依赖 |
| 锁定的 Python 安装包 | numpy、opencv-python | 数组运算、图像处理及视频读写 |
| 锁定的 Python 安装包 | PySide6、PySide6_Addons、PySide6_Essentials、shiboken6 | 桌面图形界面和语言绑定 |
| 锁定的 Python 安装包 | psutil | 系统与进程指标 |
| 用户另行配置的可选工具 | FFmpeg、ffprobe、libx264 | UI 录像转码与时间轴核验 |

需要核对安装来源时，使用专用解释器运行 `-m pip show -f` 并在后面追加包名，检查对应发行包中的许可文件、版权声明及随附组件清单。外置工具应核对实际使用的构建版本和随附文档。

源码包提供安装清单及项目图标。Python、系统字体、第三方二进制包和硬件厂商软件由用户另行获取，分别适用其自身许可。可核对 [Python](https://docs.python.org/3/license.html)、[Qt for Python](https://doc.qt.io/qtforpython-6/licenses.html)、[OpenCV Python](https://pypi.org/project/opencv-python/4.11.0.86/)、[NumPy](https://numpy.org/doc/stable/license.html)、[psutil](https://github.com/giampaolo/psutil/blob/master/LICENSE) 和 [FFmpeg](https://ffmpeg.org/legal.html) 的许可与组件说明。
