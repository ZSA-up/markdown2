"""
模块4：图谱存储 —— 将评估后的论文知识写入 Neo4j / JSON
=========================================================
v2 变更：新增 PerformanceEvidence 节点类型和 HasPerformance/PerformanceOn/ComparesTo 关系类型。

节点类型: Algorithm, Problem, Benchmark, Objective, Mechanism,
          TransferAssessment, PerformanceEvidence (v2), TechReserve
边类型:   Solves, SuperiorTo, EvaluatedOn, AppliedTo, SubClassOf,
          UsesMechanism, Introduces, AssessesTransfer,
          PotentialMigrateTo, InspiredBy,
          HasPerformance (v2), PerformanceOn (v2), ComparesTo (v2)
"""

import json
import logging
import os
from pathlib import Path
from datetime import datetime
from typing import Optional

from .entity_resolver import EntityResolver

logger = logging.getLogger("graph_store")


# ============================================================
# 图谱存储抽象
# ============================================================
class GraphStore:
    """图谱存储接口。"""

    def save_entities(self, entities: list, paper_source: str):
        raise NotImplementedError

    def save_relations(self, relations: list, paper_source: str):
        raise NotImplementedError

    def update_sota(self, benchmark: str, algorithm: str, makespan: int, paper_source: str):
        raise NotImplementedError

    def query_sota(self, benchmark: str) -> Optional[dict]:
        raise NotImplementedError

    def get_all_nodes(self) -> list:
        raise NotImplementedError

    def get_all_edges(self) -> list:
        raise NotImplementedError


