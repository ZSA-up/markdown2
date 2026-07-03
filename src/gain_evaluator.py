"""
模块3：评估增益器 —— 判断论文是否值得收录（决策中枢）
======================================================
输入一篇结构化论文（Hyper-Extract 输出），
输出增益向量及决策结果。

v2 变更：性能不再是静态数值，而是建模为 PerformanceEvidence 实体，
带实验条件、可信度和可迁移性。增益对比仅在条件可比时成立。

增益类型：
- 性能增益 (Performance Gain): 相同 Benchmark 实例+目标上的客观值改进
  需检查实验条件兼容性，不可比条件不产生增益
- 新颖性增益 (Novelty Gain): 首次引入的新算法范式或新目标/约束
- 覆盖增益 (Coverage Gain): 填补图谱中缺失的 (问题, 算法, Benchmark) 组合

跨界孵化评分：
- Potential = 0.4*S + 0.4*M + 0.2*T
"""

import json
import logging
import os
import re
from pathlib import Path
from datetime import datetime
from typing import Optional, List, Dict

from .entity_resolver import EntityResolver
from .utils import create_evaluation_llm_client

logger = logging.getLogger("gain_evaluator")


def _provider_extra_body(base_url: str) -> Optional[dict]:
    """根据 API 服务商返回特定的 extra_body 参数。

    目前仅阿里云百炼兼容接口需要 enable_thinking；DeepSeek 等标准 OpenAI 兼容接口不需要。
    """
    if not base_url:
        return None
    url = str(base_url).lower()
    if any(k in url for k in ("dashscope", "aliyun", "bailian")):
        return {"enable_thinking": True}
    return None


