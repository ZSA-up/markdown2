"""
模块3：评估增益器 —— 判断论文是否值得收录（决策中枢）
======================================================
输入一篇结构化论文（scheduler_extract.py 的输出），
输出增益向量及决策结果。

增益类型：
- 性能增益 (Performance Gain): 相同Benchmark上对SOTA的改进幅度
- 新颖性增益 (Novelty Gain): 首次引入的新算法范式或新目标/约束
- 覆盖增益 (Coverage Gain): 填补图谱中缺失的(问题,算法,Benchmark)组合

跨界孵化评分：
- Potential = 0.4*S + 0.4*M + 0.2*T
"""

import json
import logging
import os
import re
from pathlib import Path
from datetime import datetime
from typing import Optional

logger = logging.getLogger("gain_evaluator")


# ============================================================
# 知识库状态（从 JSON 文件加载，后续替换为 Neo4j 查询）
# ============================================================
class KnowledgeBase:
    """知识库状态查询接口。MVP 阶段用 JSON 文件模拟，后续替换为 Neo4j。"""

    def __init__(self, kb_path: str = "kb/kb_state.json"):
        self.kb_path = Path(kb_path)
        self.state = self._load()

    def _load(self) -> dict:
        if self.kb_path.exists():
            state = json.loads(self.kb_path.read_text(encoding="utf-8"))
            logger.info("知识库加载: %s, 已有 algorithms=%d, problems=%d, benchmarks=%d, relations=%d, papers=%d",
                        self.kb_path,
                        len(state.get("algorithms", {})),
                        len(state.get("problems", {})),
                        len(state.get("benchmarks", {})),
                        len(state.get("relations", [])),
                        len(state.get("papers_indexed", [])))
            return state
        logger.info("知识库初始化(空): %s", self.kb_path)
        return {
            "algorithms": {},      # name -> {mechanisms, problems}
            "problems": {},        # name -> {alpha_beta_gamma, objectives}
            "benchmarks": {},      # name -> {sota_algorithm, sota_makespan}
            "relations": [],       # [{source, target, type, benchmark, ...}]
            "papers_indexed": [],  # [paper_source, ...]
        }

    def save(self):
        self.kb_path.parent.mkdir(parents=True, exist_ok=True)
        self.kb_path.write_text(
            json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        logger.debug("知识库已保存: %s", self.kb_path)

    def get_sota(self, benchmark: str) -> Optional[dict]:
        """获取某 Benchmark 上的当前 SOTA。"""
        sota = self.state["benchmarks"].get(benchmark)
        if sota:
            logger.debug("查询SOTA: benchmark=%s -> algorithm=%s, makespan=%s",
                         benchmark, sota.get("sota_algorithm"), sota.get("sota_makespan"))
        else:
            logger.debug("查询SOTA: benchmark=%s -> 无记录", benchmark)
        return sota

    def has_algorithm(self, name: str) -> bool:
        exists = name in self.state["algorithms"]
        logger.debug("查询算法: '%s' -> %s", name, "已存在" if exists else "新算法")
        return exists

    def has_problem(self, name: str) -> bool:
        exists = name in self.state["problems"]
        logger.debug("查询问题: '%s' -> %s", name, "已存在" if exists else "新问题")
        return exists

    def has_combination(self, algorithm: str, benchmark: str) -> bool:
        """检查 (算法, Benchmark) 组合是否已存在。"""
        for r in self.state["relations"]:
            if (r.get("source") == algorithm and
                r.get("benchmark") == benchmark and
                r.get("type") in ("EvaluatedOn", "SuperiorTo")):
                logger.debug("查询组合: (%s, %s) -> 已存在", algorithm, benchmark)
                return True
        logger.debug("查询组合: (%s, %s) -> 新组合", algorithm, benchmark)
        return False

    def get_known_mechanisms(self) -> set:
        """获取知识库中已有的算法机制集合。"""
        mechanisms = set()
        for alg_info in self.state["algorithms"].values():
            m = alg_info.get("core_mechanism", "")
            if m:
                mechanisms.add(m.lower())
            m2 = alg_info.get("search_mechanism", "")
            if m2:
                mechanisms.add(m2.lower())
        logger.debug("已知机制集合: %s", mechanisms if mechanisms else "(空)")
        return mechanisms

    def get_known_objectives(self) -> set:
        """获取知识库中已有的优化目标集合。"""
        objectives = set()
        for prob_info in self.state["problems"].values():
            for obj in prob_info.get("objectives", []):
                objectives.add(obj.lower())
        logger.debug("已知目标集合: %s", objectives if objectives else "(空)")
        return objectives

    def update_from_paper(self, paper_result: dict, decision: dict):
        """根据评估决策更新知识库状态。"""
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
                    "problems": [],
                }
                logger.info("更新算法: '%s' (core=%s, search=%s)",
                            name, e.get("core_mechanism", ""), e.get("search_mechanism", ""))
            elif etype == "Problem":
                self.state["problems"][name] = {
                    "alpha_beta_gamma": e.get("alpha_beta_gamma", ""),
                    "objectives": [],
                }
                logger.info("更新问题: '%s' (abg=%s)", name, e.get("alpha_beta_gamma", ""))
            elif etype == "Benchmark":
                if name not in self.state["benchmarks"]:
                    self.state["benchmarks"][name] = {}
                    logger.info("新增Benchmark: '%s'", name)

        # 更新关系和 SOTA（去重）
        existing_keys = set()
        for er in self.state["relations"]:
            key = f"{er.get('source')}|{er.get('type')}|{er.get('target')}|{er.get('benchmark', '')}"
            existing_keys.add(key)

        new_rel_count = 0
        for r in relations:
            rtype = r.get("type", "")
            benchmark = r.get("benchmark", "")
            makespan = r.get("makespan")

            # 去重：相同 source+type+target+benchmark 不重复添加
            rkey = f"{r.get('source')}|{rtype}|{r.get('target')}|{benchmark}"
            if rkey not in existing_keys:
                self.state["relations"].append(r)
                existing_keys.add(rkey)
                new_rel_count += 1
                logger.debug("新增关系: %s", rkey)

            # 更新 SOTA
            if rtype == "SuperiorTo" and benchmark and makespan:
                current = self.state["benchmarks"].get(benchmark, {})
                current_sota = current.get("sota_makespan")
                if current_sota is None or makespan < current_sota:
                    self.state["benchmarks"][benchmark] = {
                        "sota_algorithm": r.get("source", ""),
                        "sota_makespan": makespan,
                        "updated_at": datetime.now().isoformat(),
                        "source_paper": paper_result.get("source", ""),
                    }
                    logger.info("SOTA更新: benchmark=%s, algorithm=%s, makespan=%s (旧值=%s)",
                                benchmark, r.get("source", ""), makespan, current_sota)

            elif rtype == "EvaluatedOn" and benchmark and makespan:
                current = self.state["benchmarks"].get(benchmark, {})
                if "sota_makespan" not in current:
                    self.state["benchmarks"][benchmark] = {
                        "sota_algorithm": r.get("source", ""),
                        "sota_makespan": makespan,
                        "updated_at": datetime.now().isoformat(),
                        "source_paper": paper_result.get("source", ""),
                    }
                    logger.info("SOTA首次记录: benchmark=%s, algorithm=%s, makespan=%s",
                                benchmark, r.get("source", ""), makespan)

        logger.info("关系更新: 新增 %d 条, 总计 %d 条", new_rel_count, len(self.state["relations"]))

        self.state["papers_indexed"] = list(set(
            self.state.get("papers_indexed", []) + [paper_result.get("source", "")]
        ))
        self.save()


