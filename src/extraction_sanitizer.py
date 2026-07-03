"""
提取层清洗器（Extraction Sanitizer）
====================================

对 Hyper-Extract 的原始输出进行后处理：
1. 按实体类型做字段白名单裁剪（解决字段污染问题）；
2. 将 Algorithm.innovation_components 拆分为独立的 Mechanism 实体；
3. 对跨领域论文补全 TransferAssessment 骨架实体；
4. 清洗关系（删除 dangling edge、去重）；
5. 输出格式统一的 paper_extracted.json 与清洗报告。

设计原则：只保证「结构化正确性」，不做业务判断。
"""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# 所有实体类型共享的通用字段
COMMON_FIELDS: Set[str] = {
    "name",
    "type",
    "aliases",
    "entity_id",
    "confidence",
    "evidence_sentence",
    "evidence_location",
    "evidence_type",
    "description",
}

# 每类实体允许的专属字段
TYPE_FIELDS: Dict[str, Set[str]] = {
    "Problem": {
        "alpha_beta_gamma",
        "variant",
        "constraints",
        "problem_objective",
        "problem_characteristics",
    },
    "Algorithm": {
        "category",
        "base_algorithm",
        "innovation_components",
        "core_mechanism",
        "search_mechanism",
        "mechanism_metadata",
        "main_contribution",
    },
    "PerformanceEvidence": {
        "objective_value",
        "objective",
        "benchmark_instance",
        "problem_scale",
        "baseline",
        "baseline_algorithm",
        "baseline_type",
        "comparison_result",
        "gap",
        "experiment_hardware",
        "experiment_stopping_criterion",
        "experiment_parameters",
        "credibility_runs",
        "credibility_statistical_test",
        "credibility_variance",
        "transferability_scale",
        "transferability_limitations",
    },
    "Benchmark": {
        "dataset_type",
        "source",
        "instances",
    },
    "Mechanism": {
        "mechanism_type",
        "mechanism_description",
        "mechanism_abstraction",
        "mechanism_bottleneck",
        "mechanism_principle",
        "mechanism_effect",
    },
    "TransferAssessment": {
        "structure_score",
        "mechanism_score",
        "transfer_score",
        "assessment_reasoning",
        "abstract_problem",
        "transferable_principle",
        "target_component",
    },
}

# 全部允许的实体类型
VALID_ENTITY_TYPES: Set[str] = set(TYPE_FIELDS.keys())

# 机制类型枚举
VALID_MECHANISM_TYPES: Set[str] = {
    "initialization",
    "local_search",
    "global_search",
    "encoding_strategy",
    "decoding_strategy",
    "parallelization",
    "selection",
    "crossover",
    "mutation",
    "rescheduling",
    "memory_structure",
    "neighborhood",
    "surrogate_model",
    "other",
}

# 从 innovation_components 文本推断 mechanism_type 的启发式规则
_MECHANISM_TYPE_PATTERNS: List[Tuple[str, str]] = [
    ("initialization", r"\b(initiali[sz]ation|init)\b"),
    ("local_search", r"\b(local search|local search engine|neighborhood search)\b"),
    ("global_search", r"\b(global search|population search)\b"),
    ("encoding_strategy", r"\b(encod(e|ing)|representation)\b"),
    ("decoding_strategy", r"\b(decod(e|ing)|scheduling generation scheme|SGS)\b"),
    ("parallelization", r"\b(parallel|GPU|CUDA|multi.?core|fork.?join|MapReduce)\b"),
    ("selection", r"\b(selection mechanism|selection operator|parent selection)\b"),
    ("crossover", r"\b(crossover|recombination)\b"),
    ("mutation", r"\b(mutation|mutate)\b"),
    ("rescheduling", r"\b(reschedul(e|ing)|reactive|dynamic response)\b"),
    ("memory_structure", r"\b(memory|tabu list|archive|elite set|pheromone)\b"),
    ("neighborhood", r"\b(neighborhood|neighbourhood|N(x)|move)\b"),
    ("surrogate_model", r"\b(surrogate|proxy|approximation model)\b"),
]


