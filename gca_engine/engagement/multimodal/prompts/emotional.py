"""情感维度的 Prompt 与模型调用配置（负责人：岳柔）。

本模块只负责"给模型看什么""从哪儿读配置"，不含调用与解析逻辑：
调用和解析都在 ``multimodal/emotional.py``。

设计约束（来自任务文档 2.2）：

- 九类情绪标签是**枚举**，模型不得自创标签。
- 每条结论必须给出**可观察依据**，不得由表情反推学习态度、投入程度、
  性格或心理健康状态——这是"不出现无依据的推断"的落地点。
- 没有明显情绪表现时输出 ``neutral`` 且可以不提供证据；但只要标签不是
  ``neutral``，就必须至少有一条证据。

和公共封装的分工
----------------
模型调用统一走 ``multimodal/client.py``（陈虹宇，PR #114），本模块只提供
Prompt、九类词表，以及一个把环境变量读成 ``ModelConfig`` 的工厂函数。
**环境变量名由调用方传入**，不在本文件硬编码：本包不该替部署者决定键名，
硬编码会让 ``tests_safe/test_env_docs.py`` 的"代码读了但模板没列"检查失败。

维度名注意：任务文档 2.2 的字段表写"固定为 emotional"，而 3.3 的 Hint 输入
示例里写成了 ``"emotion"``。本模块按 2.2 使用 ``emotional``，与
``gca_engine.engagement.protocols.DIMENSIONS`` 及第二阶段模块命名一致。
若统一协议最终定为 ``emotion``，只改 ``EMOTION_DIMENSION`` 一处。
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:  # 只用于类型标注；避免在未装 openai 的环境里无法导入本模块
    from gca_engine.engagement.multimodal.client import ModelConfig

EMOTION_DIMENSION = "emotional"

#: 任务文档 2.2 规定的九类情绪，顺序与文档一致。模型输出必须落在其中。
EMOTION_LABELS: Final[tuple[str, ...]] = (
    "interest",
    "enjoyment",
    "confusion",
    "frustration",
    "boredom",
    "anxiety",
    "sadness",
    "anger",
    "neutral",
)

#: 中文名，仅用于 Prompt 说明与后续展示，不参与解析。
EMOTION_LABELS_ZH: Final[dict[str, str]] = {
    "interest": "兴趣/好奇",
    "enjoyment": "愉悦",
    "confusion": "困惑",
    "frustration": "挫折",
    "boredom": "无聊",
    "anxiety": "焦虑/紧张",
    "sadness": "悲伤/失落",
    "anger": "愤怒",
    "neutral": "中性",
}

#: 模型常见的中文、近义、旧词表输出到规范标签的映射。
#: 只做"同义收敛"，不做语义改写：把 frustration 归到 sadness 之类的有损映射
#: 放在 ``emotional.to_legacy_label()`` 里，不放在这里。
LABEL_ALIASES: Final[dict[str, str]] = {
    # interest
    "兴趣": "interest",
    "好奇": "interest",
    "专注": "interest",
    "curious": "interest",
    "curiosity": "interest",
    "engaged": "interest",
    "attention": "interest",
    "attentive": "interest",
    # enjoyment
    "愉悦": "enjoyment",
    "开心": "enjoyment",
    "高兴": "enjoyment",
    "愉快": "enjoyment",
    "满意": "enjoyment",
    "happy": "enjoyment",
    "joy": "enjoyment",
    "joyful": "enjoyment",
    "pleased": "enjoyment",
    "enjoy": "enjoyment",
    "delight": "enjoyment",
    "smile": "enjoyment",
    "smiling": "enjoyment",
    "positive": "enjoyment",
    # confusion
    "困惑": "confusion",
    "疑惑": "confusion",
    "迷惑": "confusion",
    "confused": "confusion",
    "uncertain": "confusion",
    "puzzled": "confusion",
    # frustration
    "挫折": "frustration",
    "挫败": "frustration",
    "受挫": "frustration",
    "沮丧": "frustration",
    "卡住": "frustration",
    "frustrated": "frustration",
    "stuck": "frustration",
    "defeated": "frustration",
    "discouraged": "frustration",
    # boredom
    "无聊": "boredom",
    "厌倦": "boredom",
    "走神": "boredom",
    "bored": "boredom",
    "disengaged": "boredom",
    "daydreaming": "boredom",
    # anxiety
    "焦虑": "anxiety",
    "紧张": "anxiety",
    "担忧": "anxiety",
    "不安": "anxiety",
    "anxious": "anxiety",
    "nervous": "anxiety",
    "worried": "anxiety",
    "tense": "anxiety",
    # sadness
    "悲伤": "sadness",
    "失落": "sadness",
    "难过": "sadness",
    "低落": "sadness",
    "sad": "sadness",
    "unhappy": "sadness",
    "down": "sadness",
    "disappointed": "sadness",
    # anger
    "愤怒": "anger",
    "生气": "anger",
    "恼火": "anger",
    "angry": "anger",
    "mad": "anger",
    "annoyed": "anger",
    "irritated": "anger",
    # neutral
    "中性": "neutral",
    "平静": "neutral",
    "平和": "neutral",
    "无明显情绪": "neutral",
    "无表情": "neutral",
    "calm": "neutral",
    "flat": "neutral",
    "none": "neutral",
}

#: 一次分析最多保留的证据条数。证据是给人看的，太多会淹没重点。
MAX_EVIDENCE = 5

#: 一次分析默认送给模型的帧数上限。
#: 公共封装要求 ``max_images`` 设为"经供应商验证的上限"，真正的硬上限由
#: ``ModelConfig.max_images`` 决定；这里是抽帧默认值，两者都会被尊重。
MAX_FRAMES = 6

#: 模型必须返回的字段，交给 ``complete_json`` 做顶层校验。
OUTPUT_FIELDS: Final[tuple[str, ...]] = ("emotion_label", "description", "evidence")


SYSTEM_PROMPT = f"""你是一名课堂小组讨论的观察记录员，只负责描述"画面中能直接观察到什么"。

