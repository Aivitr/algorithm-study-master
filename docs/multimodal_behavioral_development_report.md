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

## 首轮测试记录

| 检查 | 实际结果 |
| --- | --- |
| `python -m pytest tests_safe/gca/multimodal -q` | 34 通过，覆盖 Mock 模型、HTTP 失败、证据校验、三维隔离和 Hint 证据适配。 |
| `python -m pytest tests_safe/gca -q` | 369 通过，含原有 335 项及新增 34 项，4 条既有警告。 |
| `python -m ruff check gca_engine/engagement/multimodal tests_safe/gca/multimodal` | 通过。 |
| `python -m pytest tests_safe/test_hint_candidate_service.py -q` | 缺少 FastAPI，收集阶段中断。原工作区复测同样失败。 |
| `python -m pytest tests_safe/test_engagement_api.py tests_safe/test_engagement_service.py tests_safe/test_hint_endpoints.py tests_safe/test_hint_scheduler.py -q` | 1 通过，30 项因缺少 FastAPI 在测试初始化时报错。 |

当前能看到三个已解压的候选素材目录。当前会话未确认真实课堂样本外发授权，且环境未发现 DashScope 密钥。真实请求、识别质量人工核验及端到端联调均未执行。上线接入依赖组员协议与模块、窗口和帧时间对齐、Hint 维度映射。待 GitHub 可访问后核实两位组员 PR，并审阅协议、原文或视觉证据、异常用例与现有 GCA 兼容性。

## 后续交付复查

### GitHub 与认证

- 在隔离工作副本核对了唯一远端及个人分支。以本地缓存的 `origin/feat/gca`（`4d6b4ac`）为准，功能提交 `ca512a0` 领先 1 个提交，落后 0 个提交。这个比较仅反映缓存快照。
- `git ls-remote` 和 `curl.exe` 均在 `getaddrinfo()` 阶段失败。Windows DNS 查询返回拒绝访问，GitHub CLI 对 `api.github.com` 的查询返回 `no such host`。当前执行环境无法完成网络与认证握手。CLI 检测到本机保存的账号，但其认证检查同时遭遇 DNS 失败，无法确认令牌是否有效。
- 远程基线、远程同名分支及 PR 状态无法刷新。本轮未同步、未推送、未创建 PR，保留原功能提交。

### 接口核对

本地已有历史统计分支 `origin/feature/gca-engagement-emotional`（`661e98f`）和 `origin/feature/gca-engagement-cognitive`（`15c74f2`），两个提交均已包含在缓存版 `origin/feat/gca`。本地远程跟踪引用中未发现本阶段的情感或认知多模态分支，线上分支和 PR 存在性仍待核实。

| 项目 | 历史统计接口 | 本阶段多模态待对齐项 |
| --- | --- | --- |
| 情感 | `analyze_emotional(records, meeting_id, *, duration_seconds=None)` 读取 `EmotionRecord` | 待核对视觉输入、学生和帧时间归属，以及情感证据结构 |
| 认知 | `analyze_cognitive(meeting_id, utterances, quality, gca_result=None)` 读取发言和评分记录 | 待核对原文证据、speaker 与 student ID 映射、讨论相对秒 |
| 结果 | 两者返回课堂级 `EngagementDimensionResult`，含 `student_metrics`、`group_metrics` 和 `timeline`，状态为 `ok`、`insufficient`、`unavailable` | 当前多模态编排接收学生级字典，要求 `student_id`、带时区 `timestamp`、`analysis`、`evidence`，状态为 `success`、`no_input`、`error`。历史统计结果无法直接传入。待多模态协议确认后再对齐。 |

### 依赖与复测

项目依赖已经声明 FastAPI，锁文件版本为 `0.163.1`，项目要求 Python 3.12。隔离的 Python 3.12 环境向配置的包镜像安装锁定版本时，连接被执行环境拒绝（Windows 套接字错误 10013）。本地可复用 FastAPI 0.162.0 来自 Python 3.13 环境，仅用于离线诊断，无法替代锁定环境验收。

在独立 Python 3.13 虚拟环境中使用本机现有 FastAPI 0.162.0 及配套依赖，使用仅用于测试的本地占位凭据，复测结果如下。

| 检查 | 最终结果 |
| --- | --- |
| `python -m pytest tests_safe/test_engagement_service.py tests_safe/test_hint_candidate_service.py tests_safe/test_hint_scheduler.py --tb=short -q` | 10 项通过，8 条警告 |
| 同批加入 `tests_safe/test_engagement_api.py` 和 `tests_safe/test_hint_endpoints.py` | 测试夹具创建 Starlette TestClient 时挂起。20 秒堆栈表明 Windows asyncio 的 `_fallback_socketpair` 卡在 `accept`，随后中断。25 项 HTTP 用例未到达接口断言 |
| 锁定 Python 3.12 / FastAPI 0.163.1 环境的应用层复测 | 镜像连接被拒，未执行 |

`python -m pytest tests_safe/gca -q` 本轮复测 369 通过，含 34 项多模态专项测试，4 条既有警告。多模态代码和测试通过 Ruff 检查。真实模型调用、课堂样本人工核验、三维与 Hint 端到端联调仍未执行。

## 2026-12-13 同步与接口适配轮次

### 远端与 PR 核实

- `origin/feat/gca` 已含 PR #114（公共模型 API），本分支已合并同步（`a7c6dbe`），
  唯一冲突为 `test_client.py` add/add，采用上游最终版（其测试为超集）。
- 岳柔 PR #116（情感）：代码与测试完整，本地 67 项多模态测试通过；
  CI quality 失败，原因为 2 个可自动修复的 ruff 错误
  （`prompts/emotional.py` F541 多余 f 前缀、`tools/run_emotional_samples.py`
  F401 未使用 import），已作为 review 意见反馈。
- 葛艾蓝 PR #117（认知 + 统一协议）：CI 全绿，本地 163 项多模态测试通过；
  分支与 feat/gca 零落后、干净合并。协议 envelope 六字段与本模块一致。
- 两个成员分支经 `git merge-tree` 验证均可无冲突合并入 feat/gca。

### 编排入口适配

- `analyzer.py` 新增适配：维度结果支持 dataclass 形态（`to_dict()` 转换，兼容
  认知模块的 `MultimodalResult`）；维度调用异常除 `ModelError` 外新增
  `ValueError` 族处理，按异常类名沿 MRO 识别 `*NoInput` 映射为
  `no_input`，其余映射为 `error`，不吞未知异常。
- `test_integration.py` 新增 3 项用例覆盖 dataclass 转换、no_input 映射与
  一般 ValueError 映射。

### 依赖声明

- `pyproject.toml` 增加 `pillow` 直接依赖并重生成 `uv.lock`
  （pillow 此前仅作为 imageio 的传递依赖存在）；CI 的
  `uv sync --only-group lint --no-install-project --frozen` 本地验证通过。

### 测试记录（本轮）

| 检查 | 结果 |
| --- | --- |
| `pytest tests_safe/gca/multimodal -q` | 43 通过（client 22 + 行为 11 + 集成 10） |
| `pytest tests_safe/gca -q` | 378 通过，4 条既有警告 |
| `ruff check .` / `ruff format --check .` | 通过 |
| `mypy gca_engine/engagement/multimodal/` | 通过 |

真实模型调用与课堂样本人工核验仍受密钥与样本授权限制，未执行。