# ============================================================
# 增益计算
# ============================================================
def calc_performance_gain(paper_result: dict, kb: KnowledgeBase) -> dict:
    """
    性能增益：在相同 Benchmark 上对现有 SOTA 的改进幅度。
    返回 {benchmark, old_sota, new_value, improvement_pct} 列表。
    """
    gains = []
    relations = paper_result.get("relations", [])

    logger.info("计算性能增益: 检查 %d 条关系", len(relations))

    for r in relations:
        if r.get("type") not in ("SuperiorTo", "EvaluatedOn"):
            continue
        benchmark = r.get("benchmark", "")
        makespan = r.get("makespan")
        if not benchmark or makespan is None:
            logger.debug("跳过关系(缺benchmark/makespan): type=%s, benchmark=%s, makespan=%s",
                         r.get("type"), benchmark, makespan)
            continue

        sota = kb.get_sota(benchmark)
        if sota and sota.get("sota_makespan") is not None:
            old_makespan = sota["sota_makespan"]
            if old_makespan > 0:
                improvement = (old_makespan - makespan) / old_makespan * 100
                gains.append({
                    "benchmark": benchmark,
                    "old_sota_algorithm": sota.get("sota_algorithm", ""),
                    "old_sota_makespan": old_makespan,
                    "new_algorithm": r.get("source", ""),
                    "new_makespan": makespan,
                    "improvement_pct": round(improvement, 2),
                })
                logger.info("性能增益: benchmark=%s, %s(makespan=%s) -> %s(makespan=%s), 提升=%.2f%%",
                            benchmark, sota.get("sota_algorithm", ""), old_makespan,
                            r.get("source", ""), makespan, improvement)
        else:
            # 首次有数据，覆盖增益
            gains.append({
                "benchmark": benchmark,
                "old_sota_algorithm": None,
                "old_sota_makespan": None,
                "new_algorithm": r.get("source", ""),
                "new_makespan": makespan,
                "improvement_pct": None,  # 首次记录，无对比
            })
            logger.info("性能增益(首次记录): benchmark=%s, algorithm=%s, makespan=%s",
                        benchmark, r.get("source", ""), makespan)

    logger.info("性能增益计算完成: 共 %d 条增益记录", len(gains))
    return gains


