"""
MVP 主流程：1篇论文 → 结构化提取 → 增益评估 → 图谱存储
=======================================================
串联模块1-4，一键跑通完整闭环。

用法:
    python mvp.py                              # 使用默认论文
    python mvp.py output/1/1.md                # 指定论文
    python mvp.py output/1/1.md --backend neo4j  # 使用 Neo4j 存储
    python mvp.py --skip-extract               # 跳过提取，使用已有结果
"""

import sys
import io
import json
import logging
import os
from pathlib import Path
from datetime import datetime

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8")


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


def run_mvp(md_path: str, output_dir: str = "kb",
            backend: str = "json", skip_extract: bool = False,
            neo4j_uri: str = "bolt://localhost:7687",
            neo4j_user: str = "neo4j", neo4j_password: str = ""):
    """
    运行 MVP 完整流程。

    Step 1: 论文结构化提取 (Hyper-Extract AutoSchedulingGraph)
    Step 2: 增益评估 (gain_evaluator.py)
    Step 3: 图谱存储 (graph_store.py)
    """
    logger = logging.getLogger("mvp")

    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")

    md_path = Path(md_path)
    stem = md_path.stem
    paper_dir = Path(output_dir) / stem

    logger.info("MVP启动: input=%s, output=%s, backend=%s, skip_extract=%s",
                md_path, output_dir, backend, skip_extract)

    print("=" * 60)
    print("  生产调度领域自演化知识库 MVP")
    print("  流程: 论文 → 提取 → 评估 → 入库")
    print("=" * 60)

    # ============================================================
    # Step 1: 论文结构化提取
    # ============================================================
    extracted_path = paper_dir / "scheduling_extracted.json"

    if skip_extract and extracted_path.exists():
        print(f"\n⏭️ [Step 1] 跳过提取，使用已有结果: {extracted_path}")
        logger.info("Step1: 跳过提取，使用已有结果: %s", extracted_path)
        paper_result = json.loads(extracted_path.read_text(encoding="utf-8"))
    else:
        print(f"\n{'─' * 60}")
        print(f"  [Step 1] 论文结构化提取")
        print(f"{'─' * 60}")
        print(f"  输入: {md_path}")
        logger.info("Step1: 开始提取, input=%s", md_path)

        from hyperextract import Template
        from hyperextract.utils.client import create_client

        # 读取论文文本
        md_text = md_path.read_text(encoding="utf-8")
        logger.info("论文读取完成: %d 字符", len(md_text))
        print(f"   📄 论文长度: {len(md_text):,} 字符")

        # 加载调度领域模板
        template_path = Path(__file__).resolve().parent / "templates" / "scheduling_graph.yaml"

        # 创建百炼兼容的 LLM 客户端（所有配置统一从 .env 读取）
        api_key = os.environ.get("OPENAI_API_KEY", "")
        base_url = os.environ.get("OPENAI_BASE_URL", "")
        model = os.environ.get("OPENAI_MODEL", "qwen3.7-plus")
        llm_timeout = int(os.environ.get("OPENAI_TIMEOUT", "120"))
        llm_temperature = float(os.environ.get("OPENAI_TEMPERATURE", "0.1"))

        if base_url:
            llm_spec = f"bailian:{model}@{base_url}"
        else:
            llm_spec = f"bailian:{model}"

        logger.info("LLM 客户端配置: spec=%s, timeout=%ds, temperature=%.2f",
                    llm_spec, llm_timeout, llm_temperature)
        print(f"   🔧 LLM: {model} (超时={llm_timeout}s, 温度={llm_temperature})")

        llm, _ = create_client(
            llm=llm_spec, api_key=api_key,
            timeout=llm_timeout, temperature=llm_temperature,
        )
        # chunk_size 由模板 YAML 的 options 段控制，此处不再硬编码覆盖
        ka = Template.create(
            str(template_path), "zh", llm_client=llm, embedder=DummyEmbeddings(),
        )
        logger.info("提取引擎初始化完成: chunk_size=%d, extraction_mode=%s",
                    getattr(ka, 'chunk_size', '?'),
                    getattr(ka, 'extraction_mode', '?'))
        print(f"   ⚙️ 提取引擎: chunk_size={getattr(ka, 'chunk_size', '?')}, "
              f"mode={getattr(ka, 'extraction_mode', '?')}")

        # 提取并执行调度领域后处理（置信度校验等）
        # 加超时保护，防止 API 长时间无响应卡住
        # 超时时间 = max(300, chunk_count * llm_timeout)，至少 600 秒
        # 粗略估算分块数
        estimated_chunks = max(1, len(md_text) // max(1, getattr(ka, 'chunk_size', 8192)))
        parse_timeout = max(600, estimated_chunks * llm_timeout)
        logger.info("提取超时估算: estimated_chunks=%d, parse_timeout=%ds",
                    estimated_chunks, parse_timeout)
        print(f"   ⏱️ 预计分 {estimated_chunks} 块，超时阈值 {parse_timeout}s")

        from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError

        def _parse_with_timeout(ka_instance, text, timeout=600):
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(ka_instance.parse, text)
                return future.result(timeout=timeout)

        try:
            result_ka = _parse_with_timeout(ka, md_text, timeout=parse_timeout)
        except FutureTimeoutError:
            logger.error("提取超时 (%ds)，可能是 API 响应过慢或论文过大", parse_timeout)
            print(f"\n❌ 提取超时 ({parse_timeout}s)")
            print(f"   建议：1) 检查 API 是否正常  2) 减小 chunk_size  3) 先用短论文测试")
            raise RuntimeError(
                f"论文提取超时 ({parse_timeout}s)，"
                f"论文 {len(md_text):,} 字符，预估 {estimated_chunks} 个分块"
            )
        # [DEBUG] 临时调试：确认 parse 返回结果
        print(f"[DEBUG] result_ka type: {type(result_ka)}")
        print(f"[DEBUG] result_ka.nodes count: {len(result_ka.nodes)}")
        for n in result_ka.nodes:
            print(f"[DEBUG]   node: {n.name} ({n.type})")
        raw_data = result_ka.data.model_dump()
        print(f"[DEBUG] raw_data nodes count: {len(raw_data.get('nodes', []))}")
        # hyperextract 返回 nodes/edges，映射为 mvp 期望的 entities/relations
        raw_result = {
            "entities": raw_data.get("nodes", []),
            "relations": raw_data.get("edges", []),
        }

        # 标准化输出结构
        paper_result = {
            "source": str(md_path),
            "extracted_at": datetime.now().isoformat(),
            **raw_result,
        }

        # 保存提取结果
        paper_dir.mkdir(parents=True, exist_ok=True)
        extracted_path.write_text(json.dumps(paper_result, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("Step1: 提取完成, entities=%d, relations=%d",
                    len(paper_result.get("entities", [])), len(paper_result.get("relations", [])))

    # 打印提取摘要
    entities = paper_result.get("entities", [])
    relations = paper_result.get("relations", [])
    print(f"\n📋 提取摘要:")
    for e in entities:
        conf = e.get("confidence", "?")
        print(f"   [{e.get('type', '?')}] {e.get('name', '?')} (置信度={conf})")
    print(f"\n📋 关系摘要:")
    for r in relations:
        bm = f" [{r.get('benchmark')}]" if r.get("benchmark") else ""
        ms = f" makespan={r.get('makespan')}" if r.get("makespan") else ""
        print(f"   {r.get('source', '?')} --{r.get('type', '?')}--> {r.get('target', '?')}{bm}{ms}")

    # ============================================================
    # Step 2: 增益评估
    # ============================================================
    print(f"\n{'─' * 60}")
    print(f"  [Step 2] 增益评估")
    print(f"{'─' * 60}")

    from gain_evaluator import evaluate_paper
    logger.info("Step2: 开始增益评估, kb_path=%s", str(Path(output_dir) / "kb_state.json"))
    evaluation = evaluate_paper(paper_result, str(Path(output_dir) / "kb_state.json"))
    logger.info("Step2: 评估完成, track=%s, decision=%s, reason=%s",
                evaluation.get("track"), evaluation.get("decision"), evaluation.get("decision_reason"))

    track = evaluation.get("track", "?")
    decision = evaluation.get("decision", "?")
    reason = evaluation.get("decision_reason", "?")

    print(f"\n📊 评估结果:")
    print(f"   轨道: {track}")
    print(f"   决策: {decision}")
    print(f"   原因: {reason}")

    gv = evaluation.get("gain_vector", {})

    # 性能增益
    perf = gv.get("performance", [])
    if perf:
        print(f"\n   📈 性能增益:")
        for g in perf:
            if g.get("improvement_pct") is not None:
                print(f"      {g['benchmark']}: {g.get('old_sota_makespan', '?')} → {g['new_makespan']} ({g['improvement_pct']}%)")
            else:
                print(f"      {g['benchmark']}: 首次记录 makespan={g['new_makespan']}")

    # 新颖性增益
    novelty = gv.get("novelty", {})
    print(f"\n   💡 新颖性增益: {novelty.get('novelty_score', 0)}")
    if novelty.get("novel_mechanisms"):
        print(f"      新机制: {', '.join(novelty['novel_mechanisms'])}")
    if novelty.get("novel_problems"):
        print(f"      新问题: {', '.join(novelty['novel_problems'])}")

    # 覆盖增益
    coverage = gv.get("coverage", {})
    print(f"\n   🗺️ 覆盖增益: {coverage.get('coverage_score', 0)}")
    if coverage.get("new_algorithms"):
        print(f"      新算法: {', '.join(coverage['new_algorithms'])}")
    if coverage.get("new_combinations"):
        print(f"      新组合: {', '.join(coverage['new_combinations'][:5])}")

    # 跨界孵化
    cd = evaluation.get("cross_domain_potential")
    if cd and cd.get("applicable"):
        print(f"\n   🔬 跨界孵化: S={cd['S']}, M={cd['M']}, T={cd['T']}, Potential={cd['potential']}")
        print(f"      {cd.get('label', '')}: {cd.get('reasoning', '')}")

    # 冲突
    conflicts = evaluation.get("conflicts", [])
    if conflicts:
        print(f"\n   ⚠️ 冲突检测: {len(conflicts)} 个")
        for c in conflicts:
            print(f"      {c.get('type', '?')}: {c.get('benchmark', '?')}")

    # 保存评估结果
    eval_path = paper_dir / "evaluation_result.json"
    eval_path.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8")

    # ============================================================
    # Step 3: 图谱存储
    # ============================================================
    print(f"\n{'─' * 60}")
    print(f"  [Step 3] 图谱存储 ({backend})")
    print(f"{'─' * 60}")

    from graph_store import create_graph_store, write_to_graph

    logger.info("Step3: 开始图谱存储, backend=%s", backend)
    if backend == "neo4j":
        store = create_graph_store("neo4j", uri=neo4j_uri,
                                   user=neo4j_user, password=neo4j_password)
    else:
        store = create_graph_store("json", store_path=str(Path(output_dir) / "graph_store.json"))

    write_to_graph(paper_result, evaluation, store)
    logger.info("Step3: 图谱存储完成")

    # ============================================================
    # 汇总
    # ============================================================
    print(f"\n{'=' * 60}")
    print(f"  MVP 执行完成!")
    print(f"{'=' * 60}")
    print(f"  论文: {md_path.name}")
    print(f"  轨道: {track}")
    print(f"  决策: {decision}")
    print(f"  原因: {reason}")
    print(f"  实体: {len(entities)} 个 | 关系: {len(relations)} 条")
    print(f"  评估结果: {eval_path}")

    if isinstance(store, type(store)) and hasattr(store, 'export_mermaid'):
        mermaid = store.export_mermaid()
        mermaid_path = Path(output_dir) / "graph.mmd"
        mermaid_path.write_text(mermaid, encoding="utf-8")
        print(f"  图谱可视化: {mermaid_path}")

    # 打印演化日志
    evo = evaluation.get("evolution_log", {})
    if evo:
        print(f"\n📜 演化日志:")
        print(f"   时间: {evo.get('timestamp', '')}")
        print(f"   来源: {evo.get('source_paper', '')}")
        print(f"   操作: {evo.get('decision', '')} - {evo.get('reason', '')}")

    return {
        "paper_result": paper_result,
        "evaluation": evaluation,
    }


# ============================================================
# CLI
# ============================================================
def main():
    import argparse

    parser = argparse.ArgumentParser(
        description="生产调度领域自演化知识库 MVP",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("input", nargs="?", default="output/1/1.md",
                        help="论文 Markdown 文件路径")
    parser.add_argument("-o", "--output", default="kb", help="输出目录")
    parser.add_argument("-b", "--backend", default="json", choices=["json", "neo4j"],
                        help="存储后端 (默认: json)")
    parser.add_argument("--skip-extract", action="store_true",
                        help="跳过提取步骤，使用已有结果")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="启用详细日志输出(DEBUG级别)")
    parser.add_argument("--log-file", default="", help="日志输出文件路径")
    parser.add_argument("--neo4j-uri", default="bolt://localhost:7687")
    parser.add_argument("--neo4j-user", default="neo4j")
    parser.add_argument("--neo4j-password", default="")
    args = parser.parse_args()

    # 日志初始化
    level = logging.DEBUG if args.verbose else logging.INFO
    handlers = [logging.StreamHandler()]
    if args.log_file:
        handlers.append(logging.FileHandler(args.log_file, encoding="utf-8"))
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        handlers=handlers,
    )

    run_mvp(
        md_path=args.input,
        output_dir=args.output,
        backend=args.backend,
        skip_extract=args.skip_extract,
        neo4j_uri=args.neo4j_uri,
        neo4j_user=args.neo4j_user,
        neo4j_password=args.neo4j_password,
    )


if __name__ == "__main__":
    main()
