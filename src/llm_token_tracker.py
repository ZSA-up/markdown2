"""
LLM Token 用量追踪器
====================
包装 LangChain BaseChatModel，在结构化提取阶段记录每次 LLM 调用的 token 消耗。

支持两种常见返回格式：
1. LangChain 标准 usage_metadata: {input_tokens, output_tokens, total_tokens}
2. OpenAI 风格 response_metadata.token_usage: {prompt_tokens, completion_tokens, total_tokens}
"""

from typing import Any, List

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from pydantic import ConfigDict, Field


class TokenUsageTracker:
    """累积 LLM token 用量。"""

    def __init__(self):
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.calls = 0

    def add_message(self, msg: BaseMessage) -> None:
        """从单条 AIMessage 中提取并累加 token 用量。"""
        if not msg:
            return

        # 1. LangChain 标准 usage_metadata
        usage = getattr(msg, "usage_metadata", None) or {}
        if usage:
            self.prompt_tokens += int(usage.get("input_tokens", 0) or 0)
            self.completion_tokens += int(usage.get("output_tokens", 0) or 0)
            self.total_tokens += int(usage.get("total_tokens", 0) or 0)
            self.calls += 1
            return

        # 2. OpenAI 风格 response_metadata.token_usage
        response_metadata = getattr(msg, "response_metadata", None) or {}
        token_usage = response_metadata.get("token_usage") or {}
        if token_usage:
            self.prompt_tokens += int(token_usage.get("prompt_tokens", 0) or 0)
            self.completion_tokens += int(token_usage.get("completion_tokens", 0) or 0)
            self.total_tokens += int(token_usage.get("total_tokens", 0) or 0)
            self.calls += 1

    def add_messages(self, messages: List[BaseMessage]) -> None:
        """批量累加 token 用量。"""
        for msg in messages:
            self.add_message(msg)

    def to_dict(self) -> dict:
        """导出为可序列化字典。"""
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "calls": self.calls,
        }

    def reset(self) -> None:
        """清空累计数据。"""
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.calls = 0


class TokenUsageWrappingChatModel(BaseChatModel):
    """包装 BaseChatModel，自动追踪每次 LLM 调用的 token 用量。

    通过重写底层 _generate / _agenerate，覆盖 invoke、batch、with_structured_output
    等所有高层调用路径，无需修改 Hyper-Extract 源码。

    暴露属性 ``token_tracker`` 供外部读取累计用量。
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    inner: BaseChatModel = Field(...)
    token_tracker: TokenUsageTracker = Field(default_factory=TokenUsageTracker)

    @property
    def _llm_type(self) -> str:
        return f"token_usage_wrapped_{self.inner._llm_type}"

    def _extract_from_llm_output(self, result: ChatResult) -> bool:
        """尝试从 ChatResult.llm_output 中直接读取 token_usage。"""
        llm_output = getattr(result, "llm_output", None)
        if not isinstance(llm_output, dict):
            return False
        token_usage = llm_output.get("token_usage")
        if not token_usage:
            return False
        self.token_tracker.prompt_tokens += int(token_usage.get("prompt_tokens", 0) or 0)
        self.token_tracker.completion_tokens += int(token_usage.get("completion_tokens", 0) or 0)
        self.token_tracker.total_tokens += int(token_usage.get("total_tokens", 0) or 0)
        self.token_tracker.calls += 1
        return True

    def _extract_from_messages(self, result: ChatResult) -> None:
        """从返回的 AIMessage 中读取 usage_metadata / response_metadata。"""
        for generation_list in result.generations:
            for generation in generation_list:
                msg = getattr(generation, "message", None)
                if isinstance(msg, BaseMessage):
                    self.token_tracker.add_message(msg)

    def _generate(
        self,
        messages: List[Any],
        stop: List[str] = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        result = self.inner._generate(
            messages, stop=stop, run_manager=run_manager, **kwargs
        )
        if not self._extract_from_llm_output(result):
            self._extract_from_messages(result)
        return result

    async def _agenerate(
        self,
        messages: List[Any],
        stop: List[str] = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        result = await self.inner._agenerate(
            messages, stop=stop, run_manager=run_manager, **kwargs
        )
        if not self._extract_from_llm_output(result):
            self._extract_from_messages(result)
        return result

    def __getattr__(self, name: str) -> Any:
        """未显式实现的属性/方法全部委托给被包装模型。"""
        return getattr(self.inner, name)


def wrap_llm_with_token_tracker(llm: BaseChatModel) -> TokenUsageWrappingChatModel:
    """为 LLM 客户端启用 token 用量追踪。"""
    return TokenUsageWrappingChatModel(inner=llm)
