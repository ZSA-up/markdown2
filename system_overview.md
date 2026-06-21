# 生产调度领域自演化知识库 — 系统架构与数据流

## 一、系统总览

本系统是一个面向**生产调度算法领域**（JSSP/FJSP/HFSP）的增益驱动自演化知识库，核心能力是：

> 输入一篇论文 → 自动提取结构化知识 → 评估是否值得收录 → 写入知识图谱

当前 MVP 实现了**半自动闭环**：手动提供论文，系统自动完成提取、评估、入库。

---

## 二、模块架构

```
┌─────────────┐    ┌──────────────────┐    ┌──────────────┐    ┌─────────────┐
│  PDF → MD   │───>│  模块1: 结构化提取 │───>│ 模块3: 评估器 │───>│ 模块4: 存储  │
│  (前置步骤)  │    │  scheduler_extract│    │ gain_evaluator│    │ graph_store │
└─────────────┘    └──────────────────┘    └──────────────┘    └─────────────┘
                          │                       │                     │
                     Hyper-Extract              增益向量              Neo4j/JSON
                     + 调度领域模板            + 跨界孵化评分
                     + 置信度校验              + 冲突检测
```

---

## 三、完整数据流

### Step 0: PDF → Markdown（前置步骤，手动触发）

```
input/1.pdf ──[MinerU API]──> output/1/1.md
```

- **入口**: `python pdf2md.py` 或 `from pdf2md import MinerUClient`
- **依赖**: MinerU v4 API（Token 存储在 `api.md`）
- **产出**: 论文全文 Markdown（含表格、公式、图片引用）

### Step 1: 论文结构化提取

```
output/1/1.md ──[Hyper-Extract + 调度模板]──> kb/1/scheduling_extracted.json
                    │
                    ├── 优先: Hyper-Extract SDK + templates/scheduling_graph.yaml
                    │   └── 输出: entities + relations (标准 JSON)
                    │
                    └── 回退: LLM 直接提取 (DeepSeek/OpenAI)
                        └── 输出: entities + relations (相同结构)
```

- **入口**: `python scheduler_extract.py output/1/1.md`
- **核心逻辑**:
  1. 加载自定义调度领域 YAML 模板
  2. 调用 Hyper-Extract SDK 提取（优先）
  3. 若失败，回退到 LLM 直接提取
  4. 对每个实体执行**置信度双轨校验**：
     - A. 原文锚定度（evidence_sentence 是否在原文中找到）
     - B. 模式符合度（Graham 符号格式、标准 Benchmark 名等）
  5. 输出标准化 JSON

- **提取的实体类型**:

| 类型 | 字段 | 示例 |
|------|------|------|
| Problem | name, alpha_beta_gamma, confidence | FJSP, `FJSP\|pmtn\|Cmax` |
| Algorithm | name, core_mechanism, search_mechanism, confidence | Hybrid GA+TS |
| Benchmark | name, confidence | LA20, BRdata |
| Objective | name, confidence | Makespan |
| Mechanism | name, confidence | Genetic Algorithm |

- **提取的关系类型**:

| 关系 | 含义 | 关键属性 |
|------|------|---------|
| Solves | 算法解决某问题 | - |
| SuperiorTo | 算法优于另一算法 | benchmark, makespan, improvement_pct |
| EvaluatedOn | 算法在某 Benchmark 上评测 | benchmark, makespan, cpu_time |
| AppliedTo | 算法应用于某问题 | - |
| UsesMechanism | 算法使用某机制 | - |
| SubClassOf | 问题约束特化 | - |

### Step 2: 增益评估（决策中枢）

```
kb/1/scheduling_extracted.json ──[增益评估器]──> kb/1/evaluation_result.json
                                        │
                                        ├── 实体对齐 → 确定轨道
                                        ├── 三维增益向量计算
                                        ├── 跨界孵化评分 (可选)
                                        ├── 冲突检测
                                        └── 决策: accept / observe / reject
```

- **入口**: `python gain_evaluator.py kb/1/scheduling_extracted.json`
- **核心逻辑**:

#### 2.1 轨道判定

```
论文是否有调度实验数据？
├── 有 (Problem + α|β|γ, 或 Benchmark 评测) → 实证增益轨道
└── 无 → 跨界孵化轨道
```