# ============================================================
# JSON 文件存储（MVP 默认）
# ============================================================
class JSONGraphStore(GraphStore):
    """JSON 文件存储，用于 MVP 阶段验证逻辑。v2 支持 PerformanceEvidence。"""

    def __init__(self, store_path: str = "kb/graph_store.json",
                 enable_fuzzy: bool = True):
        self.store_path = Path(store_path)
        self.data = self._load()
        self.enable_fuzzy = enable_fuzzy
        self._resolver: Optional[EntityResolver] = None

    @property
    def resolver(self) -> EntityResolver:
        if self._resolver is None:
            self._resolver = EntityResolver()
        return self._resolver

    def _load(self) -> dict:
        if self.store_path.exists():
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            pe_count = sum(1 for n in data.get("nodes", []) if n.get("type") == "PerformanceEvidence")
            logger.info("JSON图谱加载: %s, nodes=%d (含PerformanceEvidence=%d), edges=%d",
                        self.store_path, len(data.get("nodes", [])), pe_count,
                        len(data.get("edges", [])))
            return data
        logger.info("JSON图谱初始化(空): %s", self.store_path)
        return {"nodes": [], "edges": [], "metadata": {"created_at": datetime.now().isoformat()}}

    def _save(self):
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.data["metadata"]["updated_at"] = datetime.now().isoformat()
        self.store_path.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def _find_node(self, name: str, type_: str,
                   fuzzy: bool = True) -> Optional[dict]:
        """查找节点。先精确匹配，未命中时启用模糊实体解析。"""
        # 精确匹配
        for n in self.data["nodes"]:
            if n.get("name") == name and n.get("type") == type_:
                return n
        # 模糊匹配：别名规范解析 + 名称规范化
        if fuzzy and self.enable_fuzzy:
            normalized = self.resolver.normalize(name)
            for n in self.data["nodes"]:
                if n.get("type") != type_:
                    continue
                # 别名匹配
                resolved = self.resolver.resolve(n.get("name", ""))
                if self.resolver.normalize(resolved) == normalized:
                    return n
                # 规范化名称匹配
                if self.resolver.normalize(n.get("name", "")) == normalized:
                    return n
            # Token Jaccard 模糊匹配
            candidates = [n.get("name", "") for n in self.data["nodes"]
                         if n.get("type") == type_]
            similar = self.resolver.find_similar(name, candidates, threshold=0.75)
            if similar:
                matched_name = similar[0][0]
                logger.debug("图谱模糊匹配: '%s' → '%s' (score=%.2f)",
                           name, matched_name, similar[0][1])
                for n in self.data["nodes"]:
                    if n.get("name") == matched_name and n.get("type") == type_:
                        return n
        return None

    def _find_edge(self, source: str, target: str, type_: str, benchmark: str = "") -> Optional[dict]:
        for e in self.data["edges"]:
            if (e.get("source") == source and e.get("target") == target
                and e.get("type") == type_ and e.get("benchmark", "") == benchmark):
                return e
        return None

    def save_entities(self, entities: list, paper_source: str):
        logger.info("JSON图谱 save_entities: %d 个实体, paper=%s", len(entities), paper_source)
        for e in entities:
            name = e.get("name", "")
            etype = e.get("type", "")
            if not name or not etype:
                continue

            existing = self._find_node(name, etype)
            if existing:
                for k, v in e.items():
                    if v is not None and v != "" and k not in ("name", "type"):
                        existing[k] = v
                existing["updated_at"] = datetime.now().isoformat()
                existing["source_papers"] = list(set(
                    existing.get("source_papers", []) + [paper_source]
                ))
                logger.debug("合并已有节点: [%s] '%s'", etype, name)
            else:
                node = dict(e)
                node["source_papers"] = [paper_source]
                node["created_at"] = datetime.now().isoformat()
                self.data["nodes"].append(node)
                logger.info("新增节点: [%s] '%s'", etype, name)

        self._save()

    def save_relations(self, relations: list, paper_source: str):
        logger.info("JSON图谱 save_relations: %d 条关系, paper=%s", len(relations), paper_source)
        for r in relations:
            source = r.get("source", "")
            target = r.get("target", "")
            rtype = r.get("type", "")
            benchmark = r.get("benchmark", "")
            if not source or not target or not rtype:
                continue

            existing = self._find_edge(source, target, rtype, benchmark)
            if existing:
                for k, v in r.items():
                    if v is not None and v != "" and k not in ("source", "target", "type"):
                        existing[k] = v
                existing["updated_at"] = datetime.now().isoformat()
                existing["source_papers"] = list(set(
                    existing.get("source_papers", []) + [paper_source]
                ))
            else:
                edge = dict(r)
                edge["source_papers"] = [paper_source]
                edge["created_at"] = datetime.now().isoformat()
                self.data["edges"].append(edge)
                logger.info("新增边: %s --%s--> %s [benchmark=%s]", source, rtype, target, benchmark)

        self._save()

    def update_sota(self, benchmark: str, algorithm: str, makespan: int, paper_source: str):
        """更新 SOTA 标记。"""
        # 撤销旧 SOTA
        revoked = 0
        for e in self.data["edges"]:
            if (e.get("type") == "SuperiorTo"
                and e.get("benchmark") == benchmark
                and e.get("is_sota", False)):
                e["is_sota"] = False
                e["sota_revoked_at"] = datetime.now().isoformat()
                revoked += 1
        if revoked:
            logger.info("SOTA标记撤销: benchmark=%s, 撤销 %d 条", benchmark, revoked)

        # 设置新 SOTA
        edge = self._find_edge(algorithm, "", "SuperiorTo", benchmark)
        if edge:
            edge["is_sota"] = True
            edge["sota_since"] = datetime.now().isoformat()

        # 更新 Benchmark 节点
        bm_node = self._find_node(benchmark, "Benchmark")
        if bm_node:
            bm_node["sota_algorithm"] = algorithm
            bm_node["sota_makespan"] = makespan
            bm_node["sota_updated_at"] = datetime.now().isoformat()

        self._save()

    def query_sota(self, benchmark: str) -> Optional[dict]:
        bm_node = self._find_node(benchmark, "Benchmark")
        if bm_node and bm_node.get("sota_algorithm"):
            return {
                "algorithm": bm_node["sota_algorithm"],
                "makespan": bm_node.get("sota_makespan"),
                "since": bm_node.get("sota_updated_at"),
            }
        return None

    def get_all_nodes(self) -> list:
        return self.data.get("nodes", [])

    def get_all_edges(self) -> list:
        return self.data.get("edges", [])

    def export_mermaid(self) -> str:
        """导出 Mermaid 图谱可视化。v2 用不同样式区分 PerformanceEvidence 节点。"""
        lines = ["graph TD"]
        node_id_map = {}

        for n in self.data["nodes"]:
            name = n.get("name", "").replace('"', "'")
            ntype = n.get("type", "")
            nid = name.replace(" ", "_").replace("-", "_").replace("(", "").replace(")", "").replace("[", "").replace("]", "")
            node_id_map[name] = nid

            if ntype == "PerformanceEvidence":
                # 用不同形状/颜色标记性能证据节点
                lines.append(f'    {nid}["{name}<br/>(📊 PerformanceEvidence)"]')
            elif ntype == "TechReserve":
                lines.append(f'    {nid}["{name}<br/>(🔬 TechReserve)"]')
            else:
                label = f"{name}({ntype})"
                lines.append(f'    {nid}["{label}"]')

        for e in self.data["edges"]:
            src = e.get("source", "")
            tgt = e.get("target", "")
            rtype = e.get("type", "")
            bm = e.get("benchmark", "")
            src_id = node_id_map.get(src, src.replace(" ", "_"))
            tgt_id = node_id_map.get(tgt, tgt.replace(" ", "_"))

            # v2 关系类型用不同样式
            if rtype == "HasPerformance":
                label = "取得了"
                lines.append(f'    {src_id} -.->|"{label}"| {tgt_id}')
            elif rtype == "PerformanceOn":
                label = f"在{tgt}上测得"
                lines.append(f'    {src_id} -.->|"{label}"| {tgt_id}')
            elif rtype == "ComparesTo":
                label = "对比于"
                lines.append(f'    {src_id} ==>"|{label}"| {tgt_id}')
            else:
                label = f"{rtype}" + (f" [{bm}]" if bm else "")
                lines.append(f'    {src_id} -->|"{label}"| {tgt_id}')

        return "\n".join(lines)


