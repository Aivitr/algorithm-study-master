# 多模态 Hint 生成与认知追问（成员二）

以分工 §2.2、正式设计 §3、§6、§8 为准。HintContext、HintEvaluation 和扩展后的 HintCandidate 已正式交付（HintContext 含 discussion_topic / stage）。测试用例中的对象仅用于验证，不定义公共字段。

## 生成

build_hint_prompt(candidate, ctx) 返回 system、user。generate_hint(candidate, ctx) 使用公共 ModelClient，默认 qwen3.8-flash、temperature=0、max_images=0。连接配置沿用 [模型调用说明](multimodal_model_api.md)。提示版本见 prompts/hint.py 的 PROMPT_VERSION，由主流程另存。只有通过 HintOutput 校验的 generated 可进入待审，no_hint 不发送。ModelError 保留客户端错误码，缺少依据报 insufficient_evidence，非法输入或输出报 invalid_input 或 invalid_output。如何持久化由主流程与存储层对接。

| 场景 | 给学生的单个任务 | 候选中的补充信息 |
| --- | --- | --- |
| discussion_stall | 从最后一个未解决问题重新切入 | 沉默秒数 |
| low_participation | 就同伴的一个观点补充观察，不预设本人已发言 | 匿名目标、本人及同伴发言量 |
| off_topic | 将刚出现的内容联系到讨论主题 | 已确认有效的相关度分数 |
| no_interaction | 直接回应另一位成员的一个问题或观点 | 回应度、阈值、发言人数（有则提供） |
| cognitive_deepening | 从本人原话中选一个判断，请其给出理由或例子 | 按本人发言 ID 关联的标签、轮次，追问时附实际提示和评估结果 |

严格使用已有十个顶层字段。discussion_context 是序列化的字符串，包含最近至多十条学生发言和场景材料。三维结果按正式设计使用数组，个人只取本人，每人每维度最多一份，缺失传空数组。只裁剪现有 GCA 数值。低参与原因内的身份在模型侧使用别名，核对返回原因后恢复后端原值。学生端只展示审核后的引导语，不展示原因和证据。

上游须提供本轮、当前证据窗口内的可信数据，并过滤教师及自由文本中的个人信息。生成侧会再次核对可用的会议、轮次、角色和已知姓名信息。仅凭无角色标记的文本无法识别教师或所有姓名。一个任务、事实对应和语气由模板约束，仍需审核。

三维证据优先使用 with_multimodal_evidence 挂载的 candidate.evidence.multimodal。六字段结果不包含会议 ID，挂载方须先核实会议和窗口。未挂载时才读 ctx.dimension_results。两条路径均校验本人归属、结果协议和有效证据。开场无学生发言时沿用原行为，不仅凭主题生成，是否支持开场提示待确认。

## 暂定评估方案（待团队确认）

内部函数 _assess_responses 必须显式传入 ModelClient。调度器已通过 hint_generator.build_hint_client() 每轮构建并注入客户端，未配置 GCA_MODEL_BASE_URL 时生成标 failed、评估继续等待，配置就绪后模型链路自动接通。暂按 HintLog.text 存放教师确认或编辑后的实际正文，不读取 original_text 草稿。独立评估 Prompt 对照实际问题、可选的 guidance_goal 和 expected_response，结合三条匿名发言原文判断。标签只作辅助。

模型给出简短理由、发言序号和原文片段。程序核验引用后映射回发言 ID，区分完整三条窗口和实际引用的子集。证据含混或缺正文时保留待判定，模型异常或引用不合法时抛出 ModelError，不触发追问。未满三条默认继续等待，只有调用方显式结束收集（final=True）才判 insufficient。

只对实际发送的个人认知提示收集证据。发送时间须先与发言起始时间统一时间轴。按本人的发言 ID 去重，冲突记录舍弃，按发言起始时间稳定排序，取严格晚于发送的前三条有效发言。未分析的发言不能用第四条替代。

| 状态 | 依据 | 首轮动作 |
| --- | --- | --- |
| resolved | 已充分满足实际引导要求 | end，不再鼓励或追问 |
| partial | 部分满足 | deepen，追问尚未解释的关系 |
| unresolved | 原文明确但未回应具体要求 | retry_easier，降为一个具体例子 |
| insufficient | 有效发言不足三条 | stop，不追加 |
| not_required | 已判定无需评估 | end |

只有首轮 partial 或 unresolved 且三条证据齐全才准备第二轮，parent_hint_id 指向首轮实际记录。第二轮重新从发送之后取证，结束后不产生第三轮。三条齐全但尚无改善判定时只保留证据，不编造档位。

## 离线验证

运行 `python -m pytest -q tests_safe/gca/multimodal/test_hint_prompt.py -k mock_pipeline`。假客户端覆盖首轮生成、模拟教师编辑发送、三条回应、评估、直接结束或两种追问、二轮重新取证及结束。二轮候选如携带证据 ID，须与首轮评估的三条发言一致。测试仅验证流程与协议，模型实际判定质量仍需用团队认可的样例验证。

## 联调前确认

- 岳柔提供正式上下文、评估对象、候选扩展与五场景样例，确认教师排除、本轮边界、逐句认知归属、目标身份、有效发言口径和第二轮窗口及去重键。
- 与陈虹宇确认实际发送时间如何换算为发言时间轴，如何读取教师编辑后的正文、首轮评估和证据，谁保存失败码与提示版本。
- 三方确认 guidance_goal 和 expected_response 的来源及教师编辑后的更新方式、三档改善标准、无需评估条件，以及不足三条何时最终落库。字段不加入 HintOutput。
- 确认后再接 evaluate_hint_effect 和 build_followup_candidate 的正式返回类型，联测生成、审核、发送、评估、二轮及持久化。
