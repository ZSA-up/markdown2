# 生产调度领域增益驱动自演化知识库 — 系统设计文档

> 本文档定义系统架构、数据流与各模块职责边界。底层提取框架基于 Hyper-Extract（含自定义扩展），增益评估与持久化层为自研实现。

---

## 一、系统定位

面向**生产调度算法领域**（JSSP / FJSP / HFSP 等）的增益驱动自演化知识库。系统接收论文输入，自动提取结构化知识，评估其相对于现有知识库的增量价值，并驱动知识图谱持续更新。

### 1.1 核心域与外围域

| 区域 | 范围 | 处理策略 |
|------|------|----------|
| **核心域** | JSSP、FJSP、HFSP 等经典调度问题 | 所有评估围绕**是否对调度产生可量化增益**展开 |
| **外围域** | OR、RL、GNN、LLM Planning 等 | 仅当方法与调度问题具有**结构同构性或机制互补性**时，进入跨界孵化轨道 |

> 系统不无差别收录全学科论文，知识库边界由增益判定机制自动约束。

### 1.2 核心概念

以 **"问题–算法–性能"三元知识单元**为基本组织结构，通过持续评估新文献带来的**性能增益、新颖性增益与覆盖增益**，驱动知识图谱的动态演化。

---

## 二、技术栈与框架分工

| 层级 | 技术/框架 | 职责 |
|------|-----------|------|
| **PDF 解析** | MinerU v4 API | PDF → Markdown，保留表格与公式结构 |
| **结构化提取** | Hyper-Extract + 自定义扩展 | 长文本分块、并行 LLM 提取、实体去重、结果合并、增量更新 |
| **领域校验** | `AutoSchedulingGraph`（Hyper-Extract 扩展） | Graham 符号验证、标准 Benchmark 校验、双轨置信度评分 |
| **增益评估** | 自研 `gain_evaluator` | 三维增益向量计算、跨界孵化 Potential 评分、冲突检测、收录决策 |
| **持久化存储** | 自研 `graph_store` + Neo4j / JSON | SOTA 追踪、节点/边 MERGE、演化日志、Mermaid 导出 |
| **检索与对话** | Hyper-Extract 内置 | `build_index` / `search` / `chat` / `show`（OntoSight 可视化） |

### 2.1 Hyper-Extract 已覆盖的能力（不再重复实现）

- **长文本分块提取**：`BaseAutoType` 内置 `RecursiveCharacterTextSplitter`（默认 2048 字符、256 重叠），超长文本自动切片并行处理
- **失败结果过滤**：`_filter_none_results()` 自动剔除 LLM 返回的 `None`（如上下文超限、JSON Schema 校验失败）
- **去重与合并**：基于 OMem 的实体/关系去重，支持 LLM 智能合并与简单合并两种策略
- **增量更新**：`feed_text()` 支持向已有知识库追加新文档，自动合并重复实体
- **本地序列化**：`dump()` / `load()` 保存提取结果（`data.json` + `metadata.json` + 可选 FAISS 索引）
- **语义检索与对话**：`build_index()` → `search()` / `chat()`，基于向量相似度的 RAG 查询
- **交互式可视化**：`show()` 调用 OntoSight 渲染可搜索、可对话的知识图谱界面

### 2.2 需要自研的能力（系统核心创新点）

- **调度领域模板与校验**：`scheduling_graph.yaml` + `AutoSchedulingGraph`，定义领域实体/关系 schema 并在提取后执行置信度校验
- **增益评估引擎**：性能/新颖性/覆盖三维增益计算，跨界孵化 Potential 公式，收录决策逻辑
- **图数据库持久化**：Neo4j / JSON 双后端，支持 SOTA 标记更新、冲突仲裁、演化日志版本快照
- **主动检索模块**（第二阶段）：基于知识库关键词与引用网络的 arXiv / 学术数据库定时检索

---

## 三、数据流与模块设计

