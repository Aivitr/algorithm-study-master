# 三维多模态 Hint 设计（下一阶段）

岳柔 · 2026-12-21 · 基线 `feat/gca`（三维分析已合入）
配套：`docs/multimodal_hint_division.md`（分工 + AI 开工指令）· 权威协议：`docs/multimodal_api_protocol.md`

---

## 0. 一页看懂

**Hint = 系统替老师盯着课堂，发现「该提醒了」就给老师一条带证据的建议；发不发，老师说了算。**

| 问题 | 答案 |
|---|---|
| 做几类 | **5 类**：已有 2 类 + 新增 3 类 |
| 谁判断「要不要提醒」 | **后端规则**（不是模型） |
| 谁写那句话 | 大模型 `qwen3.8-flash`（复用 `multimodal/client.py`） |
| 谁发 | **老师确认**后才发（可改、可忽略、会过期） |
| 三维结果干什么用 | 当**证据**，不单独触发 |
| 几轮 | 认知深化最多 **两轮** |

```
①攒数据 → ②判规则 → ③挂证据 → ④写建议 → ⑤老师审
build_hint   compute_hint   with_multimodal   generate_hint   send / ignore
_context     _candidates    _evidence         (HintOutput)    / expired
                                                  ↓
                                          evaluate_hint_effect（两轮评估）
```

**谁管哪步**：岳柔 = ①② + 主流程；葛艾蓝 = ④ + 评估；陈虹宇 = ⑤ + 存储/后端接口。

**范围：只做后端**。前端页面（多条卡片、倒计时、编辑框、角标）由前端同学负责，不在本组范围。

**上一阶段已交（本轮不改）**：`analyze_multimodal()`、`MultimodalResult`、`HintOutput`、
`validate_hint_input_fields()`、`with_multimodal_evidence()`、`client.py`、三维三模块与 Prompt。
**本轮要补**：5 类场景、`HintContext`、把三维证据接进流程、按 `HintOutput` 生成、审核扩展、评估、表加列。

---

## 1. 数据从哪来：GCA 管触发，三维模型管证据

**量化用 GCA，定性用模型。GCA 决定「要不要提醒」，模型的三维结果只当「证据」。**

| 用途 | 用哪份 | 从哪来 | 放哪个字段 |
|---|---|---|---|
| 触发判定 | **GCA 量化**：发言次数、间隔、相关度、OR | `analyze_meeting_metrics(meeting_id, db)` | 规则输入；同时填 `gca_metrics` |
| 生成时找证据 | **模型三维定性**：情绪/行为/认知 标签+证据 | `analyze_multimodal()`，每人一份 | `emotion_result` / `behavior_result` / `cognitive_result`；也挂 `evidence.multimodal` |
| 上下文 | 发言原文 | `Transcript` / `Utterance` | `discussion_context` |
| 历史 | 已发/待审提示 | `HintLog` | `recent_hints` |

**四条规矩**：① GCA 是算好的数，直接用，不要为 Hint 再算一遍；② 三维结果只是证据，不单独触发（例外：`cognitive_deepening` 的判定本来就要看认知标签）；③ `no_input`/`error`/空证据**不能当负面证据**，也不能触发；④ 不接第二阶段 `build_engagement` 的「三维投入」统计（名字像、东西不同）。

**GCA 数据长什么样**（`analyze_meeting_metrics()` 返回的就是 `GroupAnalysisResult.to_dict()`）：

```json
{
  "meeting_id": "117", "status": "success",
  "student_metrics": {"52": {"participation": 0.2, "internal_cohesion": 0.3,
      "overall_responsivity": 0.18, "social_impact": 0.0, "newness": 0.4,
      "communication_density": 0.5}},
  "group_metrics": {"overall_responsivity": {"mean": 0.31, "min": 0.12, "max": 0.5,
      "std": 0.1, "count": 3}},
  "timeline": {"sliding_5min": [{"center_second": 30, "group_metrics": {}}]}
}
```

- 群体平均 OR = `group_metrics["overall_responsivity"]["mean"]`
- 最近两个窗口 = `timeline["sliding_5min"][-2:]`（每项里也有 `group_metrics`）
- 某学生 OR = `student_metrics["52"]["overall_responsivity"]`
- 六指标固定名：`participation`、`internal_cohesion`、`overall_responsivity`、`social_impact`、`newness`、`communication_density`

