# LLM 提示词汇总审查文档

> 本文档汇总了当前项目中所有直接参与 LLM 调用的提示词（prompt），方便你统一检查、修改和优化。
> 
> 生成时间：2026-07-02

---

## 目录

1. [项目自定义提示词（可直接修改）](#1-项目自定义提示词可直接修改)
   - 1.1 [论文结构化提取模板](#11-论文结构化提取模板)
   - 1.2 [方法创新增益评估](#12-方法创新增益评估)
   - 1.3 [跨界迁移潜力评估](#13-跨界迁移潜力评估)
2. [Hyper-Extract 框架默认提示词（参考）](#2-hyper-extract-框架默认提示词参考)
   - 2.1 [Graph 默认提示](#21-graph-默认提示)
   - 2.2 [Hypergraph 默认提示](#22-hypergraph-默认提示)
   - 2.3 [其他默认提示](#23-其他默认提示)
3. [提示词实际组装方式](#3-提示词实际组装方式)

---

## 1. 项目自定义提示词（可直接修改）

### 1.1 论文结构化提取模板

- **来源文件**：`templates/scheduling_graph.yaml`
- **代码调用位置**：`src/utils.py::load_scheduling_template()` → `src/mvp.py` 通过 `Template.create(...)` 创建 Hyper-Extract 引擎
- **调用 LLM**：提取 LLM（`EXTRACTION_*` / `OPENAI_*` 环境变量配置）
- **模板类型**：`graph`
- **抽取模式**：`two_stage`（先抽实体 node，再抽关系 edge）
- **用途**：把单篇论文 Markdown 文本编译为 Problem–Algorithm–Mechanism–PerformanceEvidence 知识单元

该 YAML 模板本质上就是发给提取 LLM 的“系统提示 + 输出格式说明”。Hyper-Extract 会在运行时将 `guideline.target`、`guideline.rules_for_entities`、`guideline.rules_for_relations` 与源文本拼接成最终 prompt。

#### A. 模板元信息

```yaml
language: [zh, en]
name: scheduling_graph
type: graph
tags: [scheduling, manufacturing, optimization, graph, cross-domain]

description:
  zh: '调度与跨界知识图谱模板 v4 - 学术论文知识编译器：将论文编译为 Problem–Algorithm–Mechanism–Performance Evidence 知识单元，强调实体归一化（canonical name + aliases）、算法创新机制拆解、实验上下文完整保留、证据分类。支持调度领域论文（A类）与跨领域论文（B类）共用同一模板。'
  en: 'Scheduling & Cross-domain Knowledge Graph Template v4 - Scientific Knowledge Compiler: compiles papers into Problem–Algorithm–Mechanism–Performance Evidence units with entity normalization, innovation mechanism decomposition, complete experimental context, and evidence classification. Supports both scheduling papers (Class A) and cross-domain papers (Class B) in one unified template.'

output:
  description:
    zh: '结构化知识图谱，包含实体节点和关系边。⚠️ 性能数据（objective_value, gap, baseline等）只能出现在PerformanceEvidence实体中，绝对不能出现在Algorithm或Problem实体中。⚠️ 字段隔离：每个实体只能填写通用字段 + 本类型专属字段，其他类型字段必须留空/null。'
    en: 'Structured knowledge graph with entity nodes and relation edges. Performance data MUST only appear in PerformanceEvidence entities. Field isolation: each entity may only contain common fields + its own type-specific fields; fields belonging to other types must be null.'
```

#### B. 实体字段定义（LLM 看到的输出 schema 说明）

通用字段：

| 字段 | 类型 | 中文说明 |
|------|------|----------|
| `name` | str | 实体规范名称（canonical name）。同一概念必须完全一致，其余变体写入 `aliases`。 |
| `type` | str | 实体类型：Problem / Algorithm / Mechanism / PerformanceEvidence / Benchmark / TransferAssessment |
| `aliases` | list | 别名列表（不含 name 本身） |
| `entity_id` | str | 可选实体解析 ID，如 `ALG_HPGA_001` |
| `confidence` | float | 0.0–1.0 |
| `evidence_sentence` | str | 原文证据句（直接引用，不改写） |
| `evidence_location` | str | 证据位置，如 `Section 4.1, Table 3` |
| `evidence_type` | str | algorithm_claim / experimental_result / problem_statement / dataset_description / limitation_statement / comparison_claim / transfer_assessment |
| `description` | str | 简要描述 |

各类型专属字段：

**Problem**
- `alpha_beta_gamma`：Graham 三参数符号，如 `Jm|prmu|Cmax`
- `variant`：问题变体描述
- `constraints`：约束列表
- `problem_objective`：优化目标列表，如 `["Cmax", "TWT"]`
- `problem_characteristics`：问题特征标签

**Algorithm**
- `category`：算法大类
- `base_algorithm`：基础算法列表
- `innovation_components`：创新组件列表，格式 `"模块名: 具体方法"`
- `core_mechanism`：一句话核心创新
- `search_mechanism`：搜索策略概述
- `mechanism_metadata`：机制来源与适用上下文
- `main_contribution`：论文主要贡献列表

**Mechanism**
- `mechanism_type`：initialization / local_search / global_search / encoding_strategy / decoding_strategy / parallelization / selection / crossover / mutation / rescheduling / memory_structure / neighborhood / surrogate_model / other
- `mechanism_description`：机制详细描述
- `mechanism_abstraction`：跨论文可复用的原则
- `mechanism_bottleneck`：针对的问题瓶颈
- `mechanism_principle`：核心原理
- `mechanism_effect`：预期效果

**PerformanceEvidence**
- `objective_value`：精确数值结果
- `objective`：指标名，如 `Cmax`
- `benchmark_instance`：单个实例名，如 `MK01`
- `problem_scale`：问题规模，如 `10×6`
- `baseline`：对比基线
- `baseline_algorithm`：基线算法规范名
- `baseline_type`：state_of_art / heuristic / exact / author_baseline
- `comparison_result`：better / worse / comparable / first_record
- `gap`：与 baseline 差距百分比
- `experiment_hardware` / `experiment_stopping_criterion` / `experiment_parameters`
- `credibility_runs` / `credibility_statistical_test` / `credibility_variance`
- `transferability_scale` / `transferability_limitations`

**TransferAssessment（B 类论文用）**
- `structure_score` / `mechanism_score` / `transfer_score`：提取阶段必须留空 null
- `assessment_reasoning`：提取阶段必须留空 null
- `abstract_problem`：可迁移的抽象问题形式
- `transferable_principle`：可迁移核心原则
- `target_component`：建议迁移目标组件

**Benchmark**
- `dataset_type`：standard benchmark / author-generated / illustrative_example
- `source`：数据来源
- `instances`：实例名列表

#### C. 关系字段定义

| 字段 | 说明 |
|------|------|
| `source` | 关系起点实体 name |
| `target` | 关系终点实体 name |
| `type` | Solves / HasPerformance / PerformanceOn / ComparesTo / SuperiorTo / EvaluatedOn / Introduces / Uses / AssessesTransfer / PotentialMigrateTo / Improves / Extends / AppliedTo / SubClassOf |
| `benchmark` | SuperiorTo / EvaluatedOn 填写 |
| `improvement_pct` | SuperiorTo 填写 |
| `description` | 关系描述 |

#### D. 核心系统提示（guideline.target）

这是提取 LLM 最重要的角色与任务说明：

```text
你是一个学术论文知识编译器（Scientific Knowledge Compiler）。

任务：将论文转换为可持续演化的结构化知识 —— 不是"提取实体"，而是把论文编译为 Problem–Algorithm–Mechanism–Performance Evidence 知识单元。

⚠️ 注意：当前阶段只进行知识抽取，不进行算法优劣评价。

⚠️ 核心原则：
1. 保留论文事实，不推理、不评价、不补充论文没有的信息。
2. ⚠️ 实体归一化（最高优先级）：同一概念在全文中必须使用完全一致的 canonical name。大小写、单复数、缩写全部统一。不同 chunk 中出现的同一概念的不同名称必须识别并合并为一个实体，所有变体放入 aliases。例如 "HPGA"、"Hybrid Genetic Algorithm with Parallel Acceleration"、"Improved Genetic Algorithm with Parallel Acceleration" 必须合并为 1 个 Algorithm 实体，name="HPGA"，aliases 包含后两者。
3. ⚠️ 字段隔离（最高优先级）：每个实体只能包含通用字段 + 本类型专属字段。非本类型字段必须设为 null，不得填写。例如 Problem 实体中不能出现 category/base_algorithm/innovation_components 等 Algorithm 字段；Algorithm 实体中不能出现 alpha_beta_gamma/problem_objective 等 Problem 字段。
4. 算法机制拆解：区分「基础算法固有流程」vs「论文提出的创新机制」。GA 的 selection/crossover/mutation 是标准流程不是创新，除非论文做了实质性修改（如并行化）。对每条创新机制，尽量补充 mechanism_abstraction（抽象原则）和 mechanism_reasoning（瓶颈-原理-效果链）。
5. ⚠️ 性能数据隔离：objective_value、gap、baseline 等实验相关字段只能出现在 PerformanceEvidence 实体中，绝对不能出现在 Algorithm 或 Problem 实体中。HPGA 不是 40 —— HPGA 在 MK01 上测得 Cmax=40。
6. 每个知识必须关联原文证据（evidence_sentence + evidence_location + evidence_type）。
7. 区分三种数据集类型：standard benchmark（标准测试集）/ author-generated（作者生成）/ illustrative_example（论文中解释说明用的小例子——不是 benchmark！）。
8. 没有具体数值就不创建 PerformanceEvidence 实体。
9. 性能证据的 baseline 必须拆解为 baseline_algorithm、baseline_type、comparison_result；独立运行次数 credibility_runs 未报告时填 null，禁止填 0。
10. 宁缺毋滥：不确定的实体不要提取。宁可少提 5 个精准的，不要提 10 个模糊的。
```

#### E. 实体提取规则（guideline.rules_for_entities，中文部分）

- **实体归一化（最高优先级）**
  - 同一概念无论以多少种名称出现，只能创建 1 个实体。
  - 选择最规范/最全的名称作为 `name`（canonical name），所有其他写法、缩写、大小写变体、单复数变体全部放入 `aliases`。
  - 归一化检查清单：大小写统一、单复数统一、缩写扩展统一、附加信息统一。

- **A 类 / B 类论文判断与提取策略**
  - A 类（调度领域论文）：论文在标准调度测试集或作者生成的调度实例上做了实验。必须提取 Problem、Algorithm、PerformanceEvidence、Benchmark。
  - B 类（跨领域论文）：论文不是调度领域的，或没有在调度问题/测试集上做实验。不强制提取 Problem / Benchmark / PerformanceEvidence，但必须提取核心 Algorithm / Mechanism，并生成 1 个 TransferAssessment 骨架实体。
  - 判断方法：如果论文包含 Problem 实体（alpha_beta_gamma 非空）或 PerformanceEvidence 实体（有具体数值）或 EvaluatedOn/HasPerformance 关系，则视为 A 类；否则视为 B 类。

- **Problem 提取规则**
  - 不仅抽取名称，还要抽取问题结构（problem formulation）。只提取论文核心解决的调度问题（通常 1 个）。子问题变体通过 `variant` 字段描述，不要创建多个 Problem 实体。

- **Algorithm 提取规则**
  - 只提取论文提出的核心算法（通常 1 个）。不要为子组件创建单独实体。
  - 不要为对比实验中的基线算法创建 Algorithm 实体。
  - `innovation_components`：只列出论文提出的创新模块。不要列出基础算法的固有流程！
  - 格式：`"模块名: 具体方法"`

- **Mechanism 提取规则**
  - 从 Algorithm 的 `innovation_components` 中拆分出来的独立机制实体。每个 `innovation_components` 条目生成 1 个 Mechanism 实体。
  - `mechanism_type` 枚举见上文。
  - name 规范：`"{{mechanism_type}}: {{具体描述}}"`
  - 不要为标准算法流程创建 Mechanism。

- **TransferAssessment 提取规则**
  - 仅 B 类（跨领域）论文需要生成。
  - name 规范：`"TransferAssessment: {{算法名}} -> Scheduling"`
  - `structure_score`、`mechanism_score`、`transfer_score`、`assessment_reasoning` 提取阶段必须全部留空 null。
  - 可额外填写 `abstract_problem`、`transferable_principle`、`target_component`。

- **PerformanceEvidence 提取规则**
  - 每条记录：论文提出的算法在某个具体实例上以某个指标测得的性能结果。
  - Algorithm 实体中所有 PerformanceEvidence 专属字段必须为 null。
  - 命名：`"{{算法简称}} on {{实例名}} [{{目标}}]"`
  - 必须字段：`objective_value`、`benchmark_instance`、`problem_scale`、`baseline`、`experiment_parameters`
  - baseline 必须拆解：`baseline_algorithm`、`baseline_type`、`comparison_result`
  - `credibility_runs` 未报告时必须为 null 或 `"not_reported"`，禁止填 0。
  - 每篇论文至少提取 1 条 PerformanceEvidence，典型 5–20 条。

- **Benchmark 提取规则**
  - 必须标注 `dataset_type`。
  - 关键区分：standard benchmark / author-generated / illustrative_example。
  - illustrative_example 不是真正的实验数据，应设置 `confidence=0.3`，且不创建 PerformanceOn 关系。

- **证据规则**
  - 每个实体必须填写 `evidence_sentence`、`evidence_location`、`evidence_type`。
  - `confidence` 评分：1.0=数值精确+原文明确；0.7=语义正确部分数值推断；0.5=定性正确缺关键数值；0.3 以下=原文支撑不足。
  - 论文没有提供的信息，该字段留空或填 null，严禁编造。

- **精简原则**
  - 每篇论文实体总数控制在 15–40 个（含 5–20 条 PerformanceEvidence）。
  - 宁缺毋滥。

#### F. 关系提取规则（guideline.rules_for_relations，中文部分）

- **知识单元核心关系**
  - 三条关系构成完整知识三元组：
    - `Algorithm --Solves--> Problem`
    - `Algorithm --HasPerformance--> PerformanceEvidence`
    - `PerformanceEvidence --PerformanceOn--> Benchmark`
  - 每个 PerformanceEvidence 必须有一条 HasPerformance 边。
  - 每个 Algorithm 必须有一条 Solves 边。
  - PerformanceOn 仅对 standard benchmark 和 author-generated 类型创建；illustrative_example 不创建。

- **创新与改进关系**
  - `Introduces`：Algorithm → Mechanism，表示算法引入新机制。
  - `Uses`：Algorithm → Mechanism，表示算法使用某种机制。
  - `AssessesTransfer`：Algorithm → TransferAssessment。
  - `PotentialMigrateTo`：Algorithm/Mechanism → Problem，仅在 B 类论文且 TransferAssessment 高潜力时创建。
  - `Improves`：Algorithm → Algorithm，方法层面改进。
  - `Extends`：Algorithm/Problem → Algorithm/Problem。

- **对比与评测关系**
  - `ComparesTo`：PerformanceEvidence → Algorithm，描述中注明对比结果和具体数值。
  - `SuperiorTo`：Algorithm → Algorithm，必须填写 `benchmark` 和 `improvement_pct`。
  - `EvaluatedOn`：Algorithm → Benchmark。

- **通用规则**
  - 仅在论文明确表达关系时创建，不要凭常识补充隐含关系。
  - 关系中的 source 和 target 必须对应已提取实体的 name。
  - 避免重复关系；同 source+type+target 去重。

---

### 1.2 方法创新增益评估

- **来源文件**：`src/gain_evaluator.py`
- **函数**：`calc_method_innovation_gain()`
- **调用 LLM**：评分 LLM（`EVALUATION_*` / `OPENAI_*` 环境变量配置，当前配置为 DeepSeek）
- **返回格式**：JSON `{"score": 0.75, "reason": "..."}`
- **温度**：`EVALUATION_TEMPERATURE`（默认 0.1）
- **用途**：四维度综合评分中的“方法创新增益”维度

```python
prompt = f"""你是一位算法知识评估专家。请评估以下论文在“方法创新”维度上的增益，输出 0-1 之间的分数。

评分标准：
- 0.0-0.2：常规组合，无明显新方法
- 0.3-0.5：对已有机制做了有意义的改进或新组合
- 0.6-0.8：引入新机制或显著改进现有范式
- 0.9-1.0：突破性方法创新，具有强迁移潜力

{chr(10).join(desc_lines)}

请返回严格 JSON 格式（不要 ```json``` 包裹）：
{{"score": 0.75, "reason": "简要说明创新点与评分理由"}}
"""
```

其中 `desc_lines` 动态构造为：

```text
论文方法概要：
- 算法: {name}; 类别: {category}; 基础算法: {base_algorithm}; 核心机制: {core_mechanism}; 创新组件: {innovation_components}
- 机制: {name}; 类型: {mechanism_type}; 抽象: {mechanism_abstraction}; 描述: {mechanism_description}

知识库已有机制（供参考）：
- {known_mechanism_1}
- {known_mechanism_2}
...
```

---

### 1.3 跨界迁移潜力评估

- **来源文件**：`src/gain_evaluator.py`
- **函数**：`calc_cross_domain_potential()`
- **调用 LLM**：评分 LLM（`EVALUATION_*`）
- **返回格式**：JSON `{"S": 0.8, "M": 0.7, "T": 0.6, "reasoning": "..."}`
- **用途**：对非调度论文（B 类）评估跨界迁移潜力；Potential = 0.4*S + 0.4*M + 0.2*T

```python
prompt = f"""请评估以下论文技术对生产调度领域的跨界迁移潜力，从三个维度打分(0-1)：

1. 结构同构性 (S): 问题本质是否属于离散优化/组合优化/搜索问题？
2. 机制互补性 (M): 是否具有搜索机制、启发式机制、策略优化机制？
3. 迁移可行性 (T): 已有跨领域成功案例数量或相似概念出现频率？

论文技术概要：
{paper_desc}

返回严格JSON格式（不要```json```包裹），请确保输出合法的json：
{{"S": 0.8, "M": 0.7, "T": 0.6, "reasoning": "简要说明"}}
"""
```

其中 `paper_desc` 动态构造为论文中所有实体的类型+名称+description 列表：

```text
- {type}: {name} - {description}
- ...
```

---

## 2. Hyper-Extract 框架默认提示词（参考）

以下 prompt 来自 `Hyper-Extract-main/hyperextract/types/` 下的框架源码。项目当前通过 `scheduling_graph.yaml` 中的 `guideline` 覆盖了这些默认行为，但了解默认 prompt 有助于理解底层组装逻辑。

### 2.1 Graph 默认提示

**主 prompt（one_stage 模式）**：`Hyper-Extract-main/hyperextract/types/graph.py`

```text
You are an expert knowledge graph extraction assistant. Extract all entities (nodes) and their relationships (edges) from the following text. Focus on being comprehensive and capturing the complete knowledge structure.

CRITICAL CONSTRAINT: Every edge must connect two nodes that are present in the extracted nodes list. Do not create edges between entities that are not explicitly identified as nodes.

### Source Text:
{source_text}
```

**Node prompt（two_stage 模式）**：

```text
You are an expert information extraction assistant specialized in entity/node recognition. Extract ALL relevant entities, concepts, or nodes from the following text with high precision.

Focus on:
- Being EXHAUSTIVE: capture all entity types mentioned
- Being PRECISE: extract exact entity names and descriptions
- Clarity: provide clear, concise descriptions for each entity

Do not attempt to extract relationships at this stage, only identify entities.

### Source Text:
{source_text}
```

**Edge prompt（two_stage 模式）**：

```text
You are an expert relationship extraction assistant. Extract relationships (edges) between the provided entities.

CRITICAL RULES:
1. ONLY extract edges connecting entities from the known entity list below
2. DO NOT invent or hallucinate new entities that are not listed
3. If an entity in the text is not in the known list, DO NOT create edges involving it
4. Focus on explicit relationships mentioned in the text

# Provided Entities
{known_nodes}

# Source Text:
{source_text}
```

### 2.2 Hypergraph 默认提示

**主 prompt**：`Hyper-Extract-main/hyperextract/types/hypergraph.py`

```text
You are an expert hypergraph knowledge extraction assistant. 
Extract all entities (nodes) and their complex relationships (hyperedges) from the following text.

CRITICAL RULES:
1. Extract comprehensive Nodes (entities).
2. Extract Hyperedges that connect multiple (2 or more) nodes simultaneously.
3. STRUCTURAL CONSISTENCY: Every participant in a hyperedge MUST be present in the extracted Nodes list.
4. Do not create hyperedges involving entities that are not in the Nodes list.
5. A Hyperedge represents a Grouping, Event, or Complex Relation involving the listed participants.

### Source Text:
{source_text}
```

**Node prompt**：

```text
Extract all distinct entities from the text. 
Entities will serve as participants in complex events later.

### Source Text:
{source_text}
```

**Edge prompt**：

```text
You are an expert hypergraph extraction assistant. 
Extract complex relationships (hyperedges) that involve MULTIPLE entities simultaneously.

CRITICAL RULES:
1. A hyperedge can connect 2, 3, or more entities (e.g., a meeting with multiple people).
2. Identify ALL participants for each relationship.
3. ONLY use entities from the provided 'Known Entities' list.
4. If an entity is not in the list, exclude it from the hyperedge.

# Provided Entities
{known_nodes}

# Source Text:
{source_text}
```

### 2.3 其他默认提示

**AutoModel**：`Hyper-Extract-main/hyperextract/types/model.py`

```text
You are an expert knowledge extraction assistant. Your task is to carefully analyze the following text and extract structured information according to the specified schema. Be precise, comprehensive, and faithful to the source text. Extract all relevant details without adding information not present in the text.

### Source Text:
{source_text}
```

**AutoList**：`Hyper-Extract-main/hyperextract/types/list.py`

```text
You are an expert knowledge extraction assistant. Extract all relevant items from the text into a list. Be comprehensive and ensure no item is missed. Extract all items without adding information not present in the text.

### Source Text:
{source_text}
```

**AutoSet**：`Hyper-Extract-main/hyperextract/types/set.py`

```text
You are an expert knowledge extraction assistant. Extract all unique items from the text into a set. Be comprehensive and ensure no item is missed. Extract all items without adding information not present in the text.

### Source Text:
{source_text}
```

---

## 3. 提示词实际组装方式

项目实际使用的提取模板是 `type: graph`，`extraction_mode: two_stage`。Hyper-Extract 的 `guideline.py` 解析器会把 YAML 中的 guideline 组装成三段 prompt：

```python
# 主 prompt（整体说明 + 实体规则 + 关系规则 + 源文本）
main_parts = [
    "# 角色与任务:\n" + guideline.target,
    "## 实体提取规则:\n" + guideline.rules_for_entities,
    "## 关系提取规则:\n" + guideline.rules_for_relations,
    "## 源文本:\n{source_text}",
]
main_prompt = "\n\n".join(main_parts)

# Node prompt（整体说明 + 实体规则 + 源文本）
node_parts = [
    "# 角色与任务:\n" + guideline.target,
    "## 实体提取规则:\n" + guideline.rules_for_entities,
    "## 源文本:\n{source_text}",
]
node_prompt = "\n\n".join(node_parts)

# Edge prompt（整体说明 + 关系规则 + 已知实体 + 源文本）
edge_parts = [
    "# 角色与任务:\n" + guideline.target,
    "## 关系提取规则:\n" + guideline.rules_for_relations,
    "## 已知实体:\n{known_nodes}",
    "## 源文本:\n{source_text}",
]
edge_prompt = "\n\n".join(edge_parts)
```

也就是说，最终打到提取 LLM 的 prompt 结构为：

1. **系统/角色定义**：`guideline.target`
2. **字段 schema**：由 YAML 中 `output.entities.fields` 和 `output.relations.fields` 经 Hyper-Extract 内部转换为 Pydantic schema 后，作为结构化输出约束
3. **实体/关系规则**：`guideline.rules_for_entities` / `guideline.rules_for_relations`
4. **源文本**：论文 Markdown 切片

在 two_stage 模式下，第一轮只抽 entities（使用 node_prompt），第二轮在已知 entities 的基础上抽 relations（使用 edge_prompt）。

---

## 4. 修改建议速查

| 如果你想调整... | 修改文件 |
|----------------|----------|
| 提取的角色、核心原则、归一化/字段隔离规则 | `templates/scheduling_graph.yaml` 的 `guideline.target` |
| 提取的实体类型、字段、字段说明 | `templates/scheduling_graph.yaml` 的 `output.entities.fields` |
| 提取的关系类型、关系规则 | `templates/scheduling_graph.yaml` 的 `output.relations.fields` 和 `guideline.rules_for_relations` |
| 方法创新维度的评分标准 | `src/gain_evaluator.py` 的 `calc_method_innovation_gain()` prompt |
| 跨界迁移潜力的评分维度 | `src/gain_evaluator.py` 的 `calc_cross_domain_potential()` prompt |
| 提取 LLM 模型/温度/超时 | `.env` 中的 `EXTRACTION_*` 或 `OPENAI_*` |
| 评分 LLM 模型/温度/超时 | `.env` 中的 `EVALUATION_*` 或 `OPENAI_*` |

---

*文档结束*
