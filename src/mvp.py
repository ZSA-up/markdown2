"""
MVP 主流程：1篇论文 → 结构化提取 → （可选）增益评估 → （可选）图谱存储
==========================================================================
提取 LLM 与评分 LLM 已分离。默认只执行提取；评估/入库需显式开启或单独执行。

用法:
    python -m src.mvp                           # 仅执行提取（默认）
    python -m src.mvp output/1/1.md             # 指定论文
    python -m src.mvp output/1/1.md --evaluate  # 提取后继续评估与入库
    python -m src.mvp output/1/1.md --backend neo4j --evaluate
    python -m src.mvp --skip-extract --evaluate # 跳过提取，使用已有结果评估
"""

import json
import logging
import os
from pathlib import Path
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError

from .utils import (
    fix_windows_encoding,
    create_extraction_llm_client,
    load_scheduling_template,
    setup_logging,
)


def run_mvp(md_path: str, output_dir: str = "kb",
            backend: str = "json", skip_extract: bool = False,
            skip_evaluate: bool = True,
            neo4j_uri: str = "bolt://localhost:7687",
            neo4j_user: str = "neo4j", neo4j_password: str = ""):
    """
    运行 MVP 流程。

    Step 1: 论文结构化提取 (Hyper-Extract)
    Step 2（可选）: 增益评估 (gain_evaluator)
    Step 3（可选）: 图谱存储 (graph_store)

    提取 LLM 与评分 LLM 已分离；默认只执行提取，不自动评分。
    如需完整闭环，请传 skip_evaluate=False 或单独运行 evaluate 子命令。
    """
    logger = logging.getLogger("mvp")

    md_path = Path(md_path)
    stem = md_path.stem
    paper_dir = Path(output_dir) / stem

    logger.info("MVP启动: input=%s, output=%s, backend=%s, skip_extract=%s",
                md_path, output_dir, backend, skip_extract)

    print("=" * 60)
    print("  生产调度领域自演化知识库 MVP")
    if skip_evaluate:
        print("  流程: 论文 → 提取 （评估/入库需单独执行）")
    else:
        print("  流程: 论文 → 提取 → 评估 → 入库")
    print("=" * 60)

    # ============================================================
    # Step 1: 论文结构化提取
    # ============================================================
    extracted_path = paper_dir / "paper_extracted.json"
    raw_extracted_path = paper_dir / "raw_extracted.json"
    sanitizer_report_path = paper_dir / "extraction_sanitizer_report.json"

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

        # 读取论文文本
        md_text = md_path.read_text(encoding="utf-8")
        logger.info("论文读取完成: %d 字符", len(md_text))
        print(f"   📄 论文长度: {len(md_text):,} 字符")

        # 加载调度领域模板
        template_path = load_scheduling_template()

        # 创建提取专用 LLM 客户端（与评分 LLM 分离）
        llm, embedder = create_extraction_llm_client()
        # 重新读取实际生效的 extraction 配置用于日志展示
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().parent.parent / ".env")
        model = (os.environ.get("EXTRACTION_MODEL")
                 or os.environ.get("OPENAI_MODEL", "qwen3.7-plus"))
        llm_timeout = int(os.environ.get("EXTRACTION_TIMEOUT")
                          or os.environ.get("OPENAI_TIMEOUT", "120"))
        llm_temperature = float(os.environ.get("EXTRACTION_TEMPERATURE")
                                or os.environ.get("OPENAI_TEMPERATURE", "0.1"))

        logger.info("提取 LLM 配置: model=%s, timeout=%ds, temperature=%.2f",
                    model, llm_timeout, llm_temperature)
        print(f"   🔧 提取 LLM: {model} (超时={llm_timeout}s, 温度={llm_temperature})")

        ka = Template.create(
            template_path, "zh", llm_client=llm, embedder=embedder,
            max_workers=1,
        )
        logger.info("提取引擎初始化完成: chunk_size=%d, extraction_mode=%s",
                    getattr(ka, 'chunk_size', '?'),
                    getattr(ka, 'extraction_mode', '?'))
        print(f"   ⚙️ 提取引擎: chunk_size={getattr(ka, 'chunk_size', '?')}, "
              f"mode={getattr(ka, 'extraction_mode', '?')}")

        # 提取并加超时保护
        estimated_chunks = max(1, len(md_text) // max(1, getattr(ka, 'chunk_size', 8192)))
        parse_timeout = max(600, estimated_chunks * llm_timeout)
        logger.info("提取超时估算: estimated_chunks=%d, parse_timeout=%ds",
                    estimated_chunks, parse_timeout)
        print(f"   ⏱️ 预计分 {estimated_chunks} 块，超时阈值 {parse_timeout}s")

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

        # 结果映射
        print(f"[DEBUG] result_ka type: {type(result_ka)}")
        print(f"[DEBUG] result_ka.nodes count: {len(result_ka.nodes)}")
        for n in result_ka.nodes:
            print(f"[DEBUG]   node: {n.name} ({n.type})")
        raw_data = result_ka.data.model_dump()
        print(f"[DEBUG] raw_data nodes count: {len(raw_data.get('nodes', []))}")
        raw_result = {
            "entities": raw_data.get("nodes", []),
            "relations": raw_data.get("edges", []),
        }

        # 获取提取阶段 token 用量
        token_tracker = getattr(llm, "token_tracker", None)
        token_usage = token_tracker.to_dict() if token_tracker else {}
        if token_usage:
            logger.info("提取阶段 LLM token 用量: %s", token_usage)
            print(f"   💰 Token 用量: {token_usage.get('total_tokens', 0):,} "
                  f"(prompt={token_usage.get('prompt_tokens', 0):,}, "
                  f"completion={token_usage.get('completion_tokens', 0):,}, "
                  f"calls={token_usage.get('calls', 0)})")

        # 原始提取结果（未清洗）
        raw_paper_result = {
            "source": str(md_path),
            "extracted_at": datetime.now().isoformat(),
            "token_usage": token_usage,
            **raw_result,
        }

        # 保存原始提取结果（便于调试与复现）
        paper_dir.mkdir(parents=True, exist_ok=True)
        raw_extracted_path.write_text(
            json.dumps(raw_paper_result, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 保存 token 用量明细
        token_usage_path = paper_dir / "extraction_token_usage.json"
        token_usage_path.write_text(
            json.dumps({
                "source": str(md_path),
                "extracted_at": raw_paper_result["extracted_at"],
                "model": model,
                "token_usage": token_usage,
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # 调用清洗层：字段裁剪、Mechanism 实体化、关系清洗
        print("\n🧹 调用提取层清洗器...")
        from .extraction_sanitizer import sanitize
        paper_result, sanitizer_report = sanitize(raw_paper_result)

        # 将 token 用量写入清洗报告，方便审计
        sanitizer_report["token_usage"] = token_usage
        sanitizer_report["model"] = model

        # 保存清洗后的最终结果
        extracted_path.write_text(
            json.dumps(paper_result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        sanitizer_report_path.write_text(
            json.dumps(sanitizer_report, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        logger.info("Step1: 提取完成并清洗, entities=%d, relations=%d, "
                    "mechanisms_created=%d, dangling_removed=%d",
                    len(paper_result.get("entities", [])),
                    len(paper_result.get("relations", [])),
                    sanitizer_report.get("mechanisms_created", 0),
                    sanitizer_report.get("dangling_removed", 0))
        print(f"   清洗报告: 越界字段删除 {sum(sanitizer_report.get('removed_fields_count', {}).values())}, "
              f"新增 Mechanism {sanitizer_report.get('mechanisms_created', 0)}, "
              f"新增 TransferAssessment {sanitizer_report.get('transfer_assessment_created', 0)}, "
              f"删除 dangling 关系 {sanitizer_report.get('dangling_removed', 0)}")

    # 打印提取摘要
    entities = paper_result.get("entities", [])
    relations = paper_result.get("relations", [])
    print(f"\n📋 提取摘要 ({len(entities)} 个实体):")
    for e in entities:
        conf = e.get("confidence", "?")
        etype = e.get("type", "?")
        ename = e.get("name", "?")
        aliases = e.get("aliases", [])

        if etype == "PerformanceEvidence":
            obj_val = e.get("objective_value", "?")
            obj = e.get("objective", "")
            inst = e.get("benchmark_instance", "")
            pscale = e.get("problem_scale", "")
            baseline = e.get("baseline", "")
            gap = e.get("gap")
            cr = e.get("credibility_runs", 0) or 0
            stat = "✓统计检验" if e.get("credibility_statistical_test") else ""
            print(f"   📊 [{etype}] {ename}")
            parts = [f"值={obj_val} [{obj}] @{inst}"]
            if pscale:
                parts.append(f"规模={pscale}")
            if baseline:
                parts.append(f"基线={baseline}")
            if gap is not None:
                parts.append(f"gap={gap:+.1f}%")
            parts.append(f"运行{cr}次 {stat}")
            parts.append(f"置信度={conf}")
            print(f"      {' | '.join(parts)}")
        elif etype == "Algorithm":
            cat = e.get("category", "")
            base = e.get("base_algorithm", [])
            comps = e.get("innovation_components", e.get("components", []))  # v3+v2兼容
            cm = e.get("core_mechanism", "")
            print(f"   🔧 [{etype}] {ename} (置信度={conf})")
            if aliases:
                print(f"      别名: {', '.join(aliases)}")
            if cat:
                print(f"      类别: {cat}")
            if base:
                print(f"      基础算法: {', '.join(base)}")
            if cm:
                print(f"      核心创新: {cm[:80]}")
            if comps:
                print(f"      创新组件 ({len(comps)}):")
                for c in comps[:5]:
                    print(f"        └ {c}")
                if len(comps) > 5:
                    print(f"        └ ...共{len(comps)}个")
        elif etype == "Problem":
            abg = e.get("alpha_beta_gamma", "")
            variant = e.get("variant", "")
            constraints = e.get("constraints", [])
            obj_list = e.get("problem_objective", [])
            chars = e.get("problem_characteristics", [])
            print(f"   📐 [{etype}] {ename} (置信度={conf})")
            if aliases:
                print(f"      别名: {', '.join(aliases)}")
            if abg:
                print(f"      Graham符号: {abg}")
            if variant:
                print(f"      变体: {variant}")
            if constraints:
                print(f"      约束: {', '.join(constraints)}")
            if obj_list:
                print(f"      目标: {', '.join(obj_list)}")
            if chars:
                print(f"      特征: {', '.join(chars)}")
        elif etype == "Benchmark":
            dtype = e.get("dataset_type", "")
            src = e.get("source", "")
            insts = e.get("instances", [])
            is_example = (dtype == "illustrative_example")
            icon = "📝" if is_example else "📦"
            print(f"   {icon} [{etype}] {ename} (置信度={conf})")
            if dtype:
                warn = " ⚠️ 非真实实验数据!" if is_example else ""
                print(f"      类型: {dtype}{warn}")
            if src:
                print(f"      来源: {src}")
            if insts:
                print(f"      实例({len(insts)}): {', '.join(insts[:10])}")
                if len(insts) > 10:
                    print(f"      ...共{len(insts)}个实例")
        elif etype == "Mechanism":
            mt = e.get("mechanism_type", "")
            md = e.get("mechanism_description", "")
            print(f"   ⚙️ [{etype}] {ename} (置信度={conf})")
            if mt:
                print(f"      类型: {mt}")
            if md:
                print(f"      描述: {md[:100]}")
        elif etype == "TransferAssessment":
            print(f"   🔬 [{etype}] {ename} (置信度={conf})")
            print(f"      S/M/T 分数: 待入库 agent 填写")
        else:
            print(f"   [{etype}] {ename} (置信度={conf})")

    print(f"\n📋 关系摘要 ({len(relations)} 条):")
    for r in relations:
        rtype = r.get("type", "?")
        src = r.get("source", "?")
        tgt = r.get("target", "?")

        if rtype == "HasPerformance":
            print(f"   {src} --取得性能数据--> {tgt}")
        elif rtype == "ComparesTo":
            desc = (r.get("description") or "")[:60]
            print(f"   {src} --对比--> {tgt} | {desc}")
        elif rtype == "Solves":
            print(f"   {src} --解决--> {tgt}")
        elif rtype == "Introduces":
            desc = (r.get("description") or "")[:60]
            print(f"   💡 {src} --引入新机制--> {tgt}" + (f" | {desc}" if desc else ""))
        elif rtype == "Uses":
            desc = (r.get("description") or "")[:60]
            print(f"   🔗 {src} --使用机制--> {tgt}" + (f" | {desc}" if desc else ""))
        elif rtype == "AssessesTransfer":
            print(f"   🔬 {src} --跨界评估--> {tgt}")
        elif rtype == "PotentialMigrateTo":
            score = r.get("potential_score", "")
            score_str = f" (potential={score})" if score != "" else ""
            print(f"   🌉 {src} --可能迁移到--> {tgt}{score_str}")
        elif rtype == "Improves":
            desc = (r.get("description") or "")[:60]
            print(f"   🔄 {src} --改进--> {tgt}" + (f" | {desc}" if desc else ""))
        elif rtype == "Extends":
            print(f"   ➕ {src} --扩展--> {tgt}")
        elif rtype == "Uses":
            print(f"   🔗 {src} --使用--> {tgt}")
        elif rtype == "PerformanceOn":
            bm = r.get("benchmark", "")
            print(f"   {src} --在{bm}上测得--> {tgt}")
        else:
            bm = f" [{r.get('benchmark')}]" if r.get("benchmark") else ""
            print(f"   {src} --{rtype}--> {tgt}{bm}")

    # ============================================================
    # Step 2: 增益评估（默认跳过，由独立评分 LLM 后续执行）
    # ============================================================
    evaluation = None
    track = decision = reason = "未执行"
    eval_path = None
    store = None

    if skip_evaluate:
        print(f"\n{'─' * 60}")
        print(f"  [Step 2] 增益评估（已跳过）")
        print(f"{'─' * 60}")
        print(f"  提取 LLM 与评分 LLM 已分离，本次不自动评分。")
        print(f"  如需评估，请运行:")
        print(f"    python -m src.cli evaluate {extracted_path}")
        logger.info("Step2: 跳过增益评估（按配置分离提取/评分 LLM）")
    else:
        print(f"\n{'─' * 60}")
        print(f"  [Step 2] 增益评估")
        print(f"{'─' * 60}")

        from .gain_evaluator import evaluate_paper, build_evaluation_audit
        kb_state_path = str(Path(output_dir) / "kb_state.json")
        logger.info("Step2: 开始增益评估, kb_path=%s", kb_state_path)
        evaluation = evaluate_paper(paper_result, kb_state_path)
        logger.info("Step2: 评估完成, track=%s, decision=%s, reason=%s",
                    evaluation.get("track"), evaluation.get("decision"),
                    evaluation.get("decision_reason"))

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
            improvements = [g for g in perf if g.get("type") == "improvement"]
            first_records = [g for g in perf if g.get("type") == "first_record"]
            incomparables = [g for g in perf if g.get("type") == "incomparable"]
            legacy = [g for g in perf if g.get("type") not in
                      ("improvement", "first_record", "incomparable")]

            print(f"\n   📈 性能证据 ({len(perf)} 条):")

            if improvements:
                print(f"      ✅ 条件可比的改进 ({len(improvements)} 条):")
                for g in improvements:
                    wip = g.get("weighted_improvement_pct", g.get("improvement_pct", 0))
                    print(f"         {g['benchmark_instance']}[{g.get('objective','')}]: "
                          f"{g.get('existing_value','?')}→{g['objective_value']} "
                          f"({g['improvement_pct']:+.1f}%, 加权={wip:+.1f}%)")
                    if g.get("warnings"):
                        print(f"         ⚠️ {g['warnings']}")

            if first_records:
                print(f"      🆕 首次记录 ({len(first_records)} 条):")
                for g in first_records:
                    print(f"         {g['benchmark_instance']}[{g.get('objective','')}]: "
                          f"值={g['objective_value']} "
                          f"(可信度={g.get('credibility_score','?')}, "
                          f"统计检验={'有' if g.get('has_statistical_test') else '无'})")

            if incomparables:
                print(f"      ⚠️ 条件不可比 ({len(incomparables)} 条):")
                for g in incomparables[:3]:
                    warnings = '; '.join(g.get('warnings', []))
                    print(f"         {g['benchmark_instance']}: {warnings}")

            if legacy:
                print(f"      📦 旧格式 ({len(legacy)} 条):")
                for g in legacy:
                    imp = g.get("improvement_pct")
                    if imp is not None:
                        print(f"         {g.get('benchmark','?')}: "
                              f"{g.get('old_sota_makespan','?')} → "
                              f"{g.get('new_makespan','?')} ({imp}%)")
                    else:
                        print(f"         {g.get('benchmark','?')}: "
                              f"首次记录 makespan={g.get('new_makespan','?')}")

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
            print(f"\n   🔬 跨界孵化: S={cd['S']}, M={cd['M']}, T={cd['T']}, "
                  f"Potential={cd['potential']}")
            print(f"      {cd.get('label', '')}: {cd.get('reasoning', '')}")

        # 冲突
        conflicts = evaluation.get("conflicts", [])
        if conflicts:
            print(f"\n   ⚠️ 冲突检测: {len(conflicts)} 个")
            for c in conflicts:
                print(f"      {c.get('type', '?')}: {c.get('benchmark', '?')}")

        # 保存评估结果
        eval_path = paper_dir / "evaluation_result.json"
        eval_path.write_text(
            json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 保存评估审计日志（包含 evaluation_result 关键摘要）
        audit = build_evaluation_audit(
            paper_result, evaluation, kb_state_path,
            input_path=str(extracted_path),
            source_path=paper_result.get("source", str(md_path)),
        )
        audit_path = paper_dir / "evaluation_audit.json"
        audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2),
                              encoding="utf-8")
        logger.info("评估审计日志已保存: %s", audit_path)

        # ============================================================
        # Step 3: 图谱存储
        # ============================================================
        print(f"\n{'─' * 60}")
        print(f"  [Step 3] 图谱存储 ({backend})")
        print(f"{'─' * 60}")

        from .graph_store import create_graph_store, write_to_graph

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
    print(f"  实体: {len(entities)} 个 | 关系: {len(relations)} 条")

    if skip_evaluate:
        print(f"  提取结果: {extracted_path}")
        print(f"  评估/入库已跳过，请单独执行 evaluate / store 子命令")
    else:
        print(f"  轨道: {track}")
        print(f"  决策: {decision}")
        print(f"  原因: {reason}")
        print(f"  评估结果: {eval_path}")

        if store and hasattr(store, 'export_mermaid'):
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

    fix_windows_encoding()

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
    parser.add_argument("--evaluate", action="store_true",
                        help="提取后继续执行增益评估与图谱存储（默认跳过）")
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
        skip_evaluate=not args.evaluate,
        neo4j_uri=args.neo4j_uri,
        neo4j_user=args.neo4j_user,
        neo4j_password=args.neo4j_password,
    )


if __name__ == "__main__":
    main()
