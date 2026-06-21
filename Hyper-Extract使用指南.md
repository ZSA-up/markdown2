# Hyper-Extract 结构化提取实践指南

本文档基于实际项目经验，总结如何通过程序设置确保 Hyper-Extract 成功完成结构化知识提取。

---

## 一、环境准备

### 1.1 安装方式（必须可编辑安装）

由于需要修改源码适配国内模型，必须使用 `-e` 可编辑模式安装：

```bash
git clone https://github.com/yifanfeng97/Hyper-Extract.git
cd Hyper-Extract
pip install -e .
```

> 普通 `pip install` 安装后无法修改源码，会导致百炼等平台无法使用。

### 1.2 依赖检查

核心依赖：
- `langchain-openai`
- `pydantic`
- `ontomem`（内部去重与合并引擎）
- `ontosight`（可视化）

---

## 二、LLM 客户端配置（关键步骤）

### 2.1 阿里云百炼平台适配

百炼的 OpenAI 兼容层**不支持** `chat.completions.parse` / `json_schema`，需要修改两处源码：

#### 修改 1：标记 LLM 提供商

**文件**：`hyperextract/utils/client.py`

在为百炼创建 `ChatOpenAI` 实例后，添加 `_he_provider` 标记：

```python
llm = ChatOpenAI(
    model=config["model"],
    api_key=config["api_key"],
    base_url=config.get("base_url"),
    temperature=config.get("temperature", 0),
)

if config.get("provider") == "bailian":
    llm._he_provider = "bailian"

return llm
```

#### 修改 2：替换 with_structured_output

**文件**：`hyperextract/types/base.py` 的 `__init__` 方法

在 `self.data_extractor` 构建逻辑处，添加百炼兼容分支：

```python
if getattr(self.llm_client, "_he_provider", None) == "bailian":
    from langchain_core.output_parsers import PydanticOutputParser
    from langchain_core.prompts import SystemMessagePromptTemplate
    from langchain_core.runnables import RunnableLambda

    _parser = PydanticOutputParser(pydantic_object=self._data_schema)
    _fmt = SystemMessagePromptTemplate.from_template(
        _parser.get_format_instructions(), template_format="jinja2"
    )
    _prompt_template = ChatPromptTemplate.from_messages(
        [_fmt] + list(self.prompt_template.messages)
    )
    self.data_extractor = (
        _prompt_template
        | self.llm_client
        | RunnableLambda(lambda msg: _parser.parse(msg.content))
    )
else:
    self.data_extractor = (
        self.prompt_template
        | self.llm_client.with_structured_output(self._data_schema)
    )
```

#### 修改 3：非必填字段类型修复

**文件**：`hyperextract/utils/template_engine/parsers/output.py`

当 `required: false` 且 `default: null` 时，字段类型应为 `Optional`，否则 Pydantic 验证会拒绝 `null`：

```python
from typing import Optional

# 在 build_naive_schema 中，字段类型处理部分：
field_type = TYPE_MAPPING[field.type]
if field.required is False and field.default is None:
    field_type = Optional[field_type]
schema_fields[field.name] = (
    field_type,
    Field(**kwargs),
)
```

### 2.2 客户端调用代码

```python
from hyperextract import create_client, Template

llm, emb = create_client(
    llm='bailian:qwen3.7-plus',       # 百炼模型
    embedder='bailian:text-embedding-v4',
    api_key='your-api-key',
)
```

支持的百炼模型：
- `qwen3.7-plus`（推荐，综合能力好）
- `qwen-plus`
- `deepseek-r1`

---

## 三、模板选择策略

### 3.1 按知识结构选择

| 目标 | 模板 | 说明 |
|:---|:---|:---|
| 实体+关系（标准 KG） | `general/concept_graph` | 学术概念、算法、问题 |
| 通用实体关系 | `general/base_graph` | 不限制领域 |
| 人物传记 | `general/biography_graph` | 人物、事件、时间线 |
| 时间线 | `general/timeline` | 事件序列 |
| 原子事实 | `general/atom` | 独立事实陈述 |
| 超图关系 | `general/hypergraph` | N-ary 关系（会议、交易） |

### 3.2 按语言选择

- 英文论文：`language='en'`
- 中文文本：`language='zh'`

```python
ka = Template.create('general/concept_graph', language='en', llm=llm, embedder=emb)
```

---

## 四、文本预处理（决定成败）

### 4.1 长度控制

**不要直接传整篇论文！** 百炼 API 对长文本的处理慢且费用高。

```python
with open('paper.md', 'r', encoding='utf-8') as f:
    text = f.read()[:3000]   # 先测前 3000 字
```

建议策略：
- 测试阶段：800~3000 字
- 生产阶段：按需分段，每段 2048 字（默认 chunk_size）

### 4.2 PDF 转文本

Hyper-Extract **没有内置 PDF 解析**。预处理方案：

