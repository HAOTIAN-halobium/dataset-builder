# 首次部署

```text
【开始】先读 AGENTS.md 和 project/README.md，核对当前版本。请先让我补齐下方影响操作的空项。
【场景】我想在 Windows x64 上首次安装 DATASET BUILDER，并用合成演示确认可以启动。
【用户输入】程序位置〔填写〕，安装环境〔默认或新目录〕，包来源〔经批准联网或本地 wheels 目录〕。
【允许】检查 64 位 CPython 3.11、启动器、空间和写权限。按 project/environment.md 在专用环境安装。默认环境用 Install.cmd，离线用 install.py --wheels，新环境加 --env。
【禁止】未经允许联网、改系统 Python、占用已有目录或访问外部设备。
【验收】用同一解释器执行安装检查和 verify.py --quick，核对退出状态与报告，再运行 main.py --demo，看到 SIMULATION。报告实际解释器和首条错误。
【恢复】任一步失败就停止后续启动。保留安装记录和原有环境，核对解释器、包来源和锁文件后仅重试专用环境。
```
