"""
实体对齐与解析模块
==================
多策略实体解析管道，解决知识库中的实体重复问题。

三层次策略：
  L1 - 精确匹配 + 别名表（100% 精确）
  L2 - Token Jaccard + Levenshtein 模糊匹配（≥70%）
  L3 - 嵌入语义相似度（预留接口，≥85% 余弦）

核心类：
  EntityResolver — 实体解析器，支持规范化、别名管理、模糊搜索
  deduplicate_kb_state — 对现有 kb_state.json 执行去重
"""

import re
import json
import logging
from pathlib import Path
from typing import Optional, List, Dict, Tuple, Set
from difflib import SequenceMatcher
from collections import defaultdict

logger = logging.getLogger("entity_resolver")


# ============================================================
# 实体名称规范化
# ============================================================
def normalize_entity_name(name: str) -> str:
    """归一化实体名称用于比较。

    规则（按顺序执行）：
    1. 小写化
    2. 去掉括号中的说明文字
    3. 去掉常见修饰前缀（improved, enhanced, modified, novel, new, hybrid）
    4. 折叠多余空格
    5. 去掉首尾标点和空格

    Args:
        name: 原始实体名称

    Returns:
        规范化后的名称（纯小写，无修饰词，无括号内容）

    Examples:
        >>> normalize_entity_name("HPGA (Hybrid Parallel Genetic Algorithm)")
        "hpga"
        >>> normalize_entity_name("Improved Genetic Algorithm with Parallel Acceleration (HPGA)")
        "genetic algorithm with parallel acceleration"
        >>> normalize_entity_name("Flexible Job Shop Scheduling Problem (FJSP)")
        "flexible job shop scheduling problem"
    """
    if not name:
        return ""

    normalized = name.lower().strip()

    # 去掉括号中的补充说明（保留括号前的主名称部分）
    # 如 "HPGA (Hybrid Parallel..." → "HPGA" + "Hybrid Parallel..." 的token
    main_part = re.sub(r'\([^)]*\)', ' ', normalized)
    # 把括号内的内容也提取出来作为 token（有时括号内包含有用信息）
    paren_content = ' '.join(re.findall(r'\(([^)]*)\)', normalized))

    # 合并主名称和括号内容
    combined = f"{main_part} {paren_content}"

    # 折叠空格
    combined = re.sub(r'\s+', ' ', combined).strip()

    # 去掉常见修饰前缀（避免 "Improved X" 和 "X" 被当作不同实体）
    modifier_pattern = r'\b(improved|enhanced|modified|novel|new|hybrid|effective|efficient)\s+'
    combined = re.sub(modifier_pattern, '', combined)

    # 再次折叠空格
    combined = re.sub(r'\s+', ' ', combined).strip()

    # 去掉首尾标点
    combined = combined.strip('.,;:!?-_()[]{}')

    return combined


def tokenize_name(name: str) -> Set[str]:
    """将实体名称分词为 token 集合。"""
    normalized = normalize_entity_name(name)
    return set(normalized.split())


def jaccard_similarity(name_a: str, name_b: str) -> float:
    """计算两个实体名称的 Token Jaccard 相似度。"""
    tokens_a = tokenize_name(name_a)
    tokens_b = tokenize_name(name_b)

    if not tokens_a or not tokens_b:
        return 0.0

    intersection = tokens_a & tokens_b
    union = tokens_a | tokens_b
    return len(intersection) / len(union)


