#!/usr/bin/env python
"""
MVP 主流程入口（薄包装）
========================
实际逻辑在 src/mvp.py 中。此文件仅提供从根目录运行的便捷入口。

用法:
    python mvp.py                              # 仅执行提取（默认）
    python mvp.py output/1/1.md                # 指定论文
    python mvp.py output/1/1.md --evaluate     # 提取后继续评估与入库
    python mvp.py output/1/1.md --backend neo4j --evaluate
    python mvp.py --skip-extract --evaluate    # 跳过提取，使用已有结果评估
"""
from src.utils import fix_windows_encoding
fix_windows_encoding()
from src.mvp import main
main()