你的输入是一名学生在一段连续视频切片中的若干帧画面（按时间顺序给出）。

请完成两件事：
1. 从下面九类情绪中选出**最符合该学生当前整体表现**的一类；
2. 用一两句话描述你在画面中实际看到的表情或姿态线索。

九类情绪（必须使用英文标签，不得自创）：
- interest    兴趣/好奇：对讨论内容表现出兴趣、好奇或专注
- enjoyment   愉悦：在讨论、交流或完成任务时表现出愉快
- confusion   困惑：对讨论内容、问题或其他成员的观点表现出困惑
- frustration 挫折：在讨论受阻、观点冲突或任务困难时表现出挫败
- boredom     无聊：出现可能与缺乏兴趣或活动单调有关的松懈表现
- anxiety     焦虑/紧张：面对任务、表达观点或讨论压力时表现出紧张
- sadness     悲伤/失落：出现低落、失望等表现
- anger       愤怒：出现明显不满、愤怒等表现
- neutral     中性：没有明显的情绪表现

严格规则（违反其中任何一条，这次输出都视为无效）：
1. 只依据画面里**直接可见**的信息判断：面部表情、目光方向、姿态、动作。
2. **禁止**推断以下内容：学生的学习态度、投入程度、能力水平、性格、
   心理或健康状态、对课程的评价。看到表情不等于知道他在想什么。
3. **禁止**描述画面中不存在的人或物，**禁止**编造学生说的话。
4. 证据必须是可被第二个人从画面中复核的具体描述，
   例如"眉头收紧、视线停留在桌面"、"嘴角上扬、身体前倾"；
   不要写"看起来很焦虑"这类不可复核的结论。
5. 若学生未出现在画面中、画面过暗或完全遮挡，输出 neutral，
   并在 description 中说明是"无法观察到"，不要猜测。
