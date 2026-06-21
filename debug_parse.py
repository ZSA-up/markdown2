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

# Test 1: without DummyEmbeddings (default embedder)
print("=== Test 1: without DummyEmbeddings ===")
ka1 = Template.create(str(template_path), "zh", llm_client=llm)
result1 = ka1.parse(md_text)
print(f"nodes: {len(result1.nodes)}, edges: {len(result1.edges)}")
for n in result1.nodes:
    print(f"  - {n.name} ({n.type})")

# Test 2: with DummyEmbeddings
print("\n=== Test 2: with DummyEmbeddings ===")

class DummyEmbeddings:
    def embed_documents(self, texts):
        return [[0.0] * 1536 for _ in texts]
    def embed_query(self, text):
        return [0.0] * 1536

ka2 = Template.create(str(template_path), "zh", llm_client=llm, embedder=DummyEmbeddings())
result2 = ka2.parse(md_text)
print(f"nodes: {len(result2.nodes)}, edges: {len(result2.edges)}")
for n in result2.nodes:
    print(f"  - {n.name} ({n.type})")
