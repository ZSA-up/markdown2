# 提取层改造方案：按图片 schema 重新设计

> 版本：v1.1（已按用户确认更新）  
> 目标：在不改动 `gain_evaluator.py` / `graph_store.py` 核心决策与存储逻辑的前提下，重构 `templates/scheduling_graph.yaml` 并新增 `src/extraction_sanitizer.py`，使提取输出严格符合图片中的类型—字段 schema。  
> 范围：调度论文（A 类）与跨领域论文（B 类）共用同一模板，B 类额外产出 `TransferAssessment` 骨架实体。

---

## 一、现状问题定位

### 1.1 字段污染（Field Pollution）

Hyper-Extract 的 `AutoGraph` 在内部会把 `output.entities.fields` 平铺成所有 node 的 Pydantic 字段。因此当前输出里：

- `Problem` 实体携带了 `category`、`base_algorithm`、`innovation_components` 等 Algorithm 字段；
- `Algorithm` 实体携带了 `alpha_beta_gamma`、`constraints`、`problem_objective` 等 Problem 字段；
- `Benchmark` 和 `PerformanceEvidence` 也带上了大量空字段。

这会导致：

1. 下游 `gain_evaluator` 在统计 `known_mechanisms`、`known_objectives` 时混入空值或错误值；
2. `graph_store` 写入时把无意义字段持久化，浪费存储且污染图谱；
3. 人可读性极差，难以人工复核。

### 1.2 创新机制未实体化

当前 `innovation_components` 只是 `Algorithm` 实体里的字符串列表。idea.md 里强调要「以问题—算法—性能三元知识单元为中心」，机制（Mechanism）其实是连接算法与跨界孵化的关键节点。图片 schema 把 `Mechanism` 提升为独立实体类型，更利于：

- 追踪某项机制被哪些算法复用；
- 评估跨领域方法时直接比对机制层面的互补性；
- 为后续「演化控制 agent」按机制检索论文提供索引。

### 1.3 跨界评估结果未结构化

当前 `calc_cross_domain_potential()` 直接调用 LLM 返回 S/M/T 分数，只写入 `evaluation_result.json`，没有进入知识图谱。图片 schema 要求把这部分作为 `TransferAssessment` 实体随论文一起存储。本次改造先由提取 agent 生成**骨架实体**，S/M/T 分数与 reasoning 由入库判断 agent 后续填写。

---

## 二、改造目标

1. **类型字段隔离**：每类实体只保留通用字段 + 本类型专属字段，其余字段彻底删除。  
2. **新增实体类型**：`Mechanism`（机制）、`TransferAssessment`（跨界评估骨架）。  
3. **统一模板**：调度论文与跨领域论文使用同一 YAML 模板，通过 guideline 区分 A/B 两类提取策略。  
4. **后处理清洗**：在 Hyper-Extract 输出后、JSON 落盘前加入 `extraction_sanitizer.py`，作为兜底和质量闸门。  
5. **下游零侵入**：`gain_evaluator.py` 和 `graph_store.py` 本轮不改，但清洗后的输出要能自然兼容它们。  
6. **输出文件改名**：`paper_extracted.json` 统一改为 `paper_extracted.json`。

---

## 三、新 schema 设计（严格对应图片）

### 3.1 通用字段（所有实体类型）

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | str | 规范名称（canonical name），全局去重键。 |
| `type` | str | 实体类型，必须是限定枚举之一。 |
| `aliases` | list[str] | 该实体的所有别名，不包含 `name` 本身。 |
| `confidence` | float | 0.0–1.0，提取置信度。 |
| `evidence_sentence` | str | 直接引用论文原文的证据句。 |
| `evidence_location` | str | 位置，如 "Section 4.1, Table 3"。 |
| `evidence_type` | str | 枚举：algorithm_claim / experimental_result / problem_statement / dataset_description / limitation_statement / comparison_claim / transfer_assessment。 |
| `description` | str | 简要描述或补充说明。 |

### 3.2 各类型专属字段

#### Problem（调度问题）