def _is_empty(value: Any) -> bool:
    """判断一个值是否为空（需删除或转为 null）。"""
    if value is None:
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    if isinstance(value, (list, dict, set)) and len(value) == 0:
        return True
    return False


def _normalize_value(value: Any) -> Any:
    """规范化空值：空字符串/空数组转为 None，其余保留。"""
    if _is_empty(value):
        return None
    return value


def _normalize_type_field(etype: str, key: str, value: Any) -> Any:
    """对特定类型的字段做业务规范化。"""
    if etype == "PerformanceEvidence" and key == "credibility_runs":
        # 论文未报告运行次数时应为 null/None；旧数据中的 0 视为未报告
        if value == 0 or value == "0" or value == "not_reported":
            return None
        if isinstance(value, str):
            try:
                return int(value)
            except ValueError:
                return None
    return value


def _detect_mechanism_type(text: str) -> str:
    """根据 innovation_component 文本推断 mechanism_type。"""
    if not text:
        return "other"
    lower_text = text.lower()
    for mech_type, pattern in _MECHANISM_TYPE_PATTERNS:
        if re.search(pattern, lower_text, re.IGNORECASE):
            return mech_type
    return "other"


def _split_component_text(text: str) -> Tuple[str, str]:
    """
    将 innovation_components 条目拆分为 (机制类型标签, 描述)。
    支持格式："Initialization: greedy strategy" 或 "greedy initialization strategy"。
    """
    if not text:
        return "other", ""

    # 尝试 "Type: description" 格式
    if ":" in text:
        parts = text.split(":", 1)
        label = parts[0].strip()
        desc = parts[1].strip()
        mech_type = _detect_mechanism_type(label + " " + desc)
        return mech_type, desc

    # 无冒号格式，整体推断
    mech_type = _detect_mechanism_type(text)
    return mech_type, text.strip()


def _entity_name_exists(name: str, entities: List[dict]) -> bool:
    """检查 entities 中是否已存在同名实体（不区分类型，因为 name 是全局去重键）。"""
    for e in entities:
        if e.get("name") == name:
            return True
    return False


def sanitize_entities(
    entities: List[dict],
) -> Tuple[List[dict], Dict[str, Any]]:
    """
    Step 1: 字段白名单裁剪 + 空值规范化。

    返回：清洗后的实体列表，以及报告统计信息。
    """
    cleaned: List[dict] = []
    removed_fields_count: Dict[str, int] = {}
    normalized_empty_count: int = 0
    field_pollution_warnings: List[str] = []
    unknown_type_warnings: List[str] = []

    for idx, e in enumerate(entities):
        etype = e.get("type")
        ename = e.get("name", f"<entity_{idx}>")

        if not etype or etype not in VALID_ENTITY_TYPES:
            unknown_type_warnings.append(
                f"第 {idx} 个实体类型异常: type={etype}, name={ename}"
            )
            # 如果 type 缺失，保留通用字段，避免数据完全丢失
            allowed = COMMON_FIELDS
        else:
            allowed = COMMON_FIELDS | TYPE_FIELDS[etype]

        new_e: Dict[str, Any] = {}
        removed_for_entity = 0

        for k, v in e.items():
            if k not in allowed:
                removed_for_entity += 1
                field_pollution_warnings.append(
                    f"[{etype or '?'}] '{ename}' 删除越界字段 '{k}'"
                )
                continue

            nv = _normalize_value(v)
            nv = _normalize_type_field(etype, k, nv)
            if nv is None and v is not None:
                normalized_empty_count += 1

            # 保留白名单字段，即使是 null 也保留（如 TransferAssessment 的 score 字段）
            new_e[k] = nv

        if removed_for_entity:
            removed_fields_count[etype or "UNKNOWN"] = (
                removed_fields_count.get(etype or "UNKNOWN", 0) + removed_for_entity
            )

        cleaned.append(new_e)

    report = {
        "removed_fields_count": removed_fields_count,
        "normalized_empty_count": normalized_empty_count,
        "field_pollution_warnings": field_pollution_warnings,
        "unknown_type_warnings": unknown_type_warnings,
    }
    return cleaned, report