# ============================================================
# 知识库状态（从 JSON 文件加载，后续替换为 Neo4j 查询）
# ============================================================
class KnowledgeBase:
    """知识库状态查询接口。v2 增加 PerformanceEvidence 追踪与实体模糊匹配。"""

    def __init__(self, kb_path: str = "kb/kb_state.json",
                 enable_fuzzy: bool = True):
        self.kb_path = Path(kb_path)
        self.state = self._load()
        self.enable_fuzzy = enable_fuzzy
        # 懒加载实体解析器
        self._resolver: Optional[EntityResolver] = None

    @property
    def resolver(self) -> EntityResolver:
        if self._resolver is None:
            self._resolver = EntityResolver()
        return self._resolver

    def _load(self) -> dict:
        if self.kb_path.exists():
            state = json.loads(self.kb_path.read_text(encoding="utf-8"))
            logger.info(
                "知识库加载: %s, algorithms=%d, problems=%d, benchmarks=%d, "
                "performance_evidences=%d, relations=%d, papers=%d",
                self.kb_path,
                len(state.get("algorithms", {})),
                len(state.get("problems", {})),
                len(state.get("benchmarks", {})),
                len(state.get("performance_evidences", {})),
                len(state.get("relations", [])),
                len(state.get("papers_indexed", [])),
            )
            return state
        logger.info("知识库初始化(空): %s", self.kb_path)
        return {
            "algorithms": {},           # name -> {mechanisms, problems}
            "problems": {},             # name -> {alpha_beta_gamma, objectives}
            "benchmarks": {},           # name -> {sota_algorithm, sota_makespan}
            "performance_evidences": {}, # name -> {algorithm, benchmark_instance, objective, objective_value, ...}
            "relations": [],            # [{source, target, type, benchmark, ...}]
            "papers_indexed": [],       # [paper_source, ...]
        }

    def save(self):
        self.kb_path.parent.mkdir(parents=True, exist_ok=True)
        self.kb_path.write_text(
            json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def get_sota(self, benchmark: str) -> Optional[dict]:
        """获取某 Benchmark 上的当前 SOTA。"""
        return self.state["benchmarks"].get(benchmark)

    def get_evidences_for_benchmark(self, benchmark_set: str) -> list:
        """获取某个测试集上的所有性能证据。"""
        results = []
        for name, ev in self.state.get("performance_evidences", {}).items():
            if ev.get("benchmark") == benchmark_set:
                results.append(ev)
        return results

    def get_evidence_by_instance(self, benchmark_instance: str, objective: str = "") -> list:
        """查找特定实例+目标上的已有证据（用于对比）。"""
        results = []
        for name, ev in self.state.get("performance_evidences", {}).items():
            if ev.get("benchmark_instance") == benchmark_instance:
                if not objective or ev.get("objective", "").lower() == objective.lower():
                    results.append(ev)
        return results

    def has_algorithm(self, name: str, fuzzy: bool = True) -> bool:
        """检查算法是否已存在知识库。启用模糊匹配以处理名称变体。"""
        if name in self.state["algorithms"]:
            return True
        if fuzzy and self.enable_fuzzy:
            # 1. 别名规范解析
            resolved = self.resolver.resolve(name)
            if resolved != name and resolved in self.state["algorithms"]:
                return True
            # 2. 模糊匹配
            candidates = list(self.state["algorithms"].keys())
            similar = self.resolver.find_similar(name, candidates, threshold=0.75)
            if similar:
                logger.debug("模糊匹配: '%s' → '%s' (score=%.2f)",
                           name, similar[0][0], similar[0][1])
                return True
        return False

    def has_problem(self, name: str, fuzzy: bool = True) -> bool:
        """检查问题是否已存在知识库。"""
        if name in self.state["problems"]:
            return True
        if fuzzy and self.enable_fuzzy:
            resolved = self.resolver.resolve(name)
            if resolved != name and resolved in self.state["problems"]:
                return True
            candidates = list(self.state["problems"].keys())
            similar = self.resolver.find_similar(name, candidates, threshold=0.75)
            if similar:
                logger.debug("模糊匹配问题: '%s' → '%s' (score=%.2f)",
                           name, similar[0][0], similar[0][1])
                return True
        return False

    def has_combination(self, algorithm: str, benchmark: str) -> bool:
        """检查 (算法, Benchmark) 组合是否已存在。"""
        for r in self.state["relations"]:
            if (r.get("source") == algorithm
                and r.get("benchmark") == benchmark
                and r.get("type") in ("EvaluatedOn", "SuperiorTo")):
                return True
        return False

    def get_known_mechanisms(self) -> set:
        mechanisms = set()
        for alg_info in self.state["algorithms"].values():
            m = alg_info.get("core_mechanism", "")
            if m:
                mechanisms.add(m.lower())
            m2 = alg_info.get("search_mechanism", "")
            if m2:
                mechanisms.add(m2.lower())
            # v3: 追踪创新组件
            for comp in alg_info.get("innovation_components") or alg_info.get("components") or []:
                if comp:
                    mechanisms.add(comp.lower() if isinstance(comp, str) else str(comp).lower())
        return mechanisms

    def get_known_objectives(self) -> set:
        objectives = set()
        for prob_info in self.state["problems"].values():
            for obj in prob_info.get("objectives") or []:
                objectives.add(obj.lower())
            # v2: 也检查 problem_objective 字段
            for obj in prob_info.get("problem_objective") or []:
                objectives.add(obj.lower())
        # 也从性能证据中收集目标
        for ev in self.state.get("performance_evidences", {}).values():
            obj = ev.get("objective", "")
            if obj:
                objectives.add(obj.lower())
        return objectives

    def update_from_paper(self, paper_result: dict, decision: dict):
        """根据评估决策更新知识库状态。v2 增加 PerformanceEvidence 存储。"""
        entities = paper_result.get("entities", [])
        relations = paper_result.get("relations", [])

        logger.info("更新知识库: entities=%d, relations=%d", len(entities), len(relations))

        # 更新实体
        for e in entities:
            etype = e.get("type", "")
            name = e.get("name", "")
            if not name:
                continue

            if etype == "Algorithm":
                self.state["algorithms"][name] = {
                    "core_mechanism": e.get("core_mechanism", ""),
                    "search_mechanism": e.get("search_mechanism", ""),
                    "category": e.get("category", ""),
                    "base_algorithm": e.get("base_algorithm") or [],
                    "innovation_components": e.get("innovation_components") or e.get("components") or [],
                    "aliases": e.get("aliases", []),
                    "problems": [],
                }
            elif etype == "Problem":
                self.state["problems"][name] = {
                    "alpha_beta_gamma": e.get("alpha_beta_gamma", ""),
                    "variant": e.get("variant", ""),
                    "constraints": e.get("constraints") or [],
                    "problem_objective": e.get("problem_objective") or [],
                    "problem_characteristics": e.get("problem_characteristics") or [],
                    "aliases": e.get("aliases") or [],
                    "objectives": [],  # 向后兼容
                }
            elif etype == "Benchmark":
                if name not in self.state["benchmarks"]:
                    self.state["benchmarks"][name] = {}
                self.state["benchmarks"][name].update({
                    "dataset_type": e.get("dataset_type", ""),
                    "source": e.get("source", ""),
                    "instances": e.get("instances") or [],
                })
            elif etype == "PerformanceEvidence":
                self.state["performance_evidences"][name] = {
                    "algorithm": "",  # 由 HasPerformance 关系反推
                    "benchmark_instance": e.get("benchmark_instance", ""),
                    "objective": e.get("objective", ""),
                    "objective_value": e.get("objective_value"),
                    "problem_scale": e.get("problem_scale", ""),
                    "baseline": e.get("baseline", ""),
                    "gap": e.get("gap"),
                    "evidence_type": e.get("evidence_type", "experimental_result"),
                    "experiment_hardware": e.get("experiment_hardware", ""),
                    "experiment_stopping_criterion": e.get("experiment_stopping_criterion", ""),
                    "experiment_parameters": e.get("experiment_parameters", ""),
                    "credibility_runs": e.get("credibility_runs", 0),
                    "credibility_statistical_test": e.get("credibility_statistical_test", ""),
                    "credibility_variance": e.get("credibility_variance", ""),
                    "transferability_scale": e.get("transferability_scale", ""),
                    "transferability_limitations": e.get("transferability_limitations", ""),
                    "confidence": e.get("confidence", 0.5),
                    "source_paper": paper_result.get("source", ""),
                }

        # 回填 PerformanceEvidence 的 algorithm 字段（从 HasPerformance 关系推导）
        for r in relations:
            if r.get("type") == "HasPerformance":
                ev_name = r.get("target", "")
                if ev_name in self.state["performance_evidences"]:
                    self.state["performance_evidences"][ev_name]["algorithm"] = r.get("source", "")

        # 更新关系（去重）
        existing_keys = set()
        for er in self.state["relations"]:
            key = f"{er.get('source')}|{er.get('type')}|{er.get('target')}|{er.get('benchmark', '')}"
            existing_keys.add(key)

        for r in relations:
            rtype = r.get("type", "")
            benchmark = r.get("benchmark", "")
            rkey = f"{r.get('source')}|{rtype}|{r.get('target')}|{benchmark}"
            if rkey not in existing_keys:
                self.state["relations"].append(r)
                existing_keys.add(rkey)

        self.state["papers_indexed"] = list(set(
            self.state.get("papers_indexed", []) + [paper_result.get("source", "")]
        ))
        self.save()


# ============================================================
# 实验条件兼容性检查（v2 新增）
# ============================================================
def check_condition_compatibility(evidence_a: dict, evidence_b: dict) -> dict:
    """
    检查两条性能证据的实验条件是否可比。

    返回 {"compatible": bool, "score": 0.0-1.0, "warnings": [...]}
    score=1.0 表示条件完全可比，<0.3 表示不可直接比较。
    """
    warnings = []
    checks = []

    # 1. 检查 benchmark_instance 是否一致（硬约束）
    inst_a = evidence_a.get("benchmark_instance", "")
    inst_b = evidence_b.get("benchmark_instance", "")
    if inst_a and inst_b and inst_a != inst_b:
        return {"compatible": False, "score": 0.0,
                "warnings": [f"不同实例不可比: {inst_a} vs {inst_b}"]}

    # 2. 检查 objective 是否一致（硬约束）
    obj_a = (evidence_a.get("objective") or "").lower()
    obj_b = (evidence_b.get("objective") or "").lower()
    if obj_a and obj_b and obj_a != obj_b:
        return {"compatible": False, "score": 0.0,
                "warnings": [f"不同目标不可比: {obj_a} vs {obj_b}"]}

    # 3. 停止条件兼容性（软约束）
    stop_a = evidence_a.get("experiment_stopping_criterion") or ""
    stop_b = evidence_b.get("experiment_stopping_criterion") or ""
    if stop_a and stop_b:
        # 简单归一化比对
        stop_a_norm = stop_a.lower().replace(" ", "")
        stop_b_norm = stop_b.lower().replace(" ", "")
        if stop_a_norm == stop_b_norm:
            checks.append(1.0)
        else:
            # 提取数值部分比较
            nums_a = re.findall(r'\d+', stop_a_norm)
            nums_b = re.findall(r'\d+', stop_b_norm)
            if nums_a and nums_b and nums_a == nums_b:
                checks.append(0.8)
            else:
                checks.append(0.4)
                warnings.append(f"停止条件不同: '{stop_a[:50]}' vs '{stop_b[:50]}'")

    # 4. 问题规模兼容性（软约束）- v2 优先使用 problem_scale
    scale_a = evidence_a.get("problem_scale", "") or evidence_a.get("transferability_scale", "")
    scale_b = evidence_b.get("problem_scale", "") or evidence_b.get("transferability_scale", "")
    if scale_a and scale_b:
        # 提取数值范围
        nums_a = [int(x) for x in re.findall(r'\d+', scale_a)]
        nums_b = [int(x) for x in re.findall(r'\d+', scale_b)]
        if nums_a and nums_b:
            range_a = max(nums_a) - min(nums_a) if len(nums_a) >= 2 else 0
            range_b = max(nums_b) - min(nums_b) if len(nums_b) >= 2 else 0
            # 重叠度
            min_overlap = min(max(nums_a), max(nums_b)) - max(min(nums_a), min(nums_b))
            if min_overlap > 0:
                overlap_ratio = min_overlap / max(range_a, range_b, 1)
                checks.append(min(1.0, overlap_ratio))
            else:
                checks.append(0.3)
                warnings.append(f"规模范围不重叠: '{scale_a}' vs '{scale_b}'")

    # 5. 综合兼容性分
    if not checks:
        score = 0.5  # 不确定，默认中等
    else:
        score = sum(checks) / len(checks)

    compatible = score >= 0.4
    result = {"compatible": compatible, "score": round(score, 2), "warnings": warnings}
    logger.debug("条件兼容性检查: score=%.2f, compatible=%s, warnings=%s",
                score, compatible, warnings)
    return result


# ============================================================
# 证据可信度评分（v2 新增）
# ============================================================
def calc_credibility_score(evidence: dict) -> float:
    """
    计算单条性能证据的可信度得分 (0.0-1.0)。

    评分维度：
    - 是否有独立运行次数 (0-0.3)
    - 是否有统计检验 (0-0.3)
    - 是否有变异信息 (0-0.2)
    - 置信度 (0-0.2)
    """
    score = 0.0

    # credibility_runs 未报告时应为 null/None；旧数据中的 0 视为未报告
    runs_raw = evidence.get("credibility_runs")
    runs = runs_raw if isinstance(runs_raw, int) and runs_raw > 0 else 0
    if runs >= 30:
        score += 0.3
    elif runs >= 10:
        score += 0.2
    elif runs >= 1:
        score += 0.1

    stat_test = evidence.get("credibility_statistical_test", "") or ""
    if stat_test:
        score += 0.3

    variance = evidence.get("credibility_variance", "") or ""
    if variance:
        score += 0.2

    conf = evidence.get("confidence", 0.5) or 0.5
    score += 0.2 * conf

    return min(score, 1.0)


# ============================================================
# 增益计算
# ============================================================
def calc_performance_gain(paper_result: dict, kb: KnowledgeBase) -> dict:
    """
    性能增益（v2 证据化版本）：基于 PerformanceEvidence 实体进行对比。

    核心逻辑：
    1. 从 paper_result 中提取所有 PerformanceEvidence
    2. 对每条证据，在 KB 中查找相同 (benchmark_instance, objective) 的已有证据
    3. 检查实验条件兼容性
    4. 仅当条件可比时计算提升百分比
    5. 附带可信度信息
    """
    gains = []
    entities = paper_result.get("entities", [])
    relations = paper_result.get("relations", [])

    # 构建算法→PerformanceEvidence 映射（从 HasPerformance 关系）
    pe_by_algorithm = {}
    for r in relations:
        if r.get("type") == "HasPerformance":
            alg = r.get("source", "")
            pe_name = r.get("target", "")
            pe_by_algorithm.setdefault(alg, []).append(pe_name)

    # 找出 PerformanceEvidence 实体
    pe_entities = [e for e in entities if e.get("type") == "PerformanceEvidence"]
    logger.info("计算性能增益(v2): 发现 %d 条 PerformanceEvidence, %d 条 HasPerformance 关系",
                len(pe_entities), sum(len(v) for v in pe_by_algorithm.values()))

    for pe in pe_entities:
        pe_name = pe.get("name", "")
        objective_value = pe.get("objective_value")
        benchmark_instance = pe.get("benchmark_instance", "")
        objective = pe.get("objective", "")

        if objective_value is None or objective_value == 0:
            logger.debug("跳过 PerformanceEvidence(无数值): %s", pe_name)
            continue

        # 找关联的算法
        algorithm = ""
        for alg, pe_list in pe_by_algorithm.items():
            if pe_name in pe_list:
                algorithm = alg
                break

        # 在知识库中查找可比证据
        existing_evidences = kb.get_evidence_by_instance(benchmark_instance, objective)

        if not existing_evidences:
            # 首次记录该实例+目标组合
            gains.append({
                "type": "first_record",
                "benchmark_instance": benchmark_instance,
                "objective": objective,
                "algorithm": algorithm,
                "objective_value": objective_value,
                "credibility_score": round(calc_credibility_score(pe), 2),
                "has_statistical_test": bool(pe.get("credibility_statistical_test", "")),
                "experiment_stopping_criterion": pe.get("experiment_stopping_criterion", ""),
            })
            logger.info("性能增益(首次记录): instance=%s, objective=%s, value=%s, "
                       "algorithm=%s, credibility=%.2f",
                       benchmark_instance, objective, objective_value,
                       algorithm, calc_credibility_score(pe))
            continue

        # 与每条已有证据对比
        best_improvement = None
        for existing in existing_evidences:
            compat = check_condition_compatibility(pe, existing)
            if not compat["compatible"]:
                logger.debug("条件不可比: %s vs %s (score=%.2f)",
                           pe_name, existing.get("name", ""), compat["score"])
                gains.append({
                    "type": "incomparable",
                    "benchmark_instance": benchmark_instance,
                    "objective": objective,
                    "algorithm": algorithm,
                    "objective_value": objective_value,
                    "existing_algorithm": existing.get("algorithm", ""),
                    "existing_value": existing.get("objective_value"),
                    "compatibility_score": compat["score"],
                    "warnings": compat["warnings"],
                })
                continue

            existing_value = existing.get("objective_value")
            if existing_value and existing_value > 0:
                improvement = (existing_value - objective_value) / existing_value * 100
                if (best_improvement is None and improvement > 0) or (
                    best_improvement is not None and improvement > best_improvement
                ):
                    # 可信度加权：高可信度证据的增益更有价值
                    new_cred = calc_credibility_score(pe)
                    existing_cred = calc_credibility_score(existing)
                    weighted_improvement = improvement * (0.5 + 0.25 * new_cred + 0.25 * existing_cred)

                    best_improvement = improvement
                    gains.append({
                        "type": "improvement",
                        "benchmark_instance": benchmark_instance,
                        "objective": objective,
                        "algorithm": algorithm,
                        "objective_value": objective_value,
                        "existing_algorithm": existing.get("algorithm", ""),
                        "existing_value": existing_value,
                        "improvement_pct": round(improvement, 2),
                        "weighted_improvement_pct": round(weighted_improvement, 2),
                        "condition_compatibility": compat["score"],
                        "new_credibility": round(new_cred, 2),
                        "existing_credibility": round(existing_cred, 2),
                        "warnings": compat["warnings"],
                    })
                    logger.info("性能增益(改进): instance=%s, objective=%s, "
                              "%s=%.2f → %s=%.2f, 提升=%.2f%%, 可信度加权=%.2f%%, "
                              "兼容性=%.2f",
                              benchmark_instance, objective,
                              existing.get("algorithm", ""), existing_value,
                              algorithm, objective_value,
                              improvement, weighted_improvement, compat["score"])

    # 也检查传统 makespan 字段（向后兼容旧提取结果）
    traditional_relations = paper_result.get("relations", [])
    legacy_gains = _calc_legacy_performance_gain(traditional_relations, kb)
    # 去重：legacy_gains 中的 benchmark 如果在 pe_gains 的 benchmark_instance 中已出现，跳过
    pe_instances = {g.get("benchmark_instance", "") for g in gains}
    for lg in legacy_gains:
        if lg.get("benchmark", "") not in pe_instances:
            gains.append(lg)

    logger.info("性能增益计算完成: 共 %d 条记录", len(gains))
    return gains


def _calc_legacy_performance_gain(relations: list, kb: KnowledgeBase) -> list:
    """向后兼容：从传统 SuperiorTo/EvaluatedOn 关系中计算性能增益。"""
    gains = []
    for r in relations:
        if r.get("type") not in ("SuperiorTo", "EvaluatedOn"):
            continue
        benchmark = r.get("benchmark", "")
        makespan = r.get("makespan")
        if not benchmark or makespan is None or makespan == 0:
            continue

        sota = kb.get_sota(benchmark)
        if sota and sota.get("sota_makespan") is not None and sota["sota_makespan"] > 0:
            old_makespan = sota["sota_makespan"]
            improvement = (old_makespan - makespan) / old_makespan * 100
            gains.append({
                "type": "improvement_legacy",
                "benchmark": benchmark,
                "old_sota_algorithm": sota.get("sota_algorithm", ""),
                "old_sota_makespan": old_makespan,
                "new_algorithm": r.get("source", ""),
                "new_makespan": makespan,
                "improvement_pct": round(improvement, 2),
            })
        else:
            gains.append({
                "type": "first_record_legacy",
                "benchmark": benchmark,
                "new_algorithm": r.get("source", ""),
                "new_makespan": makespan,
                "improvement_pct": None,
            })
    return gains


def calc_novelty_gain(paper_result: dict, kb: KnowledgeBase) -> dict:
    """
    新颖性增益：首次引入调度领域的新算法范式或新目标/约束。
    v2：基于主算法（而非子组件）判断新颖性。
    """
    entities = paper_result.get("entities", [])
    known_mechanisms = kb.get_known_mechanisms()
    known_objectives = kb.get_known_objectives()

    novel_mechanisms = []
    novel_objectives = []
    novel_problems = []

    for e in entities:
        etype = e.get("type", "")
        name = e.get("name", "")

        if etype == "Algorithm":
            cm = (e.get("core_mechanism") or "").lower()
            sm = (e.get("search_mechanism") or "").lower()
            if cm and cm not in known_mechanisms:
                novel_mechanisms.append(e.get("core_mechanism", ""))
            if sm and sm not in known_mechanisms:
                novel_mechanisms.append(e.get("search_mechanism", ""))
            # v3: 检查创新组件（优先 innovation_components，回退 components）
            for comp in e.get("innovation_components") or e.get("components") or []:
                comp_lower = comp.lower() if isinstance(comp, str) else str(comp).lower()
                if comp_lower and comp_lower not in known_mechanisms:
                    novel_mechanisms.append(comp)

        elif etype == "Objective":
            if name.lower() not in known_objectives:
                novel_objectives.append(name)

        elif etype == "Problem":
            if not kb.has_problem(name):
                novel_problems.append(name)

    # 新颖性评分
    novelty_score = 0.0
    if novel_mechanisms:
        novelty_score += 0.4 * min(len(novel_mechanisms) / 3, 1.0)
    if novel_objectives:
        novelty_score += 0.3 * min(len(novel_objectives) / 2, 1.0)
    if novel_problems:
        novelty_score += 0.3 * min(len(novel_problems) / 2, 1.0)
    novelty_score = min(novelty_score, 1.0)

    return {
        "novelty_score": round(novelty_score, 2),
        "novel_mechanisms": novel_mechanisms,
        "novel_objectives": novel_objectives,
        "novel_problems": novel_problems,
    }


def calc_coverage_gain(paper_result: dict, kb: KnowledgeBase) -> dict:
    """
    覆盖增益：填补了图谱中缺失的 (问题, 算法, Benchmark实例) 组合。
    v2：以 PerformanceEvidence 的 benchmark_instance 作为覆盖粒度。
    """
    entities = paper_result.get("entities", [])
    relations = paper_result.get("relations", [])

    new_combinations = []
    new_algorithms = []
    new_problems = []

    for e in entities:
        name = e.get("name", "")
        etype = e.get("type", "")
        if etype == "Algorithm" and not kb.has_algorithm(name):
            new_algorithms.append(name)
        if etype == "Problem" and not kb.has_problem(name):
            new_problems.append(name)

    # v2: 以 (algorithm, benchmark_instance, objective) 为覆盖组合粒度
    pe_entities = [e for e in entities if e.get("type") == "PerformanceEvidence"]
    alg_by_pe = {}
    for r in relations:
        if r.get("type") == "HasPerformance":
            alg_by_pe[r.get("target", "")] = r.get("source", "")

    for pe in pe_entities:
        alg = alg_by_pe.get(pe.get("name", ""), "")
        inst = pe.get("benchmark_instance", "")
        obj = pe.get("objective", "")
        if alg and inst:
            combo_key = f"({alg}, {inst}, {obj})"
            existing = kb.get_evidence_by_instance(inst, obj)
            if not existing:
                new_combinations.append(combo_key)

    # 也检查传统 (algorithm, benchmark) 组合
    for r in relations:
        if r.get("type") in ("EvaluatedOn", "SuperiorTo"):
            alg = r.get("source", "")
            bm = r.get("benchmark", "")
            if alg and bm and not kb.has_combination(alg, bm):
                combo_key = f"({alg}, {bm})"
                if combo_key not in new_combinations:
                    new_combinations.append(combo_key)

    # 覆盖评分
    coverage_score = 0.0
    if new_algorithms:
        coverage_score += 0.3 * min(len(new_algorithms) / 3, 1.0)
    if new_problems:
        coverage_score += 0.3 * min(len(new_problems) / 2, 1.0)
    if new_combinations:
        coverage_score += 0.4 * min(len(new_combinations) / 5, 1.0)
    coverage_score = min(coverage_score, 1.0)

    return {
        "coverage_score": round(coverage_score, 2),
        "new_algorithms": new_algorithms,
        "new_problems": new_problems,
        "new_combinations": new_combinations,
    }


# ============================================================
# 四维度增益评分 Agent（v3 新增）
# ============================================================

def calc_performance_gain_score(paper_result: dict, kb: KnowledgeBase,
                                perf_details: Optional[List[dict]] = None) -> dict:
    """
    性能提升增益：基于 PerformanceEvidence 计算论文相较 KB 的客观性能提升得分 (0-1)。

    评分逻辑：
    - 高可信度改进 (>5%, 可信度加权后 >2%)：每条 +0.25，封顶 1.0
    - 普通改进 (>0%)：每条 +0.15
    - 首次记录 + 有统计检验：每条 +0.15
    - 首次记录但可信度低：每条 +0.05
    """
    if perf_details is None:
        perf_details = calc_performance_gain(paper_result, kb)

    score = 0.0
    reasons = []
    improvements = [g for g in perf_details if g.get("type") == "improvement"]
    first_records = [g for g in perf_details if g.get("type") == "first_record"]

    for g in improvements:
        imp = g.get("improvement_pct", 0) or 0
        weighted = g.get("weighted_improvement_pct", imp)
        compat = g.get("condition_compatibility", 0.5)
        if weighted >= 2.0 and compat >= 0.5 and imp >= 5.0:
            score += 0.25
            reasons.append(
                f"{g['benchmark_instance']}[{g.get('objective', '')}] 提升 {imp:.1f}% "
                f"(加权 {weighted:.1f}%, 兼容 {compat})"
            )
        elif imp > 0:
            score += 0.15
            reasons.append(
                f"{g['benchmark_instance']}[{g.get('objective', '')}] 提升 {imp:.1f}%"
            )

    for g in first_records:
        cred = g.get("credibility_score", 0) or 0
        has_stat = g.get("has_statistical_test", False)
        if has_stat and cred >= 0.3:
            score += 0.15
            reasons.append(
                f"{g['benchmark_instance']}[{g.get('objective', '')}] 首次记录 "
                f"(可信度 {cred:.2f})"
            )
        else:
            score += 0.05
            reasons.append(
                f"{g['benchmark_instance']}[{g.get('objective', '')}] 首次记录 "
                f"(可信度待核实)"
            )

    score = min(score, 1.0)
    return {
        "score": round(score, 2),
        "reason": "；".join(reasons) if reasons else "未发现可量化性能增益",
        "improvements_count": len(improvements),
        "first_records_count": len(first_records),
    }


def calc_knowledge_expansion_gain(paper_result: dict, kb: KnowledgeBase) -> dict:
    """
    知识扩展增益：衡量论文为知识库引入的新实体数量与多样性 (0-1)。

    统计：新 Algorithm、新 Problem、新 Benchmark、新 Mechanism。
    """
    entities = paper_result.get("entities", [])
    new_algorithms = []
    new_problems = []
    new_benchmarks = []
    new_mechanisms = []

    known_mechs = kb.get_known_mechanisms()

    for e in entities:
        etype = e.get("type", "")
        name = e.get("name", "")
        if not name:
            continue

        if etype == "Algorithm" and not kb.has_algorithm(name):
            new_algorithms.append(name)
        elif etype == "Problem" and not kb.has_problem(name):
            new_problems.append(name)
        elif etype == "Benchmark" and name not in kb.state.get("benchmarks", {}):
            new_benchmarks.append(name)
        elif etype == "Mechanism":
            mech_name = name.lower()
            desc = (e.get("mechanism_abstraction") or e.get("mechanism_description") or "").lower()
            if mech_name not in known_mechs and desc not in known_mechs:
                new_mechanisms.append(name)

    # 计算得分：每类新实体按权重累加，封顶 1.0
    score = 0.0
    score += min(len(new_algorithms) / 3, 1.0) * 0.25
    score += min(len(new_problems) / 2, 1.0) * 0.25
    score += min(len(new_benchmarks) / 2, 1.0) * 0.20
    score += min(len(new_mechanisms) / 3, 1.0) * 0.30
    score = min(score, 1.0)

    reason_parts = []
    if new_algorithms:
        reason_parts.append(f"新算法 {len(new_algorithms)} 个")
    if new_problems:
        reason_parts.append(f"新问题 {len(new_problems)} 个")
    if new_benchmarks:
        reason_parts.append(f"新 Benchmark {len(new_benchmarks)} 个")
    if new_mechanisms:
        reason_parts.append(f"新机制 {len(new_mechanisms)} 个")

    return {
        "score": round(score, 2),
        "reason": "，".join(reason_parts) if reason_parts else "未引入新实体",
        "new_algorithms": new_algorithms,
        "new_problems": new_problems,
        "new_benchmarks": new_benchmarks,
        "new_mechanisms": new_mechanisms,
    }


def calc_problem_coverage_gain(paper_result: dict, kb: KnowledgeBase) -> dict:
    """
    问题覆盖增益：衡量论文在问题维度上的覆盖扩展 (0-1)。

    统计：
    - 全新 Problem 实体
    - 已有 Problem 的新 variant / 新约束 / 新目标
    """
    entities = paper_result.get("entities", [])
    new_problems = []
    extended_problems = []

    known_objectives = kb.get_known_objectives()

    for e in entities:
        if e.get("type") != "Problem":
            continue
        name = e.get("name", "")
        if not name:
            continue

        if not kb.has_problem(name):
            new_problems.append(name)
            continue

        # 检查已有问题是否有新目标/约束/变体
        existing = kb.state["problems"].get(name, {})
        ext = []

        new_objs = [
            obj for obj in (e.get("problem_objective") or [])
            if obj.lower() not in known_objectives
        ]
        if new_objs:
            ext.append(f"新目标 {', '.join(new_objs)}")

        existing_constraints = {c.lower() for c in existing.get("constraints") or []}
        new_constraints = [
            c for c in (e.get("constraints") or [])
            if c.lower() not in existing_constraints
        ]
        if new_constraints:
            ext.append(f"新约束 {len(new_constraints)} 条")

        if e.get("variant") and e.get("variant") != existing.get("variant", ""):
            ext.append(f"变体 {e.get('variant')}")

        if ext:
            extended_problems.append({"name": name, "extensions": ext})

    score = 0.0
    score += min(len(new_problems) / 2, 1.0) * 0.5
    score += min(len(extended_problems) / 2, 1.0) * 0.5
    score = min(score, 1.0)

    reason_parts = []
    if new_problems:
        reason_parts.append(f"新问题 {len(new_problems)} 个")
    if extended_problems:
        reason_parts.append(f"问题扩展 {len(extended_problems)} 个")

    return {
        "score": round(score, 2),
        "reason": "，".join(reason_parts) if reason_parts else "未扩展问题覆盖",
        "new_problems": new_problems,
        "extended_problems": extended_problems,
    }


def calc_method_innovation_gain(paper_result: dict, kb: KnowledgeBase) -> dict:
    """
    方法创新增益：基于提取的 Mechanism 与 Algorithm，由评分 LLM 打分 (0-1)。

    评分关注：
    - 是否引入新的搜索/优化机制
    - 是否对已有机制进行非平凡组合或改进
    - 是否具备跨问题迁移的潜力
    """
    entities = paper_result.get("entities", [])
    algorithms = [e for e in entities if e.get("type") == "Algorithm"]
    mechanisms = [e for e in entities if e.get("type") == "Mechanism"]

    if not algorithms and not mechanisms:
        return {"score": 0.0, "reason": "未提取到算法或机制实体", "llm_used": False}

    known_mechs = sorted(kb.get_known_mechanisms())

    desc_lines = []
    desc_lines.append("论文方法概要：")
    for alg in algorithms:
        desc_lines.append(
            f"- 算法: {alg.get('name', '')}; "
            f"类别: {alg.get('category', '')}; "
            f"基础算法: {alg.get('base_algorithm') or []}; "
            f"核心机制: {alg.get('core_mechanism', '')}; "
            f"创新组件: {alg.get('innovation_components') or alg.get('components') or []}"
        )
    for mech in mechanisms:
        desc_lines.append(
            f"- 机制: {mech.get('name', '')}; "
            f"类型: {mech.get('mechanism_type', '')}; "
            f"抽象: {mech.get('mechanism_abstraction', '')}; "
            f"描述: {mech.get('mechanism_description', '')}"
        )

    desc_lines.append("\n知识库已有机制（供参考）：")
    desc_lines.extend(f"- {m}" for m in known_mechs[:30])
    if len(known_mechs) > 30:
        desc_lines.append(f"... 等共 {len(known_mechs)} 个机制")

    prompt = f"""你是一位算法知识评估专家。请评估以下论文在“方法创新”维度上的增益，输出 0-1 之间的分数。

评分标准：
- 0.0-0.2：常规组合，无明显新方法
- 0.3-0.5：对已有机制做了有意义的改进或新组合
- 0.6-0.8：引入新机制或显著改进现有范式
- 0.9-1.0：突破性方法创新，具有强迁移潜力

{chr(10).join(desc_lines)}

请返回严格 JSON 格式（不要 ```json``` 包裹）：
{{"score": 0.75, "reason": "简要说明创新点与评分理由"}}
"""

    try:
        client, model, temperature = create_evaluation_llm_client()
        extra_body = _provider_extra_body(getattr(client, "base_url", ""))
        kwargs = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        if extra_body:
            kwargs["extra_body"] = extra_body
        resp = client.chat.completions.create(**kwargs)
        scores = json.loads(resp.choices[0].message.content)
        score = float(scores.get("score", 0))
        reason = scores.get("reason", "")
        llm_used = True
    except Exception as e:
        logger.warning("方法创新 LLM 评分失败: %s", e)
        score = 0.0
        reason = f"LLM 评分失败({e})，默认 0 分"
        llm_used = False

    return {
        "score": round(max(0.0, min(1.0, score)), 2),
        "reason": reason,
        "llm_used": llm_used,
    }


def calc_dimension_scores(paper_result: dict, kb: KnowledgeBase,
                          perf_details: Optional[List[dict]] = None) -> dict:
    """
    综合四维度增益评分。

    返回包含 performance_gain、problem_coverage_gain、method_innovation_gain、
    knowledge_expansion_gain 以及 overall_score 的字典。
    """
    perf = calc_performance_gain_score(paper_result, kb, perf_details)
    know = calc_knowledge_expansion_gain(paper_result, kb)
    prob = calc_problem_coverage_gain(paper_result, kb)
    meth = calc_method_innovation_gain(paper_result, kb)

    # 综合得分：性能与方法各占 0.3，知识扩展与问题覆盖各占 0.2
    overall = round(
        0.30 * perf["score"]
        + 0.30 * meth["score"]
        + 0.20 * know["score"]
        + 0.20 * prob["score"],
        2,
    )

    return {
        "performance_gain": perf,
        "knowledge_expansion_gain": know,
        "problem_coverage_gain": prob,
        "method_innovation_gain": meth,
        "overall_score": overall,
    }


def calc_cross_domain_potential(paper_result: dict) -> dict:
    """
    跨界孵化评分（仅对非调度论文或无调度实验数据的论文）。
    Potential = 0.4*S + 0.4*M + 0.2*T
    """
    entities = paper_result.get("entities", [])
    relations = paper_result.get("relations", [])

    # 判断是否有调度实验数据
    has_scheduling_data = False
    for e in entities:
        if e.get("type") == "Problem" and e.get("alpha_beta_gamma"):
            has_scheduling_data = True
            break
    for r in relations:
        if r.get("type") in ("EvaluatedOn", "SuperiorTo", "HasPerformance") and (
            r.get("benchmark") or r.get("type") == "HasPerformance"
        ):
            has_scheduling_data = True
            break

    if has_scheduling_data:
        return {"applicable": False, "reason": "论文包含调度实验数据，走实证增益轨道"}

    paper_desc = ""
    for e in entities:
        paper_desc += f"- {e.get('type', '')}: {e.get('name', '')} - {e.get('description', '')}\n"

    prompt = f"""请评估以下论文技术对生产调度领域的跨界迁移潜力，从三个维度打分(0-1)：

1. 结构同构性 (S): 问题本质是否属于离散优化/组合优化/搜索问题？
2. 机制互补性 (M): 是否具有搜索机制、启发式机制、策略优化机制？
3. 迁移可行性 (T): 已有跨领域成功案例数量或相似概念出现频率？

论文技术概要：
{paper_desc}

返回严格JSON格式（不要```json```包裹），请确保输出合法的json：
{{"S": 0.8, "M": 0.7, "T": 0.6, "reasoning": "简要说明"}}
"""

    try:
        client, model, llm_temperature = create_evaluation_llm_client()
        extra_body = _provider_extra_body(getattr(client, "base_url", ""))
        kwargs = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": llm_temperature,
            "response_format": {"type": "json_object"},
        }
        if extra_body:
            kwargs["extra_body"] = extra_body
        resp = client.chat.completions.create(**kwargs)
        scores = json.loads(resp.choices[0].message.content)
        S = float(scores.get("S", 0))
        M = float(scores.get("M", 0))
        T = float(scores.get("T", 0))
        potential = 0.4 * S + 0.4 * M + 0.2 * T
    except Exception as e:
        S, M, T = 0.5, 0.5, 0.3
        potential = 0.4 * S + 0.4 * M + 0.2 * T
        scores = {"reasoning": f"LLM评估失败({e})，使用默认值"}
        logger.warning("跨界孵化LLM评分失败: %s", e)

    if potential >= 0.6:
        decision = "high_potential"
        label = "高潜力技术储备"
    elif potential >= 0.4:
        decision = "observe"
        label = "待观察"
    else:
        decision = "reject"
        label = "不收录"

    return {
        "applicable": True,
        "S": round(S, 2), "M": round(M, 2), "T": round(T, 2),
        "potential": round(potential, 2),
        "decision": decision, "label": label,
        "reasoning": scores.get("reasoning", ""),
    }