| 字段 | 类型 | 说明 |
|---|---|---|
| `alpha_beta_gamma` | str | Graham 三参数符号，如 `FJSP\|sijk\|Cmax`。 |
| `variant` | str | 问题变体描述，如 "dynamic with new job insertion"。 |
| `constraints` | list[str] | 明确约束条件列表。 |
| `problem_objective` | list[str] | 优化目标列表，如 `["Cmax", "TWT"]`。 |
| `problem_characteristics` | list[str] | 特征标签，如 `["NP-hard", "flexible routing"]`。 |

#### Algorithm（算法）

| 字段 | 类型 | 说明 |
|---|---|---|
| `category` | str | 算法大类，如 "Hybrid Metaheuristic"。 |
| `base_algorithm` | list[str] | 基础算法列表，如 `["Genetic Algorithm", "Tabu Search"]`。 |
| `innovation_components` | list[str] | 论文新增或实质性改进的模块，格式 `"模块名: 具体方法"`。 |
| `core_mechanism` | str | 一句话总结核心创新。 |
| `search_mechanism` | str | 搜索策略概述。 |
| `mechanism_metadata` | str | 机制补充元信息（图片新增字段），如机制来源、适用上下文。 |

> 说明：`innovation_components` 保留在 Algorithm 里，但 sanitizer 会将其拆出为独立的 `Mechanism` 实体，同时保留原字段作为快照。

#### PerformanceEvidence（性能证据）

| 字段 | 类型 | 说明 |
|---|---|---|
| `objective_value` | float | 数值结果。 |
| `objective` | str | 指标名，如 "Cmax"。 |
| `benchmark_instance` | str | 单个实例名，如 "MK01"。 |
| `problem_scale` | str | 问题规模，如 "10×6"。 |
| `baseline` | str | 对比基线。 |
| `gap` | float | 与 baseline 的差距百分比。 |
| `experiment_hardware` | str | 实验硬件。 |
| `experiment_stopping_criterion` | str | 停止条件。 |
| `experiment_parameters` | str | 关键参数。 |
| `credibility_runs` | int | 独立运行次数。 |
| `credibility_statistical_test` | str | 统计检验方法。 |
| `credibility_variance` | str | 变异信息。 |
| `transferability_scale` | str | 可迁移的规模范围。 |
| `transferability_limitations` | str | 作者自述局限。 |

#### Benchmark（测试集）

| 字段 | 类型 | 说明 |
|---|---|---|
| `dataset_type` | str | 枚举：standard_benchmark / author_generated / illustrative_example。 |
| `source` | str | 数据来源。 |
| `instances` | list[str] | 实例名列表；illustrative_example 为空。 |

#### Mechanism（机制，新增）

| 字段 | 类型 | 说明 |
|---|---|---|
| `mechanism_type` | str | 机制类型，如 "initialization", "local_search", "parallelization", "encoding_strategy"。 |
| `mechanism_description` | str | 机制的详细描述。 |

#### TransferAssessment（跨界评估骨架，新增）

| 字段 | 类型 | 说明 |
|---|---|---|
| `structure_score` | float / null | 结构同构性 S，0–1；**提取阶段留空**，由入库 agent 打分。 |
| `mechanism_score` | float / null | 机制互补性 M，0–1；**提取阶段留空**，由入库 agent 打分。 |
| `transfer_score` | float / null | 迁移可行性 T，0–1；**提取阶段留空**，由入库 agent 打分。 |
| `assessment_reasoning` | str / null | 评分理由说明；**提取阶段留空**，由入库 agent 填写。 |

### 3.3 关系类型

沿用现有关系，补充以下两种：

| 关系 | source | target | 说明 |
|---|---|---|---|
| `Introduces` | Algorithm | Mechanism | 算法引入某机制。 |
| `Uses` | Algorithm | Mechanism | 算法使用某机制。 |
| `PotentialMigrateTo` | Algorithm / Mechanism | Problem | 跨领域技术/机制可能迁移到某调度问题。 |
| `AssessesTransfer` | Algorithm | TransferAssessment | 算法对应的跨界评估结果。 |

---

## 四、统一模板设计要点

### 4.1 为什么用统一模板而不是独立模板？