def materialize_mechanisms(
    entities: List[dict], relations: List[dict]
) -> Tuple[List[dict], List[dict], int]:
    """
    Step 3: 从 Algorithm.innovation_components 中拆出 Mechanism 实体，
    并生成 Algorithm --Introduces--> Mechanism 关系。

    返回：(新实体列表, 新关系列表, 生成的 Mechanism 数量)
    """
    new_entities = list(entities)
    new_relations = list(relations)
    mechanisms_created = 0

    # 先构建已存在实体名集合（用于防止命名冲突）
    existing_names = {e.get("name") for e in new_entities if e.get("name")}

    for alg in entities:
        if alg.get("type") != "Algorithm":
            continue

        alg_name = alg.get("name", "")
        if not alg_name:
            continue

        components = alg.get("innovation_components") or []
        if not isinstance(components, list):
            components = [components]

        for comp in components:
            if not comp or not isinstance(comp, str):
                continue

            mech_type, mech_desc = _split_component_text(comp)
            # 构造 Mechanism 名称：避免与已有实体冲突
            base_name = f"{mech_type}: {mech_desc}" if mech_desc else f"{mech_type}: unspecified"
            mech_name = base_name
            suffix = 1
            while mech_name in existing_names:
                mech_name = f"{base_name} ({suffix})"
                suffix += 1
            existing_names.add(mech_name)

            mechanism = {
                "name": mech_name,
                "type": "Mechanism",
                "mechanism_type": mech_type if mech_type in VALID_MECHANISM_TYPES else "other",
                "mechanism_description": mech_desc,
                "confidence": alg.get("confidence", 0.5),
                "evidence_sentence": alg.get("evidence_sentence", ""),
                "evidence_location": alg.get("evidence_location", ""),
                "evidence_type": "algorithm_claim",
                "description": f"从算法 '{alg_name}' 的 innovation_components 拆分出的机制。",
            }
            new_entities.append(mechanism)
            mechanisms_created += 1

            # 默认视为 Introduces；如果后续发现是复用机制，可由外部改为 Uses
            new_relations.append({
                "source": alg_name,
                "target": mech_name,
                "type": "Introduces",
                "description": f"{alg_name} 引入了机制 '{mech_name}'",
            })

    return new_entities, new_relations, mechanisms_created


def ensure_transfer_assessment(
    entities: List[dict], relations: List[dict]
) -> Tuple[List[dict], List[dict], bool]:
    """
    Step 4: 如果论文看起来是跨领域论文（没有 Problem/Benchmark/PerformanceEvidence），
    且没有 TransferAssessment 实体，则补全一个骨架实体。

    返回：(新实体列表, 新关系列表, 是否创建了 TransferAssessment)
    """
    has_problem = any(e.get("type") == "Problem" for e in entities)
    has_benchmark = any(e.get("type") == "Benchmark" for e in entities)
    has_pe = any(e.get("type") == "PerformanceEvidence" for e in entities)
    has_ta = any(e.get("type") == "TransferAssessment" for e in entities)

    # 只要存在任一调度领域核心实体，就不强制补全 TransferAssessment
    if has_problem or has_benchmark or has_pe or has_ta:
        return entities, relations, False

    # 找核心 Algorithm 作为命名依据
    algorithms = [e for e in entities if e.get("type") == "Algorithm"]
    if algorithms:
        alg_name = algorithms[0].get("name", "UnknownAlgorithm")
    else:
        alg_name = "UnknownCrossDomainMethod"

    ta_name = f"TransferAssessment: {alg_name} -> Scheduling"

    transfer_assessment = {
        "name": ta_name,
        "type": "TransferAssessment",
        "structure_score": None,
        "mechanism_score": None,
        "transfer_score": None,
        "assessment_reasoning": None,
        "confidence": 0.5,
        "evidence_sentence": "",
        "evidence_location": "",
        "evidence_type": "transfer_assessment",
        "description": "跨领域方法迁移到调度领域的潜力评估骨架，待入库 agent 填写 S/M/T 分数。",
    }

    new_entities = list(entities)
    new_relations = list(relations)
    new_entities.append(transfer_assessment)

    # 如果有 Algorithm，建立 AssessesTransfer 关系
    if algorithms:
        new_relations.append({
            "source": alg_name,
            "target": ta_name,
            "type": "AssessesTransfer",
            "description": f"{alg_name} 的跨界迁移评估",
        })

    return new_entities, new_relations, True


