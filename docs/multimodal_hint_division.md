# Hint 下一阶段 · 三人分工（含 AI 可直接使用的实现说明）

**日期**：2026-12-21　·　基线：`feat/gca` 快照（三维分析已完成）
**依据**：`hint实现分工.pdf`（参考稿，初步）+ 已交付代码 + `docs/multimodal_hint_design_next.md`
**读法**：人看 §0–§3 即可；**把 §5 里自己那一段整段粘给 AI，它就能直接开工**。

---

## 0. 先看现状：上一阶段已经做完什么

**已完成，下一阶段不要重复做、不要改字段：**

| 已交付 | 在哪 |
|---|---|
| 三维统一入口 `analyze_multimodal()` → `{meeting_id, student_id, timestamp, dimensions}` | `gca_engine/engagement/multimodal/analyzer.py` |
| 三维协议：`MultimodalResult`、`validate_result_envelope()`、`validate_hint_input_fields()`、**`HintOutput`**、`HINT_INPUT_FIELDS`（10 个） | `gca_engine/engagement/multimodal/protocols.py` |
| 三维证据适配 `with_multimodal_evidence()` | `gca_engine/engagement/multimodal/hint_context.py` |
| 情感 / 行为 / 认知三个模块 + Prompt | `multimodal/emotional.py`、`behavioral.py`、`cognitive.py`、`prompts/*.py` |
| 公共模型客户端 | `multimodal/client.py`（`ModelClient` / `ModelConfig` / `ModelError`） |
| 端到端验证脚本 | `tools/validate_multimodal.py` |

**现有旧 Hint（2 类，可用）：**

- `gca_engine/engagement/protocols.py`：`HINT_TYPES = ("low_participation", "discussion_stall")`、`HintCandidate`
- `gca_engine/engagement/triggers.py`：2 类规则 + `HintTriggerConfig`（120s / 0.3 / 冷却 120s、300s）
- `app/services/hint_candidate_service.py`：评估、去重、生成待审
- `app/services/hint_scheduler.py`：30 秒定时
- `app/models/hint.py`（`HintLog`）；`app/routers/hints.py`（`/send` `/ignore` `/response` `GET`）

**下一阶段还差的（就是本轮分工要做的）：**

| 缺口 | 现状 → 目标 | 谁 |
|---|---|---|
| 场景只有 2 类 | `HINT_TYPES` 2 → **5** | 岳柔 |
| 没有 `HintContext` | 无 → 新增 `app/services/hint_context_service.py` | 岳柔 |
| 三维证据没接进业务 | 只在 tests 和 `tools/validate_multimodal.py` 用 → 业务调用 `with_multimodal_evidence` | 岳柔 |
| 生成没走协议 | 旧 `llm_service.generate_topic_suggestion_with_usage` 自由文本 → `ModelClient` + `HintOutput` | 葛艾蓝 |
| 审核缺状态 | `candidate/sent/ignored` → 加 `expired`，支持编辑发送、多条并存 | 陈虹宇 |
| 没有评估 | 无 → `HintEvaluation` + 认知深化两轮 | 葛艾蓝 |
| 评分有效性 | `app/realtime/speech.py:376` 的 `or 50` bug；无 `relevance_status` | 岳柔修 bug，陈虹宇加列 |

> **数据用哪份**（详见设计文档 §1）：**量化用 GCA**（`analyze_meeting_metrics` 的输出），**定性用模型**（`analyze_multimodal` 的三维结果，只当证据，不单独触发）。

---

## 1. 三人分工总览

| 人 | 角色（成员） | 一句话 | 本轮核心产出 |
|---|---|---|---|
| **岳柔** | 成员一 | **发现问题**：攒数据、判规则、要不要提醒 | `HintContext` + 5 类规则 + 触发管理 + 主流程串联 |
| **葛艾蓝** | 成员二 | **把问题说成人话**：写 Prompt、生成建议、评估有没有用 | 5 场景 Prompt + `hint_generator.py` + `hint_evaluation.py`（两轮） |
| **陈虹宇** | 成员三 | **管住状态**：建表、存、接口、前端 | 表扩展 + 接口 + 前端多条 + 存储发送服务 |

**流水线：**

