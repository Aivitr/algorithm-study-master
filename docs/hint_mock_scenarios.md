# Hint 五场景模拟数据（成员一 · 岳柔 交付）

给 **葛艾蓝**（生成/评估）和 **陈虹宇**（存储/接口）独立开发用。
每份给：**输入** → **按规则算出的期望候选**（不是最终文案，最终文案由成员二生成）。

- `meeting_id = "mock-1"`，时间都是**课堂相对秒数**（float）。
- 阈值都是 `HintTriggerConfig()` 默认值（其中新场景阈值为「待校准」）。
- 用 `gca_engine.engagement.triggers` 里的规则函数可直接跑出这些结果（测试见
  `tests_safe/gca/test_hint_new_scenarios.py`）。

## 1. 讨论停滞 `discussion_stall`（已有 · 小组）

```json
{"utterances": [
  {"utterance_id": "t1", "speaker_id": "A", "text": "先说观点", "timestamp": 10.0, "end_time": null},
  {"utterance_id": "t2", "speaker_id": "B", "text": "我补充一下", "timestamp": 100.0, "end_time": null}
], "now_second": 230.0}
```

期望候选：`hint_type="discussion_stall"`，`target_type="group"`，`target_user_id=null`，
`trigger_reason="全组已 130 秒没有新发言（阈值 120 秒）"`，
`evidence={"last_speech_second": 100.0, "silence_seconds": 130.0, "threshold_seconds": 120}`，
`dedupe_key="discussion_stall:mock-1:group:all"`。

## 2. 参与不足 `low_participation`（已有 · 学生）

```json
{"utterances": [
  {"utterance_id": "t1", "speaker_id": "A", "text": "……", "timestamp": 10.0, "end_time": null},
  {"utterance_id": "t2", "speaker_id": "A", "text": "……", "timestamp": 300.0, "end_time": null},
  {"utterance_id": "t3", "speaker_id": "B", "text": "……", "timestamp": 400.0, "end_time": null},
  {"utterance_id": "t4", "speaker_id": "B", "text": "……", "timestamp": 500.0, "end_time": null},
  {"utterance_id": "t5", "speaker_id": "C", "text": "……", "timestamp": 450.0, "end_time": null},
  {"utterance_id": "t6", "speaker_id": "C", "text": "……", "timestamp": 600.0, "end_time": null}
], "now_second": 660.0}
```

期望候选（未传在线名单）：`target_user_id="A"`，`rule="zero_speech"`：
最近窗口 (360, 660] 里 A 0 条，B、C 都有发言；上一个评估点 (330, 630] 也一样 → 连续 2 个点。
`evidence`：`rule="zero_speech"`, `self_utterances=0`, `peer_utterances_mean=2.0`,
`peers_spoken=2`, `peers_total=2`, `consecutive_points=2`；
`window={"start_second": 360.0, "end_second": 660.0}`，
`dedupe_key="low_participation:mock-1:student:A"`。

另一条路是 `rule="low_ratio"`（他人平均 ≥ 3 且自己 < 平均 × 0.3）——场景见
`tests_safe/gca/test_hint_triggers.py::TestLowParticipation.test_low_ratio_rule_triggers`。

## 3. 偏离主题 `off_topic`（新增 · 小组）

```json
{"utterances": [
  {"utterance_id": "t1", "speaker_id": "A", "text": "……", "timestamp": 10.0, "end_time": null},
  {"utterance_id": "t2", "speaker_id": "B", "text": "……", "timestamp": 20.0, "end_time": null},
  {"utterance_id": "t3", "speaker_id": "A", "text": "……", "timestamp": 30.0, "end_time": null}
], "relevance_scores": {"t1": 25, "t2": 30, "t3": 15}, "now_second": 40.0}
```

期望候选：

```json
{
  "hint_type": "off_topic", "target_type": "group", "target_user_id": null,
  "trigger_reason": "连续 3 条发言相关度低于 40 分",
  "evidence": {"scores": [25, 30, 15], "threshold": 40},
  "evidence_ids": ["t1", "t2", "t3"], "dedupe_key": "off_topic:mock-1:group:t3",
  "window": {"start_second": 0.0, "end_second": 40.0}, "data_status": "ok",
  "generated_at": 40.0, "round_number": 1, "parent_hint_id": null
}
```

不触发的反例：任一条 ≥ 40 分、有效评分不足 3 条、缺评分（`None`）→ 都返回 `[]`。

## 4. 缺少相互回应 `no_interaction`（新增 · 小组）

```json
{"gca_metrics": {
  "status": "success",
  "timeline": {"sliding_5min": [
    {"center_second": 30, "group_metrics": {"overall_responsivity": {"mean": 0.21, "min": 0.1, "max": 0.3, "std": 0.08, "count": 3}}},
    {"center_second": 60, "group_metrics": {"overall_responsivity": {"mean": 0.18, "min": 0.1, "max": 0.25, "std": 0.06, "count": 3}}}
  ]}
}, "now_second": 60.0}
```

期望候选：`hint_type="no_interaction"`，`target_type="group"`，
`evidence={"group_responsivity": 0.18, "previous_or": 0.21, "threshold": 0.3, "consecutive_points": 2}`，
`dedupe_key="no_interaction:mock-1:group:60"`，
`trigger_reason="群体平均回应度 0.18 低于阈值 0.30（连续 2 个窗口点）"`。

不触发：上一个窗口 ≥ 阈值、只有一个窗口、`status != "success"`、缺 `group_metrics`。

## 5. 个人认知深化 `cognitive_deepening`（新增 · 学生）

```json
{"utterances": [
  {"utterance_id": "a1", "speaker_id": "A", "text": "……", "timestamp": 10.0, "end_time": null},
  {"utterance_id": "a2", "speaker_id": "A", "text": "……", "timestamp": 20.0, "end_time": null},
  {"utterance_id": "a3", "speaker_id": "A", "text": "……", "timestamp": 30.0, "end_time": null}
], "cognitive_labels": {
  "a1": ["opinion_expression"], "a2": ["opinion_expression"], "a3": ["opinion_expression"]
}, "now_second": 40.0}
```

期望候选：`hint_type="cognitive_deepening"`，`target_type="student"`，`target_user_id="A"`，
`evidence={"cognitive_types": ["opinion_expression"], "shallow_ratio": 1.0, "utterance_count": 3}`，
`evidence_ids=["a1", "a2", "a3"]`，
`dedupe_key="cognitive_deepening:mock-1:student:A"`，
`trigger_reason="该生连续 3 条发言停留在浅层认知（缺少分析推理、反思或拓展）"`。

「浅层」= 标签全部不在 `analytical_reasoning / elaboration / reflection` 里。
任一条有深层标签、缺认知结果（`None`）、不足 3 条 → 不触发。

---

## 用 HintContext 的完整字段去跑

`app/services/hint_context_service.py::build_hint_context(db, meeting_id, now, dimension_results=...)`
会产出 `HintContext`；上面的 `relevance_scores`、`gca_metrics`、`cognitive_labels` 都能从
`ctx.utterances[].relevance_score`、`ctx.gca_metrics`、`ctx.cognitive_results` 推出来：

```python
relevance_scores = {
    u["utterance_id"]: u["relevance_score"]
    for u in ctx.utterances
    if u["relevance_status"] == "valid" and u["relevance_score"] is not None
}
cognitive_labels = {c["utterance_id"]: c["cognitive_types"] for c in ctx.cognitive_results}
```