def calc_novelty_gain(paper_result: dict, kb: KnowledgeBase) -> dict:
    """
    新颖性增益：首次引入调度领域的新算法范式或新目标/约束。
    使用规则 + LLM 评估。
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
            cm = e.get("core_mechanism", "").lower()
            sm = e.get("search_mechanism", "").lower()
            if cm and cm not in known_mechanisms:
                novel_mechanisms.append(e.get("core_mechanism", ""))
                logger.info("新颖机制: '%s' (不在已知集合中)", e.get("core_mechanism", ""))
            if sm and sm not in known_mechanisms:
                novel_mechanisms.append(e.get("search_mechanism", ""))
                logger.info("新颖机制: '%s' (不在已知集合中)", e.get("search_mechanism", ""))

        elif etype == "Objective":
            if name.lower() not in known_objectives:
                novel_objectives.append(name)
                logger.info("新颖目标: '%s'", name)

        elif etype == "Problem":
            if not kb.has_problem(name):
                novel_problems.append(name)
                logger.info("新颖问题: '%s'", name)

    # 新颖性评分
    novelty_score = 0.0
    if novel_mechanisms:
        novelty_score += 0.4 * min(len(novel_mechanisms) / 3, 1.0)
    if novel_objectives:
        novelty_score += 0.3 * min(len(novel_objectives) / 2, 1.0)
    if novel_problems:
        novelty_score += 0.3 * min(len(novel_problems) / 2, 1.0)
    novelty_score = min(novelty_score, 1.0)

    logger.info("新颖性增益: score=%.2f, novel_mechanisms=%s, novel_objectives=%s, novel_problems=%s",
                novelty_score, novel_mechanisms, novel_objectives, novel_problems)

    return {
        "novelty_score": round(novelty_score, 2),
        "novel_mechanisms": novel_mechanisms,
        "novel_objectives": novel_objectives,
        "novel_problems": novel_problems,
    }


def calc_coverage_gain(paper_result: dict, kb: KnowledgeBase) -> dict:
    """
    覆盖增益：填补了图谱中缺失的 (问题, 算法, Benchmark) 组合。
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

    for r in relations:
        if r.get("type") in ("EvaluatedOn", "SuperiorTo"):
            alg = r.get("source", "")
            bm = r.get("benchmark", "")
            if alg and bm and not kb.has_combination(alg, bm):
                new_combinations.append(f"({alg}, {bm})")

    # 覆盖评分
    coverage_score = 0.0
    if new_algorithms:
        coverage_score += 0.3 * min(len(new_algorithms) / 3, 1.0)
    if new_problems:
        coverage_score += 0.3 * min(len(new_problems) / 2, 1.0)
    if new_combinations:
        coverage_score += 0.4 * min(len(new_combinations) / 5, 1.0)
    coverage_score = min(coverage_score, 1.0)

    logger.info("覆盖增益: score=%.2f, new_algorithms=%s, new_problems=%s, new_combinations=%s",
                coverage_score, new_algorithms, new_problems, new_combinations)

    return {
        "coverage_score": round(coverage_score, 2),
        "new_algorithms": new_algorithms,
        "new_problems": new_problems,
        "new_combinations": new_combinations,
    }


