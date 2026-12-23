# 多模态 Hint 审核接口、存储与迁移说明

陈虹宇 · 成员三 · 2026-12-23

依据 feat/gca 的 a7566bb 及 feature/gca-hint-backend 本地实现整理。本文供前端、主流程与评估模块联调使用。数据库脚本尚未在 SQL Server 验证。

## 1. 教师审核与学生回应

沿用 Authorization 请求头的 Bearer 会话。仅本课堂教师可查询记录、发送或忽略。前端按 id 独立处理卡片，刷新和重连后重新获取待审列表。

| 方法与路径 | 请求 | 返回 |
|---|---|---|
| GET /api/hint-logs/{meeting_id} | status 可选，limit 默认 50，范围 1–200 | logs 按 id 降序 |
| POST /api/hint-logs/{hint_id}/send | 无请求体直接发送，或提交 teacher_edit | hint_id、sent_at |
| POST /api/hint-logs/{hint_id}/ignore | 无请求体 | hint_id、hint_status |
| POST /api/hint-logs/{hint_id}/response | response 为 acknowledged、need_help 或 dismissed | hint_id、response |

### 教师查询

请求 `GET /api/hint-logs/117?status=candidate&limit=10` 的示例响应节选如下。省略 status 可查询历史，也可分别筛选 sent、ignored、expired、failed。内部 generating 和 sending 占位不显示。

~~~json
{"status":"success","meeting_id":117,"logs":[
  {"id":42,"hint_type":"cognitive_deepening","target_type":"student",
   "target_user_id":"52","status":"candidate","source":"multimodal",
   "text":"你能举个具体例子说明刚才的判断吗？","round_number":1,
   "parent_hint_id":null,"expires_at":"2026-12-23T14:02:00"}
]}
~~~

### 编辑、忽略与回应

向 `POST /api/hint-logs/42/send` 提交以下 JSON。编辑内容最多 2000 字符，去掉首尾空白后不得为空。原文保存在 original_text，实际下发内容写入 text。

~~~json
{"teacher_edit":"能结合实验数据解释这个判断吗？"}
~~~

成功响应示例

~~~json
{"status":"success","hint_id":42,"sent_at":"2026-12-23T14:01:10"}
~~~

忽略另一条提示用 `POST /api/hint-logs/43/ignore`，返回示例为 `{"status":"success","hint_id":43,"hint_status":"ignored"}`。

学生兼容接口 `POST /api/hint-logs/42/response` 可提交 `{"response":"acknowledged"}`，返回示例为 `{"status":"success","hint_id":42,"response":"acknowledged"}`。个人提示仅允许目标学生回应，小组提示要求有课堂参与记录。新认知引导的效果评估依据后续课堂发言。

### 错误与时效

- 权限不足返回 403，记录不存在 404，已处理、过期或目标无效 409，无效编辑 422，课堂 600 秒内限发 5 条，超限 429。传输层抛错返回 502 并标记 failed。
- 生成完成后进入 candidate。达到 120 秒即拒绝处理。时间沿用服务端本地时间。默认每 30 秒清理，HINT_SCHEDULER_ENABLED=0 关闭后台扫描，查询和审核仍检查期限。
- 个人消息按课堂和用户名定向投递，小组消息广播。学生消息不带教师证据与评分。sent 表示现有 WebSocket 管理器正常返回，离线或内部捕获的发送错误可能没有回执，无法据此判断已读。

## 2. 主流程对接

函数首参 db 为独立 SQLAlchemy Session。写入、清理过期记录和查询历史会提交，避免与未提交的课堂业务共用事务。