> **`gca_metrics` 字段就放上面这个 dict**（可裁到相关学生/窗口），**不要新造指标名**。

---

## 2. 五个场景：什么时候启动、输出什么

### 2.0 所有场景共用的前提

1. **课堂进行中**：`meeting.status == RUNNING`（未开始 / 暂停 / 结束 → 不触发）。
2. **数据够**：每个场景单独写的条件都要满足，不够就不触发。
3. **不在冷却期**：同一 `dedupe_key` 冷却内只出一次（学生 120s / 小组 300s）。
4. **只由规则判断，不调模型**。
5. **输出统一是一个 `HintCandidate`**。下面每个场景只写它变化的部分；其余固定：
   `meeting_id`、`window={start_second: max(0, now-300), end_second: now}`、`round_number=1`、`parent_hint_id=null`、`data_status="ok"`、`generated_at=now`。
6. `evidence.multimodal` 由 §5 的 `with_multimodal_evidence()` **后挂**上去，不改上面的判定。

**速查表**

| 场景 | `hint_type` | 目标 | 一句话启动条件 | 输出到 `evidence` |
|---|---|---|---|---|
| 讨论停滞 | `discussion_stall` | 小组 | 全组 120 秒无新发言 | `last_speech_second`、`silence_seconds`、`threshold_seconds` |
| 参与不足 | `low_participation` | 学生 | 连续 2 个点发言明显少于别人 | `rule`、`self_utterances`、`peer_utterances_mean`、`peers_spoken`、`peers_total`、`ratio_threshold`、`consecutive_points` |
| 偏离主题 | `off_topic` | 小组 | 连续 3 条相关度 < 40 | `scores`、`threshold` |
| 缺少相互回应 | `no_interaction` | 小组 | 群体 OR 低于阈值，连续 2 点 | `group_responsivity`、`previous_or`、`threshold`、`consecutive_points` |
| 个人认知深化 | `cognitive_deepening` | 学生 | 连续 N 条都是浅层认知标签 | `cognitive_types`、`shallow_ratio`、`utterance_count` |

**每个场景用哪些数据**（参考稿的表，照抄）

| 数据 | 讨论停滞 | 参与不足 | 偏离主题 | 缺回应 | 认知深化 |
|---|:--:|:--:|:--:|:--:|:--:|
| 讨论状态 | ✓ | ✓ | ✓ | ✓ | ✓ |
| 在线学生 | — | ✓ | — | — | — |
| 发言时间 | ✓ | ✓ | ✓ | ✓ | ✓ |
| 发言次数 | ✓ | ✓ | ✓ | ✓ | ✓ |
| 发言相关度 | — | — | ✓ | — | — |
| GCA 回应度（OR） | — | — | — | ✓ | — |
| 认知标签 | — | — | — | — | ✓ |
| 历史 Hint | ✓ | ✓ | ✓ | ✓ | ✓ |

---

### 2.1 讨论停滞 `discussion_stall`（已有 · 小组级）

**启动条件**

1. 整节课学生发言 ≥ `min_utterances_total`（默认 2）
2. `now − 最后一条发言时间` ≥ `stall_silence_seconds`（默认 **120 秒**）
3. 课堂在 `RUNNING`（调用方把关）

**输出**

| 字段 | 值 |
|---|---|
| `hint_type` | `discussion_stall` |
| `target_type` / `target_user_id` | `group` / `null` |
| `trigger_reason` | `全组已 {silence} 秒没有新发言（阈值 {threshold} 秒）` |
| `evidence` | `last_speech_second`、`silence_seconds`、`threshold_seconds` |
| `evidence_ids` | `[]`（或最后发言 id） |
| `dedupe_key` | `discussion_stall:{meeting_id}:group:all` |

**给模型的额外信息**：`silence_seconds`　·　**现有函数**：`triggers.discussion_stall_candidates()`（已有，不改）

---

### 2.2 参与不足 `low_participation`（已有 · 学生级）

**启动条件**