def clean_relations(
    entities: List[dict], relations: List[dict]
) -> Tuple[List[dict], int, int]:
    """
    Step 6: 关系一致性检查。
    - 删除 source/target 不对应任何 entity name 的 dangling edge；
    - 同 source+type+target 去重，保留信息最完整的一条。

    返回：(清洗后的关系列表, 删除的 dangling 数, 删除的重复数)
    """
    valid_names = {e.get("name") for e in entities if e.get("name")}

    cleaned: List[dict] = []
    dangling_removed = 0
    seen: Dict[str, dict] = {}

    for r in relations:
        source = r.get("source", "")
        target = r.get("target", "")
        rtype = r.get("type", "")

        if source not in valid_names or target not in valid_names:
            dangling_removed += 1
            continue

        key = f"{source}|{rtype}|{target}"
        existing = seen.get(key)
        if existing is None:
            seen[key] = r
        else:
            # 保留信息更完整的一条：非空字段更多
            existing_score = sum(1 for v in existing.values() if not _is_empty(v))
            new_score = sum(1 for v in r.values() if not _is_empty(v))
            if new_score > existing_score:
                seen[key] = r

    duplicates_removed = len(relations) - dangling_removed - len(seen)
    cleaned = list(seen.values())
    return cleaned, dangling_removed, duplicates_removed


def sanitize(paper_result: dict) -> Tuple[dict, dict]:
    """
    主入口：清洗 Hyper-Extract 原始输出。

    返回：
        sanitized_result: 清洗后的 {source, extracted_at, sanitized_at, entities, relations}
        report: 清洗质量报告
    """
    entities = paper_result.get("entities", [])
    relations = paper_result.get("relations", [])

    report: Dict[str, Any] = {
        "original_entity_count": len(entities),
        "original_relation_count": len(relations),
    }

    # Step 1 & 2: 字段白名单 + 空值规范化
    entities, entity_report = sanitize_entities(entities)
    report.update(entity_report)

    # Step 3: Mechanism 实体化
    entities, relations, mechanisms_created = materialize_mechanisms(entities, relations)
    report["mechanisms_created"] = mechanisms_created

    # Step 4: TransferAssessment 骨架补全
    entities, relations, ta_created = ensure_transfer_assessment(entities, relations)
    report["transfer_assessment_created"] = ta_created

    # Step 5 已在 sanitize_entities 中完成（文件名统一由调用方处理）

    # Step 6: 关系一致性检查
    relations, dangling_removed, duplicates_removed = clean_relations(entities, relations)
    report["dangling_removed"] = dangling_removed
    report["duplicates_removed"] = duplicates_removed
    report["final_entity_count"] = len(entities)
    report["final_relation_count"] = len(relations)

    sanitized_result = {
        "source": paper_result.get("source", ""),
        "extracted_at": paper_result.get("extracted_at", ""),
        "sanitized_at": datetime.now().isoformat(),
        "entities": entities,
        "relations": relations,
    }

    return sanitized_result, report