```
岳柔                     葛艾蓝                       陈虹宇
build_hint_context → generate_hint() ──→ hint_repository / dispatch_hint
compute_hint_candidates →            →  hint_logs / hints 接口 / 前端
filter_hint_candidates → evaluate_hint_effect() → save_evaluation
```

**不用等上游**：岳柔先交「契约 + 五场景模拟数据」；葛艾蓝、陈虹宇拿模拟数据就能开工，各自 mock 对方。

---

## 2. 每人要交什么（输出物清单）

### 2.1 岳柔（成员一）· 数据接入、五类触发、主流程集成

**任务**

1. **契约**：新增 `HintContext`（及 `HintEvaluation`）→ `gca_engine/engagement/hint_contracts.py`
2. **数据接入**：`build_hint_context(db, meeting_id, now)` → `HintContext`
3. **五类判定**：复用 `discussion_stall` / `low_participation`，新增 `off_topic`、`no_interaction`、`cognitive_deepening`
4. **触发管理**：各场景独立冷却；同证据不重复；同学生已有认知引导任务不另开；数据缺失只跳过相关场景；不同类型可同时触发
5. **主流程**：`run_hint_pipeline(db, meeting_id, events)`，调葛艾蓝的生成/评估、陈虹宇的存储/发送
6. **修 bug**：`app/realtime/speech.py:376` 的 `or 50`

**📦 输出物**

| 类型 | 内容 |
|---|---|
| 新增文件 | `gca_engine/engagement/hint_contracts.py`（`HintContext`、`HintEvaluation` 两个 dataclass；其余复用现有） |
| 新增文件 | `app/services/hint_context_service.py`（`build_hint_context()`） |
| 修改 | `gca_engine/engagement/protocols.py`：`HINT_TYPES` 扩到 5；`HintCandidate` 加 `evidence_ids`、`round_number`、`parent_hint_id`（**都有默认值，旧调用不破**） |
| 修改 | `gca_engine/engagement/triggers.py`：3 个新 `*_candidates()`；`HintTriggerConfig` 加新阈值字段 |
| 修改 | `app/services/hint_candidate_service.py`、`hint_scheduler.py` |
| 修改 | `app/realtime/speech.py:376` |
| 测试 | `tests_safe/gca/test_hint_triggers.py`（扩）、`tests_safe/test_hint_candidate_service.py`（扩）、新增 `HintContext` 测试 |
| 数据 | **五种场景的模拟数据各一份**（给另两人独立开发） |
| 文档 | 界面说明：`HintContext` 字段 + 5 个判定函数签名（PR 描述即可） |

**要提供的函数（签名别改）**

| 函数 | 输入 | 输出 |
|---|---|---|
| `build_hint_context(db, meeting_id, now)` | DB 会话、课堂 ID、当前时间 | `HintContext` |
| `compute_hint_candidates(ctx)` | `HintContext` | `list[HintCandidate]` |
| `filter_hint_candidates(candidates, ctx)` | 候选、上下文 | 过滤后的候选 |
| `run_hint_pipeline(db, meeting_id, events)` | DB 会话、课堂 ID、事件 | 本次执行结果 |
| `check_off_topic(ctx)` / `check_low_responsivity(ctx)` / `check_cognitive_deepening(ctx)` | `HintContext` | `list[HintCandidate]` |

**验收**

- [ ] 五类场景都能用模拟数据独立触发
- [ ] `meeting.status != RUNNING` 时不产新提示
- [ ] 不同类型可同时触发；同类冷却去重
- [ ] 数据不足 / 评分异常 / 认知标签缺失时不误触发
- [ ] **不调模型**就能把规则单测跑完

---

### 2.2 葛艾蓝（成员二）· 大模型生成、认知深化、效果评估

**任务**

1. **五场景 Prompt**：复用 `multimodal/client.py`，一套公共调用 + 五套场景模板
2. **生成**：`generate_hint(candidate, ctx)` → 用已合入的 `HintOutput` 严格校验
3. **认知深化两轮**：`evaluate_hint_effect()` → `HintEvaluation`；`build_followup_candidate()` 决定第二轮
4. **效果评估**：看目标学生后续**连续 3 条**有效发言

**📦 输出物**

