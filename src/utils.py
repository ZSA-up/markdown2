"""
共享工具模块
============
提供 Windows 编码修复、虚拟嵌入器、LLM 客户端工厂、日志初始化等复用组件。
"""

import sys
import io
import os
import logging
from pathlib import Path
from typing import Optional, Tuple


# ============================================================
# Windows stdout/stderr UTF-8 修复
# ============================================================
def fix_windows_encoding():
    """在 Windows 终端强制使用 UTF-8 编码输出。"""
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
            sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8")


# ============================================================
# 虚拟嵌入器（跳过真实 embedding 调用）
# ============================================================
class DummyEmbeddings:
    """虚拟 Embedder，用于仅需提取、无需语义搜索/建索引的场景。

    Hyper-Extract 的 BaseAutoType 强制要求 embedder，但调度提取只需要
    entities + relations 的 JSON 输出，不需要 build_index / search。
    用这个假 embedder 跳过真实的 embedding 调用（避免 DeepSeek 等无
    embedding 接口的 provider 报错）。
    """

    def embed_documents(self, texts):
        return [[0.0] * 1536 for _ in texts]

    def embed_query(self, text):
        return [0.0] * 1536


# ============================================================
# LLM 客户端工厂（提取 LLM 与评分 LLM 分离）
# ============================================================
def _get_project_root() -> Path:
    """获取项目根目录（src/ 的父目录）。"""
    return Path(__file__).resolve().parent.parent


def _load_dotenv():
    """加载项目根目录的 .env 文件（幂等）。"""
    from dotenv import load_dotenv
    load_dotenv(_get_project_root() / ".env")


def _env_with_fallback(
    purpose: str,
    default_model: str,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    timeout: Optional[int] = None,
    temperature: Optional[float] = None,
) -> Tuple[str, str, str, int, float]:
    """按用途读取环境变量，优先使用 EXTRACTION_/EVALUATION_ 前缀，回退到 OPENAI_。"""
    _load_dotenv()

    prefix = purpose.upper()
    fallback = "OPENAI"

    def _get(cfg_key: str, provided: Optional[str] = None) -> str:
        if provided is not None:
            return provided
        for env_key in (f"{prefix}_{cfg_key}", f"{fallback}_{cfg_key}"):
            val = os.environ.get(env_key)
            if val:
                return val
        return default

    _api_key = _get("API_KEY", api_key)
    _base_url = _get("BASE_URL", base_url)
    _model = _get("MODEL", model)
    _timeout = timeout or int(os.environ.get(f"{prefix}_TIMEOUT")
                              or os.environ.get(f"{fallback}_TIMEOUT", "120"))
    _temperature = temperature or float(os.environ.get(f"{prefix}_TEMPERATURE")
                                        or os.environ.get(f"{fallback}_TEMPERATURE", "0.1"))
    return _api_key, _base_url, _model, _timeout, _temperature


def create_llm_client(
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    timeout: Optional[int] = None,
    temperature: Optional[float] = None,
    purpose: str = "extraction",
) -> Tuple[object, object]:
    """从环境变量创建 Hyper-Extract 兼容的 LLM 客户端。

    返回 (llm_client, embedder) 元组。embedder 固定为 DummyEmbeddings。

    参数如未显式传入，按 purpose 从 .env 读取：
      - purpose="extraction": 优先 EXTRACTION_*，回退 OPENAI_*
      - purpose="evaluation": 优先 EVALUATION_*，回退 OPENAI_*

    默认 purpose="extraction" 以保持旧调用兼容。

    注：提取用途会自动启用 token 用量追踪，tracker 挂载在 llm_client.token_tracker。
    """
    from hyperextract.utils.client import create_client
    from .llm_token_tracker import wrap_llm_with_token_tracker

    _api_key, _base_url, _model, _timeout, _temperature = _env_with_fallback(
        purpose, "qwen3.7-plus",
        api_key=api_key, base_url=base_url, model=model,
        timeout=timeout, temperature=temperature,
    )

    if _base_url:
        llm_spec = f"bailian:{_model}@{_base_url}"
    else:
        llm_spec = f"bailian:{_model}"

    llm, _ = create_client(
        llm=llm_spec, api_key=_api_key,
        timeout=_timeout, temperature=_temperature,
    )

    # 提取阶段启用 token 用量追踪
    if purpose == "extraction":
        llm = wrap_llm_with_token_tracker(llm)

    return llm, DummyEmbeddings()


def create_extraction_llm_client(
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    timeout: Optional[int] = None,
    temperature: Optional[float] = None,
) -> Tuple[object, object]:
    """创建用于论文结构化提取的 LLM 客户端（Hyper-Extract 兼容）。"""
    return create_llm_client(
        api_key=api_key, base_url=base_url, model=model,
        timeout=timeout, temperature=temperature, purpose="extraction",
    )


def create_evaluation_llm_client(
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    timeout: Optional[float] = None,
):
    """创建用于增益评估/评分的原生 OpenAI 客户端。

    默认优先读取 EVALUATION_* 环境变量，回退到 OPENAI_*。
    """
    from openai import OpenAI

    _api_key, _base_url, _model, _timeout, _temperature = _env_with_fallback(
        "EVALUATION", "qwen3.7-plus",
        api_key=api_key, base_url=base_url, model=model,
        timeout=int(timeout) if timeout is not None else None,
    )

    return OpenAI(
        api_key=_api_key,
        base_url=_base_url,
        timeout=_timeout,
    ), _model, _temperature


def create_openai_client():
    """创建原生 OpenAI 客户端（默认用于评分场景）。

    已弃用：请优先使用 create_evaluation_llm_client()。
    为兼容旧代码，保留此函数，实际调用 evaluation 客户端。
    """
    client, _, _ = create_evaluation_llm_client()
    return client


# ============================================================
# 模板路径
# ============================================================
def load_scheduling_template() -> str:
    """返回调度领域模板 YAML 的绝对路径。"""
    template_path = _get_project_root() / "templates" / "scheduling_graph.yaml"
    if not template_path.exists():
        raise FileNotFoundError(f"模板文件不存在: {template_path}")
    return str(template_path)


# ============================================================
# 日志初始化
# ============================================================
def setup_logging(name: str, verbose: bool = False, log_file: str = ""):
    """配置结构化日志。

    Args:
        name: 日志记录器名称
        verbose: True 则输出 DEBUG 级别
        log_file: 日志文件路径（空字符串表示不写文件）
    """
    level = logging.DEBUG if verbose else logging.INFO
    handlers = [logging.StreamHandler()]
    if log_file:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        handlers=handlers,
    )
    return logging.getLogger(name)