1. 整节课发言 ≥ 2；判断池 ≥ 2 人（没给在线名单时 = 发过言的人；给了 = 在线学生）
2. 最近 **300 秒**窗口内发言总数 ≥ 2
3. **连续 2 个评估点**（间隔 30 秒）都满足下面任一条：
   - **A `zero_speech`**：该生 0 条，且其他成员在窗口内**都**发过言
   - **B `low_ratio`**：其他人平均发言 ≥ 3 条，且该生发言数 < 平均 × **0.3**
4. 每个满足的学生各出一条（一位学生一条候选）

**输出**

| 字段 | 值 |
|---|---|
| `hint_type` | `low_participation` |
| `target_type` / `target_user_id` | `student` / 该生 id |
| `trigger_reason` | 程序生成，例：`最近窗口内 52 发言 1 次，不足其他成员平均 4 次的 30%` |
| `evidence` | `rule`（`zero_speech` / `low_ratio`）、`self_utterances`、`peer_utterances_mean`、`peers_spoken`、`peers_total`、`ratio_threshold`（仅 `low_ratio` 有）、`consecutive_points` |
| `evidence_ids` | 该生窗口内发言 id（可为空） |
| `dedupe_key` | `low_participation:{meeting_id}:student:{speaker}` |

**给模型的额外信息**：`target_student`（匿名）、`self_utterances`、`peer_utterances_mean`　·　**现有函数**：`triggers.low_participation_candidates()`（已有，不改）

---

### 2.3 偏离主题 `off_topic`（**新增** · 小组级）

**启动条件**（阈值 `off_topic_*` 为**待校准**配置）

1. 取最近 **3 条有效**学生发言的 `relevance_score`（`relevance_status` 必须有效）
2. **3 条都 < 40 分** → 触发
3. 有效相关度不足 3 条 → 不触发

**输出**

| 字段 | 值 |
|---|---|
| `hint_type` | `off_topic` |
| `target_type` / `target_user_id` | `group` / `null` |
| `trigger_reason` | `连续 3 条发言相关度低于 40 分` |
| `evidence` | `scores`: `[25, 30, 15]`、`threshold`: `40` |
| `evidence_ids` | 这 3 条发言的 id |
| `dedupe_key` | `off_topic:{meeting_id}:group:{最后一条 id}` |

**给模型的额外信息**：`relevance_scores`

---

### 2.4 缺少相互回应 `no_interaction`（**新增** · 小组级）

**启动条件**（OR 阈值为**待校准**配置）

1. 群体平均 OR（`group_metrics["overall_responsivity"]["mean"]`）< 阈值
2. **连续 2 个窗口点**都满足（当前点、`now − 30` 秒的点）
3. GCA 结果 `valid` 才用；数据不足 / 无效 → 不触发

**输出**

| 字段 | 值 |
|---|---|
| `hint_type` | `no_interaction` |
| `target_type` / `target_user_id` | `group` / `null` |
| `trigger_reason` | 例：`群体平均回应度 0.18，低于阈值 0.30（连续 2 个窗口点）` |
| `evidence` | `group_responsivity`（当前值）、`previous_or`（上一点）、`threshold`、`consecutive_points`: 2 |
| `evidence_ids` | 窗口内发言 id（可为空） |
| `dedupe_key` | `no_interaction:{meeting_id}:group:{当前窗口点}` |

**给模型的额外信息**：`group_responsivity`、`responsivity_threshold`、`speaker_count`

---

### 2.5 个人认知深化 `cognitive_deepening`（**新增** · 学生级）

**启动条件**（连续条数 N 为**待校准**配置，建议 3）

1. 该学生有**连续 N 条**有效认知结果（`status == "success"`）
2. 这 N 条发言的认知标签**全部是「浅层」**：没有 `analytical_reasoning`、`elaboration`、`reflection`
   （只出现 `opinion_expression` / `questioning` / `knowledge_application` 等）
3. 该学生**当前没有正在进行的认知引导任务**（有 → 不再开新任务）
4. 只算该学生本人的发言（按 `utterance_id` 关联）
5. 首轮 `round_number = 1`；第二轮由 §8 的评估决定（`round_number = 2`、`parent_hint_id = 第一轮 id`）

**输出**