```
┌─────────────┐    ┌─────────────────────────────┐    ┌──────────────┐    ┌─────────────┐
│  PDF → MD   │───>│  模块1：结构化提取           │───>│ 模块3：评估器 │───>│ 模块4：存储  │
│  MinerU     │    │  Hyper-Extract + 调度扩展    │    │ gain_evaluator│    │ graph_store │
└─────────────┘    └─────────────────────────────┘    └──────────────┘    └─────────────┘
                          │                                    │                  │
                     模板引擎 / AutoSchedulingGraph          增益向量          Neo4j / JSON
                     内置分块 / 合并 / 序列化                跨界孵化评分       SOTA 追踪
                                                               冲突检测          演化日志
```

---

## 四、模块详设

### 模块1：文献结构化提取

**输入**：论文 Markdown 文本  
**输出**：`{"entities": [...], "relations": [...]}`  
**实现框架**：Hyper-Extract `AutoGraph` → 自定义 `AutoSchedulingGraph`

#### 4.1.1 领域 Schema（`scheduling_graph.yaml`）

定义 5 种实体类型与 8 种关系类型，约束字段如下：

| 实体类型 | 必填字段 | 领域特定字段 |
|----------|----------|--------------|
| `Problem` | `name`, `type` | `alpha_beta_gamma`（Graham 符号） |
| `Algorithm` | `name`, `type` | `core_mechanism`, `search_mechanism` |
| `Benchmark` | `name`, `type` | — |
| `Objective` | `name`, `type` | — |
| `Mechanism` | `name`, `type` | — |

| 关系类型 | 关键属性 |
|----------|----------|
| `SuperiorTo` | `benchmark`, `makespan`, `improvement_pct` |
| `EvaluatedOn` | `benchmark`, `makespan`, `cpu_time` |
| `Solves` / `AppliedTo` / `UsesMechanism` / `SubClassOf` / `PotentialMigrateTo` / `InspiredBy` | — |

#### 4.1.2 置信度双轨校验（`AutoSchedulingGraph._validate_confidence`）

在 Hyper-Extract 标准提取流程（`parse()` → `_extract_data()` → 分块 → 合并）完成后，自动注入领域后处理：

| 维度 | 规则 | 量化 |
|------|------|------|
| **A. 原文锚定度** | `evidence_sentence` 在原文中的匹配程度 | 精确匹配=1.0 / 模糊匹配=0.8 / 未匹配=0.3 / 无证据=0.0 |
| **B. 模式符合度** | Graham 符号格式、标准 Benchmark 名、机制字段完整性 | 完全符合=1.0 / 格式不规范=0.5 / 缺少关键字段=0.3 |

综合置信度：`min(original_confidence, (anchor + pattern) / 2)`。低于 0.5 的实体在入库阶段被过滤。

> 注：分块提取、并行调用、None 结果过滤、OMem 去重合并在 Hyper-Extract `BaseAutoType` 中已内置，本模块通过继承复用，不重复实现。

---

### 模块2：检索模块（第二阶段）

**目标**：从被动接收论文升级为主动发现候选论文。

**检索源**：
- 核心域：arXiv cs.AI / cs.DS、 scheduling 相关期刊
- 外围域：OR、RL、GNN 顶会/顶刊（经同构性初筛后进入评估）

**过滤机制**：基于知识库现有关键词、引用网络、协同过滤生成检索 query，LLM 快速判断相关性。

---

### 模块3：评估增益器（`gain_evaluator`）

**输入**：模块1 的结构化输出 + 知识库当前状态  
**输出**：增益向量 + 收录决策（`accept` / `observe` / `reject`）+ 演化日志

#### 4.3.1 轨道判定

```
论文是否包含调度实验数据？
├── 有（Problem + α|β|γ，或 Benchmark 评测）→ 实证增益轨道
└── 无 → 跨界孵化轨道
```

#### 4.3.2 实证增益轨道 — 三维增益向量

| 增益类型 | 定义 | 计算方式 |
|----------|------|----------|
| **性能增益** | 相同 Benchmark 上对新 SOTA 的改进幅度 | 硬编码数值比对，计算相对提升百分比 |
| **新颖性增益** | 首次引入调度领域的新算法范式或新目标/约束 | 与知识库已有集合比对，LLM 辅助评估 |
| **覆盖增益** | 填补图谱中缺失的 (问题, 算法, Benchmark) 组合 | 图谱查询该组合是否存在 |

决策规则：三维中任一维度达到阈值 → `accept`；均低 → `reject`。

#### 4.3.3 跨界孵化轨道 — Potential 评分

