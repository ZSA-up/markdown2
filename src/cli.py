#!/usr/bin/env python
"""统一 CLI 入口
=============
提供 run、dedup、evaluate、store、sanitize 等子命令。

用法:
    python -m src.cli run output/1/1.md -v        # 运行 MVP 管道
    python -m src.cli dedup kb/kb_state.json       # 预览去重
    python -m src.cli dedup --apply                # 执行去重
    python -m src.cli evaluate kb/1/paper_extracted.json 
    python -m src.cli sanitize kb/1/raw_extracted.json  # 清洗已有原始提取结果
"""
import sys
import json
import logging
from datetime import datetime
from pathlib import Path

# 确保 src/ 可被导入
_project_root = Path(__file__).resolve().parent.parent
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))

from src.utils import fix_windows_encoding, setup_logging


def main():
    fix_windows_encoding()

    import argparse
    parser = argparse.ArgumentParser(
        description="生产调度领域自演化知识库 CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", help="子命令")

    # ── run: MVP 管道 ──
    run_parser = subparsers.add_parser("run", help="运行 MVP 完整管道")
    run_parser.add_argument("input", nargs="?", default="output/1/1.md",
                            help="论文 Markdown 文件路径")
    run_parser.add_argument("-o", "--output", default="kb", help="输出目录")
    run_parser.add_argument("-b", "--backend", default="json",
                            choices=["json", "neo4j"], help="存储后端")
    run_parser.add_argument("--skip-extract", action="store_true",
                            help="跳过提取步骤")
    run_parser.add_argument("--evaluate", action="store_true",
                            help="提取后继续执行增益评估与图谱存储（默认跳过）")
    run_parser.add_argument("-v", "--verbose", action="store_true",
                            help="详细日志")
    run_parser.add_argument("--log-file", default="", help="日志文件路径")
    run_parser.add_argument("--neo4j-uri", default="bolt://localhost:7687")
    run_parser.add_argument("--neo4j-user", default="neo4j")
    run_parser.add_argument("--neo4j-password", default="")

    # ── dedup: 实体去重 ──
    dedup_parser = subparsers.add_parser("dedup", help="对 kb_state.json 执行实体去重")
    dedup_parser.add_argument("kb_state", nargs="?", default="kb/kb_state.json",
                              help="知识库状态文件路径")
    dedup_parser.add_argument("--apply", action="store_true",
                              help="应用去重（默认仅预览）")
    dedup_parser.add_argument("--no-auto-discover", action="store_true",
                              help="禁用自动发现注册别名")

    # ── evaluate: 单独评估 ──
    eval_parser = subparsers.add_parser("evaluate", help="评估已提取的论文知识")
    eval_parser.add_argument("input", help="paper_extracted.json 路径")
    eval_parser.add_argument("-k", "--kb", default="kb/kb_state.json",
                             help="知识库状态文件路径")
    eval_parser.add_argument("-v", "--verbose", action="store_true")
    eval_parser.add_argument("--log-file", default="",
                             help="评估日志文件路径（默认不写文件）")

    # ── store: 单独存储 ──
    store_parser = subparsers.add_parser("store", help="将评估结果写入图谱存储")
    store_parser.add_argument("extracted", help="paper_extracted.json 路径")
    store_parser.add_argument("evaluation", help="evaluation_result.json 路径")
    store_parser.add_argument("-b", "--backend", default="json",
                              choices=["json", "neo4j"], help="存储后端")

    # ── batch: 批量处理 ──
    batch_parser = subparsers.add_parser("batch", help="批量处理目录下所有 Markdown 论文")
    batch_parser.add_argument("input_dir", nargs="?", default="output",
                              help="Markdown 文件所在目录 (默认: output)")
    batch_parser.add_argument("-o", "--output", default="kb", help="输出目录")
    batch_parser.add_argument("-b", "--backend", default="json",
                              choices=["json", "neo4j"], help="存储后端")
    batch_parser.add_argument("--no-skip-existing", action="store_true",
                              help="不跳过已存在 paper_extracted.json 的论文")
    batch_parser.add_argument("--evaluate", action="store_true",
                              help="每篇提取后继续执行评估与存储（默认跳过）")
    batch_parser.add_argument("-v", "--verbose", action="store_true",
                              help="详细日志")
    batch_parser.add_argument("--log-file", default="", help="日志文件路径")
    batch_parser.add_argument("--neo4j-uri", default="bolt://localhost:7687")
    batch_parser.add_argument("--neo4j-user", default="neo4j")
    batch_parser.add_argument("--neo4j-password", default="")

    # ── sanitize: 清洗原始提取结果 ──
    sanitize_parser = subparsers.add_parser("sanitize", help="清洗原始提取结果并输出 paper_extracted.json")
    sanitize_parser.add_argument("input", help="原始提取结果 JSON 文件路径 (raw_extracted.json)")
    sanitize_parser.add_argument("-o", "--output", help="清洗后输出路径 (默认: input 同级 paper_extracted.json)")
    sanitize_parser.add_argument("-r", "--report", help="清洗报告输出路径 (默认: output 同级 extraction_sanitizer_report.json)")

    args = parser.parse_args()

    if args.command == "run":
        logger = setup_logging("mvp", args.verbose, args.log_file)
        from src.mvp import run_mvp
        run_mvp(
            md_path=args.input, output_dir=args.output,
            backend=args.backend, skip_extract=args.skip_extract,
            skip_evaluate=not args.evaluate,
            neo4j_uri=args.neo4j_uri, neo4j_user=args.neo4j_user,
            neo4j_password=args.neo4j_password,
        )

    elif args.command == "dedup":
        from src.entity_resolver import deduplicate_kb_state
        result = deduplicate_kb_state(
            args.kb_state,
            dry_run=not args.apply,
            auto_discover=not args.no_auto_discover,
        )
        print("\n" + "=" * 55)
        print("  实体去重" + ("（预览）" if result.get("dry_run") else "（已应用）"))
        print("=" * 55)

        for etype, info in result.get("entity_types", {}).items():
            print(f"\n  [{etype}]")
            print(f"    原始数量: {info['original_count']}")
            print(f"    发现组数: {info['groups_found']}")
            print(f"    待合并:   {info['entities_to_merge']}")
            if info['groups']:
                print(f"    分组详情:")
                for canonical, variants in info['groups'].items():
                    print(f"      规范名: \"{canonical}\"")
                    for v in variants:
                        if v != canonical:
                            print(f"        ← \"{v}\"")

        if result.get("aliases_added"):
            print(f"\n  新增别名注册: {result['aliases_added']} 条 → kb/entity_aliases.json")

        if result.get("dry_run"):
            print(f"\n  ⚠️ 预览模式，未实际修改。使用 --apply 执行去重。")
        else:
            print(f"\n  ✅ 去重完成: {result.get('output_path', '')}")

    elif args.command == "evaluate":
        setup_logging("evaluate", args.verbose, args.log_file)
        from src.gain_evaluator import evaluate_paper, build_evaluation_audit
        input_path = Path(args.input)
        if not input_path.exists():
            print(f"❌ 文件不存在: {input_path}")
            sys.exit(1)
        paper_result = json.loads(input_path.read_text(encoding="utf-8"))
        result = evaluate_paper(paper_result, args.kb)

        # 保存评估审计日志（包含关键摘要）
        audit = build_evaluation_audit(
            paper_result, result, args.kb,
            input_path=str(input_path),
            source_path=paper_result.get("source", str(input_path)),
        )
        audit_path = input_path.parent / "evaluation_audit.json"
        audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2),
                              encoding="utf-8")
        logger = logging.getLogger("evaluate")
        logger.info("评估审计日志已保存: %s", audit_path)

        print(json.dumps(result, ensure_ascii=False, indent=2))

    elif args.command == "store":
        from src.graph_store import create_graph_store, write_to_graph
        paper = json.loads(Path(args.extracted).read_text(encoding="utf-8"))
        evaluation = json.loads(Path(args.evaluation).read_text(encoding="utf-8"))
        store = create_graph_store(args.backend)
        write_to_graph(paper, evaluation, store)
        print("✅ 图谱存储完成")

    elif args.command == "batch":
        logger = setup_logging("batch", args.verbose, args.log_file)
        from src.mvp import run_mvp

        input_dir = Path(args.input_dir)
        if not input_dir.exists():
            print(f"❌ 目录不存在: {input_dir}")
            sys.exit(1)

        md_files = sorted(input_dir.rglob("*.md"))
        if not md_files:
            print(f"❌ {input_dir}/ 下没有 Markdown 文件")
            sys.exit(1)

        print("=" * 60)
        print("  批量处理 Markdown 论文")
        print(f"  输入目录: {input_dir}")
        print(f"  输出目录: {args.output}")
        print(f"  发现论文: {len(md_files)} 篇")
        print(f"  跳过已存在: {'否' if args.no_skip_existing else '是'}")
        print("=" * 60)

        skipped = []
        processed = []
        failed = []

        for md_path in md_files:
            stem = md_path.stem
            extracted_path = Path(args.output) / stem / "paper_extracted.json"

            if extracted_path.exists() and not args.no_skip_existing:
                skipped.append(md_path)
                print(f"\n⏭️ 跳过（已存在 {extracted_path}）: {md_path}")
                continue

            print(f"\n{'─' * 60}")
            print(f"  处理 [{len(processed) + len(failed) + len(skipped) + 1}/{len(md_files)}]: {md_path}")
            print(f"{'─' * 60}")

            try:
                run_mvp(
                    md_path=str(md_path), output_dir=args.output,
                    backend=args.backend, skip_extract=False,
                    skip_evaluate=not args.evaluate,
                    neo4j_uri=args.neo4j_uri, neo4j_user=args.neo4j_user,
                    neo4j_password=args.neo4j_password,
                )
                processed.append(md_path)
            except Exception as e:
                failed.append((md_path, e))
                logger.error("处理失败: %s, error=%s", md_path, e)
                print(f"\n❌ 处理失败: {md_path}\n   {e}")

        print(f"\n{'=' * 60}")
        print("  批量处理完成")
        print(f"{'=' * 60}")
        print(f"  成功: {len(processed)}")
        print(f"  跳过: {len(skipped)}")
        print(f"  失败: {len(failed)}")
        if failed:
            print("\n  失败列表:")
            for md_path, e in failed:
                print(f"    - {md_path}: {e}")

    elif args.command == "sanitize":
        from src.extraction_sanitizer import sanitize_paper_file
        input_path = Path(args.input)
        if not input_path.exists():
            print(f"❌ 文件不存在: {input_path}")
            sys.exit(1)
        sanitized, report = sanitize_paper_file(str(input_path), args.output, args.report)
        print(f"✅ 清洗完成: {input_path}")
        print(f"   实体: {report['original_entity_count']} -> {report['final_entity_count']}")
        print(f"   关系: {report['original_relation_count']} -> {report['final_relation_count']}")
        print(f"   新增 Mechanism: {report['mechanisms_created']}")
        print(f"   新增 TransferAssessment: {report['transfer_assessment_created']}")
        print(f"   删除越界字段: {sum(report['removed_fields_count'].values())}")
        print(f"   删除 dangling 关系: {report['dangling_removed']}")
        print(f"   删除重复关系: {report['duplicates_removed']}")

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