- **减少维护成本**：A、B 两类论文 80% 字段通用（Problem、Algorithm、Mechanism、PerformanceEvidence、Benchmark），独立模板会导致重复字段和 guideline 冗余。  
- **便于混合输入**：未来演化控制 agent 检索到的论文在提取前未必能精确判断是 A 还是 B，统一模板让 LLM 自行判断产出哪些实体。  
- **保留扩展性**：通过 `TransferAssessment` 实体的存在与否区分是否走跨界轨道，而不是通过模板选择。

### 4.2 模板里的 A/B 提取策略

在 `guideline.rules_for_entities` 中增加规则：

```text
A 类（调度领域论文）：
- 必须提取 Problem、Algorithm、PerformanceEvidence、Benchmark。
- 如果论文包含跨领域方法借鉴，可额外提取 Mechanism 并说明来源。

B 类（跨领域论文）：
- 不强制提取 Problem / Benchmark / PerformanceEvidence。
- 必须提取核心 Algorithm / Mechanism。
- 必须生成 1 个 TransferAssessment 实体，但 structure_score / mechanism_score / transfer_score / assessment_reasoning 留空。
- TransferAssessment 的 name 规范："TransferAssessment: {算法名} -> Scheduling"。
```

### 4.3 关键 guideline 增强

1. **字段隔离强制**：在 guideline 里用加粗说明「非本类型字段必须设为 null，严禁在 Problem 里填 category、在 Algorithm 里填 alpha_beta_gamma」。  
2. **Mechanism 提取规则**：从 `innovation_components` 和 `core_mechanism` 中拆出，每个机制独立成实体；标准算法流程（如 GA 的 selection/crossover/mutation）不建 Mechanism。  
3. **TransferAssessment 仅建骨架**：提取阶段只判断是否为跨领域论文并生成 `TransferAssessment` 实体，`structure_score` / `mechanism_score` / `transfer_score` / `assessment_reasoning` 留空，交给 `gain_evaluator` 入库前打分。  
4. **实体数量控制**：每篇论文实体总数仍控制在 15–40 个，其中 PerformanceEvidence 5–20 条，Mechanism 1–5 个。

---

## 五、清洗层 `src/extraction_sanitizer.py` 设计

### 5.1 职责边界

清洗层只负责「结构化正确性」，不负责「业务正确性」（如判断数值是否真实、SOTA 是否被超越）。

### 5.2 处理流程

```
输入：Hyper-Extract 原始输出 (raw entities + relations)
│
├─ Step 1: 字段白名单裁剪
│   └─ 按 type 只保留通用字段 + 该类型专属字段，其余删除（不是置 null，而是删除键）。
│
├─ Step 2: 空值规范化
│   ├─ ""、[]、null、0（对于非数值字段）统一处理为 null 或删除。
│   └─ 数组字段去重、去空字符串。
│
├─ Step 3: Mechanism 实体化
│   ├─ 扫描 Algorithm.innovation_components。
│   ├─ 每个条目生成一个 Mechanism 实体。
│   ├─ 生成 Algorithm --Introduces--> Mechanism 关系。
│   └─ 如果条目描述的是复用已有机制，生成 Uses 关系。
│
├─ Step 4: TransferAssessment 骨架补全
│   ├─ 如果论文无 Problem / Benchmark / PerformanceEvidence，且没有 TransferAssessment，
│   └─ 则生成一个仅含通用字段的 TransferAssessment 骨架实体，S/M/T 分数与 reasoning 留空。
│
├─ Step 5: 文件名统一
│   └─ 清洗后的输出保存为 paper_extracted.json（替代 paper_extracted.json）。
│
├─ Step 6: 关系一致性检查
│   ├─ 删除 source/target 不对应任何 entity name 的 dangling edge。
│   └─ 同 source+type+target 去重（保留信息最完整的一条）。
│
└─ 输出：清洗后的 entities + relations
```

### 5.3 字段白名单示例