| 字段 | 值 |
|---|---|
| `hint_type` | `cognitive_deepening` |
| `target_type` / `target_user_id` | `student` / 该生 id |
| `trigger_reason` | 例：`该生连续 3 条发言只有观点表达，缺少分析推理、反思或拓展` |
| `evidence` | `cognitive_types`（这几条发言的标签）、`shallow_ratio`（浅层占比，1.0 = 全是浅层）、`utterance_count`（N） |
| `evidence_ids` | 这几条发言的 id |
| `dedupe_key` | `cognitive_deepening:{meeting_id}:student:{speaker}` |

**给模型的额外信息**：`target_student`、`target_utterances`（含认知标签）、`round`、`previous_hint`、`evaluation_result`

> 原任务文档六类里，「缺少理由支撑」并入本节判定；「缺少观点整合」放 P2（`no_synthesis`）。

---

## 3. 数据结构（只列新增/要改的）

### 3.1 `HintContext`（**新增**，岳柔）

`meeting_id`、`meeting_status`（`meeting.status == RUNNING` 才检测）、`now`、`online_students`、
`discussion_topic`（课堂主题，取 `meeting.topic`）、`stage`（讨论阶段，没有值就是 `"讨论中"`）、
`utterances[]`（`utterance_id`、`student_id`、`text`、`timestamp`、`end_time`、`relevance_score`、**`relevance_status`**，后者区分「0 分」与「没评」）、
`gca_metrics`（§1 的 GCA 输出）、`cognitive_results[]`（`student_id`、`utterance_id`、`cognitive_types`、`description`、`status`）、
`dimension_results[]`（`analyze_multimodal()` 的返回，每人一份）、`hint_history[]`。

### 3.2 `HintCandidate`（**已有**，加 3 个字段）

原有字段不动：`meeting_id`、`hint_type`、`target_type`、`target_user_id`、`window`、`trigger_reason`、`evidence`、`data_status`、`generated_at`、`dedupe_key`。
新增：`evidence_ids: list[str] = []`、`round_number: int = 1`、`parent_hint_id: int | None = None`。

```json
{"meeting_id": "117", "hint_type": "off_topic", "target_type": "group", "target_user_id": null,
 "trigger_reason": "连续 3 条发言相关度低于 40 分",
 "evidence": {"scores": [25, 30, 15], "threshold": 40,
              "multimodal": [{"dimension": "cognitive", "student_id": "52", "status": "success"}]},
 "evidence_ids": ["201", "202", "203"], "round_number": 1, "parent_hint_id": null,
 "data_status": "ok", "generated_at": 451.0, "dedupe_key": "117:off_topic:203"}
```

`evidence.multimodal` 由已合入的 `with_multimodal_evidence()` 写入，不是新造字段。

### 3.3 给模型的 10 个字段（**已合入** `HINT_INPUT_FIELDS`，**不能加字段**）

`validate_hint_input_fields()` 会拒绝未列出的 key。

| 字段 | 填什么 |
|---|---|
| `group_id` / `discussion_topic` / `stage` | 候选的 `meeting_id`（字符串）/ 课堂主题 / 讨论阶段（没有就 `"讨论中"`） |
| `trigger_reason` | `[candidate.trigger_reason]`（后端确认过，模型不得改） |
| `gca_metrics` | §1 的 GCA 输出（原样，可裁剪） |
| `emotion_result` / `behavior_result` / `cognitive_result` | **三维结果数组**（见下） |
| `discussion_context` | 近期发言文本（匿名 ID） |
| `recent_hints` | 近期已发建议 |

**三维结果容器：本稿定为数组**——个人级 `[该学生的 envelope]`，小组级 `[相关成员各自的 envelope]`，没结果传 `[]` 或省略。
每个 envelope 就是 `MultimodalResult` 的 6 个字段：`dimension`、`student_id`、`timestamp`、`status`、`analysis`、`evidence`。
（需葛艾蓝确认后补进协议文档。）

### 3.4 `HintOutput`（**已合入**，模型输出，不要改）

```json
{"status": "generated", "trigger_reason": ["缺少互动回应"],
 "hint_content": "请各组员补充看法并说明理由。", "target": "group",
 "evidence": ["近期讨论已有观点表达，缺少组员之间的直接回应。"], "priority": "medium"}
```

证据不足时固定：

```json
{"status":"no_hint","trigger_reason":[],"hint_content":"","target":"none","evidence":[],"priority":"none"}
```

