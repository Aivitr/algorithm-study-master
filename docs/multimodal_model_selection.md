# 多模态模型选型说明

**负责人**：岳柔
**对应任务**：任务文档 §2.2 任务 1「模型选型」
**日期**：2026-12-12

---

## 1. 选型结论

| 用途 | 模型 | 输入 | 输出 | 是否需要图像 |
|---|---|---|---|---|
| 情感分析 | `qwen3.8-omni-flash` | 3～5 帧画面 + 文本提示 | JSON（九类标签 + 描述 + 证据） | ✅ 需要 |
| 行为分析 | `qwen3.8-omni-flash` | 同上 | JSON（四类行为 + 证据） | ✅ 需要 |
| 认知分析 | `qwen3.8-flash` | ASR 转写文本 + speaker 信息 | JSON（六类认知 + 证据） | ❌ 不需要 |
| Hint 生成 | `qwen3.8-flash` | GCA 指标 + 三维结果 + 讨论上下文 | JSON（建议 + 证据 + 优先级） | ❌ 不需要 |

**按任务文档执行**：情感与行为用视觉模型 `qwen3.8-omni-flash`，
认知与 Hint 用文本模型 `qwen3.8-flash`。

## 2. 视觉模型实测对比

`qwen3.8-omni-flash` 与 `qwen3.8-flash` 在百炼平台**均可用且均支持图像输入**，
用同一批真实课堂样本（6 名学生 × 4 帧）对比：

| 指标 | `qwen3.8-omni-flash` | `qwen3.8-flash` |
|---|---|---|
| 调用成功 | 6/6 | 6/6 |
| 标签结论 | enjoyment ×2、neutral ×4 | enjoyment ×2、neutral ×4 |
| 有证据比例 | 100% | 100% |
| **平均证据条数** | **3.3 条/组** | 2.3 条/组 |
| 累计 tokens（6 组） | 16,207 | 17,786 |
| 单组耗时 | 7.2 – 16.2 秒 | 5.5 – 13.7 秒 |

**选择 `qwen3.8-omni-flash` 的理由**：

1. 与任务文档指定一致，无需报备偏离；
2. 证据密度高出约 40%，帧级描述更细（能识别"相机禁用图标""头发遮眼"这类细节），
   更符合"证据可复核"的要求；
3. 单次 token 消耗与延迟在同一量级，没有明显额外成本。

**`qwen3.8-flash` 作为备选**：若 `omni` 出现额度紧张或服务波动，
把环境变量 `GCA_EMOTIONAL_MODEL` 改成 `qwen3.8-flash` 即可切换，**不需要改代码**。

## 3. 输入能力与限制

| 项 | 值与说明 |
|---|---|
| 图像格式 | 仅 `data:image/jpeg;base64` / `data:image/png;base64`（公共封装只接受这两种） |
| 单次图片数 | 由 `ModelConfig.max_images` 控制；情感维度默认 6，实测 4～5 帧效果良好 |
| 上下文窗口 | 1M（模型页标注），实际单次请求远未触及 |
| 单帧建议 | 640×480 采集帧可直接使用；超过 4MB 的原始图建议先缩放 |
| 温度 | 固定 `0.0`，保证同类输入结果稳定、可复现 |

## 4. 调用方式

统一走公共封装（`gca_engine/engagement/multimodal/client.py`，PR #114）：

```python
from gca_engine.engagement.multimodal.client import ModelClient, ModelConfig, ModelError

client = ModelClient(
    ModelConfig(
        model=os.environ["GCA_EMOTIONAL_MODEL"],
        base_url=os.environ["GCA_MODEL_BASE_URL"],
        api_key_env="GCA_MODEL_API_KEY",  # 环境变量名，不是 Key 本身
        max_images=6,  # 视觉任务必须显式设置，默认 0
        timeout=60,
        max_retries=2,
    )
)

result = client.complete_json(
    system_prompt,
    user_prompt,
    images=("data:image/jpeg;base64,...",),
    required_fields=("emotion_label", "description", "evidence"),
)
```

要点：

- `complete_json(system, text, ...)` 前两个参数**是位置参数**；
- 返回**已解析的 dict**，但业务字段类型仍需调用方自行校验；
- 失败抛 `ModelError`，`exc.code` 为固定错误码：
  `invalid_config` / `invalid_input` / `missing_api_key` / `unsupported_images` /
  `invalid_image` / `timeout` / `connection_error` / `rate_limited` /
  `server_error` / `request_rejected` / `invalid_response` / `empty_output` /
  `refused` / `truncated_output` / `invalid_json` / `invalid_output`。

情感维度的实现见 `gca_engine/engagement/multimodal/emotional.py`，
Prompt 与九类词表见 `gca_engine/engagement/multimodal/prompts/emotional.py`。

## 5. API 配置要求

### 5.1 必需项

| 配置 | 说明 |
|---|---|
| `base_url` | 百炼**业务空间专属域名** + `/compatible-mode/v1`，形如 `https://<业务空间>.maas.aliyuncs.com/compatible-mode/v1` |
| `API Key` | 百炼控制台「API-KEY 管理」创建，`sk-` 开头，**按人分开建**便于额度对账 |
| 模型名 | 情感/行为：`qwen3.8-omni-flash`；认知/Hint：`qwen3.8-flash` |
| 业务空间 | 华北2（北京），共享一个业务空间与免费额度 |

### 5.2 两个容易踩的坑

1. **不要用 `dashscope.aliyuncs.com`**。控制台明确提示：DashScope 域名
   将于 **2026-09-30** 起进入维护状态、不再支持新特性，新业务应使用
   业务空间专属域名。
2. **Key 只放 `.env`（已被 `.gitignore` 忽略）**，不得写入代码或提交仓库
   （任务文档 §2.3 注意 6）。截图、聊天记录、桌面 txt 都不算安全存放。

### 5.3 额度与成本

模型页标价：输入 ¥0.8 / 百万 tokens，输出 ¥2.7 / 百万 tokens；新账号有免费额度。

实测成本参考（情感维度，4 帧一组，6 组样本）：

- `qwen3.8-omni-flash`：**约 2,500～3,000 tokens / 组**，6 组合计 16,207
- `qwen3.8-flash`：约 2,200～2,700 tokens / 组，6 组合计 17,786

即 1M 免费额度约可跑 **350～400 组**左右，足够完成小规模验证与演示。
大规模回归需另行评估额度或接入团队网关。

## 6. 选型未覆盖的部分

- **未做跨模型横向对比**：本轮目标是打通链路与验证协议，未执行
  A/B 或多模型精度对比；若需要，建议固定 30～50 组标注样本再评估。
- **未验证视频直接输入**：当前链路是"客户端抽帧 → 多帧图片输入"，
  未使用模型的原生视频接口。这与现有系统的 FFmpeg/OpenCV 抽帧链路一致，
  且便于按帧索引证据。