1. 在 app/services/hint_repository.py 调用 get_meeting_state(db, meeting_id) 读取课堂状态。get_or_windows(db, meeting_id) 返回最近两个 sliding_5min 窗口。save_cognitive(db, meeting_id, student_id, result) 复用 analysis_runs，kind 为 hint_cognitive，source 为学生 ID。get_cognitive(db, meeting_id, student_id) 按记录顺序读取。get_hint_history(db, meeting_id, limit=50, status=None) 返回 ORM 记录。
2. 调用 reserve_hint(db, candidate, guidance_goal=..., expected_response=...)。返回 None 时跳过生成。成功返回整数占位 ID，作为 candidate_key，与规则的 dedupe_key 分开。占位成功后再调用模型。生成中、待审、发送中合计上限 10。冷却结束后可复用规则键。
3. 调用 complete_hint(db, candidate_key, hint_result)，传 HintOutput 或同结构字典。生成异常时传 None 结束占位并标记 failed。只有合法 generated 且目标匹配、课堂仍在进行才进入 candidate。生成证据保存在 evidence.generation。
4. 教师确认后由接口调用 app/services/hint_delivery.py 的 dispatch_hint(db, hint_id, teacher_edit=None, teacher_id=...)。先对 candidate 做条件更新取得处理权，再调用 WebSocket。SQL Server 采用课堂更新锁检查配额。异常退出后须核实残留的 generating 和 sending，尤其不能盲目重发 sending。批量过期函数位于 hint_repository.expire_hints(db, now)。
5. 对已发送的对应轮次调用 save_evaluation(db, evaluation)。字段为 hint_id、round_number、evaluation_status、evaluation_reason、evidence_ids、next_action。评估完整内容保留在 evidence.evaluation。仅首轮认知引导 partial 或 unresolved 可向同课堂同学生追加一条第二轮，使用独立键及 parent_hint_id。resolved、insufficient、not_required 不追加。

## 3. SQL Server 迁移

先备份并记录行数。在有 hint_logs、transcripts 和 analysis_runs 的测试库执行 db/migrations/20261223_hint_review.sql，再启动新版应用。脚本按列和索引名检查，历史 candidate 的期限按 created_at 加 120 秒回填。

| 表 | 字段 | SQL 类型 | 用途 |
|---|---|---|---|
| hint_logs | source | NVARCHAR(30) | 新流程写 multimodal |
| hint_logs | original_text | NVARCHAR(2000) | 审核前原文 |
| hint_logs | expires_at、handled_at | DATETIME2 | 截止和处理时间 |
| hint_logs | parent_hint_id | INT | 首轮记录自引用 |
| hint_logs | round_number | INT NOT NULL DEFAULT 1 | 第 1 或 2 轮 |
| hint_logs | guidance_goal、expected_response | NVARCHAR(2000) | 引导目标和预期回应 |
| hint_logs | evaluation_status | NVARCHAR(30) | 独立评估状态 |
| hint_logs | evaluation_reason | NVARCHAR(2000) | 判定依据 |
| hint_logs | evaluated_at | DATETIME2 | 评估完成时间 |
| transcripts | relevance_status | NVARCHAR(20) | 评分状态 |

除轮次外新列均可空。历史 0 分不推断是否已评，保留 NULL。建议与岳柔确认 pending、success、failed 三个取值后，仅将 success 的 0 分用于偏题判断。

### 迁移验证

~~~sql
SELECT OBJECT_NAME(object_id) AS table_name, name, is_nullable
FROM sys.columns
WHERE (object_id=OBJECT_ID('dbo.hint_logs') AND name IN
 ('source','original_text','expires_at','handled_at','parent_hint_id','round_number',
  'guidance_goal','expected_response','evaluation_status','evaluation_reason','evaluated_at'))
 OR (object_id=OBJECT_ID('dbo.transcripts') AND name='relevance_status');

SELECT name, is_unique, filter_definition FROM sys.indexes
WHERE object_id=OBJECT_ID('dbo.hint_logs') AND name IN ('uq_hint_active','uq_hint_parent');
SELECT name FROM sys.foreign_keys WHERE name='FK_hint_parent';
~~~

预期依次返回 12 行、2 行和 1 行。核对旧记录行数，重复执行脚本验证幂等性，再用两个会话验证同键占位与并发发送。旧流程的历史记录不应被过滤唯一索引阻止。

### 回退

先停止新版写入、备份增量并核对未完成占位。优先回退应用、保留兼容列。确需恢复原结构时，在测试库演练备份恢复并核对迁移后新增数据。若单独撤销新增结构，须先移除 uq_hint_active、uq_hint_parent、FK_hint_parent 及 DF_hint_round，再移除新增列。删列会丢失审核和评估数据。

## 4. 验证记录与待办

- 上次 Windows 会话中，新增 8 项测试通过，覆盖独立审核、权限、编辑、过期边界、并发占位和发送、失败、两轮关联、认知与窗口读写。
- 原有 24 项 Hint 测试在隔离声纹依赖的 FastAPI 路由环境通过。测试使用合成数据、SQLite 和模拟 WebSocket。
- 补充分词依赖后，GCA 回归 578 项通过，另有 43 项子测试通过。
- SQL Server 实库迁移、完整服务启动、真实 WebSocket 联调及上游主流程接入尚未验证。目标 PR 为 feature/gca-hint-backend → feat/gca，保留审核状态。