已有校验：`generated` 时 `hint_content` 非空，`trigger_reason`、`evidence` 都是**非空**字符串数组，`target` 是 `group`/`student`；`no_hint` 时其余必须是约定空值；字段集合完全相等。
用法：`HintOutput.from_dict(d)` → `.to_dict()`；不通过记 `failed`，**不发送**。

### 3.5 `HintEvaluation`（**新增**，葛艾蓝）

字段：`hint_id`、`round_number`、`evaluation_status`、`evaluation_reason`、`evidence_ids`、`next_action`。

| evaluation_status | 含义 | next_action |
|---|---|---|
| `resolved` | 充分改善 | `end` |
| `partial` | 部分改善 | `deepen`（开第二轮） |
| `unresolved` | 未改善 | `retry_easier` |
| `insufficient` | 后续发言 < 3 条 | `stop` |
| `not_required` | 无需评估 | `end` |

### 3.6 状态（`HintLog.status`）

`candidate`（待审，已有）→ `sent` / `ignored`（已有）/ `expired`（**新**，超 120 秒）/ `failed`（**新**）。
**发送状态** `status` 与**评估状态** `evaluation_status` 分列存。

---

## 4. 阈值一览

**沿用仓库现值，不改**：沉默 120s；低参与 0.3；学生冷却 120s；小组冷却 300s；滑动窗口 300s / 步长 30s；待审上限 10；发送限流 600s 内 5 条；定时 30s。

**新场景阈值先做成 `HintTriggerConfig` 配置项，标「待校准」**：`off_topic` 连续 3 条 < 40；`no_interaction` 的 OR 阈值 + 连续 2 点；`cognitive_deepening` 连续 N 条（建议 3）；待审过期 120s。

**触发管理**：每类独立冷却、同 `dedupe_key` 不重复；同学生已有认知引导任务不另开；某类数据缺只跳过依赖它的场景；不同类型可同时触发；`meeting.status != RUNNING` 不产新提示；旧接口 `/api/check-silence`、`/api/check-quiet-members` 改走统一流程。

---

## 5. 三维证据怎么接（已合入的函数）

```python
from gca_engine.engagement.multimodal.hint_context import with_multimodal_evidence

adapted = with_multimodal_evidence(
    candidate, results, meeting_id="117", dimensions=("emotional", "behavioral", "cognitive")
)
```

行为（读源码确认）：候选没有 `trigger_reason` 或 `target_type` 非法 → 原样返回；先按 `meeting_id` 过滤；学生级只留 `student_id == str(target_user_id)` 的；每个维度只取 `status == "success"` **且** `evidence` 非空的；放进 `candidate["evidence"]["multimodal"]`，**原有 `evidence` 其它键保留**；没有可用证据就不加这个键。

约定：**调用方负责时间窗筛选与维度选择**；不合成总分；不改原 GCA 指标；`results` 是 `analyze_multimodal()` 的返回（每个学生一个）。

---

## 6. 生成：Prompt 输入与输出

**七条要求**：只用本轮讨论数据、不含教师发言；不传教学目标；不足 10 条用已有；匿名 ID；不虚构；**30～80 字**；**每次只提一个**引导任务。

**各场景额外信息**（放进上面 §3.3 的 10 个字段里，不能当新顶层字段）：见 §2 每个场景的「给模型的额外信息」那一行。

```python
from gca_engine.engagement.multimodal.client import ModelClient, ModelConfig

client = ModelClient(
    ModelConfig(model="qwen3.8-flash", base_url=..., api_key_env=..., max_images=0, timeout=30)
)
raw = client.complete_json(
    system_prompt, user_prompt, required_fields=("status", "hint_content", ...)
)
out = HintOutput.from_dict(raw)  # 严格校验；失败 → failed，不发送
```

`ModelError` 按 `code` 分支；`temperature=0`；`prompt_version` 入库；Prompt 放 `gca_engine/engagement/multimodal/prompts/hint.py`（新）。

---

## 7. 教师审核、状态与发送

生成落库为 `candidate`，**不自动发送**；教师可**编辑后发送 / 直接发送 / 忽略**；超 **120 秒**未处理 → `expired`；多条可并存、各自处理；学生级 Hint **只发给目标学生**；学生用正常课堂发言回应，**不设回复输入框**。