# ============================================================
# 冲突检测（v2 证据化版本）
# ============================================================
def detect_conflicts(paper_result: dict, kb: KnowledgeBase) -> list:
    """
    检测冲突：相同 Benchmark 实例+目标上数值矛盾。
    v2：检查条件兼容性后判断是否为真正冲突。
    """
    conflicts = []
    entities = paper_result.get("entities", [])

    pe_entities = [e for e in entities if e.get("type") == "PerformanceEvidence"]

    for pe in pe_entities:
        objective_value = pe.get("objective_value")
        if objective_value is None or objective_value == 0:
            continue

        benchmark_instance = pe.get("benchmark_instance", "")
        objective = pe.get("objective", "")

        existing_evidences = kb.get_evidence_by_instance(benchmark_instance, objective)
        for existing in existing_evidences:
            compat = check_condition_compatibility(pe, existing)
            if not compat["compatible"]:
                continue  # 条件不可比，不算冲突

            existing_value = existing.get("objective_value")
            if existing_value is None:
                continue

            # 同一算法给出不同结果 → 冲突
            if pe.get("name") and existing.get("algorithm"):
                algo_new = ""
                # 从 paper_result 的 relations 中找算法
                for r in paper_result.get("relations", []):
                    if r.get("type") == "HasPerformance" and r.get("target") == pe.get("name"):
                        algo_new = r.get("source", "")
                        break

                if algo_new == existing.get("algorithm"):
                    if abs(objective_value - existing_value) / max(existing_value, 1) > 0.05:
                        conflicts.append({
                            "type": "same_algorithm_different_value",
                            "benchmark_instance": benchmark_instance,
                            "objective": objective,
                            "existing_value": existing_value,
                            "new_value": objective_value,
                            "existing_algorithm": existing.get("algorithm", ""),
                            "new_algorithm": algo_new,
                            "existing_paper": existing.get("source_paper", ""),
                            "condition_compatibility": compat["score"],
                            "warnings": compat["warnings"],
                        })
                        logger.warning("冲突: 同算法不同值, algo=%s, instance=%s, %s vs %s",
                                     algo_new, benchmark_instance, existing_value, objective_value)

    # 也检查传统关系冲突（向后兼容）
    legacy_conflicts = _detect_legacy_conflicts(paper_result, kb)
    conflicts.extend(legacy_conflicts)

    return conflicts