```python
ENTITY_FIELD_WHITELIST = {
    "Problem": {
        "name", "type", "aliases", "confidence",
        "evidence_sentence", "evidence_location", "evidence_type", "description",
        "alpha_beta_gamma", "variant", "constraints",
        "problem_objective", "problem_characteristics",
    },
    "Algorithm": {
        "name", "type", "aliases", "confidence",
        "evidence_sentence", "evidence_location", "evidence_type", "description",
        "category", "base_algorithm", "innovation_components",
        "core_mechanism", "search_mechanism", "mechanism_metadata",
    },
    "PerformanceEvidence": {
        "name", "type", "aliases", "confidence",
        "evidence_sentence", "evidence_location", "evidence_type", "description",
        "objective_value", "objective", "benchmark_instance", "problem_scale",
        "baseline", "gap", "experiment_hardware", "experiment_stopping_criterion",
        "experiment_parameters", "credibility_runs", "credibility_statistical_test",
        "credibility_variance", "transferability_scale", "transferability_limitations",
    },
    "Benchmark": {
        "name", "type", "aliases", "confidence",
        "evidence_sentence", "evidence_location", "evidence_type", "description",
        "dataset_type", "source", "instances",
    },
    "Mechanism": {
        "name", "type", "aliases", "confidence",
        "evidence_sentence", "evidence_location", "evidence_type", "description",
        "mechanism_type", "mechanism_description",
    },
    "TransferAssessment": {
        "name", "type", "aliases", "confidence",
        "evidence_sentence", "evidence_location", "evidence_type", "description",
        "structure_score", "mechanism_score", "transfer_score", "assessment_reasoning",
    },
}
```

### 5.4 Mechanism 实体化规则

假设 Algorithm 的 `innovation_components` 为：

```json
[
  "Initialization: greedy strategy considering machine workload",
  "Local Search: Tabu Search with 3-opt",
  "Parallelism: Fork-Join parallel execution of GA operators"
]
```

清洗后生成：

```json
[
  {
    "name": "Greedy initialization considering machine workload",
    "type": "Mechanism",
    "mechanism_type": "initialization",
    "mechanism_description": "..."
  },
  {
    "name": "Tabu Search with 3-opt local search",
    "type": "Mechanism",
    "mechanism_type": "local_search",
    "mechanism_description": "..."
  },
  {
    "name": "Fork-Join parallel execution of GA operators",
    "type": "Mechanism",
    "mechanism_type": "parallelization",
    "mechanism_description": "..."
  }
]
```

并生成关系：

```json
[
  {"source": "HPGA", "target": "Greedy initialization considering machine workload", "type": "Introduces"},
  {"source": "HPGA", "target": "Tabu Search with 3-opt local search", "type": "Introduces"},
  {"source": "HPGA", "target": "Fork-Join parallel execution of GA operators", "type": "Introduces"}
]
```

> 注意：如果 Mechanism 名称与知识库中已有 Mechanism 高度相似，sanitizer 不负责合并，合并由 `entity_resolver.py` / 后续去重流程处理。

### 5.5 校验与日志

清洗层需要输出一份「质量报告」：

- 原始实体数 / 关系数；
- 被裁剪字段数（按类型统计）；
- 生成的 Mechanism 数；
- 删除的 dangling edge 数；
- 检测到的字段污染警告（如 Problem 出现 category）。

这份报告可以写入 `kb/{paper_id}/extraction_sanitizer_report.json`。

---

## 六、数据流变化

```
PDF ──[pdf2md.py]──> output/{id}/{id}.md
                            │
                            ▼
              [Hyper-Extract + 新模板]
                            │
                            ▼
              raw entities + relations
                            │
                            ▼
           [src/extraction_sanitizer.py]
           字段裁剪 / Mechanism 实体化 / 关系清洗
                            │
                            ▼
           kb/{id}/paper_extracted.json（新格式）
                            │
                            ▼
              [src/gain_evaluator.py]
           本轮不改，但读取的是干净输出
                            │
                            ▼
              [src/graph_store.py]
           本轮不改，但 Mechanism / TransferAssessment 会被当普通 Entity 写入
```

### 6.1 对下游的兼容性