#### 2.2 实证增益轨道 — 三维增益向量

| 增益维度 | 计算方式 | 判定逻辑 |
|----------|---------|---------|
| **性能增益** | 相同 Benchmark 上 Makespan 对比 SOTA 的提升百分比 | improvement_pct > 0 → 有增益 |
| **新颖性增益** | 新机制/新目标/新问题 vs 知识库已有集合 | score ≥ 0.3 → 有增益 |
| **覆盖增益** | (算法, Benchmark) 组合是否为图谱新增 | score ≥ 0.3 → 有增益 |

#### 2.3 跨界孵化轨道 — Potential 评分

```
Potential = 0.4 × S + 0.4 × M + 0.2 × T

S: 结构同构性 — 问题是否属于离散/组合优化
M: 机制互补性 — 是否有搜索/启发式/策略优化机制
T: 迁移可行性 — 已有跨领域成功案例数量

├── Potential ≥ 0.6 → accept (高潜力技术储备)
├── 0.4 ≤ Potential < 0.6 → observe (待观察)
└── Potential < 0.4 → reject (不收录)
```

#### 2.4 冲突检测

```
相同 Benchmark 上数值矛盾？
├── 不同 Benchmark → 各自维护 SOTA，不冲突
├── 相同 Benchmark，新值更优 → 更新 SOTA
├── 相同 Benchmark，同算法不同值 → 标记冲突节点
└── SOTA 是 (算法, Benchmark) 上的局部属性，非全局
```

#### 2.5 决策逻辑

```
实证增益轨道:
├── 性能增益 > 0 → accept
├── 首次记录 Benchmark 数据 → accept
├── 新颖性 ≥ 0.3 → accept
├── 覆盖度 ≥ 0.3 → accept
└── 三维均低 → reject

跨界孵化轨道:
├── Potential ≥ 0.6 → accept
├── 0.4 ≤ Potential < 0.6 → observe
└── Potential < 0.4 → reject
```

### Step 3: 图谱存储

```
kb/1/scheduling_extracted.json + kb/1/evaluation_result.json
    ──[graph_store]──> Neo4j / JSON 文件
```

- **入口**: `python graph_store.py <extracted> <evaluation> -b json|neo4j`
- **核心逻辑**:
  1. 仅写入 decision == "accept" 的论文
  2. 过滤低置信度实体（confidence < 0.5）
  3. MERGE 节点（同名同类型合并属性）
  4. MERGE 边（同 source+target+type+benchmark 去重）
  5. 更新 SOTA 标记（撤销旧标记 → 设置新标记）
  6. 跨界孵化: 创建 TechReserve 节点 + PotentialMigrateTo 边

- **图谱模型**:

```
节点:
  Algorithm ──Solves──> Problem
  Algorithm ──SuperiorTo──> Algorithm  [benchmark, makespan, is_sota]
  Algorithm ──EvaluatedOn──> Benchmark [makespan, cpu_time]
  Algorithm ──AppliedTo──> Problem
  Algorithm ──UsesMechanism──> Mechanism
  Problem ──SubClassOf──> Problem
  TechReserve ──PotentialMigrateTo──> Problem  [potential_score]
  Algorithm ──InspiredBy──> Algorithm
```

---

## 四、MVP 主流程

```
python mvp.py [input.md] [--backend json|neo4j] [--skip-extract] [-v] [--log-file FILE]
```

完整调用链:

```
mvp.py
  ├── Step 1: scheduler_extract.extract_scheduling_paper()
  │     ├── extract_with_hyper_extract()  # 优先
  │     ├── extract_with_llm_fallback()   # 回退
  │     └── validate_confidence()         # 置信度校验
  │
  ├── Step 2: gain_evaluator.evaluate_paper()
  │     ├── 实体对齐 → 轨道判定
  │     ├── calc_performance_gain()
  │     ├── calc_novelty_gain()
  │     ├── calc_coverage_gain()
  │     ├── calc_cross_domain_potential()  # 仅跨界轨道
  │     ├── detect_conflicts()
  │     └── 决策 → 更新 kb_state.json
  │
  └── Step 3: graph_store.write_to_graph()
        ├── 过滤低置信度实体
        ├── save_entities() → Neo4j/JSON
        ├── save_relations() → Neo4j/JSON
        └── update_sota() → 标记更新
```