| 类型 | 内容 |
|---|---|
| 新增 | `gca_engine/engagement/multimodal/prompts/hint.py`（五场景 Prompt + 输入组装） |
| 新增 | `app/services/hint_generator.py`（`build_hint_prompt()`、`generate_hint()`） |
| 新增 | `app/services/hint_evaluation.py`（`collect_cognitive()`、`evaluate_hint_effect()`、`build_followup_candidate()`） |
| 测试 | `tests_safe/gca/multimodal/test_hint_prompt.py`（5 场景、匿名化、字数、**用假客户端**）、两轮流转测试 |
| 文档 | 五场景 Prompt 说明；评估五档判定说明；`docs/multimodal_hint_design_next.md`（已写好） |

**要提供的函数**

| 函数 | 输入 | 输出 |
|---|---|---|
| `build_hint_prompt(candidate, ctx)` | `HintCandidate`、`HintContext` | 模型请求（system+user） |
| `generate_hint(candidate, ctx)` | 同上 | `HintOutput`（或失败状态） |
| `collect_cognitive(ctx, student_id)` | 上下文、学生 ID | 该生认知结果列表 |
| `evaluate_hint_effect(hint, later_ctx)` | 已发 Hint、后续上下文 | `HintEvaluation` |
| `build_followup_candidate(original, evaluation)` | 原 Hint、评估 | 第二轮 `HintCandidate` 或 `None` |

**验收**

- [ ] 五种场景都能按模拟候选独立生成
- [ ] 内容与真实讨论文本对应，**不虚构学生观点**
- [ ] 不出现学生姓名、内部评分、负面标签
- [ ] 认知深化按回应决定第二轮，**最多两轮**
- [ ] 模型异常/证据不足有明确状态，**不发送错误提示**
- [ ] 输出严格符合 `HintOutput` / `HintEvaluation`

---

### 2.3 陈虹宇（成员三）· 数据库、接口、前端交互

**任务**

1. **数据库**：`hint_logs` 加 **11 列**、`transcripts.relevance_status`、迁移脚本；**不做** `discussion_sessions`
2. **状态**：补 `expired` / `failed`；发送状态与评估状态**分列存**
3. **接口**：多条待审、编辑后发送、忽略、过期；保留现有四个接口
4. **存储/发送服务**：`reserve_hint` / `complete_hint` / `dispatch_hint` / `expire_hints` / `save_evaluation`
5. **前端**：多条提示同屏、类型与依据、过期倒计时、编辑/确认/忽略、待发数量角标、个人提示仅本人可见

**📦 输出物**

| 类型 | 内容 |
|---|---|
| 数据库 | `app/models/hint.py` 加 11 列（见设计文档 §9）；`app/models/transcript.py` 加 `relevance_status`；`db/migrations/` 新增迁移 |
| 修改 | `app/routers/hints.py`：编辑后发送、`expired` 过滤 |
| 新增 | `app/services/hint_repository.py`、`app/services/hint_delivery.py` |
| 修改 | `static/js/app.js`、`static/js/classroom-insights.js`（多条队列替代单条） |
| 测试 | 接口测试（多 Hint 并存、未确认不发送、过期、权限、并发） |
| 文档 | 新字段说明、接口文档、迁移说明 |

**要提供的函数**

| 函数 | 用途 |
|---|---|
| `get_meeting_state(meeting_id)` | 当前讨论状态（读 `meeting.status`） |
| `get_hint_history(meeting_id)` | 历史提示 |
| `get_cognitive(meeting_id, student_id)` / `save_cognitive(...)` | 认知结果存取 |
| `get_or_windows(meeting_id)` | 最近两个 OR 窗口 |
| `reserve_hint(candidate)` | 占位，防并发重复 |
| `complete_hint(candidate_key, hint_result)` | 存生成结果 |
| `dispatch_hint(hint_id, teacher_edit=None)` | 发送（全组广播 / 个人私发） |
| `expire_hints(now)` | 超 120 秒置 `expired` |
| `save_evaluation(evaluation)` | 存 `HintEvaluation` |

**验收**

- [ ] 多条 Hint 并存、单独处理
- [ ] 超 120 秒自动 `expired`
- [ ] 未确认不发送
- [ ] 个人提示不外泄
- [ ] 并发不重复生成/发送
- [ ] 刷新/重连历史可恢复
- [ ] 完整保留两轮引导与评估记录