def _detect_legacy_conflicts(paper_result: dict, kb: KnowledgeBase) -> list:
    """向后兼容：从传统关系中检测冲突。"""
    conflicts = []
    relations = paper_result.get("relations", [])
    for r in relations:
        if r.get("type") != "SuperiorTo":
            continue
        benchmark = r.get("benchmark", "")
        makespan = r.get("makespan")
        if not benchmark or makespan is None or makespan == 0:
            continue
        sota = kb.get_sota(benchmark)
        if not sota or sota.get("sota_makespan") is None:
            continue
        if makespan >= sota["sota_makespan"]:
            continue
        if r.get("source") == sota.get("sota_algorithm"):
            conflicts.append({
                "type": "same_algorithm_different_value_legacy",
                "benchmark": benchmark,
                "existing_value": sota["sota_makespan"],
                "new_value": makespan,
                "existing_paper": sota.get("source_paper", ""),
            })
    return conflicts


# ============================================================
# 主评估函数
# ============================================================
def evaluate_paper(paper_result: dict, kb_path: str = "kb/kb_state.json") -> dict:
    """
    评估一篇论文的增益向量，输出决策（v2 证据化版本）。

    返回:
    {
        "track": "empirical" | "cross_domain" | "no_gain",
        "gain_vector": {
            "performance": [...],
            "novelty": {...},
            "coverage": {...}
        },
        "cross_domain_potential": {...} | null,
        "conflicts": [...],
        "decision": "accept" | "observe" | "reject",
        "decision_reason": "...",
        "evolution_log": {...}
    }
    """
    kb = KnowledgeBase(kb_path)

    entities = paper_result.get("entities", [])
    relations = paper_result.get("relations", [])

    # Step 1: 实体对齐 - 确定轨道
    has_scheduling_data = False
    for e in entities:
        if e.get("type") == "Problem" and e.get("alpha_beta_gamma"):
            has_scheduling_data = True
            break
    for e in entities:
        if e.get("type") == "PerformanceEvidence" and e.get("objective_value"):
            has_scheduling_data = True
            break
    for r in relations:
        if r.get("type") in ("EvaluatedOn", "SuperiorTo", "HasPerformance"):
            if r.get("benchmark") or r.get("type") == "HasPerformance":
                has_scheduling_data = True
                break

    track = "empirical" if has_scheduling_data else "cross_domain"
    logger.info("轨道判定: %s", track)

    # Step 2: 增益计算
    perf_gain = calc_performance_gain(paper_result, kb)
    novelty_gain = calc_novelty_gain(paper_result, kb)
    coverage_gain = calc_coverage_gain(paper_result, kb)

    # Step 3: 四维度综合评分（v3 新增）
    dimension_scores = calc_dimension_scores(paper_result, kb, perf_gain)

    # Step 4: 跨界孵化
    cross_domain = None
    if not has_scheduling_data:
        cross_domain = calc_cross_domain_potential(paper_result)

    # Step 5: 冲突检测
    conflicts = detect_conflicts(paper_result, kb)

    # Step 6: 决策（v2 增强版）
    if track == "cross_domain":
        if cross_domain and cross_domain.get("decision") == "high_potential":
            decision = "accept"
            reason = f"跨界孵化Potential={cross_domain['potential']}>=0.6"
        elif cross_domain and cross_domain.get("decision") == "observe":
            decision = "observe"
            reason = f"跨界孵化Potential={cross_domain['potential']}在0.4-0.6之间，待观察"
        else:
            decision = "reject"
            reason = f"跨界孵化Potential={cross_domain.get('potential', 0):.2f}<0.4"
    else:
        # 实证增益轨道：综合三维增益
        # v2: 区分不同类型的性能增益
        improvements = [g for g in perf_gain if g.get("type") == "improvement"
                       and g.get("improvement_pct", 0) > 0]
        first_records = [g for g in perf_gain if g.get("type") == "first_record"]
        incomparable = [g for g in perf_gain if g.get("type") == "incomparable"]

        # 计算有效增益数（加权可信度）
        high_credibility_improvements = [
            g for g in improvements
            if g.get("weighted_improvement_pct", 0) > 2.0
            and g.get("condition_compatibility", 0) >= 0.5
        ]

        novelty_score = novelty_gain.get("novelty_score", 0)
        coverage_score = coverage_gain.get("coverage_score", 0)

        if high_credibility_improvements:
            decision = "accept"
            parts = []
            for g in high_credibility_improvements[:3]:
                parts.append(
                    f"在{g['benchmark_instance']}[{g.get('objective','')}]上提升"
                    f"{g['improvement_pct']}%"
                    f"(可信度={g.get('new_credibility',0):.1f})"
                )
            reason = "；".join(parts)
        elif first_records:
            decision = "accept"
            high_cred_first = [
                g for g in first_records
                if g.get("credibility_score", 0) >= 0.3 and g.get("has_statistical_test")
            ]
            if high_cred_first:
                reason = (f"首次记录{len(high_cred_first)}条高质量性能证据"
                         f"(有统计检验，可信度≥0.3)")
            else:
                reason = (f"首次记录{len(first_records)}条性能证据"
                         f"（注：部分证据可信度偏低，建议核实原文数据）")
        elif incomparable and len(incomparable) >= 3:
            decision = "observe"
            reason = (f"发现{len(incomparable)}条性能数据但实验条件与KB已有证据不可比，"
                     f"暂存为待观察")
        elif novelty_score >= 0.3:
            decision = "accept"
            nm = novelty_gain.get("novel_mechanisms", [])
            reason = f"新颖性增益={novelty_score}，新机制: {', '.join(nm[:3])}"
        elif coverage_score >= 0.3:
            decision = "accept"
            nc = coverage_gain.get("new_combinations", [])
            reason = f"覆盖增益={coverage_score}，新组合: {', '.join(nc[:3])}"
        else:
            decision = "reject"
            reason = f"三维增益均低，无实质增益"

    # 演化日志
    evolution_log = {
        "timestamp": datetime.now().isoformat(),
        "source_paper": paper_result.get("source", ""),
        "track": track,
        "decision": decision,
        "reason": reason,
        "gain_summary": {
            "performance_gains": len(perf_gain),
            "improvements": len([g for g in perf_gain if g.get("type") == "improvement"]),
            "first_records": len([g for g in perf_gain if g.get("type") == "first_record"]),
            "incomparable": len([g for g in perf_gain if g.get("type") == "incomparable"]),
            "novelty_score": novelty_gain.get("novelty_score", 0),
            "coverage_score": coverage_gain.get("coverage_score", 0),
        },
        "dimension_scores": dimension_scores,
        "conflicts": conflicts,
    }

    result = {
        "track": track,
        "gain_vector": {
            "performance": perf_gain,
            "novelty": novelty_gain,
            "coverage": coverage_gain,
        },
        "dimension_scores": dimension_scores,
        "cross_domain_potential": cross_domain,
        "conflicts": conflicts,
        "decision": decision,
        "decision_reason": reason,
        "evolution_log": evolution_log,
    }

    logger.info("评估完成(v2): decision=%s, reason=%s", decision, reason)

    if decision == "accept":
        kb.update_from_paper(paper_result, result)
        print(f"   📝 知识库已更新")
    else:
        logger.info("知识库未更新(decision=%s)", decision)

    return result


