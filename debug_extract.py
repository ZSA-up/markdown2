import os
import sys
import json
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

print(f"LLM provider attr: {getattr(llm, '_he_provider', 'NOT SET')}")

template_path = Path(__file__).resolve().parent / "templates" / "scheduling_graph.yaml"
ka = Template.create(str(template_path), "zh", llm_client=llm)

print(f"data_extractor type: {type(ka.data_extractor)}")
print(f"prompt: {ka.prompt[:200]}...")

# 直接调用提取器
result = ka.data_extractor.invoke({"source_text": md_text})
print(f"\nRaw result type: {type(result)}")
print(f"Raw result: {result}")

# 尝试 dump
try:
    dump = result.model_dump()
    print(f"\nDump keys: {dump.keys()}")
    print(f"nodes count: {len(dump.get('nodes', []))}")
    print(f"edges count: {len(dump.get('edges', []))}")
    print(json.dumps(dump, ensure_ascii=False, indent=2)[:2000])
except Exception as e:
    print(f"Dump error: {e}")