---

## 3. 公共文件归属（不许两人同时改）

| 文件 | 归属 | 别人怎么用 |
|---|---|---|
| `gca_engine/engagement/hint_contracts.py`、`protocols.py`、`triggers.py` | 岳柔 | 只读 import |
| `app/services/hint_context_service.py`、`hint_candidate_service.py`、`hint_scheduler.py`、`app/realtime/speech.py` | 岳柔 | 调函数 |
| `multimodal/prompts/hint.py`、`app/services/hint_generator.py`、`hint_evaluation.py` | 葛艾蓝 | 调 `generate_hint()` / `evaluate_hint_effect()` |
| `app/models/hint.py`、`transcript.py`、`app/routers/hints.py`、`static/js/*` | 陈虹宇 | 只读 ORM / 走接口 |
| `multimodal/client.py`、`analyzer.py`、`hint_context.py`（multimodal 那个）、`protocols.py`（multimodal 那个） | **已合入，不动** | 直接用 |

⚠️ `protocols.py` 的 `HINT_TYPES` 一改，全仓 `hint_type` 相关测试都会受影响——**改前先搜、改后跑全量**。

---

## 4. 并行与联调顺序

1. 岳柔 → 先交 `hint_contracts.py` + **五场景模拟数据**（共同起点）
2. 葛艾蓝、陈虹宇拿模拟数据开工，互不阻塞
3. 联调：**岳柔 → 葛艾蓝 → 陈虹宇 → 前端**，最后由岳柔 `run_hint_pipeline` 整链路

| 周 | 岳柔 | 葛艾蓝 | 陈虹宇 |
|---|---|---|---|
| W1 | 契约 + 模拟数据 + 3 个新规则 | 五场景 Prompt 草稿 + 假客户端测试 | 表设计 + 迁移草稿 + 接口清单 |
| W2 | 触发管理 + 主流程 | 生成 + 评估 + 两轮 | 接口 + 存储 + 前端 |
| W3 | 联调 | 接真实上下文 | 联调前端/发送 |
| W4 | 总验收 | 总验收 | 总验收 |

---

## 5. 🤖 给 AI 的开工指令（每人一段，整段复制）

> 用法：把你自己那一段**整段**粘给 AI（Claude / GPT / DeepSeek 都行），再让它读仓库里它点名的文件。
> 每段末尾的「验收」就是自检清单。

### 5.1 给岳柔的 AI