def build_evaluation_audit(
    paper_result: dict,
    evaluation: dict,
    kb_path: str,
    input_path: Optional[str] = None,
    source_path: Optional[str] = None,
) -> dict:
    """
    从完整评估结果中构造一份精简但信息丰富的审计日志。

    返回的 audit 包含：基础元信息、四维度评分详情、性能/新颖/覆盖摘要、
    跨界迁移摘要、冲突统计等关键字段，便于人工快速复查评估结论。
    """
    dimension_scores = evaluation.get("dimension_scores", {})

    # 性能证据摘要
    perf_gain = evaluation.get("gain_vector", {}).get("performance", [])
    improvements = [g for g in perf_gain if g.get("type") == "improvement"]
    first_records = [g for g in perf_gain if g.get("type") == "first_record"]
    incomparable = [g for g in perf_gain if g.get("type") == "incomparable"]

    top_improvements = []
    for g in sorted(
        improvements,
        key=lambda x: x.get("improvement_pct", 0),
        reverse=True,
    )[:5]:
        top_improvements.append({
            "benchmark_instance": g.get("benchmark_instance", ""),
            "objective": g.get("objective", ""),
            "algorithm": g.get("algorithm", ""),
            "improvement_pct": g.get("improvement_pct"),
            "weighted_improvement_pct": g.get("weighted_improvement_pct"),
            "condition_compatibility": g.get("condition_compatibility"),
            "credibility_score": g.get("new_credibility"),
        })

    # 新颖性摘要
    novelty = evaluation.get("gain_vector", {}).get("novelty", {})
    novelty_summary = {
        "novelty_score": novelty.get("novelty_score"),
        "novel_mechanisms": novelty.get("novel_mechanisms", [])[:5],
        "novel_objectives": novelty.get("novel_objectives", [])[:5],
        "novel_problems": novelty.get("novel_problems", [])[:5],
        "novel_mechanisms_count": len(novelty.get("novel_mechanisms", [])),
    }

    # 覆盖摘要
    coverage = evaluation.get("gain_vector", {}).get("coverage", {})
    coverage_summary = {
        "coverage_score": coverage.get("coverage_score"),
        "new_algorithms": coverage.get("new_algorithms", [])[:5],
        "new_problems": coverage.get("new_problems", [])[:5],
        "new_combinations": coverage.get("new_combinations", [])[:5],
        "new_algorithms_count": len(coverage.get("new_algorithms", [])),
        "new_problems_count": len(coverage.get("new_problems", [])),
        "new_combinations_count": len(coverage.get("new_combinations", [])),
    }

    # 跨界迁移摘要
    cross_domain = evaluation.get("cross_domain_potential")
    cross_domain_summary = None
    if cross_domain and cross_domain.get("applicable"):
        cross_domain_summary = {
            "applicable": True,
            "S": cross_domain.get("S"),
            "M": cross_domain.get("M"),
            "T": cross_domain.get("T"),
            "potential": cross_domain.get("potential"),
            "decision": cross_domain.get("decision"),
            "reasoning": cross_domain.get("reasoning", "")[:200],
        }

    # 冲突统计
    conflicts = evaluation.get("conflicts", [])
    conflict_types = {}
    for c in conflicts:
        ctype = c.get("type", "unknown")
        conflict_types[ctype] = conflict_types.get(ctype, 0) + 1

    return {
        "timestamp": datetime.now().isoformat(),
        "source": source_path or paper_result.get("source", ""),
        "input_path": input_path or "",
        "kb_path": kb_path,
        "track": evaluation.get("track"),
        "decision": evaluation.get("decision"),
        "decision_reason": evaluation.get("decision_reason"),
        "overall_score": dimension_scores.get("overall_score"),
        "dimension_scores": dimension_scores,
        "dimension_scores_summary": {
            k: v.get("score")
            for k, v in dimension_scores.items()
            if isinstance(v, dict) and "score" in v
        },
        "performance_summary": {
            "total_perf_evidence_count": len(perf_gain),
            "improvements_count": len(improvements),
            "first_records_count": len(first_records),
            "incomparable_count": len(incomparable),
            "top_improvements": top_improvements,
        },
        "novelty_summary": novelty_summary,
        "coverage_summary": coverage_summary,
        "cross_domain_summary": cross_domain_summary,
        "conflicts": {
            "conflicts_count": len(conflicts),
            "conflict_types": conflict_types,
            "conflict_list": [
                {
                    "type": c.get("type"),
                    "benchmark": c.get("benchmark"),
                    "message": c.get("message", "")[:200],
                }
                for c in conflicts[:10]
            ],
        },
        "evolution_log_summary": evaluation.get("evolution_log", {}).get(
            "gain_summary", {}
        ),
    }