- `gain_evaluator.py` 目前通过 `e.get("type")` 判断实体类型，新增 `Mechanism`、`TransferAssessment` 不会导致报错；只是暂时不会被用于 novelty/cross_domain 计算（下轮改造再接）。  
- `graph_store.py` 的 JSON 存储对任何 `type` 都直接写入；Neo4j 存储的 `label_map` 里没有 Mechanism/TransferAssessment，会落入默认 `Entity` 标签。这是可接受的临时状态，下轮再补 label。

---

## 七、实施步骤

### Phase 1：模板改造（1 天）

1. 备份现有 `templates/scheduling_graph.yaml`。  
2. 按第 3 节 schema 重写 `entities.fields`，字段按类型分组，通用字段置顶。  
3. 在 `type` 字段描述里增加 `Mechanism` 和 `TransferAssessment` 枚举。  
4. 重写 `guideline`：
   - 强化字段隔离规则；
   - 增加 Mechanism 提取规则；
   - 增加 TransferAssessment 骨架提取规则；
   - 增加 A/B 两类论文的策略说明。  
5. 更新 `relations.fields`：补充 `Introduces`、`Uses`、`PotentialMigrateTo`、`AssessesTransfer`。

### Phase 2：清洗层实现（1–2 天）

1. 新建 `src/extraction_sanitizer.py`，实现：
   - `sanitize_entities(entities)`：字段白名单裁剪、空值规范化；
   - `materialize_mechanisms(entities, relations)`：从 Algorithm 拆出 Mechanism；
   - `ensure_transfer_assessment(entities, relations)`：跨领域论文兜底生成骨架；
   - `clean_relations(entities, relations)`：dangling edge 删除与去重；
   - `sanitize(paper_result)`：组合以上步骤，返回清洗后的 dict。  
2. 新增 `src/schemas/extraction.py`（可选但推荐）：用 Pydantic 定义各类型模型，作为清洗的校验依据。  
3. 在 `src/mvp.py` 的提取步骤后调用 sanitizer，输出保存为 `kb/{id}/paper_extracted.json`。  
4. 全局搜索替换所有 `paper_extracted.json` 引用（`src/mvp.py`、`src/gain_evaluator.py`、`src/cli.py`、`src/graph_store.py`、文档等），统一改为 `paper_extracted.json`。  
5. 在 `src/cli.py` 增加 `sanitize` 子命令，支持对已有提取结果批量清洗并输出 `paper_extracted.json`。

### Phase 3：验证（0.5–1 天）

1. 用 `output/1/1.md` 和 `output/2/2.md` 跑完整流程，对比清洗前后：
   - 字段污染是否消失；
   - Mechanism 是否正确生成；
   - 关系是否仍然完整。  
2. 检查 `gain_evaluator.py` 和 `graph_store.py` 是否仍能正常运行。  
3. 人工抽查 3–5 个实体的 `evidence_sentence` 是否仍为原文引用。

### Phase 4：文档更新（0.5 天）

1. 更新 `docs/system_overview.md` 中的实体类型表和流程图。  
2. 在 `使用指南.md` 里补充 sanitizer 的使用说明。

---

## 八、关键设计取舍说明

### 8.1 为什么不在 Hyper-Extract 里直接做类型字段隔离？

Hyper-Extract 的 `AutoGraph` 使用单一 `node_schema`，所有 node 必须共享同一 Pydantic 模型。因此模板里只能「声明」哪些字段属于哪类实体，无法强制 LLM 只填部分字段。后处理清洗是不可避免的兜底手段。

### 8.2 为什么 Mechanism 既要保留 `innovation_components` 又要拆出实体？

- `innovation_components` 保留在 Algorithm 里，作为人类可读的创新快照；  
- 拆出的 `Mechanism` 实体用于图谱检索和跨界联想，是机器消费的节点。  
两者并存，互为补充。

### 8.3 TransferAssessment 的 S/M/T 分数由谁在哪个阶段产生？

- **提取阶段**：只生成 `TransferAssessment` 骨架实体（含通用字段），`structure_score` / `mechanism_score` / `transfer_score` / `assessment_reasoning` 全部留空。  
- **入库阶段**：`gain_evaluator.py` 在判断是否值得入库时，对跨领域论文计算 S/M/T 分数并填写 `assessment_reasoning`。  
这样提取 agent 不越权打分，入库判断 agent 拥有完整的评估与决策权。

