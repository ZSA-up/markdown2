"""
模块4：图谱存储 —— 将评估后的论文知识写入 Neo4j
=================================================
支持 Neo4j 和 JSON 文件两种存储后端。
MVP 阶段默认使用 JSON，待 Neo4j 配置就绪后切换。

节点类型: Algorithm, Problem, Benchmark, Objective, Mechanism, TechReserve
边类型: SuperiorTo, Solves, EvaluatedOn, AppliedTo, SubClassOf,
        UsesMechanism, PotentialMigrateTo, InspiredBy
"""

import json
import logging
import os
from pathlib import Path
from datetime import datetime
from typing import Optional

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
    """JSON 文件存储，用于 MVP 阶段验证逻辑。"""

    def __init__(self, store_path: str = "kb/graph_store.json"):
        self.store_path = Path(store_path)
        self.data = self._load()

    def _load(self) -> dict:
        if self.store_path.exists():
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            logger.info("JSON图谱加载: %s, nodes=%d, edges=%d",
                        self.store_path, len(data.get("nodes", [])), len(data.get("edges", [])))
            return data
        logger.info("JSON图谱初始化(空): %s", self.store_path)
        return {"nodes": [], "edges": [], "metadata": {"created_at": datetime.now().isoformat()}}

    def _save(self):
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.data["metadata"]["updated_at"] = datetime.now().isoformat()
        self.store_path.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        logger.debug("JSON图谱已保存: %s (nodes=%d, edges=%d)",
                     self.store_path, len(self.data["nodes"]), len(self.data["edges"]))

    def _find_node(self, name: str, type_: str) -> Optional[dict]:
        for n in self.data["nodes"]:
            if n.get("name") == name and n.get("type") == type_:
                return n
        return None

    def _find_edge(self, source: str, target: str, type_: str, benchmark: str = "") -> Optional[dict]:
        for e in self.data["edges"]:
            if (e.get("source") == source and e.get("target") == target and
                e.get("type") == type_ and e.get("benchmark", "") == benchmark):
                return e
        return None

    def save_entities(self, entities: list, paper_source: str):
        logger.info("JSON图谱 save_entities: %d 个实体, paper=%s", len(entities), paper_source)
        for e in entities:
            name = e.get("name", "")
            etype = e.get("type", "")
            if not name or not etype:
                logger.debug("跳过无效实体: name=%s, type=%s", name, etype)
                continue

            existing = self._find_node(name, etype)
            if existing:
                # 合并属性（新值覆盖旧值）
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
                logger.debug("跳过无效关系: source=%s, target=%s, type=%s", source, target, rtype)
                continue

            existing = self._find_edge(source, target, rtype, benchmark)
            if existing:
                # 合并属性
                for k, v in r.items():
                    if v is not None and v != "" and k not in ("source", "target", "type"):
                        existing[k] = v
                existing["updated_at"] = datetime.now().isoformat()
                existing["source_papers"] = list(set(
                    existing.get("source_papers", []) + [paper_source]
                ))
                logger.debug("合并已有边: %s --%s--> %s [benchmark=%s]", source, rtype, target, benchmark)
            else:
                edge = dict(r)
                edge["source_papers"] = [paper_source]
                edge["created_at"] = datetime.now().isoformat()
                self.data["edges"].append(edge)
                logger.info("新增边: %s --%s--> %s [benchmark=%s]", source, rtype, target, benchmark)

        self._save()

    def update_sota(self, benchmark: str, algorithm: str, makespan: int, paper_source: str):
        """更新 SOTA 标记。"""
        logger.info("JSON图谱 update_sota: benchmark=%s, algorithm=%s, makespan=%s",
                    benchmark, algorithm, makespan)

        # 找到该 Benchmark 上的所有 SuperiorTo 边，移除旧的 SOTA 标记
        revoked_count = 0
        for e in self.data["edges"]:
            if (e.get("type") == "SuperiorTo" and
                e.get("benchmark") == benchmark and
                e.get("is_sota", False)):
                e["is_sota"] = False
                e["sota_revoked_at"] = datetime.now().isoformat()
                revoked_count += 1
        if revoked_count:
            logger.info("SOTA标记撤销: benchmark=%s, 撤销 %d 条旧标记", benchmark, revoked_count)

        # 找到新 SOTA 对应的边并标记
        edge = self._find_edge(algorithm, "", "SuperiorTo", benchmark)
        if edge:
            edge["is_sota"] = True
            edge["sota_since"] = datetime.now().isoformat()
            logger.info("SOTA标记设置: %s on %s", algorithm, benchmark)
        else:
            logger.warning("SOTA标记未找到对应边: algorithm=%s, benchmark=%s", algorithm, benchmark)

        # 在 Benchmark 节点上记录 SOTA
        bm_node = self._find_node(benchmark, "Benchmark")
        if bm_node:
            bm_node["sota_algorithm"] = algorithm
            bm_node["sota_makespan"] = makespan
            bm_node["sota_updated_at"] = datetime.now().isoformat()
        else:
            logger.warning("SOTA更新: Benchmark节点不存在 '%s'", benchmark)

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
        """导出 Mermaid 图谱可视化。"""
        lines = ["graph TD"]
        for n in self.data["nodes"]:
            name = n.get("name", "").replace('"', "'")
            ntype = n.get("type", "")
            label = f"{name}({ntype})"
            nid = name.replace(" ", "_").replace("-", "_")
            lines.append(f'    {nid}["{label}"]')

        for e in self.data["edges"]:
            src = e.get("source", "").replace(" ", "_").replace("-", "_")
            tgt = e.get("target", "").replace(" ", "_").replace("-", "_")
            rtype = e.get("type", "")
            bm = e.get("benchmark", "")
            label = f"{rtype}" + (f" [{bm}]" if bm else "")
            lines.append(f'    {src} -->|"{label}"| {tgt}')

        return "\n".join(lines)