```
你是这个仓库的开发者。我在做「三维多模态 Hint」的下一阶段，你负责成员一的部分：
数据接入、五类触发规则、触发管理与主流程集成。

【先读】
- docs/multimodal_hint_design_next.md（§2 五类场景、§3.1 HintContext、§3.2 HintCandidate、§4 阈值）
- gca_engine/engagement/protocols.py（HINT_TYPES / HintCandidate）
- gca_engine/engagement/triggers.py（HintTriggerConfig / 两个已有规则）
- gca_engine/engagement/multimodal/hint_context.py（with_multimodal_evidence，已合入，不要改）
- gca_engine/engagement/multimodal/analyzer.py（analyze_multimodal 返回 {meeting_id, student_id, timestamp, dimensions}）
- app/services/hint_candidate_service.py、hint_scheduler.py、app/models/hint.py
- app/services/gca_service.py（analyze_meeting_metrics）

【必须实现】
1) gca_engine/engagement/protocols.py: HINT_TYPES 扩为
   ("low_participation","discussion_stall","off_topic","no_interaction","cognitive_deepening")
   HintCandidate 新增 evidence_ids: list[str] = []、round_number: int = 1、parent_hint_id: int|None = None
   （原有字段名/类型不能改；字段都有默认值，旧调用不能被破坏）
2) gca_engine/engagement/triggers.py: 新增三个判定函数，签名都是
   xxx_candidates(...) -> list[HintCandidate]，输出 HintCandidate。
   - off_topic: 连续 3 条发言 relevance_score < 40
   - no_interaction: 群体平均 overall_responsivity 低于阈值，连续 2 个更新点
   - cognitive_deepening: 目标学生连续 N 条发言的认知标签都没有 analytical_reasoning/elaboration/reflection
   阈值加到 HintTriggerConfig，并标成「待校准」的候选配置。
3) 新增 app/services/hint_context_service.py: build_hint_context(db, meeting_id, now) -> HintContext
   字段见设计文档 §3.1。gca_metrics 直接放 analyze_meeting_metrics(meeting_id, db) 的返回
   （GroupAnalysisResult.to_dict()），不要新造指标名。OR 取值：
   group_metrics['overall_responsivity']['mean'] / timeline['sliding_5min'][-2:] /
   student_metrics[sid]['overall_responsivity']（设计文档 §1）。
4) app/services/hint_candidate_service.py: 接 5 类；对每个候选调用
   with_multimodal_evidence(candidate, results, meeting_id=..., dimensions=("emotional","behavioral","cognitive"))
   把三维证据挂到 candidate["evidence"]["multimodal"]（该函数已存在，不改）。
5) app/services/hint_scheduler.py: 保留 30s 定时，增加「发言评分完成 / 认知分析完成」事件触发。
6) app/realtime/speech.py:376 把
   relevance = int(combined.get("relevance", 50) or 50)
   改掉：真实 0 分不能被 50 覆盖；要能区分「评了 0 分」与「没评上」。

【必须遵守】
- 只扩不改：已合入的 multimodal/protocols.py、analyzer.py、hint_context.py 的字段与行为不动。
- 触发由规则判断，不得调模型。量化用 GCA（analyze_meeting_metrics 的输出）；
  模型的三维定性只作证据，不单独触发（cognitive_deepening 例外：它本来就看认知标签）。
- meeting.status != RUNNING 不产新提示；不同类型可同时触发；同类独立冷却、同 dedupe_key 不重复。
- 同学生已有认知引导任务时不重复开；某类数据缺失只跳过依赖它的场景。
- 不要写死新阈值，标「待校准」放配置。

【验收（要能跑）】
- 新增/扩展 tests_safe/gca/test_hint_triggers.py、tests_safe/test_hint_candidate_service.py
- 五场景模拟数据可独立触发；不调模型可跑完单测；改完跑 pytest tests_safe/gca/test_hint_triggers.py -q
- 交一份「五场景模拟数据」和接口说明
```

### 5.2 给葛艾蓝的 AI

```
你是这个仓库的开发者。我在做「三维多模态 Hint」的下一阶段，你负责成员二的部分：
大模型生成、认知深化两轮、效果评估。

【先读】
- docs/multimodal_hint_design_next.md（§6 生成、§8 认知深化、§3.4 HintOutput、§3.5 HintEvaluation）
- gca_engine/engagement/multimodal/protocols.py（HintOutput、validate_hint_input_fields、HINT_INPUT_FIELDS）
- gca_engine/engagement/multimodal/client.py（ModelClient / ModelConfig / ModelError）
- gca_engine/engagement/multimodal/emotional.py 与 prompts/emotional.py（已有风格可参考）
- gca_engine/engagement/triggers.py（HintCandidate 字段）

【必须实现】
1) 新增 gca_engine/engagement/multimodal/prompts/hint.py：五类场景的 Prompt（讨论停滞/参与不足/偏离主题/
   缺少相互回应/个人认知深化）。每套含：system 模板 + 用户输入拼装。
2) 新增 app/services/hint_generator.py：
   build_hint_prompt(candidate, ctx) -> (system, user)
   generate_hint(candidate, ctx) -> 用 ModelClient.complete_json(...) 拿 dict，再 HintOutput.from_dict() 校验
3) 新增 app/services/hint_evaluation.py：
   collect_cognitive(ctx, student_id)
   evaluate_hint_effect(hint, later_ctx) -> HintEvaluation
   build_followup_candidate(original_hint, evaluation) -> 第二轮 HintCandidate 或 None
4) 认知深化最多两轮：每轮看目标学生后续连续 3 条有效发言；<3 条不追加；第二轮 parent_hint_id 指向第一轮。

【必须遵守】
- 只能用已合入的 HintOutput（字段完全一致，不多不少）——不要另造 HintResult 类型。
- 送给模型的输入只能用 HINT_INPUT_FIELDS 的 10 个字段：
  group_id, discussion_topic, stage, trigger_reason, gca_metrics,
  emotion_result, behavior_result, cognitive_result, discussion_context, recent_hints
  （validate_hint_input_fields 会拒绝多余 key）
  其中 gca_metrics = analyze_meeting_metrics 的 GroupAnalysisResult 结构（见设计文档 §1）；
  emotion_result/behavior_result/cognitive_result 是三维 envelope 的【数组】——个人级长度 1，
  小组级多个成员；每个 envelope 是 MultimodalResult 的 6 个字段。
- 只用本轮讨论数据，不含教师发言；不传教学目标；不足 10 条用已有；匿名 ID；不虚构；30~80 字；
  每次一个明确引导任务；不得改后端给的 trigger_reason。
- 复用 ModelClient（multimodal/client.py），max_images=0，temperature=0；不新增模型封装。
- 模型输出不合法或调用失败 → 记失败状态，不发送。

【验收（要能跑）】
- 新增 tests_safe/gca/multimodal/test_hint_prompt.py：用假客户端测五场景生成 + 异常分支。
- 两轮评估状态流转测试：resolved→end、partial→deepen、unresolved→retry_easier、insufficient→stop。
- pytest tests_safe/gca/multimodal/test_hint_prompt.py -q
```

