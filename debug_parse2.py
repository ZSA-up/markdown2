import os
import sys
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")
sys.path.insert(0, str(Path(__file__).resolve().parent / "Hyper-Extract-main"))

from hyperextract import Template
from hyperextract.utils.client import create_client

md_path = Path("output/1/11.md")
md_text = md_path.read_text(encoding="utf-8")

api_key = os.environ.get("OPENAI_API_KEY", "")
base_url = os.environ.get("OPENAI_BASE_URL", "")
model = os.environ.get("OPENAI_MODEL", "qwen3.7-plus")

llm_spec = f"bailian:{model}@{base_url}" if base_url else f"bailian:{model}"
llm, _ = create_client(llm=llm_spec, api_key=api_key)

template_path = Path(__file__).resolve().parent / "templates" / "scheduling_graph.yaml"

class DummyEmbeddings:
    def embed_documents(self, texts):
        return [[0.0] * 1536 for _ in texts]
    def embed_query(self, text):
        return [0.0] * 1536

print("=== Test: ka.parse() with DummyEmbeddings ===")
ka = Template.create(str(template_path), "zh", llm_client=llm, embedder=DummyEmbeddings())
print(f"extraction_mode: {ka.extraction_mode}")
print(f"chunk_size: {ka.chunk_size}, text_len: {len(md_text)}")

# 先直接测 data_extractor
print("\n--- direct data_extractor.invoke ---")
direct = ka.data_extractor.invoke({"source_text": md_text})
print(f"direct result nodes: {len(direct.nodes)}, edges: {len(direct.edges)}")

# 再测 parse
print("\n--- ka.parse() ---")
result = ka.parse(md_text)
print(f"parse result nodes: {len(result.nodes)}, edges: {len(result.edges)}")
for n in result.nodes:
    print(f"  node: {n.name} ({n.type})")
for e in result.edges:
    print(f"  edge: {e.source} --{e.type}--> {e.target}")
