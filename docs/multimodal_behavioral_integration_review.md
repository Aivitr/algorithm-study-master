# GCA 多模态行为接入检查

| 链路 | 当前实现与接入位置 |
| --- | --- |
| 视频上传与处理 | `static/js/app.js` 使用 MediaRecorder 和课堂 WebSocket。 `app/realtime/stream.py` 负责切片处理和 FFmpeg 转码，调用 `app/realtime/emotion_helpers.py` 的 `_detect_visual_state_from_video()`。 |
| 视觉结果 | OpenCV 内部采样多帧，当前对外只返回所选帧、情绪及身体动作。快照经 `app/realtime/speech.py` 等路径关联 `EmotionLog`，可作为单帧来源。连续帧变化分析需要已有抽帧环节提供带源时间的多帧序列，不能用所选快照反推。 |
| ASR 与统计 | `/ws-asr` 产生讨论文本。 `app/services/engagement_service.py` 读取 Transcript、EmotionLog、评分数据，将时间转为课堂相对秒并调用 `gca_engine/engagement/integration.py`。三维统计继续复用原入口。 |
| 模型调用 | `app/services/llm_service.py` 使用同步 OpenAI SDK，`app/agents/model.py` 使用异步 SDK。多模态客户端复用同步 SDK 和重试机制，以独立配置支持每个用途，避免耦合现有文本服务的模型、缓存和日志。 |
| Hint | `app/services/hint_scheduler.py` 调度，`app/services/hint_candidate_service.py` 判断并去重、生成待审核建议，`app/routers/hints.py` 处理教师发送和忽略。可在候选已触发并去重后使用证据适配函数，再进入模型生成。 |

当前代码基线为本地 `origin/feat/gca` 的 `4d6b4ac`。当前快照无多模态协议、组员模块及选型和 Hint 设计文件。GitHub API 和 Git 网络访问失败，组员 PR 状态及远端基线更新情况待核实。

- 岳柔需确认所用 Model Studio 地域、模型 ID、图片数量上限和生成参数，并提供情感模块及按触发原因选择证据的规则。
- 葛艾蓝需提供认知模块和统一协议。联调时对齐 `student_id`、`meeting_id`、分析时间、帧源时间、ASR 相对秒、空值及证据类型。当前行为信封沿用分工文档，三维聚合结构用于本地集成测试。
- 应用层需确认从哪一处取得经过授权的帧，以及何时按学生和窗口触发调用。实时媒体路径与现有 Hint 调度器均未绑定本实现。