# ============================================================
# Neo4j 存储（后续启用）
# ============================================================
class Neo4jGraphStore(GraphStore):
    """Neo4j 图数据库存储。需要 neo4j Python 驱动。"""

    def __init__(self, uri: str = "bolt://localhost:7687",
                 user: str = "neo4j", password: str = ""):
        try:
            from neo4j import GraphDatabase
            logger.info("Neo4j 连接: uri=%s, user=%s", uri, user)
            self.driver = GraphDatabase.driver(uri, auth=(user, password))
            self._create_indexes()
            logger.info("Neo4j 连接成功")
        except ImportError:
            logger.error("neo4j 驱动未安装")
            raise ImportError("请安装 neo4j 驱动: pip install neo4j")
        except Exception as e:
            logger.error("Neo4j 连接失败: %s", e)
            raise ConnectionError(f"无法连接 Neo4j: {e}")

    def _create_indexes(self):
        """创建必要的索引。"""
        with self.driver.session() as session:
            # 节点索引
            for label in ["Algorithm", "Problem", "Benchmark", "Objective", "Mechanism", "TechReserve"]:
                session.run(f"CREATE INDEX IF NOT EXISTS FOR (n:{label}) ON (n.name)")
                logger.debug("Neo4j 索引创建: %s.name", label)
            # 边属性索引
            session.run(
                "CREATE INDEX IF NOT EXISTS FOR ()-[r:SuperiorTo]-() ON (r.benchmark)"
            )
            logger.debug("Neo4j 索引创建: SuperiorTo.benchmark")

    def close(self):
        if self.driver:
            self.driver.close()
            logger.info("Neo4j 连接关闭")

    def save_entities(self, entities: list, paper_source: str):
        logger.info("Neo4j save_entities: %d 个实体, paper=%s", len(entities), paper_source)
        with self.driver.session() as session:
            for e in entities:
                name = e.get("name", "")
                etype = e.get("type", "")
                if not name or not etype:
                    logger.debug("跳过无效实体: name=%s, type=%s", name, etype)
                    continue

                # 映射实体类型到 Neo4j 标签
                label_map = {
                    "Algorithm": "Algorithm",
                    "Problem": "Problem",
                    "Benchmark": "Benchmark",
                    "Objective": "Objective",
                    "Mechanism": "Mechanism",
                    "TechReserve": "TechReserve",
                }
                label = label_map.get(etype, "Entity")

                # 构建 SET 子句（展平嵌套字典，Neo4j 只支持基本类型）
                props = {}
                for k, v in e.items():
                    if k in ("name", "type") or v is None or v == "":
                        continue
                    if isinstance(v, dict):
                        # 展平嵌套字典: confidence_detail.anchor_score -> confidence_detail_anchor_score
                        for sub_k, sub_v in v.items():
                            if sub_v is not None and sub_v != "":
                                props[f"{k}_{sub_k}"] = sub_v
                    elif isinstance(v, (str, int, float, bool)):
                        props[k] = v
                    elif isinstance(v, list):
                        props[k] = json.dumps(v, ensure_ascii=False)
                props["source_paper"] = paper_source
                props["updated_at"] = datetime.now().isoformat()

                set_clause = ", ".join(f"a.{k} = ${k}" for k in props)
                params = {"name": name, **props}

                logger.info("Neo4j MERGE节点: :%s {name=%s}, 属性数=%d", label, name, len(props))
                try:
                    session.run(
                        f"MERGE (a:{label} {{name: $name}}) SET {set_clause}",
                        params
                    )
                except Exception as ex:
                    logger.error("Neo4j MERGE节点失败: :%s {name=%s}, 错误=%s", label, name, ex)
                    raise

    def save_relations(self, relations: list, paper_source: str):
        logger.info("Neo4j save_relations: %d 条关系, paper=%s", len(relations), paper_source)
        with self.driver.session() as session:
            for r in relations:
                source = r.get("source", "")
                target = r.get("target", "")
                rtype = r.get("type", "")
                if not source or not target or not rtype:
                    logger.debug("跳过无效关系: source=%s, target=%s, type=%s", source, target, rtype)
                    continue

                # 展平嵌套属性（Neo4j 只支持基本类型）
                props = {}
                for k, v in r.items():
                    if k in ("source", "target", "type") or v is None or v == "":
                        continue
                    if isinstance(v, dict):
                        for sub_k, sub_v in v.items():
                            if sub_v is not None and sub_v != "":
                                props[f"{k}_{sub_k}"] = sub_v
                    elif isinstance(v, (str, int, float, bool)):
                        props[k] = v
                    elif isinstance(v, list):
                        props[k] = json.dumps(v, ensure_ascii=False)
                props["source_paper"] = paper_source
                props["updated_at"] = datetime.now().isoformat()

                set_clause = ", ".join(f"rel.{k} = ${k}" for k in props)
                params = {"source": source, "target": target, **props}

                logger.info("Neo4j MERGE边: %s -[:%s]-> %s, 属性数=%d", source, rtype, target, len(props))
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
                    logger.error("Neo4j MERGE边失败: %s -[:%s]-> %s, 错误=%s", source, rtype, target, ex)
                    raise

    def update_sota(self, benchmark: str, algorithm: str, makespan: int, paper_source: str):
        logger.info("Neo4j update_sota: benchmark=%s, algorithm=%s, makespan=%s",
                    benchmark, algorithm, makespan)
        with self.driver.session() as session:
            # 移除旧 SOTA 标记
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

            # 设置新 SOTA
            session.run(
                """
                MATCH (a:Algorithm {name: $algorithm})-[r:SuperiorTo {benchmark: $benchmark}]->()
                SET r.is_sota = true, r.sota_since = datetime()
                """,
                {"algorithm": algorithm, "benchmark": benchmark}
            )
            logger.info("Neo4j SOTA标记设置: %s on %s", algorithm, benchmark)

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
    """
    创建图谱存储实例。

    Args:
        backend: "json" 或 "neo4j"
        **kwargs: Neo4j 连接参数 (uri, user, password)
    """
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
# 将评估结果写入图谱
# ============================================================
def write_to_graph(paper_result: dict, evaluation: dict, store: GraphStore):
    """
    将经评估器筛选后的论文知识写入图谱。
    仅写入 decision == "accept" 的论文。
    """
    decision = evaluation.get("decision")
    logger.info("write_to_graph: decision=%s", decision)

    if decision != "accept":
        logger.info("论文未通过评估(decision=%s)，不写入图谱", decision)
        print("   ⏭️ 论文未通过评估，不写入图谱")
        return

    paper_source = paper_result.get("source", "")
    entities = paper_result.get("entities", [])
    relations = paper_result.get("relations", [])

    # 过滤低置信度实体
    high_conf_entities = [e for e in entities if e.get("confidence", 0) >= 0.5]
    low_conf_filtered = len(entities) - len(high_conf_entities)
    if low_conf_filtered > 0:
        logger.info("过滤低置信度实体: %d 个(置信度<0.5), 保留 %d 个", low_conf_filtered, len(high_conf_entities))

    print(f"   📝 写入 {len(high_conf_entities)} 个实体, {len(relations)} 条关系")
    store.save_entities(high_conf_entities, paper_source)
    store.save_relations(relations, paper_source)

    # 更新 SOTA
    perf_gains = evaluation.get("gain_vector", {}).get("performance", [])
    sota_updated = 0
    for g in perf_gains:
        if g.get("improvement_pct") is not None and g["improvement_pct"] > 0:
            store.update_sota(
                benchmark=g["benchmark"],
                algorithm=g.get("new_algorithm", ""),
                makespan=g.get("new_makespan", 0),
                paper_source=paper_source,
            )
            sota_updated += 1
            print(f"   🏆 SOTA更新: {g['benchmark']} → {g['new_algorithm']} (makespan={g['new_makespan']})")
    if sota_updated == 0:
        logger.info("无SOTA更新(无性能超越记录)")

    # 跨界孵化：创建 TechReserve 节点和 PotentialMigrateTo 边
    cd = evaluation.get("cross_domain_potential")
    if cd and cd.get("applicable") and cd.get("potential", 0) >= 0.6:
        logger.info("跨界孵化写入: Potential=%.2f, 创建TechReserve节点和PotentialMigrateTo边", cd["potential"])
        for e in entities:
            if e.get("type") == "Algorithm":
                tech_reserve = dict(e)
                tech_reserve["type"] = "TechReserve"
                tech_reserve["potential_score"] = cd["potential"]
                tech_reserve["S_score"] = cd.get("S", 0)
                tech_reserve["M_score"] = cd.get("M", 0)
                tech_reserve["T_score"] = cd.get("T", 0)
                store.save_entities([tech_reserve], paper_source)

                # 创建 PotentialMigrateTo 边
                for prob_e in entities:
                    if prob_e.get("type") == "Problem":
                        migrate_rel = {
                            "source": e["name"],
                            "target": prob_e["name"],
                            "type": "PotentialMigrateTo",
                            "potential_score": cd["potential"],
                        }
                        store.save_relations([migrate_rel], paper_source)
    else:
        logger.debug("无跨界孵化写入(cd=%s)", cd)

    print("   ✅ 图谱写入完成")
    logger.info("图谱写入完成: entities=%d, relations=%d, sota_updated=%d",
                len(high_conf_entities), len(relations), sota_updated)


# ============================================================
# CLI
# ============================================================
def main():
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="图谱存储")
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

    # 导出 Mermaid 可视化
    if isinstance(store, JSONGraphStore):
        mermaid = store.export_mermaid()
        mermaid_path = Path("kb/graph.mmd")
        mermaid_path.write_text(mermaid, encoding="utf-8")
        print(f"\n📊 Mermaid 图谱: {mermaid_path}")


if __name__ == "__main__":
    main()