对无调度实验数据的外围域论文，从三个维度量化迁移潜力：

| 维度 | 含义 | 权重 |
|------|------|------|
| **S** 结构同构性 | 问题是否属于离散/组合优化 | 0.4 |
| **M** 机制互补性 | 是否具备搜索/启发式/策略优化机制 | 0.4 |
| **T** 迁移可行性 | 已有跨领域成功案例数量 | 0.2 |

```
Potential = 0.4 × S + 0.4 × M + 0.2 × T
```

| Potential | 决策 |
|-----------|------|
| ≥ 0.6 | `accept` → 创建 `TechReserve` 节点，挂载 `PotentialMigrateTo` 边 |
| 0.4 ~ 0.6 | `observe` → 标记为待观察，不入主图谱 |
| < 0.4 | `reject` → 不收录 |

#### 4.3.4 冲突处理

- **SOTA 是局部属性**：绑定于 `(算法, Benchmark)`，不同 Benchmark 各自维护最优值，互不冲突
- **相同 Benchmark 数值矛盾**：
  1. 优先采信更高 venue 等级（需预设会议排名表）
  2. 相同 venue 采信更高置信度（模块1 的 `confidence`）
  3. 仍无法判定 → 标记为冲突节点，暂停更新，人工介入

#### 4.3.5 演化日志

每次 `accept` 触发更新时，自动生成日志条目：
- 更新理由（增益类型、数值变化、Potential 分数）
- 时间戳与来源论文标识
- 冲突解决记录（若有）

---

### 模块4：整合与反馈（`graph_store`）

**输入**：经评估器筛选后的结构化知识 + 决策结果  
**输出**：持久化知识图谱 + SOTA 标记 + Mermaid 可视化

#### 4.4.1 存储后端

| 后端 | 用途 | 说明 |
|------|------|------|
| **JSON 文件** | MVP 阶段验证 | 本地 `graph_store.json`，支持 MERGE 去重、SOTA 追踪、Mermaid 导出 |
| **Neo4j** | 生产环境 | 图数据库存储，支持复杂查询与拓扑分析 |

> Hyper-Extract 的 `dump()` 仅提供提取结果的本地缓存（`data.json` + FAISS 索引），不具备 SOTA 追踪、冲突仲裁、演化日志等图谱级生命周期管理能力。本模块为系统自研持久化层。

#### 4.4.2 写入规则

1. 仅写入 `decision == "accept"` 的论文
2. 过滤 `confidence < 0.5` 的低置信度实体
3. **MERGE 节点**：同名同类型合并属性，来源论文列表去重追加
4. **MERGE 边**：同 `source + target + type + benchmark` 去重，属性合并
5. **SOTA 更新**：
   - 撤销该 Benchmark 上旧 `SuperiorTo` 边的 `is_sota` 标记
   - 设置新最优边的 `is_sota = true`
   - 在 `Benchmark` 节点记录 `sota_algorithm` 与 `sota_makespan`

#### 4.4.3 图模型

```
(Algorithm)-[:Solves]->(Problem)
(Algorithm)-[:SuperiorTo {benchmark, makespan, is_sota}]->(Algorithm)
(Algorithm)-[:EvaluatedOn {benchmark, makespan}]->(Benchmark)
(Algorithm)-[:AppliedTo]->(Problem)
(Algorithm)-[:UsesMechanism]->(Mechanism)
(Problem)-[:SubClassOf]->(Problem)
(TechReserve)-[:PotentialMigrateTo {potential_score}]->(Problem)
(Algorithm)-[:InspiredBy]->(Algorithm)
```

---

## 五、闭环效果

- **实证战将**：图谱保留经严格数值验证的 SOTA 算法，SOTA 绑定具体 Benchmark，避免全局矛盾
- **未来奇兵**：跨界孵化轨道存储高潜力技术储备，迁移潜力由可量化评分确定
- **研究启发**：查询时不仅返回当前最优，还能提示跨领域高潜力机制及其 Potential 分数

---

## 六、论文创新性定位（供后续撰写参考）

核心贡献建议聚焦于：

> **一种面向调度领域的增益驱动知识图谱自演化机制 —— 包括多维知识增益定义、跨界迁移可量化评分、冲突处理与局部 SOTA 模型**