def calc_cross_domain_potential(paper_result: dict) -> dict:
    """
    跨界孵化评分（仅对非调度论文或无调度实验数据的论文）。
    Potential = 0.4*S + 0.4*M + 0.2*T
    """
    from openai import OpenAI

    entities = paper_result.get("entities", [])
    relations = paper_result.get("relations", [])

    # 判断是否有调度实验数据
    has_scheduling_data = False
    for e in entities:
        if e.get("type") == "Problem" and e.get("alpha_beta_gamma"):
            has_scheduling_data = True
            break
    for r in relations:
        if r.get("type") in ("EvaluatedOn", "SuperiorTo") and r.get("benchmark"):
            has_scheduling_data = True
            break

    if has_scheduling_data:
        logger.info("跨界孵化: 不适用(论文包含调度实验数据，走实证增益轨道)")
        return {
            "applicable": False,
            "reason": "论文包含调度实验数据，走实证增益轨道",
        }

    logger.info("跨界孵化: 论文无调度实验数据，进入跨界孵化评估")

    # 使用 LLM 评估 S/M/T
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
        llm_timeout = float(os.environ.get("OPENAI_TIMEOUT", "120"))
        llm_temperature = float(os.environ.get("OPENAI_TEMPERATURE", "0.1"))
        client = OpenAI(
            api_key=os.environ.get("OPENAI_API_KEY"),
            base_url=os.environ.get("OPENAI_BASE_URL"),
            timeout=llm_timeout,
        )
        model = os.environ.get("OPENAI_MODEL", "deepseek-chat")

        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=llm_temperature,
            response_format={"type": "json_object"},
            extra_body={"enable_thinking": True},
        )
        scores = json.loads(resp.choices[0].message.content)
        S = float(scores.get("S", 0))
        M = float(scores.get("M", 0))
        T = float(scores.get("T", 0))
        potential = 0.4 * S + 0.4 * M + 0.2 * T
        logger.info("跨界孵化LLM评分: S=%.2f, M=%.2f, T=%.2f, Potential=%.2f, reasoning=%s",
                    S, M, T, potential, scores.get("reasoning", ""))
    except Exception as e:
        # LLM 不可用时，用简单规则
        S, M, T = 0.5, 0.5, 0.3
        potential = 0.4 * S + 0.4 * M + 0.2 * T
        scores = {"reasoning": f"LLM评估失败({e})，使用默认值"}
        logger.warning("跨界孵化LLM评分失败: %s, 使用默认值 S=0.5, M=0.5, T=0.3", e)

    # 决策
    if potential >= 0.6:
        decision = "high_potential"
        label = "高潜力技术储备"
    elif potential >= 0.4:
        decision = "observe"
        label = "待观察"
    else:
        decision = "reject"
        label = "不收录"

    logger.info("跨界孵化决策: potential=%.2f -> %s (%s)", potential, decision, label)

    return {
        "applicable": True,
        "S": round(S, 2),
        "M": round(M, 2),
        "T": round(T, 2),
        "potential": round(potential, 2),
        "decision": decision,
        "label": label,
        "reasoning": scores.get("reasoning", ""),
    }