def sanitize_paper_file(
    input_path: str,
    output_path: Optional[str] = None,
    report_path: Optional[str] = None,
) -> Tuple[dict, dict]:
    """
    直接读取 JSON 文件并清洗，保存结果。

    Args:
        input_path: Hyper-Extract 原始输出 JSON 路径
        output_path: 清洗后输出路径，默认 input_path 同级 paper_extracted.json
        report_path: 清洗报告路径，默认 output_path 同级 extraction_sanitizer_report.json

    返回：(sanitized_result, report)
    """
    input_path_obj = Path(input_path)
    raw = json.loads(input_path_obj.read_text(encoding="utf-8"))

    sanitized, report = sanitize(raw)

    if output_path is None:
        output_path_obj = input_path_obj.parent / "paper_extracted.json"
    else:
        output_path_obj = Path(output_path)
    output_path_obj.parent.mkdir(parents=True, exist_ok=True)
    output_path_obj.write_text(
        json.dumps(sanitized, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    if report_path is None:
        report_path_obj = input_path_obj.parent / "extraction_sanitizer_report.json"
    else:
        report_path_obj = Path(report_path)
    report_path_obj.parent.mkdir(parents=True, exist_ok=True)
    report_path_obj.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    return sanitized, report


def main():
    """CLI 入口：对单个或批量提取结果进行清洗。"""
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="提取层清洗器")
    parser.add_argument("input", help="输入 JSON 文件路径或包含 JSON 文件的目录")
    parser.add_argument("-o", "--output", help="输出文件/目录路径（默认与输入同级）")
    parser.add_argument("-r", "--report", help="报告输出路径（默认与输出同级）")
    parser.add_argument("--pattern", default="*.json",
                        help="批量处理时匹配的文件模式（默认: *.json）")
    args = parser.parse_args()

    input_path = Path(args.input)

    if input_path.is_dir():
        # 批量处理目录下的 JSON 文件
        files = sorted(input_path.glob(args.pattern))
        if not files:
            print(f"❌ 目录 {input_path} 下未找到匹配 {args.pattern} 的文件")
            sys.exit(1)

        output_dir = Path(args.output) if args.output else input_path
        report_dir = Path(args.report) if args.report else output_dir
        output_dir.mkdir(parents=True, exist_ok=True)
        report_dir.mkdir(parents=True, exist_ok=True)

        for f in files:
            out = output_dir / f"{f.stem}_paper_extracted.json"
            rep = report_dir / f"{f.stem}_sanitizer_report.json"
            _, report = sanitize_paper_file(str(f), str(out), str(rep))
            print(f"✅ {f.name} -> {out.name} | "
                  f"entities: {report['original_entity_count']}→{report['final_entity_count']}, "
                  f"mechanisms: +{report['mechanisms_created']}, "
                  f"dangling: -{report['dangling_removed']}, "
                  f"duplicates: -{report['duplicates_removed']}")
    else:
        if not input_path.exists():
            print(f"❌ 文件不存在: {input_path}")
            sys.exit(1)

        sanitized, report = sanitize_paper_file(
            str(input_path), args.output, args.report
        )
        print(f"✅ 清洗完成: {input_path}")
        print(f"   实体: {report['original_entity_count']} -> {report['final_entity_count']}")
        print(f"   关系: {report['original_relation_count']} -> {report['final_relation_count']}")
        print(f"   新增 Mechanism: {report['mechanisms_created']}")
        print(f"   新增 TransferAssessment: {report['transfer_assessment_created']}")
        print(f"   删除越界字段: {sum(report['removed_fields_count'].values())}")
        print(f"   删除 dangling 关系: {report['dangling_removed']}")
        print(f"   删除重复关系: {report['duplicates_removed']}")


if __name__ == "__main__":
    main()
