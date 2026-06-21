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

ka = Template.create(
    str(template_path), "zh", llm_client=llm, embedder=DummyEmbeddings(),
    chunk_size=32768,
)

print(f"text_len={len(md_text)}, chunk_size={ka.chunk_size}")
print(f"extraction_mode={ka.extraction_mode}")

# 直接调用 parse
print("\n=== calling ka.parse() ===")
result_ka = ka.parse(md_text)
print(f"result_ka type: {type(result_ka)}")
print(f"result_ka.nodes count: {len(result_ka.nodes)}")
for n in result_ka.nodes:
    print(f"  node: {n.name} ({n.type})")

print(f"\nresult_ka.data type: {type(result_ka.data)}")
raw_data = result_ka.data.model_dump()
print(f"raw_data keys: {raw_data.keys()}")
print(f"nodes count from data: {len(raw_data.get('nodes', []))}")
print(f"edges count from data: {len(raw_data.get('edges', []))}")