# ============================================================
# Neo4j 存储（后续启用）
# ============================================================
class Neo4jGraphStore(GraphStore):
    """Neo4j 图数据库存储。v2 支持 PerformanceEvidence。"""

    def __init__(self, uri: str = "bolt://localhost:7687",
                 user: str = "neo4j", password: str = ""):
        try:
            from neo4j import GraphDatabase
            self.driver = GraphDatabase.driver(uri, auth=(user, password))
            self._create_indexes()
            logger.info("Neo4j 连接成功")
        except ImportError:
            raise ImportError("请安装 neo4j 驱动: pip install neo4j")
        except Exception as e:
            raise ConnectionError(f"无法连接 Neo4j: {e}")

    def _create_indexes(self):
        with self.driver.session() as session:
            for label in ["Algorithm", "Problem", "Benchmark", "Objective",
                          "Mechanism", "TransferAssessment",
                          "TechReserve", "PerformanceEvidence"]:
                session.run(f"CREATE INDEX IF NOT EXISTS FOR (n:{label}) ON (n.name)")
            session.run(
                "CREATE INDEX IF NOT EXISTS FOR ()-[r:SuperiorTo]-() ON (r.benchmark)"
            )

    def close(self):
        if self.driver:
            self.driver.close()

    def _flatten_props(self, entity: dict, exclude: set = None) -> dict:
        """展平嵌套属性为 Neo4j 兼容的基本类型。"""
        if exclude is None:
            exclude = {"name", "type", "source", "target"}
        props = {}
        for k, v in entity.items():
            if k in exclude or v is None or v == "":
                continue
            if isinstance(v, dict):
                for sub_k, sub_v in v.items():
                    if sub_v is not None and sub_v != "":
                        props[f"{k}_{sub_k}"] = sub_v
            elif isinstance(v, (str, int, float, bool)):
                props[k] = v
            elif isinstance(v, list):
                props[k] = json.dumps(v, ensure_ascii=False)
        return props

    def save_entities(self, entities: list, paper_source: str):
        logger.info("Neo4j save_entities: %d 个实体", len(entities))
        with self.driver.session() as session:
            for e in entities:
                name = e.get("name", "")
                etype = e.get("type", "")
                if not name or not etype:
                    continue

                label_map = {
                    "Algorithm": "Algorithm",
                    "Problem": "Problem",
                    "Benchmark": "Benchmark",
                    "Objective": "Objective",
                    "Mechanism": "Mechanism",
                    "TransferAssessment": "TransferAssessment",
                    "TechReserve": "TechReserve",
                    "PerformanceEvidence": "PerformanceEvidence",
                }
                label = label_map.get(etype, "Entity")

                props = self._flatten_props(e, exclude={"name", "type"})
                props["source_paper"] = paper_source
                props["updated_at"] = datetime.now().isoformat()

                set_clause = ", ".join(f"a.{k} = ${k}" for k in props)
                params = {"name": name, **props}

                try:
                    session.run(
                        f"MERGE (a:{label} {{name: $name}}) SET {set_clause}",
                        params
                    )
                except Exception as ex:
                    logger.error("Neo4j MERGE节点失败: :%s {name=%s}, 错误=%s", label, name, ex)
                    raise

    def save_relations(self, relations: list, paper_source: str):
        logger.info("Neo4j save_relations: %d 条关系", len(relations))
        # 有效的关系类型（v2 新增 HasPerformance, PerformanceOn, ComparesTo）
        valid_types = {
            "Solves", "SuperiorTo", "EvaluatedOn", "AppliedTo",
            "SubClassOf", "UsesMechanism", "Introduces", "AssessesTransfer",
            "PotentialMigrateTo", "InspiredBy",
            "HasPerformance", "PerformanceOn", "ComparesTo",
        }
        with self.driver.session() as session:
            for r in relations:
                source = r.get("source", "")
                target = r.get("target", "")
                rtype = r.get("type", "")
                if not source or not target or not rtype:
                    continue

                # 验证关系类型（防止非法 Cypher 类型）
                if rtype not in valid_types:
                    logger.warning("跳过非法关系类型: %s", rtype)
                    continue

                props = self._flatten_props(r, exclude={"source", "target", "type"})
                props["source_paper"] = paper_source
                props["updated_at"] = datetime.now().isoformat()

                set_clause = ", ".join(f"rel.{k} = ${k}" for k in props)
                params = {"source": source, "target": target, **props}

                try:
                    session.run(
                        f"""
                        MATCH (a {{name: $source}}), (b {{name: $target}})
                        MERGE (a)-[rel:{rtype}]->(b)
                        SET {set_clause}
                        """,
                        params
                    )
                except Exception as ex:
                    logger.error("Neo4j MERGE边失败: %s -[:%s]-> %s, 错误=%s",
                               source, rtype, target, ex)
                    raise

    def update_sota(self, benchmark: str, algorithm: str, makespan: int, paper_source: str):
        with self.driver.session() as session:
            result = session.run(
                """
                MATCH ()-[r:SuperiorTo {benchmark: $benchmark, is_sota: true}]->()
                SET r.is_sota = false, r.sota_revoked_at = datetime()
                RETURN count(r) as cnt
                """,
                {"benchmark": benchmark}
            )
            revoked = result.single()
            if revoked and revoked["cnt"] > 0:
                logger.info("Neo4j SOTA标记撤销: benchmark=%s, 撤销 %d 条", benchmark, revoked["cnt"])

            session.run(
                """
                MATCH (a:Algorithm {name: $algorithm})-[r:SuperiorTo {benchmark: $benchmark}]->()
                SET r.is_sota = true, r.sota_since = datetime()
                """,
                {"algorithm": algorithm, "benchmark": benchmark}
            )

    def query_sota(self, benchmark: str) -> Optional[dict]:
        with self.driver.session() as session:
            result = session.run(
                """
                MATCH (a:Algorithm)-[r:SuperiorTo {benchmark: $benchmark, is_sota: true}]->()
                RETURN a.name AS algorithm, r.makespan AS makespan
                LIMIT 1
                """,
                {"benchmark": benchmark}
            )
            record = result.single()
            if record:
                return {"algorithm": record["algorithm"], "makespan": record["makespan"]}
        return None

    def get_all_nodes(self) -> list:
        with self.driver.session() as session:
            result = session.run("MATCH (n) RETURN n")
            return [dict(record["n"]) for record in result]

    def get_all_edges(self) -> list:
        with self.driver.session() as session:
            result = session.run("MATCH ()-[r]->() RETURN r")
            return [dict(record["r"]) for record in result]