现状 `hints.py` 已有 `/send` `/ignore` `/response` `GET`；后端要补：编辑后发送、`expired` 过期清理、下发到全组/个人。**前端展示（多条卡片、倒计时、编辑框、角标）交前端同学，不在本组范围。**

---

## 8. 认知深化：两轮

```
第一轮（round_number=1）→ 收目标学生后续连续 3 条有效发言 → 评估
   resolved→end ｜ partial→deepen（第二轮，parent_hint_id=第一轮 id）
   unresolved→retry_easier ｜ insufficient→stop
第二轮 → 再收 3 条 → 评估并结束（不再追问）
```

硬规则：**最多两轮**；每轮看**后续连续 3 条有效发言**；不足 3 条不追加；第二轮必须关联第一轮；依据是上一轮**实际提示的要求**（`expected_response` / `guidance_goal`）；充分改善直接结束，**不加「进步鼓励」**。

---

## 9. 数据库改动（只列必要）

**`hint_logs` 新增 11 列**（现有 17 列）：`source`、`original_text`、`expires_at`、`handled_at`、`parent_hint_id`、`round_number`、`guidance_goal`、`expected_response`、`evaluation_status`、`evaluation_reason`、`evaluated_at`。
另加 `transcripts.relevance_status`。**不加** `discussion_id`、**不建** `discussion_sessions`（P2）。

---

## 10. 代码落点

| 环节 | 文件 | 谁 |
|---|---|---|
| `HintContext` / `HintEvaluation` | 新增 `gca_engine/engagement/hint_contracts.py` | 岳柔 |
| `HINT_TYPES`→5、`HintCandidate` +3 字段 | `gca_engine/engagement/protocols.py` | 岳柔 |
| 3 类新规则 | `gca_engine/engagement/triggers.py` | 岳柔 |
| 组装 `HintContext` | 新增 `app/services/hint_context_service.py` | 岳柔 |
| 触发编排/冷却、主流程 | `app/services/hint_candidate_service.py`、`hint_scheduler.py` | 岳柔 |
| 修 `or 50` | `app/realtime/speech.py:376` | 岳柔 |
| Prompt / 生成 / 评估 | 新增 `multimodal/prompts/hint.py`、`app/services/hint_generator.py`、`hint_evaluation.py` | 葛艾蓝 |
| 表 + 迁移、后端接口、存储发送 | `app/models/hint.py`、`transcript.py`、`app/routers/hints.py`、`app/services/hint_repository.py`、`hint_delivery.py` | 陈虹宇 |

---

## 11. 分期与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| P1-a | 契约 + 5 类规则 + 触发管理 + 接 `with_multimodal_evidence` | 五场景独立触发；数据不足不误触发；不调模型能单测 |
| P1-b | Prompt + 生成（`HintOutput`）+ 评估（两轮） | 5 场景可生成；不虚构；30–80 字 |
| P1-c | 数据库 + 后端接口 | 多 Hint 并存；未确认不发送；120s 过期；个人提示只给本人 |
| P2 | 轮次/暂停恢复、`no_synthesis`、进步鼓励 | — |

**总验收**：五场景可独立触发、冷却去重；生成与真实讨论对应、不虚构；认知深化最多两轮；未确认不发送、120s 失效；个人提示不外泄；刷新重连历史可恢复。

---

## 12. 与参考稿的主要差异

① 五种场景保留 2 原名 + 加 3；② 不新增多模态调用，只引用已有三维结果；③ 参考稿的 `HintResult` 用现有 `HintOutput`，`trigger_metrics` 用现有 `evidence`；④ 不新建 `app/hints/*` 包，扩现有文件；⑤ 不建 `discussion_sessions`，用 `meeting_status`；⑥ `hint_logs` 只加 11 列（不是 13）；⑦ 前端展示（多条卡片/倒计时）不在本组范围，交前端同学，我们只交后端接口；⑧ 认知分析已完成，不重复做。

---

## 13. 待确认

① 小组级三维结果容器（本稿定为数组），需葛艾蓝确认后写进协议；② 三个新阈值要真实数据校准；③ `relevance_score == 0` 的语义（评了 0 分还是没评上）；④ 改 `HINT_TYPES` 影响现有测试，先全仓搜；⑤ 验收坚持六类就把 `no_synthesis` 提前。
