# GCA 三维多模态 API 协议

本文依据《GCA 三维多模态 API 接入 任务分工与验收安排》第 5、8、12–13、15–18 页，说明三维定性分析结果、认知输入的现有来源及 Hint 协议。新结果适用于单个目标学生，旧的 `GroupAnalysisResult`、`EngagementResult`、量化指标和状态继续按原协议提供。

## ASR 到认知分析

| 环节 | 现有代码 | 认知接入使用方式 |
| --- | --- | --- |
| 语音转写 | [`websocket_asr_endpoint()`](../app/routers/realtime.py#L141)、[`ASRSessionManager.start_session()`](../app/realtime/asr_manager.py#L716)、[`RealtimeTranscriber`](../app/services/ai_core.py#L206) | `/ws-asr/{username}/{meeting_id}` 接收 PCM，由会话管理器转发给阿里云 NLS。认知模块使用已产生的文本。 |
| 说话者与合并 | [`_resolve_speaker_identity_sync()`](../app/realtime/asr_manager.py#L231)、[`_handle_final_result()`](../app/realtime/asr_manager.py#L610)、[`_flush_merged_sentence()`](../app/realtime/asr_manager.py#L520) | 现行标准转写路径关闭阿里云说话人分离。服务端读取可用的 speaker 信息并尝试本地声纹关联。当前句段缓冲按课堂和麦克风用户组织，续段沿用缓冲的身份信息。含回退或可能混入不同说话者的记录需要独立核实。 |
| 写入与读取 | [`_create_realtime_transcript_entry()`](../app/realtime/speech.py#L164)、[`Transcript`](../app/models/transcript.py#L12)、[`TranscriptQueryService.list_for_meeting()`](../app/services/transcript_query_service.py#L27) | 入库前有去重检查，解析后的用户 ID 存在 `user_id`，入库文本在 `content`。查询按 `meeting_id` 过滤，默认按 `created_at` 升序。广播携带的 ASR 句段索引与数据库记录 ID 是不同标识。 |
| 发言与时间 | [`build_utterances()`](../app/services/engagement_service.py#L73)、[`transcripts_to_utterances()`](../gca_engine/adapters/classroom.py#L47)、[`Utterance`](../gca_engine/schemas.py#L43) | 使用现有课堂零点，将 `Transcript.id` 作为 `utterance_id`，将 `user_id` 转成字符串作为 `speaker_id`，按相对时间与记录 ID 排序。适配器会清洗 `Utterance.text`，证据文本通过同一课堂的记录 ID 取自 `Transcript.content`。 |
| 讨论上下文 | [`MeetingContextService.to_dict()`](../app/services/meeting_context_service.py#L30)、[`get_classroom_transcripts()`](../app/agents/tools.py#L19) | 可复用课堂主题、目标、教学设计及获准的近期发言。讨论轮次由上游提供已有标记，当前适配器只提供顺序和时间。 |
| 量化与 Hint | [`analyze_meeting_metrics()`](../app/services/gca_service.py#L37)、[`build_engagement()`](../app/services/engagement_service.py#L139)、[`evaluate_hint_candidates()`](../app/services/hint_candidate_service.py#L150) | 现有 GCA 和投入曲线继续提供量化指标。候选评估使用发言与在线成员，之后由 Hint 服务去重、生成并交给教师审核。三维定性结果的组织与接入由统一入口负责。 |

## 三维输入

三维使用既有课堂数据。认知以 ASR 入库原文为主，结合可核实的学生身份、发言时间、已有讨论轮次、主题、任务要求及必要上下文。情感输入是可用的图像或视频帧，行为输入使用相关连续画面及讨论背景。统一入口 analyze_multimodal 接受 meeting_id、student_id、带时区的 timestamp 和三个无参回调。缺失时可传 None。行为传入 Frame 序列，情感接收图像字节列表，认知接收下述发言和映射。参考 [验证脚本](../tools/validate_multimodal.py)。

### 认知独立接入

[`analyze_cognitive()`](../gca_engine/engagement/multimodal/cognitive.py) 的当前 Python 接入约定供本地集成和 Mock 使用。

- 调用方按课堂及获准的时间窗口提供 `Utterance`，从同一批对应 `Transcript.content` 构造 `original_text_by_id`，并以已可靠核实的身份构造 `verified_speaker_by_id`。单独的 `user_id` 或 `speaker_id` 不能作为身份已核实的依据。目标学生 ID 使用与 `Utterance.speaker_id` 一致的字符串口径。
- 模块过滤其他课堂、缺失原文、归属缺失或冲突、空白或只有已知噪声标记的发言。相同记录可去重，记录 ID 对应的信息冲突时整条排除。文本清洗只用于核对原文和适配发言相符，提供给模型的原文保持原样。可选的 `round_by_id` 仅传递已知轮次。
- [认知 Prompt](../gca_engine/engagement/multimodal/prompts/cognitive.py) 将讨论当作数据，把其他已核实的发言作为上下文。分类只依据目标学生的可见文本，使用六种枚举，要求逐字引用一条完整的原始发言并说明理由。分类是否符合课堂语境仍需要人工核验。
- `request_model` 由调用方注入，参数依次是模型名 `qwen3.8-flash`、系统 Prompt 和序列化后的讨论数据，返回模型所生成的 JSON 文本。也可以传入 client，两者必须二选一，参见[公共 API](multimodal_model_api.md)。
- 返回成功前，代码核对目标学生、维度和分析时间，逐条检查证据是目标学生发言的完整原文，并核对结果的分类与证据分类集合完全一致。其他成员也有完全相同的原文时，当前 JSON 没有记录 ID 可供消歧，这条原文无法作为该学生的证据。
- 这些检查能验证证据原文、已核实的归属及分类字段的一致性。原文是否真正支持模型给出的认知分类及理由，仍需人工复核。

## 三维结果

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `dimension` | string | `emotional`、`behavioral` 或 `cognitive` |
| `student_id` | string | 学生唯一标识 |
| `timestamp` | string | 分析时的 ISO 8601 日期时间 |
| `status` | string | `success`、`no_input` 或 `error` |
| `analysis` | object | 对应维度的分析结果 |
| `evidence` | array | 对应维度的证据 |

六个外层字段均必填。[`validate_result_envelope()`](../gca_engine/engagement/multimodal/protocols.py) 校验三种状态的共同外层。`MultimodalResult.from_dict()`、`from_json()` 和 `to_dict()` 校验三种状态的内外层。视频证据自身的 `timestamp` 是视频帧时间位置字符串，分析结果的外层时间才使用上述日期时间规则。

### 各维度字段

| 维度 | `analysis` 必填字段 | `evidence` 元素 |
| --- | --- | --- |
| 情感 | `emotion_label`、`description` 均为字符串 | 可观察的情绪表现依据，字符串 |
| 行为 | `participation_behavior`、`communication_behavior`、`listening_behavior`、`operation_behavior`、`behavior_changes` 都是 string 或 null | 对象，必填 `frame_index` 为整数，`timestamp`、`behavior_type`、`description` 为字符串 |
| 认知 | `cognitive_types` 为字符串数组，`description` 为字符串 | 对象，`original_text`、`cognitive_type`、`description` 均必填且为字符串 |

情感描述和已有的每条情感证据须包含可观察线索的文字。行为证据的 frame_index 是从 1 起的整数，指向本次按时间排序的输入列表 frames[index - 1]，与原视频解码序号无关。单帧只能为 1。协议拒绝 0、负数及非整数。行为模块对照实际图片数拒绝越界，并逐字核对非空帧时间字符串。变化结论需要同一类行为在至少两个不同时刻有证据。无可见动作时五项可均为 null，证据为空。

- 情感 `emotion_label` 允许 `interest`、`enjoyment`、`confusion`、`frustration`、`boredom`、`anxiety`、`sadness`、`anger`、`neutral`。
- 行为 `behavior_type` 允许 `participation_behavior`、`communication_behavior`、`listening_behavior`、`operation_behavior`。
- 认知 `cognitive_types` 和 `cognitive_type` 允许 `opinion_expression`（观点表达）、`analytical_reasoning`（分析推理）、`questioning`（问题提出）、`knowledge_application`（知识应用）、`reflection`（反思评价）、`elaboration`（观点拓展）。

### 成功示例与本地异常

以下样例使用模拟文本。

```json
{
  "dimension": "emotional",
  "student_id": "student_01",
  "timestamp": "2026-12-09T10:00:00+08:00",
  "status": "success",
  "analysis": {"emotion_label": "confusion", "description": "短暂皱眉"},
  "evidence": ["听到新术语时眉头皱起，并反复查看讨论材料。"]
}
```

```json
{
  "dimension": "behavioral",
  "student_id": "student_01",
  "timestamp": "2026-12-09T10:00:00+08:00",
  "status": "success",
  "analysis": {
    "participation_behavior": null,
    "communication_behavior": null,
    "listening_behavior": null,
    "operation_behavior": "翻到记录页并写下实验数据",
    "behavior_changes": "由查阅材料转为记录数据"
  },
  "evidence": [
    {
      "frame_index": 3,
      "timestamp": "00:03",
      "behavior_type": "operation_behavior",
      "description": "该帧显示学生正在记录表格内的实验数据"
    }
  ]
}
```

```json
{
  "dimension": "cognitive",
  "student_id": "student_01",
  "timestamp": "2026-12-09T10:00:00+08:00",
  "status": "success",
  "analysis": {
    "cognitive_types": ["questioning"],
    "description": "追问实验结果的差异"
  },
  "evidence": [
    {
      "original_text": "为什么两组实验结果不同？",
      "cognitive_type": "questioning",
      "description": "明确询问两组实验结果出现差异的原因"
    }
  ]
}
```

### 三维统一入口的状态与序列化

统一入口返回 meeting_id、student_id、timestamp 和 dimensions。dimensions 按 emotional、behavioral、cognitive 存放结果。每个结果严格包含上表六项。error 是 status 的枚举值，统一 JSON 不增加同名字段。调用方不得把异常原文、请求内容、文件路径或服务商返回体放入结果。

| 情形 | status | analysis | evidence |
| --- | --- | --- | --- |
| 正常分析 | success | 各维度的字段对象 | 可追溯证据数组 |
| 没有回调、缺画面或 CognitiveNoInput | no_input | {} | [] |
| 有有效文本但 CognitiveNoEvidence | success | {"cognitive_types":[],"description":"无充分认知证据"} | [] |
| 超时、格式非法、身份或时间错位、调用失败 | error | {} | [] |

保留单模块调用接口。行为模块无输入时仍可返回五项空值，情感模块可返回空标签或私有 error 对象（code 和 message 均为字符串），认知模块使用异常。统一入口转换这些形式，清除非成功结果中的私有详情和残留证据，再供下游使用。直接对单模块原始结果调用严格解析器不能替代这一步。认知模型自身只允许输出 success，不能通过返回其他状态伪装成正常无证据。

空分类说明没有充分证据，不评价能力。任何无证据结果都不补充 Hint。时间、身份不符或成功内容缺字段只影响相应维度。行为帧上界和认知原文归属依赖输入，由相应模块验证，单独解析 JSON 无法重建来源。

## Hint 协议

Hint 输入字段为 `group_id`、`discussion_topic`、`stage`、`trigger_reason`、`gca_metrics`、`emotion_result`、`behavior_result`、`cognitive_result`、`discussion_context`、`recent_hints`。`validate_hint_input_fields()` 只检查字段名称和已明确的已提供值类型。当 `gca_metrics` 和 `recent_hints` 已提供且非 `null` 时，分别要求 JSON 对象和数组。这个阶段的校验允许字段省略或留空，请求可用性由后续接入流程确定。三维结果沿用各自结构，量化指标保留原样。小组级引导使用相关成员，个人引导明确目标身份，只取与触发原因相关的时间段。缺失数据不能作为负面证据。

`emotion_result`、`behavior_result`、`cognitive_result` 三个字段是三维结果容器，取值为 `MultimodalResult` envelope 的数组：个人级含目标学生一个 envelope，小组级含相关成员各自的 envelope，无结果传 `[]` 或省略。每个 envelope 即上文「三维结果」表的六个字段 `dimension`、`student_id`、`timestamp`、`status`、`analysis`、`evidence`。

| 输出字段 | 类型或取值 |
| --- | --- |
| `status` | `generated`、`no_hint` |
| `trigger_reason` | 字符串数组，使用后端已经确认的触发原因 |
| `hint_content` | 字符串，生成的引导建议 |
| `target` | `group`、`student`、`none` |
| `evidence` | 字符串数组，建议所依据的证据 |
| `priority` | `low`、`medium`、`high`、`none` |

`generated` 要求建议文本、触发原因和支持证据均包含内容，触发原因和证据中的每一项都应是非空白字符串，目标须为 `group` 或 `student`。与后端实际触发原因的对照和证据充分性由接入流程核验。`priority` 按已列出的枚举校验，`generated` 下的取值组合待确认。

生成建议的模拟示例为

```json
{
  "status": "generated",
  "trigger_reason": ["缺少互动回应"],
  "hint_content": "请各组员补充看法并说明理由。",
  "target": "group",
  "evidence": ["近期讨论已有观点表达，缺少组员之间的直接回应。"],
  "priority": "medium"
}
```

证据不足时使用下面的 `no_hint` 结构。

```json
{
  "status": "no_hint",
  "trigger_reason": [],
  "hint_content": "",
  "target": "none",
  "evidence": [],
  "priority": "none"
}
```

Hint 进入教师审核后才能发送。候选规则、模型调用、审核和发送沿用团队后续分工。

## 数据安全与核验

基础测试和异常测试使用构造的 ASR 与 Mock 模型。只有经过批准、去标识化且在授权范围内的数据可以用于真实测试，向外部模型发送前须核对授权。验收记录保留授权的会议编号、样本编号、模型输出与人工核验结果。真实学生数据、密钥和含敏感信息的请求响应不得写入仓库。Mock 可核验调用与数据校验，真实模型可用性和分类效果分别由真实 API 测试与人工复核验证。

## 待团队确认

| 原文位置与问题 | 影响 | 建议对齐 |
| --- | --- | --- |
| 第 5、8 页字段表使用 `emotional`、`behavioral`，第 16 页 Hint 示例使用 `emotion`、`behavior` | Hint 嵌套分析结果的反序列化 | 请岳柔与陈虹宇核对示例，保留字段定义表的维度枚举供三维结果使用。 |
| 第 11 页七项观察内容与第 12 页六种类型的完整映射未定义 | 认知 Prompt 和人工复核样例 | 确认边界样例及归类依据，尤其是解释理由、回应、整合与观点修正。 |
| 第 15–17 页未给出小组多成员容器和学生目标 ID 结构 | Hint 输入全量验证及调用 | 已定：三维结果容器为数组（见上文 Hint 协议节），目标学生由 `HintCandidate.target_user_id` 标识、成员由 envelope 的 `student_id` 标识。 |
| 第 17–18 页列出 Hint 优先级，未明确 `generated` 是否可使用 `priority: "none"` | Hint 输出状态与优先级组合 | 请 Hint 负责人给出状态和优先级的对应规则。 |
| 第 10–13 页要求按轮次和 speaker 组织，实际 `Utterance` 只含相对时间和 `speaker_id` | 认知证据的定位、轮次以及合并或声纹回退记录的可靠性 | 先确认现有权威身份来源及可追溯轮次，明确哪些记录可进入身份映射。 |