# ============================================================
# 工厂函数
# ============================================================
def create_graph_store(backend: str = "json", **kwargs) -> GraphStore:
    """创建图谱存储实例。"""
    logger.info("创建图谱存储: backend=%s", backend)
    if backend == "neo4j":
        return Neo4jGraphStore(
            uri=kwargs.get("uri", "bolt://localhost:7687"),
            user=kwargs.get("user", "neo4j"),
            password=kwargs.get("password", ""),
        )
    else:
        return JSONGraphStore(
            store_path=kwargs.get("store_path", "kb/graph_store.json")
        )


# ============================================================
# 将评估结果写入图谱（v2 增强版）
# ============================================================
def write_to_graph(paper_result: dict, evaluation: dict, store: GraphStore):
    """
    将经评估器筛选后的论文知识写入图谱。
    v2：支持 PerformanceEvidence 实体和 HasPerformance/PerformanceOn/ComparesTo 关系。
    """
    decision = evaluation.get("decision")
    logger.info("write_to_graph(v2): decision=%s", decision)

    if decision != "accept":
        logger.info("论文未通过评估(decision=%s)，不写入图谱", decision)
        print("   ⏭️ 论文未通过评估，不写入图谱")
        return

    paper_source = paper_result.get("source", "")
    entities = paper_result.get("entities", [])
    relations = paper_result.get("relations", [])

    # 过滤低置信度实体（PerformanceEvidence 置信度门槛可略低，因为有数值作锚定）
    high_conf_entities = []
    low_conf_filtered = 0
    for e in entities:
        conf = e.get("confidence", 0.5) or 0.5
        if e.get("type") == "PerformanceEvidence":
            # PerformanceEvidence: 有 objective_value 的即使 confidence 略低也保留
            if e.get("objective_value") or conf >= 0.4:
                high_conf_entities.append(e)
            else:
                low_conf_filtered += 1
        elif conf >= 0.5:
            high_conf_entities.append(e)
        else:
            low_conf_filtered += 1

    if low_conf_filtered:
        logger.info("过滤低置信度实体: %d 个, 保留 %d 个", low_conf_filtered, len(high_conf_entities))

    print(f"   📝 写入 {len(high_conf_entities)} 个实体, {len(relations)} 条关系")

    # 统计 PerformanceEvidence
    pe_count = sum(1 for e in high_conf_entities if e.get("type") == "PerformanceEvidence")
    if pe_count:
        print(f"      (含 {pe_count} 条 PerformanceEvidence 性能证据)")

    store.save_entities(high_conf_entities, paper_source)
    store.save_relations(relations, paper_source)

    # 更新 SOTA（基于 PerformanceEvidence）
    perf_gains = evaluation.get("gain_vector", {}).get("performance", [])
    sota_updated = 0
    for g in perf_gains:
        if g.get("type") == "improvement" and g.get("improvement_pct", 0) > 0:
            benchmark = g.get("benchmark_instance", g.get("benchmark", ""))
            store.update_sota(
                benchmark=benchmark,
                algorithm=g.get("algorithm", g.get("new_algorithm", "")),
                makespan=int(g.get("objective_value", g.get("new_makespan", 0))),
                paper_source=paper_source,
            )
            sota_updated += 1
            print(f"   🏆 SOTA更新: {benchmark} → "
                  f"{g.get('algorithm', g.get('new_algorithm', ''))} "
                  f"(value={g.get('objective_value', g.get('new_makespan', '?'))})")

    # 跨界孵化
    cd = evaluation.get("cross_domain_potential")
    if cd and cd.get("applicable") and cd.get("potential", 0) >= 0.6:
        for e in entities:
            if e.get("type") == "Algorithm":
                tech_reserve = dict(e)
                tech_reserve["type"] = "TechReserve"
                tech_reserve["potential_score"] = cd["potential"]
                tech_reserve["S_score"] = cd.get("S", 0)
                tech_reserve["M_score"] = cd.get("M", 0)
                tech_reserve["T_score"] = cd.get("T", 0)
                store.save_entities([tech_reserve], paper_source)

                for prob_e in entities:
                    if prob_e.get("type") == "Problem":
                        migrate_rel = {
                            "source": e["name"],
                            "target": prob_e["name"],
                            "type": "PotentialMigrateTo",
                            "potential_score": cd["potential"],
                        }
                        store.save_relations([migrate_rel], paper_source)

    print("   ✅ 图谱写入完成")


