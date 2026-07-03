"""
提取层 schema 定义（Pydantic 模型）
==============================

用于清洗层对 Hyper-Extract 输出做类型校验与字段约束。
注意：这些模型仅用于校验已清洗的实体，不直接约束 Hyper-Extract 的原始输出。
"""

from typing import Optional, List
from pydantic import BaseModel, Field





class CommonEntityFields(BaseModel):
    """所有实体类型的通用字段。"""
    name: str = Field(..., description="实体规范名称（canonical name）")
    type: str = Field(..., description="实体类型")
    aliases: Optional[List[str]] = Field(None, description="别名列表")
    entity_id: Optional[str] = Field(None, description="实体解析 ID（可选，用于后续对齐）")
    confidence: Optional[float] = Field(None, ge=0.0, le=1.0, description="置信度")
    evidence_sentence: Optional[str] = Field(None, description="原文证据句")
    evidence_location: Optional[str] = Field(None, description="证据位置")
    evidence_type: Optional[str] = Field(None, description="证据类型")
    description: Optional[str] = Field(None, description="描述或补充说明")


class Problem(CommonEntityFields):
    """调度问题实体。"""
    alpha_beta_gamma: Optional[str] = None
    variant: Optional[str] = None
    constraints: Optional[List[str]] = None
    problem_objective: Optional[List[str]] = None
    problem_characteristics: Optional[List[str]] = None


class Algorithm(CommonEntityFields):
    """算法实体。"""
    category: Optional[str] = None
    base_algorithm: Optional[List[str]] = None
    innovation_components: Optional[List[str]] = None
    core_mechanism: Optional[str] = None
    search_mechanism: Optional[str] = None
    mechanism_metadata: Optional[str] = None
    main_contribution: Optional[List[str]] = Field(None, description="论文主要贡献列表")


class PerformanceEvidence(CommonEntityFields):
    """性能证据实体。"""
    objective_value: Optional[float] = None
    objective: Optional[str] = None
    benchmark_instance: Optional[str] = None
    problem_scale: Optional[str] = None
    baseline: Optional[str] = None
    baseline_algorithm: Optional[str] = Field(None, description="基线算法规范名")
    baseline_type: Optional[str] = Field(None, description="基线类型，如 state_of_art / heuristic / exact")
    comparison_result: Optional[str] = Field(None, description="对比结果：better / worse / comparable / first_record")
    gap: Optional[float] = None
    experiment_hardware: Optional[str] = None
    experiment_stopping_criterion: Optional[str] = None
    experiment_parameters: Optional[str] = None
    credibility_runs: Optional[int] = None
    credibility_statistical_test: Optional[str] = None
    credibility_variance: Optional[str] = None
    transferability_scale: Optional[str] = None
    transferability_limitations: Optional[str] = None


class Benchmark(CommonEntityFields):
    """测试集实体。"""
    dataset_type: Optional[str] = None
    source: Optional[str] = None
    instances: Optional[List[str]] = None


class Mechanism(CommonEntityFields):
    """机制实体。"""
    mechanism_type: Optional[str] = None
    mechanism_description: Optional[str] = None
    mechanism_abstraction: Optional[str] = Field(None, description="机制抽象描述（跨论文可复用的原则）")
    mechanism_bottleneck: Optional[str] = Field(None, description="该机制针对的问题瓶颈")
    mechanism_principle: Optional[str] = Field(None, description="机制核心原理")
    mechanism_effect: Optional[str] = Field(None, description="预期效果")


class TransferAssessment(CommonEntityFields):
    """跨界评估骨架实体。"""
    structure_score: Optional[float] = Field(None, ge=0.0, le=1.0)
    mechanism_score: Optional[float] = Field(None, ge=0.0, le=1.0)
    transfer_score: Optional[float] = Field(None, ge=0.0, le=1.0)
    assessment_reasoning: Optional[str] = None
    abstract_problem: Optional[str] = Field(None, description="可迁移的抽象问题形式")
    transferable_principle: Optional[str] = Field(None, description="可迁移的核心原则")
    target_component: Optional[str] = Field(None, description="建议迁移到的目标组件")


ENTITY_MODELS = {
    "Problem": Problem,
    "Algorithm": Algorithm,
    "PerformanceEvidence": PerformanceEvidence,
    "Benchmark": Benchmark,
    "Mechanism": Mechanism,
    "TransferAssessment": TransferAssessment,
}


# 允许出现的全部实体类型
VALID_ENTITY_TYPES = set(ENTITY_MODELS.keys())