# ============================================================
# 冲突检测
# ============================================================
def detect_conflicts(paper_result: dict, kb: KnowledgeBase) -> list:
    """
    检测冲突：相同 Benchmark 上数值矛盾。
    """
    conflicts = []
    relations = paper_result.get("relations", [])

    logger.info("冲突检测: 检查 %d 条关系", len(relations))

    for r in relations:
        if r.get("type") != "SuperiorTo":
            continue
        benchmark = r.get("benchmark", "")
        makespan = r.get("makespan")
        if not benchmark or makespan is None:
            continue

        sota = kb.get_sota(benchmark)
        if not sota or sota.get("sota_makespan") is None:
            continue

        # 新值更差 → 不冲突，只是不构成增益
        if makespan >= sota["sota_makespan"]:
            logger.debug("冲突检测: benchmark=%s, 新值(%s) >= 旧SOTA(%s), 不构成冲突",
                         benchmark, makespan, sota["sota_makespan"])
            continue

        # 新值更好 → 检查是否来自同一算法
        if r.get("source") == sota.get("sota_algorithm"):
            conflicts.append({
                "type": "same_algorithm_different_value",
                "benchmark": benchmark,
                "existing_value": sota["sota_makespan"],
                "new_value": makespan,
                "existing_paper": sota.get("source_paper", ""),
            })
            logger.warning("冲突检测: 同算法不同值, algorithm=%s, benchmark=%s, 旧值=%s, 新值=%s",
                           r.get("source"), benchmark, sota["sota_makespan"], makespan)

    if not conflicts:
        logger.info("冲突检测: 无冲突")
    return conflicts


