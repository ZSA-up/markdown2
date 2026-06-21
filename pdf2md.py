"""
MinerU PDF → Markdown 命令行工具
=================================
使用 MinerU v4 API 将 PDF 转换为 Markdown。

用法:
    python pdf2md.py                        # 转换 input/ 下所有 PDF → output/
    python pdf2md.py file.pdf               # 转换单个文件
    python pdf2md.py file.pdf -o results/   # 指定输出目录
    python pdf2md.py -i papers/ -o results/ # 批量转换

依赖: pip install requests
"""

import sys
import io
from pathlib import Path

# 修复 Windows GBK 编码，并强制行缓冲确保流式输出
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
    except Exception:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", line_buffering=True)
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", line_buffering=True)

# 导入封装好的客户端
from pdf2md import MinerUClient


def main():
    import argparse

    parser = argparse.ArgumentParser(
        description="MinerU PDF → Markdown 转换工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python pdf2md.py                        默认转换 input/ 下所有 PDF
  python pdf2md.py paper.pdf              转换单个文件
  python pdf2md.py paper.pdf -o results/  指定输出目录
  python pdf2md.py -i papers/ -o results/ 批量模式
        """,
    )
    parser.add_argument("file", nargs="?", default=None, help="PDF 文件路径")
    parser.add_argument("-i", "--input", default="input", help="输入目录 (默认: input/)")
    parser.add_argument("-o", "--output", default="output", help="输出目录 (默认: output/)")
    parser.add_argument("-m", "--model", default="pipeline",
                        choices=["pipeline", "vlm", "MinerU-HTML"],
                        help="模型版本 (默认: pipeline)")
    parser.add_argument("-l", "--language", default="ch", help="文档语言 (默认: ch)")
    parser.add_argument("--no-formula", action="store_true", help="禁用公式识别")
    parser.add_argument("--no-table", action="store_true", help="禁用表格识别")
    parser.add_argument("--ocr", action="store_true", help="启用 OCR")
    args = parser.parse_args()

    # 创建客户端（带进度回调）
    stage_icons = {"upload": "📤", "poll": "⏳", "download": "📥"}
    def on_progress(stage, message):
        icon = stage_icons.get(stage, "  ")
        print(f"  {icon} {message}")

    client = MinerUClient.from_env(
        model=args.model,
        language=args.language,
        enable_formula=not args.no_formula,
        enable_table=not args.no_table,
        is_ocr=args.ocr,
        on_progress=on_progress,
    )

    print("=" * 55)
    print(f"  MinerU PDF → Markdown ({args.model})")
    print("=" * 55)

    # 单文件模式
    if args.file:
        pdf_path = Path(args.file)
        if not pdf_path.exists():
            print(f"❌ 文件不存在: {pdf_path}")
            sys.exit(1)
        print(f"\n📄 {pdf_path.name}")
        output_path = client.convert(pdf_path, args.output)
        print(f"\n✅ 完成 → {output_path}")
    else:
        # 批量模式
        input_dir = Path(args.input)
        pdf_files = sorted(input_dir.glob("*.pdf"))
        if not pdf_files:
            print(f"❌ {input_dir}/ 下没有 PDF 文件")
            sys.exit(1)

        output_dir = Path(args.output)
        to_process = []
        skipped = []
        for f in pdf_files:
            expected_md = output_dir / f.stem / f"{f.stem}.md"
            if expected_md.exists():
                skipped.append(f)
            else:
                to_process.append(f)

        if skipped:
            print(f"\n⏭️ {len(skipped)} 个已存在，跳过:")
            for f in skipped:
                print(f"   - {f.name}")

        if not to_process:
            print(f"\n✅ 所有文件均已存在，无需处理")
            sys.exit(0)

        print(f"\n📂 {len(to_process)} 个待处理 PDF:")
        for f in to_process:
            size_mb = f.stat().st_size / (1024 * 1024)
            print(f"   - {f.name} ({size_mb:.1f} MB)")

        results = []
        for f in to_process:
            path = client.convert(f, args.output)
            if path:
                results.append(path)
        print(f"\n{'=' * 55}")
        print(f"  完成: {len(results)}/{len(to_process)} → {args.output}")
        print(f"{'=' * 55}")


if __name__ == "__main__":
    main()