# ============================================================
# CLI
# ============================================================
def main():
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="评估增益器 (v2 证据化版本)")
    parser.add_argument("input", help="scheduler_extract 输出的 JSON 文件路径")
    parser.add_argument("-k", "--kb", default="kb/kb_state.json", help="知识库状态文件路径")
    parser.add_argument("-v", "--verbose", action="store_true", help="启用详细日志输出")
    args = parser.parse_args()

    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"❌ 文件不存在: {input_path}")
        sys.exit(1)

    paper_result = json.loads(input_path.read_text(encoding="utf-8"))

    print("=" * 55)
    print("  评估增益器 (v2 证据化)")
    print("=" * 55)

    result = evaluate_paper(paper_result, args.kb)

    print(f"\n📊 评估结果:")
    print(f"   轨道: {result['track']}")
    print(f"   决策: {result['decision']}")
    print(f"   原因: {result['decision_reason']}")

    perf = result["gain_vector"]["performance"]
    if perf:
        print(f"\n   性能证据 ({len(perf)} 条):")
        for g in perf:
            gtype = g.get("type", "?")
            if gtype == "improvement":
                print(f"     📈 {g['benchmark_instance']}[{g.get('objective','')}]: "
                      f"{g['existing_value']}→{g['objective_value']} "
                      f"({g['improvement_pct']:+.1f}%, "
                      f"兼容性={g.get('condition_compatibility','?')})")
            elif gtype == "first_record":
                print(f"     🆕 {g['benchmark_instance']}[{g.get('objective','')}]: "
                      f"首次记录={g['objective_value']} "
                      f"(可信度={g.get('credibility_score','?')})")
            elif gtype == "incomparable":
                print(f"     ⚠️ {g['benchmark_instance']}: "
                      f"条件不可比 (兼容性={g.get('compatibility_score','?')})")
            else:
                # legacy
                imp = g.get("improvement_pct")
                if imp is not None:
                    print(f"     📈 [旧格式] {g.get('benchmark','')}: "
                          f"提升{imp}%")
                else:
                    print(f"     🆕 [旧格式] {g.get('benchmark','')}: "
                          f"首次记录")

    print(f"\n   新颖性: {result['gain_vector']['novelty']['novelty_score']}")
    print(f"   覆盖度: {result['gain_vector']['coverage']['coverage_score']}")

    ds = result.get("dimension_scores", {})
    if ds:
        print(f"\n   四维度综合评分:")
        print(f"     性能提升增益: {ds.get('performance_gain', {}).get('score', 0)}")
        print(f"     知识扩展增益: {ds.get('knowledge_expansion_gain', {}).get('score', 0)}")
        print(f"     问题覆盖增益: {ds.get('problem_coverage_gain', {}).get('score', 0)}")
        print(f"     方法创新增益: {ds.get('method_innovation_gain', {}).get('score', 0)}")
        print(f"     综合得分: {ds.get('overall_score', 0)}")

    if result["cross_domain_potential"]:
        cd = result["cross_domain_potential"]
        print(f"\n   跨界孵化: S={cd.get('S','?')}, M={cd.get('M','?')}, "
              f"T={cd.get('T','?')}, Potential={cd.get('potential','?')}")

    out_path = input_path.parent / "evaluation_result.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n✅ 评估结果已保存: {out_path}")


if __name__ == "__main__":
    main()