# ============================================================
# CLI
# ============================================================
def main():
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="图谱存储 (v2 证据化版本)")
    parser.add_argument("extracted", help="scheduler_extract 输出的 JSON 文件")
    parser.add_argument("evaluation", help="gain_evaluator 输出的 JSON 文件")
    parser.add_argument("-b", "--backend", default="json", choices=["json", "neo4j"])
    parser.add_argument("--neo4j-uri", default="bolt://localhost:7687")
    parser.add_argument("--neo4j-user", default="neo4j")
    parser.add_argument("--neo4j-password", default="")
    parser.add_argument("-v", "--verbose", action="store_true", help="启用详细日志输出")
    args = parser.parse_args()

    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")

    paper_result = json.loads(Path(args.extracted).read_text(encoding="utf-8"))
    evaluation = json.loads(Path(args.evaluation).read_text(encoding="utf-8"))

    if args.backend == "neo4j":
        store = create_graph_store("neo4j", uri=args.neo4j_uri,
                                   user=args.neo4j_user, password=args.neo4j_password)
    else:
        store = create_graph_store("json")

    write_to_graph(paper_result, evaluation, store)

    if isinstance(store, JSONGraphStore):
        mermaid = store.export_mermaid()
        mermaid_path = Path("kb/graph.mmd")
        mermaid_path.write_text(mermaid, encoding="utf-8")
        print(f"\n📊 Mermaid 图谱: {mermaid_path}")


if __name__ == "__main__":
    main()