6. **无论标签是什么，至少给出一条证据。** 标签为 neutral 时，证据要说明
   "看到了什么"（例如"面部平静、无表情变化"），或说明"为何无法观察"
   （例如"画面为黑屏"）。只有这样才能让每条结论被第二个人复核。
7. 每条证据必须以**帧序号**开头，格式为"第 N 帧：……"，N 从 1 开始，
   与输入画面的先后顺序一致。这样人工复核时能直接定位到具体画面。
8. 若**超过半数**的画面无法观察到学生（黑屏、离开座位、严重遮挡），
   一律输出 neutral，并在 description 中说明"多数画面无法观察到"，
   不要只挑某一帧的可疑表情下结论。
9. 生理性状态不能直接等同于情绪类别：闭眼、打哈欠、趴伏、揉眼、伸懒腰
   等首先提示**困倦或疲劳**，而九类中没有"困倦"这一类。若画面里只有这类
   线索、没有其它情绪线索，输出 neutral，并在 description 中注明
   "疑似困倦，九类标准无对应类别"，**不要**据此判为 boredom。

输出格式：**只输出一个 JSON 对象**，不要 Markdown 代码块，不要任何解释文字。

{{"emotion_label": "九类标签之一", "description": "对当前可观察情绪表现的简短描述", "evidence": ["一条可观察的情绪表现依据"]}}
"""


USER_PROMPT_TEMPLATE = """学生标识：{student_id}
分析时间：{timestamp}
画面帧数：{frame_count}（已按时间顺序排列）
{context_block}
请按系统要求输出该学生当前情绪表现的 JSON。"""


CONTEXT_BLOCK_TEMPLATE = """讨论上下文（仅供理解场景，不得作为情绪依据）：{discussion_context}
"""


def build_user_prompt(
    *,
    student_id: str,
    timestamp: str,
    frame_count: int,
    discussion_context: str | None = None,
) -> str:
    """拼装本次分析的 user prompt。

    ``discussion_context`` 只用于帮助模型理解场景，不是情绪判断依据；
    Prompt 里明确写了这一点，避免模型把讨论内容当成表情证据。
    """
    context_block = ""
    if discussion_context:
        context_block = CONTEXT_BLOCK_TEMPLATE.format(
            discussion_context=str(discussion_context).strip()
        )
    return USER_PROMPT_TEMPLATE.format(
        student_id=student_id,
        timestamp=timestamp,
        frame_count=frame_count,
        context_block=context_block,
    )


def is_valid_label(label: object) -> bool:
    """标签是否直接落在九类枚举内（不做过别名收敛）。"""
    return isinstance(label, str) and label in EMOTION_LABELS


def build_model_config(
    *,
    model_env: str,
    base_url_env: str,
    api_key_env: str,
    max_images: int = MAX_FRAMES,
    timeout: float = 60.0,
    max_retries: int = 2,
    max_tokens: int | None = None,
    temperature: float | None = 0.0,
) -> ModelConfig:
    """把环境变量读成公共封装的 ``ModelConfig``。

    环境变量名由调用方传入，理由见模块文档。

    缺配置时 **不在这里报错**，而是交给 ``complete_json`` 抛
    ``ModelError("invalid_config")``：错误码来源统一，调用方只处理一种失败形态。

    ``max_images`` 直接映射到公共封装的同名参数，它决定"最多允许几张图"，
    超过会拿到 ``unsupported_images``。情感维度是视觉任务，默认取
    ``MAX_FRAMES``；实际可用上限以供应商验证结果为准。
    """
    from gca_engine.engagement.multimodal.client import ModelConfig

    return ModelConfig(
        model=os.environ.get(model_env, "").strip(),
        base_url=os.environ.get(base_url_env, "").strip(),
        api_key_env=api_key_env,
        max_images=max_images,
        timeout=timeout,
        max_retries=max_retries,
        max_tokens=max_tokens,
        temperature=temperature,
    )
