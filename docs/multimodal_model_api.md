# GCA 公共模型 API

情感、认知、行为及 Hint 模块可分别使用 `ModelConfig` 创建客户端。客户端通过兼容 OpenAI 的 Chat Completions 请求发送提示词及可选图片，将模型返回的 JSON 对象解析为 Python 字典。客户端无统一业务协议依赖，各模块校验业务证据，由统一入口规范化输出。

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

## 百炼北京工作空间与实测入口

从服务商导出的配置中读取 openAiCompatible 作为 GCA_MODEL_BASE_URL，形如 `https://<workspace>.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`。使用同一空间的 apiKey，仅在当前进程设置 GCA_MODEL_API_KEY。不要把密钥作为命令参数、写入代码或打印 CSV。客户端读取的是环境变量名称。SDK 负责 Bearer 认证并拼接请求路径。

| 变量 | 验证值 |
| --- | --- |
| GCA_EMOTIONAL_MODEL | qwen3.8-omni-flash |
| GCA_BEHAVIORAL_MODEL | qwen3.8-omni-flash |
| GCA_COGNITIVE_MODEL | qwen3.8-flash |

普通客户端默认 max_images 为 0。传图时显式设置上限，将授权的 JPEG 或 PNG 字节编码为匹配格式的 data URL。下例沿用文首导入。

```python
from base64 import b64encode
from pathlib import Path

vision = ModelClient(
    ModelConfig(
        model=os.environ["GCA_BEHAVIORAL_MODEL"],
        base_url=os.environ["GCA_MODEL_BASE_URL"],
        api_key_env="GCA_MODEL_API_KEY",
        max_images=5,
        timeout=60,
        max_retries=0,
    )
)
image = "data:image/jpeg;base64," + b64encode(Path("approved.jpg").read_bytes()).decode("ascii")
result = vision.complete_json(
    "仅返回包含 actions 数组的 JSON 对象。",
    "描述可见动作。",
    images=[image],
    required_fields=("actions",),
)
```

### 显式运行真实验证

在项目根目录使用 `python -m tools.validate_multimodal --live <授权清单路径>`。每次最多三个请求，默认不重试，只打印模型、耗时、状态和证据数。仅公开材料人工复核时可附加 `--inspect-public`，禁止用于课堂数据。常规 pytest 不触发调用。本地单测及 CI 均无需真实密钥。

清单是本地 UTF-8 JSON 对象。target 是匿名目标，context 为可选视觉背景，discussion_context 为可选讨论语境。frames 按时序提供 path（相对清单的图片路径）和 time（帧时间字符串）。turns 按时序提供 speaker（已核实的匿名发言者）、text（完整原文）和 seconds（相对秒数）。仅填写已核验的归属，脚本不会识别身份。可省略其中一种模态。跨来源样本的 target 仅用于接口路由，禁止用于人物关联分析。脚本限定北京业务空间，校验状态、协议及证据适配，失败返回非零退出码。参见[验证记录](multimodal_real_api_validation.md)。