### 8.4 本轮不改 gain_evaluator / graph_store，会不会浪费新实体？

不会浪费，但收益会延迟：

- Mechanism 和 TransferAssessment 会先作为普通节点写入图谱；  
- 下轮改造再接入学 novelty 计算、跨界孵化、按机制检索等逻辑；  
- 这种分层改造符合「核心机制先不变」的要求，降低单次改动风险。

---

## 九、风险与缓解

| 风险 | 影响 | 缓解措施 |
|---|---|---|
| LLM 仍然把字段填错类型 | 清洗后丢失有效信息 | 在 guideline 中加大量反例；清洗层只删除「完全不属于该类型」的字段，保留通用字段。 |
| Mechanism 命名不统一 | 同一机制被拆成多个节点 | 下轮用 `entity_resolver.py` 做模糊合并；本轮先保证能拆出来。 |
| TransferAssessment 评分不稳定 | 跨界孵化决策波动 | 评分交给入库 agent，保留 `assessment_reasoning` 供人工复核；评分阈值暂用 0.6/0.4。 |
| 字段白名单遗漏 | 下游读取不到某些字段 | 白名单基于现有代码和图片 schema 共同制定；实施前做 diff 检查。 |
| 文件名替换遗漏 | 流程报错或读取旧文件 | 全局搜索 `paper_extracted.json`，一次性替换并验证。 |

---

## 十、已确认的关键决策

1. **`mechanism_type` 枚举**：按暂定列表执行：`initialization` / `local_search` / `global_search` / `encoding_strategy` / `decoding_strategy` / `parallelization` / `selection` / `crossover` / `mutation` / `rescheduling` / `memory_structure` / `neighborhood` / `surrogate_model` / `other`。

2. **`TransferAssessment` 评分职责**：**提取 agent 不打分**，仅生成骨架实体；`structure_score` / `mechanism_score` / `transfer_score` / `assessment_reasoning` 由 `gain_evaluator.py`（入库判断 agent）填写。

3. **sanitizer 字段处理**：**直接删除**非本类型字段，不保留 null 占位。

4. **输出文件名**：`paper_extracted.json` 统一改名为 `paper_extracted.json`，代码与文档中所有路径引用同步替换。

---

## 十一、预期产出文件

| 文件 | 类型 | 说明 |
|---|---|---|
| `templates/scheduling_graph.yaml` | 修改 | 新 schema 统一模板。 |
| `src/extraction_sanitizer.py` | 新增 | 清洗、Mechanism 实体化、关系清洗。 |
| `src/schemas/extraction.py` | 新增（可选） | Pydantic 类型定义，供清洗校验。 |
| `src/mvp.py` | 修改 | 提取后调用 sanitizer，输出 `paper_extracted.json`。 |
| `src/cli.py` | 修改 | 增加 `sanitize` 子命令；文件名同步替换。 |
| `src/gain_evaluator.py` | 修改（仅文件名） | `paper_extracted.json` → `paper_extracted.json`。 |
| `src/graph_store.py` | 修改（仅文件名） | `paper_extracted.json` → `paper_extracted.json`。 |
| `docs/system_overview.md` | 修改 | 更新实体类型与流程。 |
| `kb/{id}/paper_extracted.json` | 替换 | 替代原来的 `paper_extracted.json`，作为清洗后的最终输出。 |
| `kb/{id}/extraction_sanitizer_report.json` | 新增 | 每篇论文的清洗质量报告。 |

---

## 十二、后续可扩展方向（不在本轮）

1. 把 `Mechanism` 纳入 `gain_evaluator.novelty_gain` 的已知机制集合。  
2. 在 `graph_store.py` 中为 `Mechanism` / `TransferAssessment` 增加 Neo4j label。  
3. 演化控制 agent 按 `Mechanism` 检索 Semantic Scholar 论文。  
4. 为 `TransferAssessment` 增加「建议迁移的目标问题」字段。
