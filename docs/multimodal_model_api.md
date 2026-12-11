# GCA 公共模型 API

情感、认知、行为及 Hint 模块可分别使用 `ModelConfig` 创建客户端。客户端通过兼容 OpenAI 的 Chat Completions 请求发送提示词及可选图片，将模型返回的 JSON 对象解析为 Python 字典。客户端无统一业务协议依赖，各模块可先约定各自的请求与响应字段，待统一协议确定后在调用方转换。

```python
import os

from gca_engine.engagement.multimodal.client import ModelClient, ModelConfig, ModelError

client = ModelClient(
    ModelConfig(
        model=os.environ["GCA_COGNITIVE_MODEL"],
        base_url=os.environ["GCA_MODEL_BASE_URL"],
        api_key_env="GCA_MODEL_API_KEY",
        timeout=30,
        max_retries=2,
        max_tokens=512,
    )
)

try:
    result = client.complete_json(
        system="请分析发言中的观点和论据，仅返回含 claims 数组的 JSON 对象。",
        text="学生甲：我认为应该先核对实验数据，因为两个样本的测量条件不同。",
        required_fields=("claims",),
    )
except ModelError as exc:
    # 按调用模块自己的错误策略处理。exc.code 是固定错误码。
    print(exc.code)
else:
    claims = result["claims"]  # 调用方仍需校验列表及元素类型
```

- `base_url` 填供应商兼容 API 的基地址，如包含 `/v1` 的地址。SDK 追加 `/chat/completions`。模型 ID 和端点按对应供应商配置填写。
- `api_key_env` 填环境变量名。注入 `sdk` 时使用调用方提供的 SDK 和凭据，由调用方关闭 SDK。
- 情感模块请使用支持视觉输入的模型，将 `max_images` 设为经供应商验证的上限，并传 `images=(image_data_url,)`。支持 `data:image/jpeg;base64,...` 和 `data:image/png;base64,...`。多张图片按传入顺序发送。输入需由调用方编码和校验。
- 认知模块通常使用纯文本，`max_images` 默认值为 0。 `timeout` 为 SDK 请求超时，单位为秒。 `max_retries` 范围为 0 到 3。 `max_tokens` 和 `temperature` 为可选参数，按模型支持情况设置。
- `complete_json` 是同步接口。`required_fields` 检查顶层字段是否存在，字段类型、业务状态和证据结构由调用模块校验。模型可以返回原始 JSON 对象或包在 Markdown 代码围栏里的 JSON 对象。

| 情况 | `ModelError.code` |
| --- | --- |
| 配置、提示词或图片有误 | `invalid_config`、`invalid_input`、`missing_api_key`、`unsupported_images`、`invalid_image` |
| 请求失败 | `timeout`、`connection_error`、`rate_limited`、`server_error`、`request_rejected` |
| 响应不可用 | `invalid_response`、`empty_output`、`refused`、`truncated_output`、`invalid_json`、`invalid_output` |

独立测试使用 `httpx.MockTransport` 模拟 SDK 请求，不需要实际模型端点或密钥。

```bash
python -m pytest tests_safe/gca/multimodal/test_client.py -q
python -m ruff check gca_engine/engagement/multimodal tests_safe/gca/multimodal
```
