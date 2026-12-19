# UI 录像压缩与空间管理

RAW 是用于重新分析的原始画面。压缩队列只处理已结束的 UI 操作录像，不处理 RAW。默认手动启动，保留 UI 原片。保存副本会增加磁盘占用，运行前还要为临时输出预留空间。

1. 单独准备包含 libx264 编码器的 FFmpeg 和 ffprobe，使当前应用的 PATH 可以找到它们。重启应用。基础安装不包含这一步。
2. 等采集、写入与离线处理结束。核对 **Prepare** 输出位置，进入 **Settings → Project → UI video compression…**。点击 **Check tools** 核对可用性，再点 **Refresh** 查看队列。
3. 先选一条合成 UI 录像，保持 **Replace originals after verification for this batch only** 未勾选。点击 **Compress selected**。完成后核对 **Status**、**Attempts** 和 **Output or error**。成功时同目录应有 `*_H264.mp4` 副本及原片。
4. 程序核对编码、尺寸、帧数与逐帧显示时间。复核前后可播放性及原片位置。失败时保留队列与原片，修正空间或工具问题后选择失败项，点击 **Retry selected**。中止批次请用 **Stop after current file**，等待当前文件处理完毕。

若启用 **Compress queued UI videos after a session ends · Keep originals**，会话结束后可在空闲时处理队列中的可重试项，包括此前未完成的项目。启用前检查整队列。取消勾选即可恢复手动方式。自动方式保留原片。

仅在用户明确要求替换本批次、已有独立备份且确认可恢复时，才勾选本批替换。核验通过后替换会改变原文件，时间轴一致不能保证图像像素完全一致。需要恢复时使用备份。

## 空间不足

打开 **Settings → Project → Check storage** 确认输出所在卷和剩余空间。可按同样设置的短录样本估算所需字节数，用样本总字节数除以秒数，再乘以计划时长。将所有录制流、临时转码副本、离线结果与预留空间分别计入，留意不同目录可能位于同一卷。

**Open local cache** 仅打开缓存目录。**Clear image memory cache** 释放界面图像内存，不删除磁盘文件。空间紧张时暂停新作业，先备份并验证，再由用户决定迁移范围。不要删除队列、原片或未完成的记录来腾空间。