```python
# 方案 1：pymupdf（推荐，速度快）
import fitz
doc = fitz.open("paper.pdf")
text = "\n".join([page.get_text() for page in doc])

# 方案 2：pdfplumber（表格保留好）
import pdfplumber
with pdfplumber.open("paper.pdf") as pdf:
    text = "\n".join([p.extract_text() for p in pdf.pages if p.extract_text()])
```

### 4.3 编码问题

Windows 终端默认 GBK，必须在脚本开头设置：

```python
import os
os.environ['PYTHONIOENCODING'] = 'utf-8'
```

---

## 五、提取执行与结果保存

### 5.1 完整示例脚本

```python
import os
import json
os.environ['PYTHONIOENCODING'] = 'utf-8'

from hyperextract import create_client, Template

# 1. 创建客户端
llm, emb = create_client(
    llm='bailian:qwen3.7-plus',
    embedder='bailian:text-embedding-v4',
    api_key='sk-xxx',
)

# 2. 加载模板
ka = Template.create('general/concept_graph', language='en', llm=llm, embedder=emb)

# 3. 读取文本
with open('paper.md', 'r', encoding='utf-8') as f:
    text = f.read()[:3000]

# 4. 执行提取
result = ka.parse(text)

# 5. 输出到 JSON
output = {
    "nodes": [{"name": n.name, "type": n.type, "definition": getattr(n, "definition", None)}
              for n in result.nodes],
    "edges": [{"source": e.source, "target": e.target, "type": e.type,
               "description": getattr(e, "description", None)}
              for e in result.edges]
}

with open('result.json', 'w', encoding='utf-8') as f:
    json.dump(output, f, ensure_ascii=False, indent=2)

print(f"节点: {len(result.nodes)}, 关系: {len(result.edges)}")
```

### 5.2 使用框架内置导出

```python
# 导出完整结果（含元数据、向量索引）
result.dump('output_folder')
# 生成：output_folder/data.json, output_folder/metadata.json
```

---

## 六、分块与并行参数调优

### 6.1 关键参数

```python
ka = Template.create(
    'general/concept_graph',
    language='en',
    llm=llm,
    embedder=emb,
    chunk_size=2048,      # 单块最大字符
    chunk_overlap=256,    # 块间重叠（保持上下文连贯）
    max_workers=10,       # 并发 LLM 请求数
)
```

### 6.2 调优建议

| 场景 | chunk_size | chunk_overlap | max_workers |
|:---|:---|:---|:---|
| 短文本（< 2048 字） | 2048 | 256 | 1 |
| 中等文本（2048~10000 字） | 2048 | 256 | 5 |
| 长文本（> 10000 字） | 4096 | 512 | 10 |
| 百炼 API（限速） | 2048 | 256 | 3~5 |

---

## 七、常见问题排查

| 错误 | 原因 | 解决 |
|:---|:---|:---|
| `ModuleNotFoundError: No module named 'hyperextract'` | 虚拟环境未激活 | 使用 `.\venv\Scripts\python.exe` 运行 |
| `openai.BadRequestError: 'messages' must contain the word 'json'` | 百炼不支持 json_schema | 执行本文档"修改 2"的适配代码 |
| `ValidationError: Input should be a valid string` | `null` 值传入必填字段 | 执行本文档"修改 3"的 Optional 修复 |
| `ValueError: Template not found` | 模板名称错误 | 使用 `Template.list()` 查看可用模板 |
| 提取结果为空 | 文本太短或模板不匹配 | 增加文本长度，或换更通用的模板 |
| API 响应极慢 | 文本太长或并发太高 | 减少 chunk_size，降低 max_workers |

---

## 八、进阶：自定义模板

如果需要提取特定结构（如"实验方法+结果+结论"），可创建自定义 YAML 模板：

```yaml
# my_template.yaml
type: graph
name: experiment_graph
language: zh

nodes:
  - name: method
    type: str
    required: true
    description: 实验方法名称
  - name: result
    type: str
    required: false
    description: 实验结果

edges:
  - name: uses
    type: str
    required: true
    description: 使用了该方法
```

放置到 `hyperextract/templates/presets/` 目录下即可通过 `Template.create('your_category/my_template')` 调用。

---

## 九、总结 checklist

- [ ] 可编辑安装 `pip install -e .`
- [ ] 修改 `client.py` 添加 `_he_provider = "bailian"`
- [ ] 修改 `base.py` 使用 `PydanticOutputParser` 替代 `with_structured_output`
- [ ] 修改 `output.py` 修复 `Optional` 类型
- [ ] 控制输入文本长度（先测 3000 字）
- [ ] 设置 `PYTHONIOENCODING=utf-8`
- [ ] 选择合适的模板和语言
- [ ] 调整 `chunk_size` 和 `max_workers` 匹配 API 限制
- [ ] 结果导出为 JSON 检查质量