# ============================================================
# EntityResolver — 多策略实体解析器
# ============================================================
class EntityResolver:
    """多策略实体解析器，支持别名管理和模糊匹配。

    用法:
        resolver = EntityResolver()
        resolver.add_alias("HPGA", "Hybrid Genetic Algorithm with Parallel Acceleration")
        canonical = resolver.resolve("HPGA (Improved)")  # → "HPGA"
        similar = resolver.find_similar("HPGA", candidates, threshold=0.70)
    """

    def __init__(self, alias_file: Optional[str] = None):
        """
        Args:
            alias_file: 别名 JSON 文件路径。None 则使用默认路径 kb/entity_aliases.json
        """
        if alias_file:
            self.alias_file = Path(alias_file)
        else:
            self.alias_file = (
                Path(__file__).resolve().parent.parent / "kb" / "entity_aliases.json"
            )
        # canonical_name -> set of aliases
        self.aliases: Dict[str, Set[str]] = defaultdict(set)
        # alias -> canonical_name (反向索引，用于快速解析)
        self._alias_to_canonical: Dict[str, str] = {}
        self._load_aliases()

    # ── 别名管理 ──
    def add_alias(self, canonical: str, alias: str):
        """注册一个别名映射。"""
        self.aliases[canonical].add(alias)
        norm_alias = normalize_entity_name(alias)
        self._alias_to_canonical[norm_alias] = canonical

    def remove_alias(self, canonical: str, alias: str):
        """移除一个别名映射。"""
        self.aliases[canonical].discard(alias)
        norm_alias = normalize_entity_name(alias)
        self._alias_to_canonical.pop(norm_alias, None)
        if not self.aliases[canonical]:
            del self.aliases[canonical]

    def _load_aliases(self):
        """从 JSON 文件加载别名映射。"""
        if self.alias_file.exists():
            try:
                data = json.loads(self.alias_file.read_text(encoding="utf-8"))
                for canonical, alias_list in data.items():
                    for alias in alias_list:
                        self.add_alias(canonical, alias)
                logger.info("别名文件加载: %s, 规范名称=%d, 别名=%d",
                           self.alias_file, len(self.aliases),
                           sum(len(v) for v in self.aliases.values()))
            except Exception as e:
                logger.warning("别名文件加载失败: %s, 错误=%s", self.alias_file, e)

    def save_aliases(self, path: Optional[str] = None):
        """持久化别名映射到 JSON 文件。"""
        target = Path(path) if path else self.alias_file
        target.parent.mkdir(parents=True, exist_ok=True)
        serializable = {k: sorted(list(v)) for k, v in self.aliases.items()}
        target.write_text(
            json.dumps(serializable, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        logger.info("别名文件保存: %s, 规范名称=%d", target, len(self.aliases))

    # ── 名称规范化 ──
    @staticmethod
    def normalize(name: str) -> str:
        """归一化实体名称（委托给模块级函数）。"""
        return normalize_entity_name(name)

    # ── 实体解析 ──
    def resolve(self, name: str) -> str:
        """将实体名称解析为其规范形式。

        解析顺序：
        1. 检查 name 本身是否为规范名称
        2. 检查 name 是否为某个规范名称的别名
        3. 通过归一化检查是否匹配已知别名

        Returns:
            规范名称（如无法解析则返回原始名称）
        """
        # 检查是否为规范名称
        if name in self.aliases:
            return name

        # 检查是否为已知别名
        norm = normalize_entity_name(name)
        if norm in self._alias_to_canonical:
            return self._alias_to_canonical[norm]

        # 模糊匹配别名
        for canonical, alias_set in self.aliases.items():
            if name in alias_set:
                return canonical
            norm_canonical = normalize_entity_name(canonical)
            if norm == norm_canonical:
                return canonical
            for alias in alias_set:
                if normalize_entity_name(alias) == norm:
                    return canonical

        return name

    # ── 模糊匹配 ──
    def find_similar(self, name: str, candidates: List[str],
                     threshold: float = 0.70) -> List[Tuple[str, float]]:
        """在候选列表中查找与给定名称相似的实体。

        使用 Token Jaccard（权重 0.7）+ Levenshtein 比值（权重 0.3）计算综合相似度。

        Args:
            name: 查询名称
            candidates: 候选名称列表
            threshold: 相似度阈值（0.0~1.0），低于此值不返回

        Returns:
            [(候选名称, 相似度得分), ...] 按得分降序排列
        """
        if not candidates:
            return []

        results = []
        for candidate in candidates:
            jaccard = jaccard_similarity(name, candidate)
            seq_ratio = SequenceMatcher(
                None,
                normalize_entity_name(name),
                normalize_entity_name(candidate)
            ).ratio()
            combined = 0.7 * jaccard + 0.3 * seq_ratio

            if combined >= threshold:
                results.append((candidate, round(combined, 3)))

        results.sort(key=lambda x: x[1], reverse=True)
        return results

    # ── 精确匹配 ──
    def exact_match(self, name: str, candidates: List[str]) -> Optional[str]:
        """在候选列表中查找精确匹配（含别名解析）。

        Returns:
            匹配的候选名称，无匹配返回 None
        """
        # 精确匹配
        if name in candidates:
            return name

        # 别名解析后匹配
        resolved = self.resolve(name)
        if resolved != name and resolved in candidates:
            return resolved

        # 归一化匹配
        norm = normalize_entity_name(name)
        for candidate in candidates:
            if normalize_entity_name(candidate) == norm:
                return candidate

        return None


# ============================================================
# KB 状态去重工具
# ============================================================
def deduplicate_kb_state(
    kb_state_path: str = "kb/kb_state.json",
    output_path: Optional[str] = None,
    dry_run: bool = True,
    auto_discover: bool = True,
) -> Dict:
    """对现有 kb_state.json 中的实体执行智能去重。

    工作流程：
    1. 加载 kb_state.json
    2. 对 algorithms 和 problems 字典中的名称分组
    3. 用 EntityResolver.find_similar() 发现重复组
    4. 合并每个组为规范名称（选最短名）
    5. 同步更新 relations 中的引用

    Args:
        kb_state_path: kb_state.json 文件路径
        output_path: 输出去重后的文件（None=覆盖原文件）
        dry_run: True 仅预览不写入
        auto_discover: True 自动发现并注册新别名到 entity_aliases.json

    Returns:
        去重统计摘要字典
    """
    state_path = Path(kb_state_path)
    if not state_path.exists():
        return {"error": f"文件不存在: {kb_state_path}"}

    state = json.loads(state_path.read_text(encoding="utf-8"))
    resolver = EntityResolver()

    def _group_similar(names: List[str], threshold: float = 0.72) -> Dict[str, List[str]]:
        """将相似名称分组。每个组选最短名作为规范名。

        优先使用别名系统：如果两个名称通过别名关联到同一规范名，直接合并。
        """
        merged: Dict[str, List[str]] = {}
        remaining = set(names)

        # 第一轮：别名驱动的分组（优先级最高）
        alias_groups: Dict[str, List[str]] = defaultdict(list)
        for name in names:
            canonical = resolver.resolve(name)
            alias_groups[canonical].append(name)

        for canonical, group in alias_groups.items():
            if len(group) > 1:
                # 选最短名作为显示规范名
                display_name = min(group, key=lambda n: (len(n), n))
                merged[display_name] = sorted(group)
                for n in group:
                    remaining.discard(n)

        # 第二轮：模糊匹配（仅对未被别名覆盖的名称）
        while remaining:
            name = remaining.pop()
            similar = resolver.find_similar(name, list(remaining), threshold=threshold)
            group = [name]
            for sim_name, _score in similar:
                if sim_name in remaining:
                    group.append(sim_name)
                    remaining.discard(sim_name)
            if len(group) > 1:
                canonical = min(group, key=lambda n: (len(n), n))
                merged[canonical] = sorted(group)
            # 单元素组不记录（无需合并）

        return merged

    def _merge_entities(entity_dict: Dict, groups: Dict[str, List[str]]) -> Dict:
        """根据分组合并实体属性。未分组的实体原样保留。"""
        new_dict = {}
        merged_names: Set[str] = set()

        for canonical, variants in groups.items():
            # 合并所有变体的属性（优先保留规范名的属性）
            merged_entry = {}
            for variant in variants:
                if variant in entity_dict:
                    entry = entity_dict[variant]
                    for k, v in entry.items():
                        if k not in merged_entry or merged_entry[k] in (None, "", [], 0):
                            merged_entry[k] = v
            new_dict[canonical] = merged_entry
            for v in variants:
                merged_names.add(v)

        # 保留所有未参与合并的实体
        for name, entry in entity_dict.items():
            if name not in merged_names:
                new_dict[name] = entry

        return new_dict

    def _update_relation_references(relations: List[dict],
                                     name_map: Dict[str, str]) -> List[dict]:
        """更新关系中的 source/target 引用，指向规范名称。"""
        updated = []
        for r in relations:
            new_r = dict(r)
            src = r.get("source", "")
            tgt = r.get("target", "")
            if src in name_map:
                new_r["source"] = name_map[src]
            if tgt in name_map:
                new_r["target"] = name_map[tgt]
            updated.append(new_r)
        return updated

    # ── 执行去重 ──
    result = {"entity_types": {}}

    for entity_type in ["algorithms", "problems"]:
        if entity_type not in state:
            continue
        entity_dict = state[entity_type]
        names = list(entity_dict.keys())
        groups = _group_similar(names)
        dedup_count = sum(len(v) - 1 for v in groups.values() if len(v) > 1)
        total_groups = sum(1 for v in groups.values() if len(v) > 1)

        result["entity_types"][entity_type] = {
            "original_count": len(names),
            "groups_found": total_groups,
            "entities_to_merge": dedup_count,
            "groups": {k: v for k, v in groups.items() if len(v) > 1},
        }

        if not dry_run:
            # 合并实体
            merged = _merge_entities(entity_dict, groups)
            state[entity_type] = merged

            # 构建名称映射（旧名→规范名）
            name_map = {}
            for canonical, variants in groups.items():
                for variant in variants:
                    if variant != canonical:
                        name_map[variant] = canonical

            # 更新关系引用
            if name_map and "relations" in state:
                state["relations"] = _update_relation_references(
                    state["relations"], name_map
                )

    # ── 自动发现并注册新别名 ──
    if auto_discover and not dry_run:
        aliases_added = 0
        for entity_type in ["algorithms", "problems"]:
            if entity_type in result["entity_types"]:
                groups = result["entity_types"][entity_type]["groups"]
                for canonical, variants in groups.items():
                    for variant in variants:
                        if variant != canonical:
                            resolver.add_alias(canonical, variant)
                            aliases_added += 1
        if aliases_added > 0:
            resolver.save_aliases()
            result["aliases_added"] = aliases_added

    # ── 输出 ──
    if not dry_run:
        out_path = Path(output_path) if output_path else state_path
        out_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        result["output_path"] = str(out_path)

    result["dry_run"] = dry_run
    return result
