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

ka = Template.create(str(template_path), "zh", llm_client=llm, embedder=DummyEmbeddings())

print(f"extraction_mode: {ka.extraction_mode}")
print(f"chunk_size: {ka.chunk_size}, text_len: {len(md_text)}")

# 直接提取
direct = ka.data_extractor.invoke({"source_text": md_text})
print(f"\nDirect extract: {len(direct.nodes)} nodes, {len(direct.edges)} edges")

# 手动走 merge_batch_data 的逻辑
print("\n--- Testing merge_batch_data ---")
graph_list = [direct]
print(f"graph_list[0] type: {type(graph_list[0])}")
print(f"self.graph_schema: {ka.graph_schema}")
print(f"isinstance: {isinstance(graph_list[0], ka.graph_schema)}")

all_nodes = []
for graph in graph_list:
    all_nodes.extend(graph.nodes)
print(f"all_nodes before merge: {len(all_nodes)}")
for n in all_nodes:
    print(f"  - {n.name}")

print(f"\nnode_merger type: {type(ka.node_merger)}")
merged = ka.node_merger.merge(all_nodes)
print(f"merged_nodes after merge: {len(merged)}")
for n in merged:
    print(f"  - {n.name}")

# 测试 _set_data_state
print("\n--- Testing _set_data_state ---")
empty = ka._create_empty_instance()
print(f"new instance nodes before set: {len(empty.nodes)}")
empty._set_data_state(direct)
print(f"new instance nodes after set: {len(empty.nodes)}")
