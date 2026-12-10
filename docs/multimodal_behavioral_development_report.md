# GCA 多模态行为开发记录

## 功能与接入

- `client.py` 提供 `ModelConfig`、`ModelClient.complete_json` 和 `ModelError`。分别为情感、行为、认知、Hint 创建不同配置。支持文本、JPEG/PNG 图文及多帧输入。SDK 使用有上限的瞬时故障重试，客户端校验拒绝、截断、空输出、JSON 和必填字段。
- `behavioral.py` 接收按时间排序的 `Frame(content, timestamp)`。调用方负责把已提取或已保存的图像字节交给模块，并提供源帧时间。模块校验图片、帧编号和时间，只有同类证据覆盖至少两个时间点才接受行为变化字段。目标学生必须由调用方绑定到输入画面。
- `analyzer.py` 收集三维结果。调用方按同一个学生、小组和带时区的分析时间绑定各维度函数。区域性时间和相对秒的统一映射待接口联调。已知模型失败在维度内处理。
- `hint_context.py` 给已有 Hint 候选补充当前窗口的相关证据。调用方按触发原因选择维度，按会议和目标学生筛选，失败及无证据的输出不进入 Hint。接入点位于候选触发及去重之后、生成建议之前。调度、审核、发送与反馈仍走现有服务。

## 配置示例

提前在运行环境设置 `DASHSCOPE_API_KEY`，并把已确认的区域兼容接口地址和行为模型 ID 分别作为 `GCA_BEHAVIORAL_BASE_URL` 与 `GCA_BEHAVIORAL_MODEL` 提供给调用者。示例中的 `max_images=3` 是应用配置示例，应按最终选型和窗口策略确认。

```python
from datetime import datetime, timezone
from os import environ

from gca_engine.engagement.multimodal.behavioral import Frame, analyze_behavioral
from gca_engine.engagement.multimodal.client import ModelClient, ModelConfig

client = ModelClient(
    ModelConfig(
        model=environ["GCA_BEHAVIORAL_MODEL"],
        base_url=environ["GCA_BEHAVIORAL_BASE_URL"],
        api_key_env="DASHSCOPE_API_KEY",
        max_images=3,
    )
)
# authorized_jpeg 是现有视觉链路已经提取、授权使用的图像字节。
output = analyze_behavioral(
    client,
    student_id="student_01",
    timestamp=datetime.now(timezone.utc),
    frames=[Frame(authorized_jpeg, "00:00:05")],
)
```

结果包含 `dimension`、`student_id`、`timestamp`、`status`、`analysis` 和 `evidence`。状态为 `success`、`no_input` 或 `error`。不可观察字段为 `null`，证据指向原始帧编号及源时间。模型输出通过格式和定位校验，证据内容与画面是否一致仍需人工核对。

阿里云官方资料列出 `qwen3.8-omni-flash`（支持 Chat Completions 图像输入）及 `qwen3.8-flash`。正式项目配置等选型负责人确认后接入。

- [Qwen3.8 Omni Flash](https://www.alibabacloud.com/help/en/model-studio/qwen3-8-omni-flash)
- [Model Studio 支持模型](https://www.alibabacloud.com/help/en/model-studio/deep-thinking.md)

## 测试与剩余事项

| 检查 | 实际结果 |
| --- | --- |
| `python -m pytest tests_safe/gca/multimodal -q` | 34 通过，覆盖 Mock 模型、HTTP 失败、证据校验、三维隔离和 Hint 证据适配。 |
| `python -m pytest tests_safe/gca -q` | 369 通过，含原有 335 项及新增 34 项，4 条既有警告。 |
| `python -m ruff check gca_engine/engagement/multimodal tests_safe/gca/multimodal` | 通过。 |
| `python -m pytest tests_safe/test_hint_candidate_service.py -q` | 缺少 FastAPI，收集阶段中断。原工作区复测同样失败。 |
| `python -m pytest tests_safe/test_engagement_api.py tests_safe/test_engagement_service.py tests_safe/test_hint_endpoints.py tests_safe/test_hint_scheduler.py -q` | 1 通过，30 项因缺少 FastAPI 在测试初始化时报错。 |

当前能看到三个已解压的候选素材目录。当前会话未确认真实课堂样本外发授权，且环境未发现 DashScope 密钥。真实请求、识别质量人工核验及端到端联调均未执行。上线接入依赖组员协议与模块、窗口和帧时间对齐、Hint 维度映射。待 GitHub 可访问后核实两位组员 PR，并审阅协议、原文或视觉证据、异常用例与现有 GCA 兼容性。