# ============================================================
# 主评估函数
# ============================================================
def evaluate_paper(paper_result: dict, kb_path: str = "kb/kb_state.json") -> dict:
    """
    评估一篇论文的增益向量，输出决策。

    返回:
    {
        "track": "empirical" | "cross_domain" | "no_gain",
        "gain_vector": {
            "performance": {...},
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

    # Step 1: 实体对齐 - 确定轨道
    entities = paper_result.get("entities", [])
    relations = paper_result.get("relations", [])

    has_scheduling_data = False
    for e in entities:
        if e.get("type") == "Problem" and e.get("alpha_beta_gamma"):
            has_scheduling_data = True
            logger.info("实体对齐: 发现调度问题 '%s' (abg=%s), 判定为实证增益轨道",
                        e.get("name"), e.get("alpha_beta_gamma"))
            break
    for r in relations:
        if r.get("type") in ("EvaluatedOn", "SuperiorTo") and r.get("benchmark"):
            has_scheduling_data = True
            logger.info("实体对齐: 发现评测关系 (benchmark=%s), 判定为实证增益轨道", r.get("benchmark"))
            break

    track = "empirical" if has_scheduling_data else "cross_domain"
    logger.info("轨道判定: %s (has_scheduling_data=%s)", track, has_scheduling_data)

    # Step 2: 增益计算
    logger.info("开始三维增益计算...")
    perf_gain = calc_performance_gain(paper_result, kb)
    novelty_gain = calc_novelty_gain(paper_result, kb)
    coverage_gain = calc_coverage_gain(paper_result, kb)

    # Step 3: 跨界孵化（仅无调度数据时）
    cross_domain = None
    if not has_scheduling_data:
        logger.info("进入跨界孵化轨道")
        cross_domain = calc_cross_domain_potential(paper_result)
    else:
        logger.info("跳过跨界孵化(实证增益轨道)")

    # Step 4: 冲突检测
    conflicts = detect_conflicts(paper_result, kb)

    # Step 5: 决策
    logger.info("开始决策判定, track=%s", track)

    if track == "cross_domain":
        if cross_domain and cross_domain.get("decision") == "high_potential":
            decision = "accept"
            reason = f"跨界孵化Potential={cross_domain['potential']}>=0.6，{cross_domain['label']}"
        elif cross_domain and cross_domain.get("decision") == "observe":
            decision = "observe"
            reason = f"跨界孵化Potential={cross_domain['potential']}在0.4-0.6之间，待观察"
        else:
            decision = "reject"
            reason = f"跨界孵化Potential={cross_domain.get('potential', 0):.2f}<0.4，不收录"
    else:
        # 实证增益轨道：综合三维增益
        has_perf = any(g.get("improvement_pct") is not None and g["improvement_pct"] > 0 for g in perf_gain)
        has_perf_coverage = any(g.get("improvement_pct") is None for g in perf_gain)  # 首次记录
        novelty_score = novelty_gain.get("novelty_score", 0)
        coverage_score = coverage_gain.get("coverage_score", 0)

        logger.info("决策输入: has_perf=%s, has_perf_coverage=%s, novelty=%.2f, coverage=%.2f",
                    has_perf, has_perf_coverage, novelty_score, coverage_score)

        if has_perf or has_perf_coverage:
            decision = "accept"
            reason_parts = []
            for g in perf_gain:
                if g.get("improvement_pct") is not None and g["improvement_pct"] > 0:
                    reason_parts.append(
                        f"在{g['benchmark']}上Makespan降低{g['improvement_pct']}%"
                    )
                elif g.get("improvement_pct") is None:
                    reason_parts.append(f"首次记录{g['benchmark']}的评测数据")
            reason = "；".join(reason_parts) if reason_parts else "有性能增益"
            logger.info("决策: accept (性能增益), reason=%s", reason)
        elif novelty_score >= 0.3:
            decision = "accept"
            nm = novelty_gain.get("novel_mechanisms", [])
            reason = f"新颖性增益={novelty_score}，新机制: {', '.join(nm[:3])}"
            logger.info("决策: accept (新颖性增益), reason=%s", reason)
        elif coverage_score >= 0.3:
            decision = "accept"
            nc = coverage_gain.get("new_combinations", [])
            reason = f"覆盖增益={coverage_score}，新组合: {', '.join(nc[:3])}"
            logger.info("决策: accept (覆盖增益), reason=%s", reason)
        else:
            decision = "reject"
            reason = f"三维增益均低(性能={len(perf_gain)}, 新颖={novelty_score}, 覆盖={coverage_score})，无实质增益"
            logger.info("决策: reject (无实质增益), reason=%s", reason)

    # 演化日志
    evolution_log = {
        "timestamp": datetime.now().isoformat(),
        "source_paper": paper_result.get("source", ""),
        "track": track,
        "decision": decision,
        "reason": reason,
        "gain_summary": {
            "performance_gains": len(perf_gain),
            "novelty_score": novelty_gain.get("novelty_score", 0),
            "coverage_score": coverage_gain.get("coverage_score", 0),
        },
        "conflicts": conflicts,
    }

    result = {
        "track": track,
        "gain_vector": {
            "performance": perf_gain,
            "novelty": novelty_gain,
            "coverage": coverage_gain,
        },
        "cross_domain_potential": cross_domain,
        "conflicts": conflicts,
        "decision": decision,
        "decision_reason": reason,
        "evolution_log": evolution_log,
    }

    logger.info("评估完成: decision=%s, reason=%s", decision, reason)

    # 如果决定收录，更新知识库
    if decision == "accept":
        kb.update_from_paper(paper_result, result)
        print(f"   📝 知识库已更新")
        logger.info("知识库已更新(决策=accept)")
    else:
        logger.info("知识库未更新(决策=%s)", decision)

    return result


# ============================================================
# CLI
# ============================================================
def main():
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="评估增益器")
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
    print("  评估增益器")
    print("=" * 55)

    result = evaluate_paper(paper_result, args.kb)

    print(f"\n📊 评估结果:")
    print(f"   轨道: {result['track']}")
    print(f"   决策: {result['decision']}")
    print(f"   原因: {result['decision_reason']}")

    if result["gain_vector"]["performance"]:
        print(f"\n   性能增益:")
        for g in result["gain_vector"]["performance"]:
            if g.get("improvement_pct") is not None:
                print(f"     - {g['benchmark']}: {g['old_sota_makespan']} → {g['new_makespan']} ({g['improvement_pct']}%)")
            else:
                print(f"     - {g['benchmark']}: 首次记录 makespan={g['new_makespan']}")

    print(f"\n   新颖性: {result['gain_vector']['novelty']['novelty_score']}")
    print(f"   覆盖度: {result['gain_vector']['coverage']['coverage_score']}")

    if result["cross_domain_potential"]:
        cd = result["cross_domain_potential"]
        print(f"\n   跨界孵化: S={cd['S']}, M={cd['M']}, T={cd['T']}, Potential={cd['potential']}")

    # 保存评估结果
    out_path = input_path.parent / "evaluation_result.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n✅ 评估结果已保存: {out_path}")


if __name__ == "__main__":
    main()