---

## 五、文件清单

### 核心代码（保留）

| 文件 | 功能 |
|------|------|
| `mvp.py` | MVP 主流程入口，串联三步 |
| `scheduler_extract.py` | 模块1: 论文结构化提取 + 置信度校验 |
| `gain_evaluator.py` | 模块3: 增益评估器（决策中枢） |
| `graph_store.py` | 模块4: 图谱存储（JSON + Neo4j 双后端） |
| `pdf2md.py` | PDF → Markdown CLI 工具 |
| `pdf2md/__init__.py` | MinerU API 客户端库 |
| `templates/scheduling_graph.yaml` | 调度领域自定义提取模板 |

### 配置与数据（保留）

| 文件 | 功能 |
|------|------|
| `.env` | LLM API 配置（OPENAI_API_KEY, OPENAI_BASE_URL, OPENAI_MODEL） |
| `api.md` | MinerU API Token |
| `input/1.pdf` | 示例输入 PDF |
| `output/1/1.md` | 示例论文 Markdown |
| `kb/` | 知识库运行时数据目录 |

### 设计文档（保留）

| 文件 | 功能 |
|------|------|
| `idea.md` | 原始方案设计 |
| `implementation_plan.md` | Hyper-Extract 集成实施方案 |



---

## 六、运行方式

```bash
# 完整流程 (JSON 存储)
python mvp.py

# 完整流程 (Neo4j 存储)
python mvp.py --backend neo4j --neo4j-password 12345678

# 指定论文
python mvp.py output/1/1.md --backend neo4j --neo4j-password 12345678

# 跳过提取（使用已有结果）
python mvp.py --skip-extract

# 详细日志
python mvp.py -v

# 日志输出到文件
python mvp.py -v --log-file kb/mvp.log

# PDF 转 Markdown (前置步骤)
python pdf2md.py input/1.pdf

# 单独运行各模块
python scheduler_extract.py output/1/1.md -v
python gain_evaluator.py kb/1/scheduling_extracted.json -v
python graph_store.py kb/1/scheduling_extracted.json kb/1/evaluation_result.json -b neo4j --neo4j-password 12345678
```

---

## 七、当前 MVP 已实现的机制 vs 待实现

| 机制 | 状态 | 说明 |
|------|------|------|
| PDF → Markdown | ✅ 已实现 | MinerU API |
| Hyper-Extract 提取 | ✅ 已实现 | 优先使用，失败自动回退 |
| LLM 直接提取 | ✅ 已实现 | 回退方案 |
| 调度领域 YAML 模板 | ✅ 已实现 | templates/scheduling_graph.yaml |
| 置信度双轨校验 | ✅ 已实现 | 原文锚定 + 模式符合 |
| 性能增益计算 | ✅ 已实现 | 硬编码数值比对 |
| 新颖性增益计算 | ✅ 已实现 | 规则 + 知识库比对 |
| 覆盖增益计算 | ✅ 已实现 | 图谱查询组合缺失 |
| 跨界孵化 Potential 评分 | ✅ 已实现 | LLM 评估 S/M/T |
| 冲突检测 | ✅ 已实现 | 同 Benchmark 数值矛盾 |
| 局部 SOTA 模型 | ✅ 已实现 | SOTA 绑定 (算法, Benchmark) |
| Neo4j 存储 | ✅ 已实现 | 双后端 (JSON + Neo4j) |
| SOTA 标记更新 | ✅ 已实现 | 撤销旧标记 + 设置新标记 |
| 演化日志 | ✅ 已实现 | 每次更新记录理由+时间戳 |
| 日志系统 | ✅ 已实现 | logging 模块，支持 -v 和 --log-file |
| 模块2: 自动检索 | ❌ 未实现 | MVP 阶段手动提供论文 |
| 多论文批量处理 | ❌ 未实现 | 当前单篇处理 |
| 消融实验验证 | ❌ 未实现 | Potential 公式权重验证 |
| 人工复核界面 | ❌ 未实现 | 低置信度/冲突节点需人工介入 |