### 5.3 给陈虹宇的 AI

```
你是这个仓库的开发者。我在做「三维多模态 Hint」的下一阶段，你负责成员三的部分：
数据库、接口、前端交互。

【先读】
- docs/multimodal_hint_design_next.md（§3.6 状态、§7 审核发送、§9 数据库改动）
- app/models/hint.py（HintLog）、app/models/transcript.py
- app/routers/hints.py、app/services/hint_candidate_service.py
- static/js/app.js（classroomHintCooldownMs、showClassroomHint）、static/js/classroom-insights.js

【必须实现】
1) app/models/hint.py：HintLog 加 11 列
   source, original_text, expires_at, handled_at, parent_hint_id, round_number,
   guidance_goal, expected_response, evaluation_status, evaluation_reason, evaluated_at
2) app/models/transcript.py：加 relevance_status 列
3) db/migrations/ 新增一条迁移脚本
4) app/routers/hints.py：支持编辑后发送、expired 过滤；保留 /send /ignore /response / GET /api/hint-logs/{meeting_id}
5) 新增 app/services/hint_repository.py 与 hint_delivery.py：
   get_meeting_state / get_hint_history / get_cognitive / save_cognitive / get_or_windows
   reserve_hint / complete_hint / dispatch_hint / expire_hints / save_evaluation
6) 前端：多条 Hint 同屏、类型/触发依据、过期倒计时、编辑/确认/忽略、待发数量角标；
   个人提示只有目标学生可见；不再一次只显示一条。

【必须遵守】
- 不做 discussion_sessions 轮次表（P2）；不加 discussion_id。
- 发送状态与评估状态分列存；未确认不发送；个人提示只给本人。
- 待审 120 秒过期 → expired。
- 并发下同一 dedupe_key 不重复生成/发送（用现有 dedupe_key 唯一性/占位实现）。

【验收】
- 接口测试：多 Hint 并存、独立处理、未确认不发送、过期、权限、并发。
- 前端：多条队列、编辑发送、倒计时。
- 交接口文档（请求/响应示例）与迁移说明。
```

---

## 6. 开工前要确认的几件事

1. **人名对应（2026-12-21 已调整）**：**岳柔 = 成员一**（数据接入 + 五类触发 + 主流程）；**葛艾蓝 = 成员二**（生成 + 认知深化 + 评估）；**陈虹宇 = 成员三**（数据库 / 接口 / 前端）。
2. **三维结果容器**：小组级是「数组」（设计文档 §3.3），需葛艾蓝确认后补进协议文档。
3. **三个新阈值**（相关度 40 / OR 阈值 / 认知深化条数）要真实数据校准，先做成配置。
4. **`relevance_score==0` 的语义**：加 `relevance_status` 前先确认 0 是「评 0 分」还是「没评上」。
5. **五类 vs 任务文档六类**：缺的 `no_synthesis`（观点整合）先 P2；验收要六类就提前。
