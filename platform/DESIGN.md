# 生产平台设计（多租户 · Langfuse 承载）

> 状态：**M0 已批准（2026-11-12）**。首版只支持 Langfuse Cloud v4 与自托管 v4；
> 自托管 v3 延后，不再进入首版范围。生产部署与依赖版本见 `platform/DEPLOYMENT.md`。
> 本文所有 Langfuse 事实均取自 2026-11-09 抓取的官方 OpenAPI 规格与文档，缓存于 `_tmp_lfdocs/`
> （含 `openapi_api.yml` 465 KB / 120 条路径、`openapi_org.yml` 17 KB / 9 条路径，均 gitignored）。
> 所有「我们侧」字段清单均取自实测，不凭记忆：`data/bench_v1/R1/traces.jsonl` 首条记录 +
> `kernel/ingest.py` 的 `EXPECTED_FIELDS` + `ontology/base.py` 的 32 键 + 对 `kernel/ ontology/`
> 全量 `.py` 的引号字面量普查。

---

## 0. 一页速览

**前提（用户拍定，不可动摇）**：两层边界 ——
**Organization = 租户**（限流 / 账务 / 审计边界，决策 1.A），**Project = 本体**（分析边界，
2026-11-09 追加拍定：一个 project 默认只承载一类 agent 的执行轨迹，一个 project 对应一个本体 YAML）。
project 内部混入的噪声属于业务方自己的行为，平台**不清理、不隔离、不度量**（§6）。
**★部署形态（2026-11-11 拍定，取代原「暂不讨论」）**：**一套平台部署只对接一个 Langfuse 实例**，
所有接入业务方共用它（各自不同 Organization / Project，但 `base_url` 与版本完全相同）。
不存在「同一部署下 A 业务方是 v3、B 业务方是 v4」。
⟹ `base_url` 与 `profile` 是**部署级单值**，**不进租户档案**。
**★2026-11-11 第二次简化（用户提出）**：profile 由**后端启动命令参数 `--profile <name>`** 选定，
首版固定两份 profile 文件（`cloud-v4` / `selfhosted-v4`），
`base_url` 放进 profile 内（可被 `--base-url` 或环境变量覆盖）。
**原设计的 `platform.yaml` 已删除**。整体迁移 = 换启动参数 + 重启。详见 `MODULES.md` §1.2.1 / §1.5。

| # | 议题 | 决策 | 落地后果 |
|---|---|---|---|
| 1 | 组织边界 | **A：一租户一 Organization** | Cloud 上 Org 要人建一次；建好后 project / apiKey / membership 全部可程序化（F1） |
| 2 | Key 保管 | **明文**（暂不考虑安全） | 但**不能放本体 YAML**，放 L0 租户档案 —— 理由是版本学不是安全（§3.3） |
| 3 | 本体绑定 | **认可 L1/L2 分层，按「谁填写」重划** | L1 业务专家 / L2 平台；原则：L1 说"什么是对的"，L2 说"从哪儿读到"（§3） |
| 4 | 混范式 cohort | **改为 1 project = 1 本体**（用户提出，F5 实测支持，我原先反对） | 删掉自动分桶；cohort 退化为 project + 时间窗 + 抽样（§5） |
| 5 | 租户内噪声 | **★2026-11-11 第三次修订：不清理、不隔离、不度量 —— 归零**（前两次修订的实测依据均已失效，见 §6.5） | 删掉范式扫描；**`foreign_ratio` 判据本身一并删除**（用户决定，§6.5.7）。噪声治理只剩一件事：cap 钉为 L2 常量 3（→ cap 5）。§6 整章降为**负面结果存档** |
| 6 | 基准数据集接入 | **认可：不导入 Langfuse** | `TraceSource` 抽象 + `JsonlTraceSource`；基准注册为平台内部租户 |
| 7 | 结果存放 | **认可：写回租户自己 project** | `POST /api/public/scores`，`source=API`；平台侧另存零残差证据链 |
| 8 | 人工复核 | **复用原生标注队列** | 有完整公开 API（F2）→ 全程可程序化；前端 M6 从"采集"缩成"看回流" |

**五条新核实事实（其中三条推翻了我自己上一轮的判断）**：F1 组织开通 · F2 标注队列 API ·
F3 `expandMetadata` 截断 + `usageDetails` 开放映射 · F4 Langfuse 自带 Topics（闭测）·
**F5 混本体 cohort 实测（新做的实验，直接决定了 #4/#5）**。见 §2。

---

## 1. 决策记录（用户 2026-11-09 拍定）

### 1.1 一租户一 Organization（决策 1 = A）
- **依据**：Cloud 限流是**按 Organization 分桶**的，桶由该 Org 下**所有 project、所有 API key 共享**。
  我们唯一的批量读路径 `GET /api/public/v2/observations` 落在 **General API 桶**：
  Hobby 30 req/min · Core 100 req/min · Pro/Team/Enterprise 1000 req/min。
  若全平台共用一个 Org，这个桶就是**全平台的总预算**，一个租户能把其余租户饿死。
- **选 A 的代价**：Cloud 上**没有**程序化建 Org 的公开 API（F1）→ 租户需手工建一次 Org。
- **选 A 的收益**：限流天然隔离、随租户数线性扩展、租户数据在自己 Org 内、审计边界清晰。
- **落地形态（F1 之后修正）**：租户只做**一次**手工动作 —— 建 Org + 铸一个 **org-scoped API key**
  交给我们；此后 project 创建、project key 铸造（可带 `expiresAt`）、成员授权全部自动化。

### 1.2 凭据明文（决策 2）
用户明示"先不考虑安全性"。本设计遵从，但把凭据放在 **L0 租户档案**而非本体 YAML，
理由是**版本学**（§3.3），不是安全。**唯一必须提一次的事实**：本仓库
`https://github.com/Stand1210/traj-engine` 是**公开仓库**，明文凭据一旦提交即公开泄露，
且历史不可擦。故 L0 档案必须 gitignored（`.gitignore` 已覆盖 `.env`；新增 `/tenants/`）。

### 1.3 本体分层按「谁填写」重划（决策 3）
见 §3。核心原则：**L1 声明"什么是对的"（业务专家签字），L2 声明"从哪儿读到它"（平台工程师维护）**。

### 1.4 基准数据集不导入 Langfuse（决策 6）
- **依据**：229.5 MB；384 维合成 `embedding` 在 Langfuse **没有存放位置**，且从未过真实编码器；
  `gt.jsonl` 的 38 个真值键**没有存放位置**；逐条摄入直接撞配额。
- **做法**：`TraceSource` 抽象 → `JsonlTraceSource`（读 `data/bench_v1/`）+ `LangfuseTraceSource`
  （读租户 project）。把基准**注册为平台内部租户**，走完全相同的代码路径。
- **附带红利**：可演示"同一个 UI 在基准 cohort 上复现已发表的 scorecard"。

### 1.5 结果写回租户自己的 project（决策 7）
- `POST /api/public/scores`（**接受 list**）。`source` 枚举 `API | EVAL | ANNOTATION` ——
  取 **`API`**，这让"我们的分数不是 LLM-as-a-Judge"在**租户自己的 Langfuse UI 里自证**，
  是专利与比赛答辩的强资产。
- `dataType`：`NUMERIC`（总分 `traj_s`、五维 `traj_dim_*`）· `CATEGORICAL`（等级 A/B/C/D）·
  `BOOLEAN`（`traj_alert`）· `TEXT`（首要扣分归因）。
- `ScoreConfig` **不可变但可归档/恢复** → 与本体"发布即不可变"同构；`configId` 关联；
  Score `id` 可当**幂等键**（重跑不产生重复分数）。
- 租户可用过滤搜索栏 `scores.traj_s:<60` 自查（Cloud 需开 v4 preview）。
- **Langfuse 表达不了的**（`contrib` 零残差分解、`gates`、`evidence` 三步下钻、版本四元组）
  由平台侧持久化，UI 从平台读，Langfuse 只做"分数入口"。

### 1.6 复用原生标注队列（决策 8）
见 F2。闭环变成：算法选出 3~5% → `POST /annotation-queues/{queueId}/items` 自动入队到**租户自己的**
队列 → 复核在租户 UI 内完成（尊重租户边界）→ 我们从 `GET /api/public/v3/scores` 带 `annotation`
字段组读回（`authorUserId` / `queueId` / `source=ANNOTATION`）→ 喂 `kernel/calib.py` 重校准。

---

## 2. 新核实事实（F1~F5）

### F1 组织开通：admin API 自托管限定，但 org-scoped key 能自动化其余全部 ★推翻我上一轮判断
- 上一轮我说"A = 无程序化开通"。**只对了一半。**
- `openapi_org.yml` 首部原文：**"This admin API is only available on self-hosted instances, not on
  Langfuse Cloud. An administrator must set the `ADMIN_API_KEY` environment variable."**
  9 条路径：`GET|POST /api/admin/organizations`、`GET|PUT|DELETE /api/admin/organizations/{id}`、
  `GET|POST /api/admin/organizations/{id}/apiKeys`、`DELETE .../apiKeys/{apiKeyId}`、
  `POST /api/admin/projects/{projectId}/transfer`。鉴权 `Bearer $ADMIN_API_KEY`。
- **但公开 API 里有这些**（`openapi_api.yml`，Cloud 可用）：
  - `POST /api/public/projects` —— 描述原文 **"Create a new project (requires organization-scoped
    API key)"**。body：`name`（必填）、`retention`（**必填**，"Must be 0 or at least 3 days.
    Requires data-retention entitlement for non-zero values"）、`metadata`（可选）。
  - `POST /api/public/projects/{projectId}/apiKeys` —— 同样需 org-scoped key；支持 `name`、
    `expiresAt`（ISO 8601，**可让 key 自动过期**）、以及**预定义** `publicKey`（须 `pk-lf-` 开头）
    与 `secretKey`（须 `sk-lf-` 开头）。`note` 是 `name` 的已弃用别名，二者不可同给。
  - `GET /api/public/projects`、`PUT /api/public/projects/{projectId}`、`DELETE /api/public/projects/{projectId}`
  - `GET /api/public/organizations/apiKeys`、`GET /api/public/organizations/projects`
  - `GET|PUT|DELETE /api/public/organizations/memberships`、`GET|PUT|DELETE /api/public/projects/{projectId}/memberships`
- **结论**：存在 **org-scoped API key** 这一独立凭据类别（区别于 project-scoped）。
  1.A 的接入流程可压到"租户手工建 Org + 交一个 org key"，其余全自动 ⟹ **1.A 的最大缺点被消掉，A 更稳。**
- ⚠ 未验证：org-scoped key 在 UI 的哪个位置铸造、Cloud 各档位是否都开放 `POST /projects`。
  接入前需用一个真实 Org 实测一次。

### F2 标注队列有完整公开 API（10 端点）
`GET|POST /api/public/annotation-queues` · `GET /api/public/annotation-queues/{queueId}` ·
`GET|POST /api/public/annotation-queues/{queueId}/items` ·
`GET|PATCH|DELETE /api/public/annotation-queues/{queueId}/items/{itemId}` ·
`POST|DELETE /api/public/annotation-queues/{queueId}/assignments`。
`GET items` 支持 `status` 过滤 + `page`/`limit`（page 从 1 起）。
文档亦确认："You can manage annotation queues via the API. This allows for scaling and automating
your annotation workflows."
⟹ 决策 8 **可全程程序化**，前端 M6 模块从"采集标注"缩为"看回流 + 触发重校准"，前端工作量下降。

### F3 两个会静默咬人的细节 ★新增适配器硬要求
- **(a) `metadata` 默认截断到 200 字符。** 官方原文：`metadata` 字段组
  "truncated to 200 chars by default, use `expandMetadata` to get full values"；
  参数表：`expandMetadata` = **"comma-separated keys — Metadata keys to return untruncated"**。
  我们有 **6 个字段只能走 metadata**（§4.3），其中 `output_citations` / `output_facts` 极易超 200 字符。
  **⟹ 适配器必须显式传 `expandMetadata=<这 6 个键>`，否则静默截断 → `traceable_number_ratio` 算错 → O 维误判。**
  这是一个"不报错、只算错"的陷阱，优先级高于任何功能开发。
- **(b) `usageDetails` / `costDetails` 是开放映射，契约不保证键名。**
  规格原文：`usageDetails: object, additionalProperties: integer` —
  "Key is the usage metric name, value is the number of units consumed"；
  `costDetails: object, additionalProperties: number(double)` — "value is the cost in USD"。
  文档示例只出现 `input` / `output` 两个键。
  **⟹ `tokens_system_prompt` / `tokens_cache_read` / `tokens_cache_write` 不是契约保证的**，
  各 provider 键名不同（如 Anthropic 系 `cache_read_input_tokens` / `cache_creation_input_tokens`）。
  必须在 **L2 做每租户可配的 `usage_key_map`**；映射不到就诚实计入 telemetry loss
  （`missing_field_ratio` 会如实上升，`kernel/score.py` 的 `mfr > 0.20` 置信度降级会生效）。
  上一轮我给这三个字段打的 hedge，现在可以定性了。
- 另：`parseIoAsJson` **已弃用**，`true` 直接返回 400；`input`/`output` 是**原始字符串**，需自行解析。

### F4 Langfuse 自带 Topics（closed beta，`unstable`）★专利/答辩必须提前想好差异化
`GET /api/public/unstable/{topics,topic-facets,topic-rules,topic-summaries}`（各含 POST/PATCH/DELETE）。
规格原文摘录：
- facet：有 `name` / `description` / `isBuiltIn` / `active`；`topic-summaries` =
  "the current Topics summary per trace and facet: **what the trace is about from the facet's
  perspective**"。
- rule："**A rule selects traces with an observation filter and a sampling rate**, runs the facets
  in `facetIds` and keeps its own live topic map."
- topic："List the topics of each active facet's **live map**, with the number of traces currently
  assigned to each topic in the window. **Retired topics are not listed.**" 窗口默认近 7 天、最长 93 天。
- 全部标注 **"Unstable: Topics is in closed beta. The shape may change without notice."**

**这是与我们「意图视图聚类」最接近的原生能力，比赛评委与专利审查都可能拿它质疑。差异化五条：**
1. **Topics 是生成式的**（每条 trace 一次 LLM 摘要）→ 正落在我们要规避的那一类：不可位级复现、
   有偏置、按条计费、输出自由文本、**不能当审计证据**。我们的聚类是判别式/结构式的。
2. **Topics 没有条件基线、没有异常识别、没有打分。** 它回答"大家在问什么"，不回答
   "哪条执行偏离了它自己那一类的基线、偏离多少、归因到哪一步"。没有 `dims` / `contrib` /
   `gates` / 零残差 / 概率校准。
3. **Topics 是单一扁平语义轴**；我们是**多视图共识**（意图 × 模式，`CONSENSUS_THRESHOLD=0.35`）
   + **弃权桶一等公民**（R3 `novelty_rate=0.2867`，藏起来就会把 71% 覆盖率读成 100%）。
4. **Topics 是本体无关的**；我们的聚类必须绑定已注册业务本体，且簇直接喂 `slo_anchors` 条件基线。
5. **Topics 处于 closed beta 且 `unstable`**，官方明示 shape 随时变 → 不能作为专利级生产依赖。
**可借鉴（不依赖）**：`topic-rules` 的"**observation filter + 采样率**"结构与本文 §5 的
cohort 选择器**同构** → 说明这是业界正在收敛的原语，我们命名与之对齐不吃亏。
若某租户已开 Topics，`GET /unstable/topic-summaries` 可作为**额外一个聚类视图的输入特征**
（当特征用，绝不当判官用）—— 但闭测，**只观望，不写进主链路**。

---

### F5 ★混本体 cohort 实测（本文件唯一新做的实验，直接决定 #4/#5）
- **动机**：R8 是**纯 ontB** cohort，"一个 cohort 里混两个本体"**从未测过**。用户在拍架构，不能靠猜。
- **方法**：**事后重算，不落盘**。替换式设计（总量恒为 4000 条，ontB 占 0 / 5 / 20 / 50%），
  全部用 **ontA** 归一与打分 —— 这正是 1:1 下生产的真实行为（project 只注册了一个本体）。
  照抄 `bench/runner.py:199-263` 的调用口径。**未改任何 `code_hash` 闭包文件**，
  `data/`、`reports/` 零写入。脚本 `platform/mixexp.py`，原始结果 `platform/mixexp-results.json`。
- **拼接伪影已排查**（这类实验最容易死在这里）：
  - `session_id` **跨 regime 撞名 658 个**（两边都叫 `sess-00000`）→ 已给 ontB 加命名空间。
    不处理的话 `FEAT.annotate_sessions` 会把两个范式的轮次合并，**静默**污染
    `session_turn_count` / `turn_index` / `reformulation_signal`。
  - `trace_id` / `span_id` 不撞（自带 regime 前缀）。
  - `ts_start` 两个 regime 天然重叠（同为 ~72 h、同一起点）→ **无需平移**。
    平移本来是必需的，因为 `drift.detect_drift` 按 `ts_start` 排序，错接时间轴会造出假漂移。
  - 实测四档 `drift_detected` 全为 `False`，确认无伪影。
- **三条结论**：
  1. **聚类是天然的噪声防火墙 —— 证伪我自己的担心。** `shared_cells = 0` 在四个污染档**全部成立**：
     外来轨迹**从不**与合法轨迹共用一个 cell。`A.mean_S_normal` 91.05 → 90.99 / 91.48 / 91.47，
     `A.fpr_pool` ≤ 0.00057，`A.p_at_50 = 1.0` 四档不变。
     我原先"混合分布会让簇内基线失效"的说法，对**结构互异的外来范式不成立**。
  2. **告警流被摧毁 —— 证伪用户假设的另一半。** B 档 `fire_unfulfilled = 1.0`、`fire_hard = 1.0`、
     `alert_rate = 0.951~0.995`；overall `fpr_pool` 0.00027 → **0.48374**（**1790 倍**），
     `f1_pool` 0.889 → **0.235**，`alert_rate` 0.0585 → **0.503**（8.6 倍）。
     机制**先由读码预言、后被实测确认**：`kernel/detect.py:280` 的 `unfulfilled` →
     `:388` 的 `hard` → `:631` 的 `alert_rule = (not novelty) and struct["hard"]`；
     外来轨迹对已注册本体声明的**任何一条** pattern 都不成立 → `unfulfilled=True` →
     `hard=True` → **无条件硬告警**，与它自己是否真的有问题无关。
     换算到业务：20% 污染、4000 条 / 3 天时，B 单独产出约 **766 条告警 ≈ 255 条/天**，
     是 `ALERT_BUDGET_PER_DAY = 5`（`bench/regime.py:167`）的 **51 倍**。
  3. **★反直觉：污染越轻，运营流越危险。** `topk(15) precision`：ctrl 1.0 → **5% 档 0.6** →
     20% 档 1.0 → 50% 档 1.0。**5% 档跌破了 `OPS_STREAM_PRECISION_MIN = 0.80`
     （`bench/regime.py:171`）门禁，而更重的污染反而恢复了。**
     机制：`a_raw` 是**簇内相对量**。少量外来轨迹挤成 **1 个紧致簇**（`n_cells_B = 1`），
     簇内基线极窄 → 每个成员都显得极端偏离 → 霸占 top-K（`topk_A_share = 0.5333`）；
     大量外来轨迹裂成 2~3 个簇、簇内方差变宽 → **自我归一** → A 的真极端值重新夺回 top
     （`topk_A_share = 1.0 / 0.9333`）。
     **⟹「少量噪声可以忽略」这个直觉是错的，方向恰好相反：少量异范式噪声在运营流里的密度最高。**
- **附带验证了一条既有不变量**：B 簇**确实被 bind 上了** ontA 的某条 pattern
  （`n_bound_cells == n_bindable_cells` 四档全成立），但 `unfulfilled` 仍以 1.0 触发 ⟹
  slice6 的不变量 `detect.unfulfilled_needs_no_binding` 正在做它该做的事，
  这是它在真实混流量下的一次独立验证。
- **诚实的适用边界**：已证明的防火墙只对**结构互异**的外来范式成立
  （ontA / ontB 声明动作交集 = ∅、模型名不同 `adn-llm-*` vs `rca-llm-*`、span 形态不同）。
  对**近邻范式**（同一个 agent 换了几个工具）**未测** —— 按 §5.2 那种情况本就该写成
  一个本体的多条 `required_steps`；若业务方没这么做，我们手上没有数据。
  这是唯一值得后续补一个 regime 的点。
- **控制组不精确复现已发表的 R1**（`f1_pool` 0.88931 vs 0.8807、`n_cells` 8 vs 6、
  `novelty_rate` 0.008 vs 0.01375），因为本 harness 用 `SEED=20261109` 而非 R1 的 spec seed，
  且跳过校准。**有效对比是同一 harness 内的 ctrl vs mixed（同 seed、同代码路径）**，
  不是与已发表 scorecard 对比。四档 wall clock 93~122 s。

---

## 3. 配置分层：L0 / L1 / L2 / L3（按「谁填写」重划）

### 3.1 划分原则
> **L1 声明"什么是对的"，L2 声明"从哪儿读到它"。**

上一轮我按"谁读取"分（内核读 = L1，适配器读 = L2），用户否掉，改按**谁有能力填 + 谁对变更负责**分。
新轴的好处：变更评审路径清晰 —— L1 改动要走**业务方评审**（改的是业务规则，分数会变），
L2 改动走**平台工程评审**（改的是取数实现，分数不该变；若变了就是 bug）。

| 层 | 谁填写 | 内容 | 变更评审 | 是否入 `spec_hash`/`anchor_version` |
|---|---|---|---|---|
| **L0 租户档案** | 平台（接入时录入） | 凭据、org/project id、队列 id、默认本体（**★2026-11-11 移除 `host` 与 `profile`**：部署级属性，见 `MODULES.md` §1.2.1） | 平台工程 | **否**（关键，见 §3.3） |
| **L0' 部署选择**（**不是文件，是启动参数**） | 部署时的**启动命令** | **`--profile <name>`**（首版二选一：`cloud-v4` / `selfhosted-v4`）· 可选 `--base-url` 覆盖 · 可选 `--skip-version-check` | 平台工程 | **否**（不入 hash：换环境不该让历史分数溯源断裂）。**原设计的 `platform.yaml` 已删** |
| **L1 分析本体** | **业务专家** | 业务语义与业务规则：动作词表、红线、必经流程、SLO、单价、意图、参数合法域 | **业务方** | **是** |
| **L2 接入映射** | **算法平台** | Langfuse 侧取数实现：识别谓词、kind 映射、root 规则、参数取值路径、usage 键名映射、metadata 键名约定、字段组、`expandMetadata` 清单、运行参数 | 平台工程 | **是** |
| **L3 合成词表** | 基准生成器 | 答案模板、错误文案、子目标措辞、KB 源名等 | 不外发 | 仅 bench |

L1 与 L2 **必须是两个文件**：变更节奏与责任人不同。混在一起会导致"改一次埋点就要动业务规则文件"，
业务方评审被无谓触发。

### 3.2 32 键归属表（普查结果；**最终租户契约以 `LIFECYCLE.md` §2.5 为准**）

> **★2026-11-10 两处纠正（都有代码出处，保留原文以留审计痕迹）**
> 1. **内核读取键是 7 个，不是 8 个。** 上一轮把 `actions` 记成读取点是**假阳性**：
>    它在 `kernel/` 的唯一命中是 `kernel/detect.py:558` 的 `{"actions": struct["illegal_actions"]}`
>    —— 那是**证据字典的 key**，不是读本体。
> 2. **「内核读不读」≠「业务方要不要填」。** 前者是静态事实，后者的判据是
>    **失败方向是否安全**（`LIFECYCLE.md` §2.3）。据此**10 个键从租户 YAML 删除**。
>    下表「最终归属」列已按此更新，被删项划掉但保留原判定。

普查方法：对 `kernel/*.py` + `ontology/*.py` 搜引号字面量，再逐条人工确认
「读本体」vs「证据字典 key」。**内核只读 7 键**：
`unit_price`(ingest，**硬索引**) · `forbidden_actions`(detect) ·
`required_steps`(binding,detect,features) · `validators`(detect) · `slo_anchors`(baseline) ·
`context_window`(features) · `models`(features)。**其余 25 键内核零引用。**

| 键 | 内核读 | 最终归属 | 谁填 | 依据 / 缺省后果 |
|---|---|---|---|---|
| `id` · `version` | ✗（bench 用） | **Tier 0** | **平台合成** | 注册标识；发布即不可变，入 `spec_hash` |
| `unit_price` | ✓ ingest（**硬索引**，缺失即 `KeyError`） | **Tier 0** | **平台合成 0 值**；业务方有采购价则覆盖 | 只在 `span.cost is None` 时兜底（`ingest.py:92`）。全 0 且 Langfuse 也无 `totalCost` ⟹ **C 维退化成常数**，预检必须报「C 维不可用」，**不得静默给成本满分** |
| `forbidden_actions` | ✓ detect（`:283`） | **Tier 1 · 唯一必填** | **业务专家（红线）** | 漏填 = **漏报**（安全侧）。ontB 的 `commit_change_without_peer_review` 就是「变更须同行评审」的红线表达 ⟹ 正向义务可写成负向红线 |
| `validators` | ✓ detect（`:216/:370` 及 loop 策略） | 可选 | 业务专家 | 被消费的旋钮（§7.17）：`number_traceable` 读 `spec.min_ratio`（默认 `1.0`）与 `spec.floor`（默认 `0.5`，t0 门门槛；**未声明该 validator ⟹ traceable_viol 与 t0 门整体不生效**，tier0 零约束）；`loop_grouping` 读 `spec.exclude_kinds`（分号分隔的 kind 列表，默认不排除 = bench 语义）。`ontology/base.py:69,71` 声明的 `max_hits`/`min_chars` **内核零引用** ⟹ UI 不得渲染成可填项 |
| ~~`pattern_count`~~ | ✗（**从未接线**） | **删除**（2026-11-11，用户质疑后实测否决） | — | 原拟替代 `required_steps` 喂 `cluster_views(n_declared_patterns=...)` → `cluster.py:794-795` `kmax_pat=min(8, n_dec+2)`。**否决依据与完整实测见 §7.3 / §7.4 / §7.6**：① 饱和（`n ≥ 6` 与不填完全等价）② 唯一可达的信息性设置全是**向下**收，而向下正是**唯一能打破已发表门禁**的方向 ③ 属建模超参不属业务判断，违反已定的 L1/L2 分层 ④「平台提案→业务确认」是装饰性的（提案本身已是答案）。**cap 机制保留**，改为 **L2 平台常量** `PATTERN_CAP_NDEC_DEFAULT = 3`（→ cap 5），**零内核改动、业务方零填写** |
| `slo_anchors` | ✓ baseline（`:347`） | 可选 | 业务专家 | **两个出厂本体本来就是 `{}`** ⟹ 已发表的全部 8 档、五维均值 +0.921022 就是在**零 SLO 声明**下跑出的。键集须 ⊆ `{L, latency_total, C, cost_total, tokens_total}` |
| `models` | ✓ features（`:405`） | 可选 | 业务方 | 可从 trace 的 `model` 取值自动兜底；缺省 ⟹ `mult={}` |
| `context_window` | ✓ features（`:437`） | 可选 | 业务方平台团队 | 缺省 ⟹ `context_utilization=None`（**如实缺失，不伪造**） |
| ~~`actions`~~ | **✗ 假阳性**（`detect.py:558` 是证据 key） | **删除** | — | ~~平台侧 `foreign_ratio` 改用 **L2 自动收集的观测 `name` 词表**（§6.1 已同步修正）~~ **★2026-11-11：`foreign_ratio` 本身已删除（§6.5.7），本备注失去对象。** 观测 `name` 词表扫描**仍然保留**，但它服务的是预检第 2 项「词表爆炸检查」（`LIFECYCLE.md` §1.2），**不再服务任何噪声判据** |
| ~~`required_steps`~~ | ✓ binding/detect/features | **删除** | — | 失败方向**危险**：漏一条合法路径 ⟹ 走该路的**所有**轨迹 `unfulfilled`（`detect.py:280`，与 binding 无关）→ `hard`（`:388`）→ **无条件告警**（`:631`）= 大规模误报。代价与缓解见 `LIFECYCLE.md` §2.4。⚠ `bench/invariants.py:379` 要求本体声明它 ⟹ **`ontology/base.py` 的 ontA/ontB 保持不动**，只在租户 YAML 层不暴露 |
| ~~`optional_steps`~~ · ~~`intents`~~ | ✗ | **删除** | — | 内核零引用。「声明性但未生效」的字段只会让业务方改了没效果、误判平台有 bug（§3.4-a 的同一原则：**不如不暴露**） |
| ~~`time_windows`~~ · ~~`param_schema`~~ | ✗ | **删除 → 下沉 L2** | — | 见 §3.4-b 的 2026-11-10 追加纠正 |
| `param_keys` · `kind_map` · `root_action` · `tool_catalog` | ✗ | **L2 · 平台** | 平台 | `kind_map` 是**平台常量**（Langfuse `type` 枚举是平台词表，对所有租户一样）；`root_action` 生产由 `isRootObservation` 原生给出 |
| `action_text` / `answer_templates` / `answer_empty_templates` / `golden_template` / `out_frames` / `subgoal_core` / `subgoal_detour` / `subgoal_frames` / `error_messages` / `warn_messages` / `kb_sources` / `query_langs` / `lang_token_factor` / `system_prompt_tokens` / `prompt_versions` | ✗ | **L3 · 基准生成器** | **永不外发** |

**L2 需新增的键**（基准里不存在，因为基准直接吐 `kind`/`arg_valid`）：
`recognition`（识别谓词）· `kind_map_from_observation_type` · `root_rule` ·
`param_paths`（参数在 `input` 原始串里的路径）· `usage_key_map`（F3-b）·
`metadata_keys`（6 个字段的键名约定 + `expandMetadata` 清单）· `field_groups`（固定请求的字段组）·
`status_map`（`level`+`statusMessage` → 我们的 `status`）· `intent_source`（`traceName` 还是 root `input`）。

### 3.3 为什么凭据不能放本体 YAML（版本学理由，非安全理由）
本体**发布即不可变**，且被哈希进 `spec_hash` → 驱动 `anchor_version` → 驱动每一条分数。
这与 Langfuse 自己给 `ScoreConfig` 选"不可变但可归档"是同一个理由。
**若 key 写在本体 YAML 里，轮换一次 key 就要升一次本体版本、重算一次 anchor、让历史分数的
溯源链断裂。** 这是可直接度量的错误，与"安不安全"无关。
⟹ 凭据放 **L0 租户档案**（明文，遵从决策 2），L0 **不入 hash**，轮换 key 不惊动任何版本。
L0 必须 gitignored（仓库是公开的，见 §1.2）。

### 3.4 三条诚实提示
- **(a) 「声明性·当前未生效」字段不能装作能改分数。** `intents` / `optional_steps` 内核零引用。
  归 L1 是对的（业务专家最懂），但 UI 上必须标注"当前版本不参与打分"，否则业务方改了没效果
  会认为平台有 bug。这与 `kernel/features.py:5` 那句"21 scalars"是同一类已知文档债，
  同一处理原则：**如实标注，不为了好看而改在 hash 闭包里的东西。**
- **(b) ★「generator-only」在生产会变强制 —— 这是上一轮分类的陷阱。**
  `param_schema` / `time_windows` / `param_keys` / `kind_map` / `tool_catalog` 被判为"生成器专用"，
  **仅仅因为基准把派生字段预先算好了**：`arg_valid` 是生成器直接写进 span 的布尔值，
  内核只读结果。**生产上 Langfuse 没有 `arg_valid` 这一列** → 必须适配器现算 →
  现算就需要 `param_schema`（合法域，L1）+ `param_keys`/`param_paths`（去哪儿读，L2）。
  同理 `kind` 在基准里是直接吐的，生产上要靠 `kind_map` 从 `type`+`name` 推。
  **⟹ 静态分析的"内核不读"不等于"生产不需要"。判断依据必须是：这个字段是不是派生字段的上游。**
  **★2026-11-10 追加纠正（推理成立，但归属改了）**：「生产需要」**不等于「要业务方填」**。
  `param_schema`（合法域）与 `time_windows`（合法取值枚举）**从 L1 删除、下沉 L2**，
  由平台在接入预检时**从观测值自动收集候选域**（与 `name` 词表同一趟扫描，**零额外 API 调用**）。
  **诚实的代价**：自动收集的域是**流行度估计，不是契约** —— 与 `binding.py:102-104`
  对 declared / learned 的区分同理。所以生产上 `arg_valid` 降级为「偏离观测域」而非「违反声明域」；
  需要契约级判定的租户走 **L1 `validators`** 这条已实现的路（被消费的旋钮：
  `number_traceable.min_ratio` / `number_traceable.floor` / `loop_grouping.exclude_kinds`，
  见 §7.17）。
  `kind_map` / `root_action` / `tool_catalog` / `param_keys` 维持 L2 不变。
- **(c) `ontology_id` 至今仍无任何校验。** 它写在每条 trace 上
  （`bench/generate.py:1270`、契约 `contracts/schemas.md:48`），但 `kernel/`、`bench/invariants.py`、
  `bench/reprocheck.py`、`bench/matrixcheck.py` **零引用**，22 条不变量没有一条覆盖它。
  绑错本体的后果是**全面崩塌而非降级**：ontA(9 动作) ∩ ontB(7 动作) = **∅**
  （⚠ 这只对**声明词表**成立；**观测词表**共有 root action `agent_run`，
  所以判据必须排除 root —— 见 §6.1，F5 实测过这一点），
  `required_steps` 指向的动作一个都不出现 → binding 交集为空 → slice6 的 `unfulfilled`
  （"声明的工作流一个都没完整实现"）对 **100%** 轨迹成立 → 大规模误报；
  同时 `forbidden_actions` 一个都匹配不上 → 该通道彻底静默。
  **⟹ 生产适配器必须在入口做 `ontology_id` 一致性断言，并把它补成第 23 条不变量。**

---

## 4. 逐字段 Langfuse 映射表

字段组提醒（F3）：默认只返回 `core,basic`。**未请求的字段组是「缺席」不是「null」**。
`kernel/ingest.py:37` 在**修复前**的原始 span 上按 `EXPECTED_FIELDS[kind]` 数缺失，
`kernel/ingest.py:32-36` 的注释记录了"在修复后测量会让它处处为 0.0，从而使
`kernel/score.py` 的 `mfr > 0.20` 置信度降级变成死代码"。
**⟹ 必须请求固定的全字段组集合并把它写进溯源，否则 `missing_field_ratio ≈ 1.0`、
每条轨迹都被降级、置信度维度退化成常数。**

`EXPECTED_FIELDS` 实测：llm 13 · agent 10 · tool 6 · retrieval 7 · guard 5；
`KEY_FIELDS = (ts_start, ts_end, tokens_prompt, tokens_completion, cost, status)`。
基准对**所有 kind 一律吐满 29 键**（不适用的置 null）。

### 4.1 span 的 29 键（实测内核消费 28，唯一无消费者的是 `status_message`）

| 我们的字段 | 内核消费 | Langfuse 来源 | 字段组 | 备注 |
|---|---|---|---|---|
| `span_id` | detect,features,ingest | `id` | core | 原生 |
| `parent_id` | features,ingest | `parentObservationId` | core | ⚠ root 陷阱见下 |
| `ts_start` | baseline,detect,features,ingest | `startTime` | core | 原生 |
| `ts_end` | baseline,detect,features,ingest | `endTime` | core | 未结束会缺 → `has:endTime` 可过滤 |
| `kind` | detect,features,ingest | **无原生列** ← L2 `kind_map` 从 `type`+`name` 推 | core,basic | `type` 枚举大写：GENERATION/SPAN/EVENT/AGENT/TOOL/CHAIN/RETRIEVER/EVALUATOR/EMBEDDING/GUARDRAIL（10 类）。我们 5 类的建议映射：`agent←AGENT` · `llm←GENERATION(+EMBEDDING)` · `tool←TOOL` · `retrieval←RETRIEVER` · `guard←GUARDRAIL(+EVALUATOR)`；**SPAN/CHAIN/EVENT 无对应，必须靠 name 规则** |
| `action` | baseline,detect,features | `name`，或 L2 `tool_catalog[tool_name]` 回退 | basic | 精确匹配 |
| `level` | baseline,features | `level` | basic | DEBUG/DEFAULT/WARNING/ERROR，原生 |
| `status` | detect,features,ingest | **无同名列** ← L2 `status_map`(`level`,`statusMessage`) | basic | |
| `status_message` | **无消费者** | `statusMessage` | basic | 留作证据展示 |
| `model` | features,ingest | `model` | model | 另有 `internalModelId`、`modelParameters` |
| `prompt_version` | features,ingest | `promptVersion` | prompt | |
| `ttft` | features,ingest | `timeToFirstToken` | metrics | 同组还有 `latency` |
| `tokens_prompt` | baseline,detect,features,ingest | `usageDetails.input` | usage | `inputUsage` 已弃用 |
| `tokens_completion` | baseline,detect,features,ingest | `usageDetails.output` | usage | |
| `tokens_system_prompt` | features,ingest | ⚠ **契约不保证** ← L2 `usage_key_map` | usage | F3-b |
| `tokens_cache_read` | features,ingest | ⚠ 同上 | usage | 如 `cache_read_input_tokens` |
| `tokens_cache_write` | features,ingest | ⚠ 同上 | usage | 如 `cache_creation_input_tokens` |
| `cost` | features,ingest | `totalCost`（USD double） | usage | `ingest.py:71` 再用 `unit_price` 归一 |
| `cost_details` | features,ingest | `costDetails`（开放浮点映射） | usage | 基准里**故意**排除在 `EXPECTED_FIELDS` 外（它分解 `cost`） |
| `input_text` | features,ingest | `input`（**原始字符串**） | io | `parseIoAsJson=true` → 400 |
| `output_text` | features,ingest | `output`（原始字符串） | io | |
| `tool_name` | features,ingest | `name`（TOOL 类型时）或从 `input` 解析 | basic,io | 无独立列 |
| `tool_params` | features | 从 `input` 解析（L2 `param_paths`） | io | 无原生列 |
| `arg_valid` | features,ingest | **无原生列** → 适配器用 L1 `param_schema`+`time_windows` 现算 | — | ⚠ 基准由生成器预写；见 §3.4-b |
| `output_citations` | features,ingest | **无原生列** → metadata + `expandMetadata` | metadata | 易超 200 字符 |
| `output_facts` | features | **无原生列** → metadata + `expandMetadata` | metadata | 易超 200 字符 |
| `subgoal_text` | features,ingest | **无原生列** → metadata | metadata | |
| `verifier` | features,ingest | **无原生列** → metadata | metadata | GUARDRAIL/EVALUATOR 的判定结果 |
| `finish_reason` | detect,score | **无原生列** → metadata | metadata | 影响 `truncation` 与 `unfinished` 两条判据 |

**root 识别陷阱（必须处理）**：`isRootObservation=true` **不等价于** `parentObservationId` 为空 ——
应用级 root 的父节点可能在另一个服务里。官方明说"multiple matching roots indicate an integration
issue"，且若本 project 没导出 root，该过滤器直接不命中 → 退回按 `traceId` 分组。
而 `kernel/ingest.py:45` 靠 `parent_id is None` 找 root、`:47-57` 按时间包含关系重建孤儿 ⟹
**朴素映射会把合法 root 错误重挂父节点，直接改变 `depth` / `branch_factor` / `critical_path`。**
处理：**以 `isRootObservation` 为准，显式把 `parent_id` 置 null**，并上报"0 个 root"与"≥2 个 root"
的轨迹计数。

### 4.2 trace 的 19 键（实测 19，不是 18）

分类三值：**遥测**（生产可得）· **平台派生**（平台侧算）· **真值专属**（基准独有，生产恒缺）。

| 字段 | 内核消费 | 生产来源 | 分类 |
|---|---|---|---|
| `trace_id` | cluster,detect,features,score | group by `traceId`（v4 是 observations-first，trace 靠分组重建） | 遥测 |
| `ts_start` | baseline,detect,features,ingest | min(`startTime`) / root 的 `startTime` | 遥测 |
| `spans` | baseline,detect,features,ingest,score | 同 `traceId` 的 observations | 遥测 |
| `session_id` | features | `sessionId` | 遥测 |
| `turn_index` | features | session 内按 `startTime` 排序推导 | 平台派生 |
| `session_turn_count` | features | session 聚合推导 | 平台派生 |
| `intent_text` | features | `traceName`（trace_context 组）或 root `input`，由 L2 `intent_source` 定 | 遥测（约定） |
| `goal_text` | features | root observation 的 `input` 原始串 | 遥测 |
| `query_lang` | features | 由 `goal_text` 语言检测 | 平台派生 |
| `embedding` | cluster,features | **平台侧可插拔编码器**（`contracts/schemas.md:46`："业务侧由可插拔编码器提供"） | 平台派生 |
| `user_feedback` | features | Score（`source=API/EVAL/ANNOTATION`）或 metadata | 遥测；⚠ `implicit_feedback`（`kernel/features.py:643`）**永久禁入** `METRICS` |
| `answer_numbers` | features | 从最终 output 抽取 | 平台派生 |
| `answer_citations` | features | 从最终 output 抽取 | 平台派生 |
| `answer_facts` | features | 从最终 output 抽取 | 平台派生 |
| `golden_facts` | features | **真值专属** —— 生产没有，除非租户用 Langfuse Dataset 挂 expected output | 真值 |
| `golden_answer` | **无消费者**（bench 算 `fact_precision_true` 用） | 真值专属 | 真值 |
| `contradicted_facts` | **无消费者** | 真值专属 | 真值 |
| `raw_flags` | **无消费者** | 真值专属（注入缺陷的记录） | 真值 |
| `ontology_id` | **无消费者**（且无校验，§3.4-c） | 生产 = L2 识别谓词命中的本体 id | 平台派生 |

**★ 必须写进接入文档的因果链**：`golden_facts` 缺失 ⟹ `fact_precision` = None ⟹
**O 维第二通道关闭** ⟹ `kernel/score.py` 的 confidence **×0.85**（若 `traceable_number_ratio`
也缺则再 ×0.90）。这正是基准里那 **38 条"盲区"**（36 in pool + 2 novelty，占 246 的 15.4%）
的同一个机制。**⟹ 生产分数系统性地比基准分数保守，这不是 bug，是"没有真值就不硬判"的设计。**
要让 O 维满血，租户必须挂 Dataset expected output，或至少埋 `output_facts` metadata。

### 4.3 六个无原生列的字段（决策 6 之外的第 6 项待确认）
`subgoal_text` · `arg_valid` · `output_citations` · `verifier` · `output_facts` · `finish_reason`
—— Langfuse **没有对应列**，只能走 metadata。其中 `arg_valid` 可由适配器现算（§3.4-b），
其余 5 个**不埋点就只能恒为 None**，`missing_field_ratio` 会如实把它们计成遥测损失
（可接受，但后果必须让租户知情）。
**待确认**：这个埋点要求能否强加给租户？（见 §7）

### 4.4 两个静默截断源
- SDK 老于 Python 4.7.0 / JS 5.4.0，或 OTel exporter 未发 `x-langfuse-ingestion-version: 4`
  → v2 端点上**最多延迟 15 分钟**才可见。
- **游标分页可能返回空页而 `meta.cursor` 仍在** → "页空就停"会静默截断整个 cohort。必须按 cursor 判停。
- **首版 API 口径已冻结为 v4-only**：读取 observations 只用 `/v2/observations`，
  写回分数用 `POST /api/public/scores`，读取分数用 `/v3/scores`。
  自托管 v3 需要 legacy v1 读适配器，已延后到真实客户要求后再评估。
- 载荷：**单请求与单响应各 5 MB**。请求 `io` 字段组时 `limit=1000` 可能撑爆响应上限
  → limit 要按字段集调。

---

## 5. 1 project = 1 本体（决策 4/5 合并，2026-11-09 改定）

### 5.1 采纳的理由
用户提出：**一个 project 默认只承载一类 agent 的执行轨迹，一个 project 对应一个本体 YAML。**
project 内的噪声是业务方自己的行为，平台不清理；要分析另一类 agent 就另起一个 project。

我原先反对（为此设计了"范式扫描 + 自动分桶"两套机制），**实测后同意并删除了它们**（F5）。四条理由：
1. **实测支持**：`shared_cells = 0` 在 0 / 5 / 20 / 50% 四个污染档全部成立 ——
   多视图共识聚类**本来就完全隔离**结构互异的外来范式，合法轨迹的分数不受污染
   （`A.mean_S_normal` 91.05 → 90.99 / 91.48 / 91.47，`A.fpr_pool` ≤ 0.00057，`A.p_at_50 = 1.0`）。
2. **与 Langfuse 的原生粒度对齐**：`ScoreConfig`、标注队列、dashboard **全是 project 级**。
   1:1 之后它们天然就是"每本体一套"，不需要任何命名约定去区分。
3. **与决策 1.A 组成干净的两层**：**Organization = 租户**（限流 / 账务 / 审计），
   **Project = 本体**（分析边界）。管控析的管理域 / 控制域 / 分析域 = **1 个 Org + 3 个 project**，
   且 `POST /api/public/projects` 可程序化创建（F1），租户只需手工建一次 Org。
4. **删掉的是实打实的复杂度**：无本体的轻量分组器（新代码，且**不能**复用 `kernel/cluster.py`，
   因为 `kernel/ingest.py:71` 的归一化需要本体）· 异步扫描作业（Hobby 档光配额就 3.3 分钟）·
   name 撞车时的退化 · "扫描不能替代打标"的纠结。
   接入要求也随之降低：**`metadata.traj_ontology` 从硬性降为可选**（埋了则 §6 的度量更准、更便宜）。

### 5.2 边界规则（防止以后扯皮）
- **多种工作流 → 一个本体，多条 `required_steps`。** R1 实测 3 条 pattern，`ari_pattern = 0.9976`。
- **多种范式（动作词表不相交 / SLO 不同 / 单价不同）→ 多个 project。**
- ~~**判据是 `foreign_ratio`**（§6.1）：它 > 0 说明业务方违反了这条边界。~~
  **★2026-11-11：`foreign_ratio` 已整体删除（§6.5.7），这条边界现在没有自动判据。**
  它退回为**纯契约条款**：写在接入文档里，由业务方自己遵守，平台**不检测、不度量、不告知**。
  平台对租户内噪声的全部处理就是**不处理** —— 所有轨迹一律同等打分、同等进告警流；
  唯一的噪声治理动作是把 cap 钉为 L2 常量（§7.6），它对干净与脏流量一视同仁。

### 5.3 cohort 选择器（1:1 之后大幅简化）
**定义不变**：cohort = **一次分析要圈定的那批轨迹的「取数规则」**，不是数据本身；
选择器会被逐字翻译成 `GET /api/public/v2/observations` 的查询参数与 `filter` JSON 数组。
但 1:1 之后它**不再承担"识别本体"的职责**，只剩三件事：

```yaml
cohort:
  id: adn-control-prod-24h
  tenant: adn-mgmt              # L0
  project_id: clxxx             # L0；本体由 project 注册关系唯一确定，不再靠谓词猜
  ontology: adn-control@1.2.0   # 由 project 绑定推出，写入 Run 溯源
  selector:
    environment: [prod]         # 可选：正常的 prod/staging/dev 卫生，不是噪声圈定
  window: {from: "now-24h", to: "now"}   # 必填：官方要求总是带 fromStartTime/toStartTime
  sampling: {max_traces: 20000, seed: 20261109}
```

- **删掉的**：`metadata.traj_ontology` 谓词匹配、`exclude_name` 排除清单、多本体自动分桶、
  范式扫描向导。
- **保留 cohort 概念的四条理由不变**：① UI 上「发起聚类」必须先选一个；
  ② 一次 Run 的完整定义 = cohort + 版本四元组
  (`pipeline_version` / `code_hash` / `ontology@version` / `anchor_version`)，
  这是专利主张「相同输入位级一致」的可视化证据；③ 时间窗是 Langfuse 的硬要求；
  ④ cohort 决定 `n`，`n < COLD_START_MIN_TRACES = 1000`（`bench/regime.py:164`）触发冷启动闸门 ——
  R6（n=600）实测 pool **F1 = 0.000 但 AUC 0.917 / P@50 0.820** ⟹
  「冷启动能排序、不能卡阈值，且校准不可用」这句话必须挂在 cohort 上显示。

---

## 6. 租户内噪声：三轮修订后**归零**（本章现为负面结果存档）

> **★本章标题历经三次修订，最终结论是「什么都不做」。**
> | 版本 | 标题 | 状态 |
> |---|---|---|
> | v1 | 「不清理噪声，但必须度量它、并把它隔离出告警流」 | **作废**（§6.5.2：依据出自已不发布的 FULL 本体） |
> | v2 | 「不清理噪声，只在接入预检里报一个数」 | **作废**（§6.5.7：用户决定连那个数也不要） |
> | **v3** | **「不清理、不隔离、不度量 —— 归零」** | **现行** |
>
> **本章不再规定任何要实现的机制。** 它保留下来是因为：
> ① §6.2 的全表与 §6.2.1 / §6.2.2 的机制分析**精确解释了一个真实存在过的失效模式**
> （`unfulfilled → hard → tier 2 → 霸占 top-K`），删掉它，下一个人会重新踩一遍；
> ② §6.5 是**「一个被引用了 20 多次的实测结论如何被自己的后续实验推翻」**的完整案例，
> 这本身就是方法论资产（专利与答辩都用得上）。
>
> **要引用本章时请注意**：§6.1 / §6.2 / §6.2.1 / §6.2.2 / §6.3 全部是**存档**，
> 只有 **§6.5** 是现行结论，而 §6.5 的结论是「无机制」。

### 6.1 ~~判据 `foreign_ratio`~~（★**整节已删除**，以下为存档）

> **★已作废，不要再引用（2026-11-11 第三次修订，用户决定，见 §6.5.7）。**
> 下面的定义、词表来源讨论、A=0.0 / B=1.0 分离度实测**在数学上仍然全部为真**
> （ROC = 1.0，零重叠，阈值恒为 0），但**平台不再计算这个量**：
> 它既无运行期效果（§6.5.2 证明排除无收益），也无告知价值（§6.5.7 用户判断：
> 违反「1 project = 1 本体」是业务自己的接入错误，平台不替他体检）。
> **保留全文的唯一理由**：它是 §6.2 那张表的读法前提，删了表就读不懂。
```
foreign_ratio(trace) = |{非 root span : action 不在 V}| / |非 root span|
V = L2 自动收集的观测 name 词表（接入预检 §1.2 第 2 项那一趟扫描） ∪ forbidden_actions
```
- **★2026-11-10 修正词表来源**：原式写的是 `actions ∪ forbidden_actions`，
  但 `actions` 已从租户 YAML **删除**（§3.2），且它本来就是**假阳性读取点** ——
  照原式实现会依赖一个不存在的声明字段。改用 **L2 观测词表 `V`**：
  由预检对 `name` 的 top-K 扫描直接产出，**不需要业务方填任何东西**，
  与「按上报的 trace 规矩聚类」的原则一致。
  **语义变化（必须记）**：`V` 从**本 project 自己的流量**学，所以 `foreign_ratio`
  度量的是「这条轨迹像不像本 project 的常态」，而不是「像不像本体声明」——
  这恰好是 **1 project = 1 本体** 决策想要的语义。
  **★新发现的耦合**：`V` 会随业务演进漂移 ⟹ **每次 R2 之后必须重算 `V`**，
  否则业务的新范式会被判成「外来」。这与 §3.2-a 的 cell 身份不稳定是同一类问题，
  应与 lineage 重算同批执行（`LIFECYCLE.md` §3.2）。
- **★必须排除 root action**：实测 `agent_run` 是 ontA 与 ontB **共有**的 root action。
  所以"声明词表交集为空"这个判据**对观测词表不成立** —— 朴素的"词表交集"测试会返回
  **0 分离度**。这修正了我上一轮的说法（声明词表 ∩ = ∅ 为真，观测词表 ∩ = `{agent_run}`）。
- **实测分离度：A = 0.0，B = 1.0，四个污染档全部如此，零重叠** ⟹ ROC = 1.0，
  **阈值恒为 0，无需调参，不新增任何白名单常数**（`adapt/playbook.md` §2.1 不必扩）。
- **成本近零**：只用已经在手里的 span 数据，约 10 行；参考实现见 `platform/mixexp.py` 的
  `foreign_ratio()`。

### 6.2 为什么**曾经**必须隔离出告警流（F5 实测全表）

> **★本节的结论已作废，数据与机制分析保留（2026-11-11，`platform/slimcap.py`）。**
> 下表测的是 **FULL 本体**（`required_steps` 已声明）。该字段已在 §3.2 从租户契约删除，
> 生产跑的是 **SLIM 本体**；在 SLIM 上同样四档污染，`topk(15) precision` **恒为 1.0**（§6.5.2）。
> **失效模式的触发条件是「声明」本身，不是「外来流量」** —— 声明删了，风暴就没了。

| 指标 | ctrl 0% | 5% | 20% | 50% |
|---|---|---|---|---|
| `shared_cells (A cells 交 B cells)` | 0 | 0 | 0 | 0 |
| `n_cells / A / B` | 8 / 8 / 0 | 7 / 6 / 1 | 4 / 2 / 2 | 5 / 2 / 3 |
| `drift_detected` | False | False | False | False |
| `A mean_S_normal` | 91.05185 | 90.98706 | 91.47617 | 91.46666 |
| `A fpr_pool` | 0.00027 | 0.00057 | 0.00034 | 0.00054 |
| `A recall_pool` | 0.77152 | 0.77972 | 0.73663 | 0.77857 |
| `A f1_pool` | 0.88931 | 0.88142 | 0.84634 | 0.872 |
| `A auc_pool` | 0.96786 | 0.96632 | 0.9207 | 0.9377 |
| `A p_at_50` | 1.0 | 1.0 | 1.0 | 1.0 |
| `B alert_rate` | - | 0.995 | 0.9575 | 0.951 |
| `B fire_unfulfilled` | - | 1.0 | 1.0 | 1.0 |
| `B fire_hard` | - | 1.0 | 1.0 | 1.0 |
| `B fpr_pool` | - | 1.0 | 1.0 | 1.0 |
| `B foreign_ratio_gt0` | - | 1.0 | 1.0 | 1.0 |
| `A foreign_ratio_gt0` | 0.0 | 0.0 | 0.0 | 0.0 |
| `overall fpr_pool` | 0.00027 | 0.05123 | 0.19113 | 0.48374 |
| `overall f1_pool` | 0.88931 | 0.65738 | 0.39428 | 0.23499 |
| `overall alert_rate` | 0.0585 | 0.106 | 0.2365 | 0.503 |
| `overall p_at_50` | 1.0 | 0.62 | 0.52 | 0.7 |
| `overall auc_pool` | 0.96786 | 0.94572 | 0.86558 | 0.82096 |
| `topk(15) precision` | 1.0 | 0.6 | 1.0 | 1.0 |
| `topk(15) A share` | 1.0 | 0.5333 | 1.0 | 0.9333 |
| `wall_s` | 122.0 | 105.1 | 96.6 | 93.4 |

读法：`A` = 合法轨迹（ontA，即该 project 注册的本体），`B` = 外来范式轨迹（ontB）。
`topk(15)` = 按 `a_raw` 排序的前 15 条，即值班运营流（`ALERT_BUDGET_PER_DAY = 5` × 3 天）。

- **打分侧安全**：`shared_cells = 0` 四档全成立；`A.mean_S_normal` 91.05 → 90.99 / 91.48 / 91.47；
  `A.fpr_pool` ≤ 0.00057；`A.p_at_50 = 1.0` 四档不变。**⟹ 「不清理噪声」对打分是可接受的。**
- **告警侧崩塌**：overall `fpr_pool` 0.00027 → **0.48374**，`f1_pool` 0.889 → **0.235**，
  `alert_rate` 0.0585 → **0.503**。B 档 `fire_unfulfilled = fire_hard = 1.0`、
  `alert_rate = 0.951~0.995`。**⟹ 「不清理噪声」对告警是不可接受的。**
- **最危险的点是轻污染**：5% 档 `topk(15) precision = 0.6`，**跌破 0.80 门禁**；
  20% / 50% 档反而恢复到 1.0。机制见 F5 结论 3。

### 6.2.1 ★两个失效模式是**脱钩**的（表里最容易被误读的一点）

- `alert` 由**硬规则**驱动（`kernel/detect.py:631`），外来轨迹**恒为真**，与污染比例无关。
- `a_raw` 的**排序**由**严重度分档 + 档内簇内排名**两级驱动（`kernel/detect.py:643-647`），
  外来轨迹在重污染下会**自己降下来**。
- 所以 `fpr_pool`（告警总量）与 `topk(15) precision`（值班实际看到的）
  **随污染比例非单调、且峰值错位**：

| 污染 | `fpr_pool`（总量层面） | `topk(15) precision`（运营流层面） | 谁先崩 |
|---|---|---|---|
| 0% | 0.00027 | 1.0 | — |
| 5% | 0.051（189×） | **0.60（跌破 0.80 门禁）** | **运营流先崩** |
| 20% | 0.191（707×） | 1.0 | 总量崩、运营流仍干净 |
| 50% | 0.484（1793×） | 1.0 | 同上，更严重 |

- **⟹ 只盯一个指标会得出错误结论**：只盯 `topk` 会以为"20% / 50% 污染没事"；
  只盯 `fpr_pool` 会以为"5% 是四档里最轻的、可以先不管"。**两个都错。**
- **★2026-11-10 机制纠正（我上一版给的解释被实测证伪，原文保留在下方）**
  **真正起决定作用的是严重度分档，不是簇内标准差。** `kernel/detect.py:96`
  `TIER_BANDS = {0:(0.00,0.40), 1:(0.40,0.75), 2:(0.75,1.00)}`，`:643`
  `tier = 2 if alert_rule else (1 if alert_stat else 0)`，`:647` `a_raw = lo + (hi-lo)*graded`。
  **tier 2 的下界 0.75 就是 tier 1 的上界** ⟹ 任何一条触发了硬规则的非 novelty 轨迹，
  **永远排在所有统计检出的异常之前**，与它自己有多异常、簇有多小都无关。
  外来轨迹 `unfulfilled → hard → alert_rule → tier 2`，而合法轨迹的统计异常只有 tier 1。
  实测（`platform/tierexp.py`，与 mixexp 同一 harness）：
  | 档 | `a_raw` 最小的 tier-2 外来轨迹 | `a_raw` 最大的 tier-1 轨迹 | 外来轨迹落在 tier 1 的数量 |
  |---|---|---|---|
  | 5% | **0.81003** | 0.72777 | **0** |
  | 20% | **0.80830** | 0.69434 | **0** |
  ⟹ 外来轨迹是「**全有或全无**」地进 tier 2，这就是它们霸榜的**充分**原因。
- **★被证伪的原解释（记录在案，不要再引用）**：我曾说「轻污染时外来轨迹挤成 1 个紧致簇、
  簇内标准差极小 → 偏离被放大成极端 z 分」。三点全错：
  ① 那个簇**不小**——实测 5% 档 B 有 **n=199** 条在同一个 cell `i2xp2`；
  ② `graded` 是**簇内排名**（`detect.py:636` 的 `_rank_norm`），**根本没有标准差参与**；
  ③ 该 cell 的 `credibility(199) = 0.8690` → level **L3**，是**完全可信**档，没有被降级。
- **★顺带证伪一个常见误解（用户提出的，实测回答）**：novelty 缓冲区**不会**接住这类噪声。
  `kernel/cluster.py:862` 的判据是
  `nov = singleton(ci) or singleton(cp) or cons_i<0.35 or cons_p<0.35 or geo<=geo_cut` ——
  它量的是**跨 8 次 bagging 重采样的可复现性（稳定性）**，**不是样本量**。
  200 条同质外来轨迹恰恰是**最可复现**的：实测 `novelty_rate` 仅 **0.005**（200 条里只有 1 条），
  `consensus_intent` **中位数 0.9565**（阈值 0.35）。
  **⟹ 「样本量不足就不成簇、转低置信人工复核」这个闸门不存在。**
  确实存在的样本量机制是 `credibility(n)=n/(n+KAPPA)`（`kernel/baseline.py:175`），
  但它只决定**锚点池的混合层级 L3/L2/L1**（借多少父层统计），
  **既不否决 cell 成立，也不把任何轨迹送人工复核**。
- **非单调性的机制：只确定了一半，剩下一半是公开未解问题。**
  实测 top-15 明细：5% 档 A 占 8 席（`graded` 0.9362→0.9065）、B 占 7 席（0.8767→0.8091）；
  20% 档 **A 占满 15 席**（`graded` 0.9733→0.8673），B 的最高 `graded` 已低于 A 的第 15 名。
  所以翻转是由 **A 自己的 `graded` 分布上移**造成的，不是 B 自己塌下去：
  A 的 cell 数从 5% 档的 **6 个**（488/2021/151/589/485/31）塌缩到 20% 档的 **2 个**（930/2268）。
  **★为什么污染变重反而让 A 的意图簇从 6 塌到 2，我没有解释，需要单独实验**（`LIFECYCLE.md` §4.3）。
  在查清之前，**不要**把「重污染更安全」当成可依赖的性质来设计任何东西。
- ~~**这就是 §6.3 要在进告警流之前摘掉 `foreign_ratio > 0` 的原因**：不是为了分数好看
  （分数本来就没事，见 F5 结论 1），是为了**保住值班那 5 个位置**。~~
  > **★已作废，不要再引用（2026-11-11，`platform/slimcap.py` 实测证伪，见 §6.5.2）。**
  > 「保住值班那 5 个位置」这个收益**只在 FULL 本体上存在**。SLIM 本体下 5% / 20% 污染的
  > `topk(15) precision` 都是 **1.0**，值班的位置本来就没被占 —— 没有东西需要保住。

### 6.2.2 ★删掉 `required_steps` 本身就能消掉这场告警风暴（实测，`platform/tierexp.py`）
上面 §6.2.1 的全部损害都源自 `unfulfilled`，而 `kernel/detect.py:279-280` 是
`declared_all = ontology.get("required_steps") or {}` / `unfulfilled = bool(declared_all) and ...`。
**键不存在 ⟹ `bool({})` 为假 ⟹ `unfulfilled` 对所有轨迹（含外来）恒为假 ⟹ tier 2 不再被霸占。**
这正是 `LIFECYCLE.md` §2.5 的 Tier-1 最小本体。实测（先由读码预言，后测量确认）：

| 指标 | 5% 声明版 | 5% **删除版** | 20% 声明版 | 20% **删除版** |
|---|---|---|---|---|
| 外来轨迹落 tier 2 | **199 / 200** | **6 / 200** | **766 / 800** | **31 / 800** |
| 外来轨迹 `alert_rate` | 0.995 | **0.030** | 0.9575 | **0.065** |
| overall `alert_rate` | 0.106 | **0.0512** | 0.2365 | **0.0530** |
| overall `fpr_pool` | 0.0512 | **0.00054** | 0.19113 | **0.00597**（32×） |
| `topk(15)` precision | **0.60** | **1.00** | 1.00 | 1.00 |
| A 侧 `f1_pool` | 0.88142 | **0.80745** | 0.84634 | **0.74300** |
| `n_pattern_clusters` | 4 | 4 | 4 | **10** |
| `novelty_rate` | 0.009 | 0.009 | 0.009 | **0.04625** |

- **收益**：0.80 门禁的破口消失（0.60 → 1.00），20% 档 overall `fpr` 降 32 倍。
- **代价**：A 侧 `f1_pool` −0.074（5%）/ −0.103（20%）。**这个代价不是污染造成的**：
  声明版下污染本身只让 A 的 f1 从 0.88931 掉到 0.88142（−0.008）。
  ⟹ 它是「**放弃 `unfulfilled` 通道**」的通用价格，**project 干不干净都要付**。
- ~~**⟹ 结论：§6.3 的 `foreign_ratio` 摘除仍然是必需的**，不能靠删字段替代 ——
  删字段是**花 0.074 F1 买保险**，摘除是**零成本**。两者解决的是同一个问题的不同侧面：
  删字段防的是「业务把 `required_steps` 填漏」，摘除防的是「外来范式混进 project」。~~
  > **★已作废，不要再引用（2026-11-11，`platform/slimcap.py` 实测证伪，见 §6.5.2 / §6.5.3）。**
  > 「删字段防 A、摘除防 B，两者不可互替」**是错的**：本节表格自己就写着
  > 5% 档 `topk(15)` **0.60 → 1.00**、20% 档 overall `fpr` **降 32 倍** —— 删字段**已经**把
  > 摘除要防的那个故障防掉了。我当时把「A 侧 f1 −0.074」误读成「摘除仍有独立价值」，
  > 但那 −0.074 是**放弃 `unfulfilled` 通道**的价格（本节上一条自己写的：干净 project 也要付），
  > **与摘除无关**。删字段之后，摘除的边际收益为零。
- **★20% 档的 `n_pattern_clusters` 4 → 10、`novelty_rate` 0.009 → 0.046（5 倍）
  是 `kernel/cluster.py:48-54` 那条「cap 是 binding constraint」警告的实测确认**：
  `n_declared_patterns=0` → `cluster.py:794` `n_dec = 0 or 8 = 8` → `kmax_pat = 8`。
  这原本被当成 `pattern_count` 字段（`LIFECYCLE.md` §2.4）要堵的洞。
  **★该字段已于 2026-11-11 删除（§7.6）**，~~但这个洞**没有因此重新打开**：
  外来范式流量正是 `cluster.py:48-54` 点名会触发碎裂的那类流量，而 §6.3 的
  `foreign_ratio` 摘除**恰好把它从聚类 cohort 里拿掉**（今天只从告警流里拿掉）。
  ⟹ **摘除与 cap 防的是同一个故障的同一侧**，摘除零成本，cap 有代价（§7.3 实测）。~~
  ~~**这使 C2 的优先级从「建议」上升为「删除 `pattern_count` 的前置条件」。**~~
  > **★已作废，不要再引用（2026-11-11，`platform/slimcap.py` 实测证伪；这是我自己当天写下的话，
  > 由我自己当天的实验推翻 —— 自证伪 #19）。** 推理链本身没错（外来流量确实会触发碎裂、
  > 摘除确实能把它从 cohort 里拿掉），**但结论错了**：堵这个洞**不需要摘除，钉 cap 就够**。
  > SLIM × cap 5 在 20% 污染下：`n_pattern_clusters` **10 → 4**、`novelty_rate` **0.04625 → 0.009**
  > （干净对照 0.008，不可区分）、A 侧 `fpr_pool` **0.00135 → 0.00034**（干净 0.00027，仅 1.26×）、
  > overall `fpr_pool` **0.00597 → 0.00027**（**恰好等于干净对照**，22×）。见 §6.5.3。
  > ⟹ **C2 从「删除 `pattern_count` 的前置条件」降级为「已作废」。**
  > 教训与 §7.3 同源：tierexp 的 slim 臂**一次改了两个变量**（`tierexp.py:113` 从本体推导 cap），
  > 所以它的「slim」结果里混进了 cap 8 的效应，而我把那份效应记在了污染头上。
  **注意 5% 档没有碎裂（4 → 4）** ⟹ 与 `LIFECYCLE.md` §2.4 的修正结论一致：**代价只在脏流量上显现。**

  > **★已作废，不要再引用（2026-11-11，`platform/capexp.py` 实测证伪）。**
  > 「代价只在脏流量上显现」是**只测了一个干净档（R1）就下的结论** —— tierexp/mixexp 的干净
  > 对照组就是 R1（`mixexp.py:176` `a = load("R1", ...)`）。补齐 8 个干净档后：**R2 `n_cells`
  > 9 → 21、`novelty_rate` 0.0083 → 0.1062（13 倍）、`ari_pattern` 0.9912 → 0.7908；R8 `n_cells`
  > 9 → 18、`ari_pattern` 0.9723 → 0.8550；R7 `novelty_rate` 0.008 → 0.041（5 倍）**。
  > **这与本文档 §2.4 在 2026-11-10 承认过的「只测 R1 是以偏概全」是同一个错误的第二次复发** ——
  > 上一次是"删声明无代价"，这一次是"代价只在脏流量"。完整数据见 §7.3。

### 6.3 处置（★2026-11-11 第三次修订：三条 → 一条 → **零条**）

**原三条（已作废，保留供追溯，不要再引用）：**

> ~~1. **照旧打分、照旧可见、不隐藏** —— 但**不进入告警流**，单独成一类发现：
>    **不是「异常」，是「走错门」（misrouted traffic）**。
>    理由：它们不是已注册 agent 的质量问题；以 ~255 条/天的量级告警，
>    会摧毁决策 7 的审计场景所依赖的那个通道。~~
> ~~2. **作为接入线索上报**：「本 project 有 X% 轨迹属于未注册范式 —— 拆一个 project，
>    还是注册第二个本体？」这是多租户平台的自然增长入口，且**由实测数字驱动**，不是拍脑袋提示。~~
> ~~3. **不设污染阈值、不做红绿灯**：既然分离器在 0 处完美分离，
>    直接排除 `foreign_ratio > 0` **严格优于**任何阈值方案。Run 头部只显示 X% 这个数字。~~

**逐条说明为什么作废（依据全部在 §6.5）：**

| 原条 | 状态 | 依据 |
|---|---|---|
| ① 不进告警流、单独成「misrouted」发现类 | **删除** | 「~255 条/天」是 FULL 本体的数；SLIM 下六臂 `topk(15) precision` **恒为 1.0**，没有需要保护的通道（§6.5.2） |
| ② 作为接入线索上报 | ~~保留，但降级~~ → **★第三次修订：也删除** | 用户判断：违反「1 project = 1 本体」是业务自己的接入错误，**平台不替他体检**（§6.5.7） |
| ③ 排除 `foreign_ratio > 0` | **删除** | 钉 cap 5 已经把 20% 污染吸收到与干净对照不可区分（§6.5.3），排除的边际收益为零 |

**★现行处置：零条。** 平台对租户内噪声**不做任何事** ——
所有轨迹一律同等打分、同等进告警流、不分桶、不标记、不排除、不度量、不告知。
噪声治理**只剩一个动作，而且它不是针对噪声设计的**：cap 钉为 L2 常量
`PATTERN_CAP_NDEC_DEFAULT = 3`（→ cap 5，§7.6）。它对干净与脏流量一视同仁，
顺带把 20% 污染吸收掉了（§6.5.3）。

**理由**（三条，按强度排序）：
1. **运行期排除无收益** —— 六臂 `topk(15) precision` 恒为 1.0（§6.5.2）。
2. **告知也无收益** —— 用户判断：契约违反的后果属于业务的接入错误，
   平台**既不代劳也不体检**；把「你违约了」写进预检报告，只是把一个
   **业务方自己就能看见的现象**（他的 project 里混着别的 agent）包装成平台功能。
3. **删掉它反而减少一个漂移耦合** —— 原 §6.1 自己记录过：词表 `V` 会随业务演进漂移，
   **每次 R2 之后必须重算 `V`**，否则业务的新范式会被判成「外来」。
   删掉判据 ⟹ **这个耦合一并消失**，R2 少一件事要做。

### 6.4 前端影响（★第三次修订：**净增量为零**）
- **删掉**：范式扫描向导、多本体自动分桶 UI、cohort 里的手写 exclude 条件、
  ~~一个「走错门」发现类别的列表页~~、~~Run 头部的「未注册范式 X%」计数~~、
  ~~B1 预检报告 / 租户详情页里的 `foreign_ratio` 建议数字~~
  （**★2026-11-11 第三次修订：连预检里的那一个数也删掉**，依据 §6.5.7）。
- **`F4` 告警工作台由四栏改为三栏**（`MODULES.md` F4 已同步）：
  ① 告警 ② 异常但未告警 ③ 弃权（novelty）。
- **★本章对前端的净增量现在是零**：不加栏、不加页、不加计数、不加徽标。
  这是三轮修订的最终形态 —— 一个**不产生任何 UI 的机制**等于没有机制。
- **不变**：M0 cohort 圈定、M1 本体注册（现在是 project ↔ 本体 1:1 的绑定页）、
  M3 聚类结果、M4 告警工作台、M5 单轨迹下钻、M6 校准回流、M8 门槛自检。

### 6.5 ★★2026-11-11 第二次修订的实测依据：`platform/slimcap.py`

**触发**：用户质疑「一个 project 对应一个本体、一个本体就是一个 agent，不会有别的 agent 报进来；
别的 agent 报进来属于业务自己用错了，不该我们处理」——**我实测后确认用户是对的，
而且结论比「不该处理」更强：是「处理了也没有收益，因为要防的故障已经不存在了」。**

#### 6.5.1 §6.2 那张全表测的是一个**已经不发布的本体**（混淆变量的来源）

`platform/tierexp.py:113` 把 cap **从本体推导出来**：

```python
n_declared_patterns = len(ont.get("required_steps") or {})
# FULL（声明 required_steps）→ len = 3 → cap 5
# SLIM（删除 required_steps）→ len = 0 → cap 8    ← cluster.py:794 `n_dec = 0 or 8`
```

⟹ **tierexp 的「slim」臂一次改了两个变量**（删声明 + cap 5→8）。
而 `required_steps` 已在 §3.2 从租户契约删除，**生产真正跑的组合是 SLIM × cap 5 ——
tierexp 从来没测过它**。`platform/slimcap.py` 补上了这一格：

- 本体固定在 `SLIM`（= `TX.SLIM`，ontA 去掉 `required_steps`，即真正的 Tier-1 最小租户本体）；
- 只扫 **cap ∈ {8, 5} × 污染 ∈ {0%, 5%, 20%}**，6 臂，565 s；
- cohort 与 mixexp / tierexp **逐字节相同**（复用 `mixexp.build()`，`SEED=20261109`）；
- 复用 `tierexp.pool_metrics` / `_tier_hist`，**臂体重写**。
  ★为什么不能「给 SLIM 注入一个假 `required_steps` 来伪造 cap」：那会重新打开 `unfulfilled` 通道，
  比较立即失去意义。这是本实验唯一的设计难点。
- 全程只在内存里跑，**不往 `data/` `reports/` 写任何东西**，`code_hash` 不变。

#### 6.5.2 结论 1：★告警风暴这个失效模式**已经不存在了**

| 臂 | `n_pat` | `n_cells` | `novelty_rate` | **`topk(15)` prec** | `topk` A 占比 | overall `fpr_pool` | overall `f1_pool` | overall `alert_rate` |
|---|---|---|---|---|---|---|---|---|
| `slim-00pct-cap8` | 6 | 8 | **0.08025** | **1.0** | 1.0 | 0.00029 | 0.82581 | 0.05246 |
| `slim-00pct-cap5` | 5 | 8 | **0.008** | **1.0** | 1.0 | 0.00027 | 0.82424 | 0.05166 |
| `slim-05pct-cap8` | 4 | 7 | 0.009 | **1.0** | 0.7333 | 0.00054 | 0.80885 | 0.05121 |
| `slim-05pct-cap5` | 4 | 7 | 0.009 | **1.0** | 0.7333 | 0.00054 | 0.80885 | 0.05121 |
| `slim-20pct-cap8` | 10 | 10 | 0.04625 | **1.0** | 0.8667 | 0.00597 | 0.72112 | 0.05295 |
| `slim-20pct-cap5` | 4 | 4 | **0.009** | **1.0** | 0.8667 | **0.00027** | **0.74297** | 0.04692 |

**六臂全部 `topk(15) precision = 1.0`，且 `topk_tiers` 全部只有 `[2]`。**
§6.2 那个「5% 档 0.60、跌破 0.80 门禁」的数出自 **FULL 本体**
（`platform/tierexp-results.json`：`full-05pct` = **0.6** vs `slim-05pct` = **1.0**）。
机制 §6.2.1 已写清：外来轨迹对**已声明**的任何 pattern 都不成立 → `unfulfilled`
（`detect.py:279-280`）→ `hard`（`:388`）→ 无条件 tier 2（`:631`）→ 霸占 top-K。
**声明删了，触发条件就没了。**

⟹ **B4 的运行期 misrouted 标记、B7 的独立通道、F4 的第三栏、待决 C2 的告警流排除，
全部失去实测依据。**

> ★注意 5% 档 cap8 与 cap5 **逐格全等**（连 `n_pattern_clusters = 4` 都一样）：
> 轻污染下共识聚类收敛到同一个划分，cap 根本不起作用。所以「轻污染最危险」这个说法
> 在 SLIM 上**连发生的场所都没有**。

#### 6.5.3 结论 2：★把 cap 钉在 5，**20% 污染被完全吸收**

| 20% 污染 | cap 8 | **cap 5** | 干净对照（0% × cap5） | cap5 vs 干净 |
|---|---|---|---|---|
| `n_pattern_clusters` | 10 | **4** | 5 | — |
| `novelty_rate` | 0.04625 | **0.009** | 0.008 | **不可区分** |
| overall `fpr_pool` | 0.00597 | **0.00027** | 0.00027 | **恰好相等（22×）** |
| A 侧 `fpr_pool` | 0.00135 | **0.00034** | 0.00027 | **1.26×** |
| overall `f1_pool` | 0.72112 | **0.74297** | 0.82424 | −0.081 |
| B 侧 `fpr_pool` | 0.02332 | **0.0** | — | — |
| B 侧 tier 直方 | `{0:748, 1:21, 2:31}` | **`{0:767, 2:33}`** | — | — |

§7.6 把 cap 钉成 L2 常量 `PATTERN_CAP_NDEC_DEFAULT = 3`（→ cap 5）这个决定，
**顺手就把噪声问题解决了** —— 而它当初是为了另一个目的（删 `pattern_count` 字段）做的。
**「零运行期排除」不是妥协，是因为已经没有什么需要排除。**

**B 侧在 cap 5 下的告警全是真异常**：`B fpr_pool = 0.0`，33/800 落 tier 2，且按 B 自己的
标签全部 `y = True`。⟹ **外来轨迹被标出来是正确行为，不是风暴。**

#### 6.5.4 结论 3（★意外收获）：cap 8 在**干净**的 SLIM 流量上就把弃权率抬高 10 倍

`slim-00pct`：**cap 8 `novelty_rate` = 0.08025（321/4000）vs cap 5 = 0.008（32/4000）**。
而 `capexp`（**FULL** 本体）上同一个对比只有 **0.01375 → 0.014**（几乎无差）。

⟹ **cap 的伤害在我们真正发布的那个本体上，比在基准本体上严重一个数量级。**
这是 §7.6「cap 降为 L2 常量 3」的**第七条理由，而且是最强的一条**：
它不是「污染时才要付的代价」，是**干净流量也要付**。已回填 §7.6。

（`n_pattern_clusters` 6 → 5、`n_cells` 8 → 8、`cell_size_min` 8 → 8、
`n_cells_below_kappa` 2 → 2 全部不变 ⟹ 这个弃权率差异**不是**切分粒度造成的，
是 8 次 bagging 重采样在 cap 8 下**可复现性变差**造成的。）

#### 6.5.5 结论 4（★诚实残留，必须记）：**运营输出没事，分析输出错了**

| 20% 污染 | cap 8 | **cap 5** |
|---|---|---|
| `n_cells` | 10 | **4** |
| `cell_size_min` | 8 | **349** |
| `cell_size_max` | 1506 | **2268** |
| A 侧 `f1_pool` | 0.74300 | **0.76768** |
| A 侧 `f1_pool` vs 0%×cap5（0.80473） | −0.062 | **−0.037** |
| A 侧 `novelty_rate` | 0.04906 | **0.00063** |

外来流量把 A 的 cell 从 8 个（干净）压到 **4 个**、最小 cell 从 8 条涨到 **349 条**
⟹ **合法工作流被合并了**。这正是 §7.4 的**欠切分方向**，也是 `LIFECYCLE.md` §4.3
「污染变重为什么反而让合法簇塌缩」的**再现**（slimcap 复现了它，**仍然没有解释**）。

**⟹ 必须把两类输出分开说，这是本节最重要的一个区分：**

| 输出 | 面向 | 20% 污染 × cap5 下的状态 |
|---|---|---|
| **运营输出**：告警 / top-K / 分数 / `fpr` | 值班 | **不受影响**，与干净对照几乎逐格相同（`fpr` 0.00027 = 干净值） |
| **分析输出**：「这个租户有几类任务」、cell 划分 | F3 聚类结果页 | **是错的**（cell 8 → 4，合法工作流被合并） |

~~**F3 要把分类学摆给租户看** ⟹ 所以**有理由告诉他**「你的 project 里有 X% 未注册范式，
它正在把你的任务分类压扁」；但**没有理由替他排除任何东西**。
这就是 §6.5.6 保留那一个预检数字、且只保留那一个数字的全部理由。~~

> **★上段已作废（2026-11-11 第三次修订，见 §6.5.7）。** 我曾以「分类学会被压扁、
> 而 F3 要把它摆给人看」为由推荐保留那一个预检数字。**用户否决了，而且否决得对**：
> 这个残留危害**不需要 `foreign_ratio` 也能被发现** —— 它的症状（cell 被合并）
> 正是 M2 批次里**已经排期的 R 项**要检测的东西（cell 内条件分布双峰检验，§8.1）。
> ⟹ **删掉 `foreign_ratio` 只损失了「归因」，没有损失「发现」**：
> R 会说「这个 cell 是双峰的、被欠切分了」，只是不会说「因为你有 X% 未注册范式」。
> 而**归因本来就是业务方自己的事** —— 他知道他往这个 project 里报了什么。
> **代价如实记录**：在 M2 的 R 落地之前，这个残留危害**无人检测**（详见 §6.5.7 的残留风险表）。

#### 6.5.6 处置总表（★第三次修订版，取代 §6.3 的三条）

| 项 | 原设计 | v2（第二次修订） | **v3（现行）** | 依据 |
|---|---|---|---|---|
| 运行期 misrouted 桶（B4 标记 / B7 独立通道 / F4 第三栏） | 有 | 删除 | **删除** | §6.5.2 |
| 告警流排除 `foreign_ratio > 0`（待决 **C2**） | 「删除 `pattern_count` 的前置条件」 | 已作废 | **已作废** | §6.5.3 |
| `foreign_ratio` 作为 B1 预检数字 | 运行期判据 | 降为建议数字 | **★删除** | §6.5.7 |
| §6.1 的定义 + A=0.0 / B=1.0 分离度实测 | 现行机制 | 保留 | **降为存档**（数学上仍为真，平台不再计算） | §6.5.7 |
| L2 观测 `name` 词表扫描（`MODULES.md` B1） | 为噪声判据服务 | 保留 | **保留，但改挂到预检第 2 项** | 它有**独立**理由：检查 `action` 词表爆炸（`LIFECYCLE.md` §1.2）。**不再是「`foreign_ratio` 的 `V`」** |
| **弃权桶（novelty）** | 一等公民 | 完全不动 | **完全不动** | 它与本议题无关：量的是租户**自己**流量跨 8 次 bagging 的可复现性（`cluster.py:862`），不是归属 |
| **适配度预检项数** | 9 项 | 9 项 | **8 项** | `foreign_ratio` 行已从 `LIFECYCLE.md` §1.2 删除；全仓 11 处「9 项」引用已同步 |

#### 6.5.7 ★第三次修订：用户决定连预检数字也删掉（2026-11-11）

**用户原话**：「`foreign_ratio` 既然没用就也删掉」。

**我的推荐被否决了，而且否决的理由比我推荐时给的理由更硬。** 我推荐保留时说的是
「F3 要把分类学摆给人看，失真的分类学会被当成结论使用」。这个推理有一个我没检查的前提：
**「只有 `foreign_ratio` 能发现这个失真」——它是假的。**

| 能力 | `foreign_ratio` | M2 批次已排期的 **R 项**（cell 内双峰检验，§8.1） |
|---|---|---|
| **发现**「cell 被合并了 / 分类学失真」 | ✗ 它根本不直接量这个，只是**间接相关** | **✓ 直接量这个**（cell 内条件分布双峰 ⟹ 欠切分） |
| **归因**「因为你有 X% 未注册范式」 | ✓ | ✗ |
| 需要业务方配合 | 否 | 否 |
| 需要额外扫描 / 额外 API | 需要词表 `V`（与预检第 2 项共用一趟） | 零 |
| 现有基准能否验证 | 能（A=0.0 / B=1.0） | **不能**（§8.1：基准里同 intent 的 pattern 本就不双峰） |

⟹ **删掉 `foreign_ratio` 只损失「归因」，没有损失「发现」**；而**归因本来就是业务方自己的事**
（他知道他往这个 project 里报了什么）。用一个平台功能去告诉业务方一件他自己造成的事，
**这才是真正的过度设计** —— 用户的判断与我上一轮的推荐相反，且正确。

**顺带消掉一个漂移耦合**：原 §6.1 自己记录过「`V` 会随业务演进漂移 ⟹ 每次 R2 之后必须重算 `V`，
否则业务的新范式会被判成『外来』」。删掉判据 ⟹ **这个耦合一并消失**，R2 少一件事要做。

**★残留风险（如实记录，不因为结论顺眼就藏）**：

| 风险 | 严重度 | 何时消失 |
|---|---|---|
| ~~在 M2 的 **R 项**落地之前，「外来范式压扁任务分类学」这件事**无人检测**（`n_cells` 8 → 4 这类塌缩不会触发任何告警）~~ | ~~**中**~~ **★已证伪（§6.5.8）**：R1 冻结结构下外来流量 **100% 进弃权桶**（`nov_B = 1.0000`，`B_absorbed = 0/1333`），`n_cells` 六臂恒 **8**、`cell_size_min/max` 恒 **29/630**。**塌缩压根不发生**，所以「无人检测」无从谈起 | — |
| ~~F3 页面上的 cell 数在脏流量下**看起来正常**（4 个干净的簇），值班无从察觉少了 4 个~~ | ~~**中**~~ **★已证伪（§6.5.8）**：cell 数看起来正常**是因为它确实正常**。而且「静默」这个前提也是假的 —— 弃权桶是 F3 的一等公民，20% 污染会显示为 `novelty_rate = 0.2088`，极其显眼 | — |
| 接入文档里的「1 project = 1 本体」契约**没有自动检查** | **低**。契约违反由业务方自己承担后果，这是决策 5 的原意 | 不消失（**设计如此**） |
| **★新增（§6.5.8 实测）**：污染率越过 **~24.2%** 时 `novelty_rate > 0.25` → **R2 触发** → 在脏流量上从零重聚类 → **这才是 `n_cells` 8 → 4 真正发生的时刻** | **中**。但**不是静默的**：每次 R2 必产 lineage，会明确报「合并」（`LIFECYCLE.md` §3.2-a） | 无需处置（已被 lineage 覆盖） |
| **★新增（§6.5.8 实测，load-bearing）**：**内核今天不支持 R1 冻结**。`bench/runner.py:210` 永远从头调 `cluster_views`，`kernel/` 里没有 `structure_version`。若 B3/B4 图省事每天直接重跑，**每一天都是一次 R2**，塌缩就会每天发生一次 | **高**（但纯工程，非算法） | **M1**：B3 持久化冻结状态 + B4 提供「只贴标签」路径。验收判据见 §6.5.8 结论 5 |

~~**⟹ 新增一条待决（已登记 §8 待决清单 T 项）**：把上面第 2 行的缓解
（F3 显示 `cell_size_min`/`max` 跨 run 趋势）**排进 F3 的 M0 出口验收** ——
它零成本、不依赖 M2，且是 R 项落地前唯一的护栏。~~
> **★T 项已否决（2026-11-11，`platform/freezeexp.py` 实测，见 §6.5.8）。**
> 它在两个 regime 里都没用：悬崖以下六臂 `n_cells` 恒 8、`cell_size_min/max` 恒 29/630
> ⟹ **趋势线是一条恒定的平线，不可能跳变**；悬崖以上 lineage 已经报「合并」了。
> 另外我上一轮说「这两个数已经在聚类制品里」也不准确：`n_cells` 在 `metrics.json`，
> 但 `cell_size_min/max` **哪儿都没存**，只存在于 `capexp.py:141` / `slimcap.py:122`
> 两个实验脚本里（真正的零成本路径是 `GROUP BY cell`，因为每条 score 记录都带 `cell`）。

#### 6.5.8 ★★第三次修订的实测收尾：`platform/freezeexp.py`（残留风险表被证伪，T 项否决）

§6.5.7 的残留风险表建立在**一个我没测过的模型**上：「外来轨迹会被吸进干净 cell、
把分类学压扁、而且没人发现」。**这个模型是错的，三行里两行作废，并新增两行。**

**为什么必须做新实验、不能沿用 slimcap**：slimcap 测的是**从零在脏流量上聚类**（= R2 语义）。
生产不是这样跑的 —— 生产在 R2 冻结结构，之后每天 R1 **只给新轨迹贴标签、只刷基线**
（`LIFECYCLE.md` §3.1「R1 … cell 定义不变」）。**两个设定给出完全相反的答案。**

**★保真度问题与处理方式（本实验唯一的方法论难点）**
**内核没有 R1 的「只贴标签」路径** —— `bench/runner.py:210` 永远调 `cluster_views` 从头聚类，
`kernel/` 里根本没有 `structure_version`。R1 是**有文档、无代码**的平台层工作（B3/B4）。
所以本实验只能**复现文档语义**；而复现只有在被证明忠实之后才可读：

- **冻结状态是从内核抓的，不是重算的**：`sys.settrace` 在 `cluster_views` 的 return 事件上
  快照帧局部变量（`cents_i` / `med_p` / `single_i,p` / `memcons_i,p` / `sigma2` / `geo_cut` /
  `_sig_ctx` / `cl` / `pl` / `cent_list` / `threshold`）。**聚类本身没有任何一行在这里重算。**
  代价可接受：`EVAL_M = 400` 把重的共识计算钉在 400 点上、与 n 无关（一次约 331 s，
  慢在 settrace 拦截每个嵌套 call 事件；状态用 **pickle** 缓存，加档重跑只需几秒 ——
  ★不能用 JSON：状态里有 int 键字典、set、tuple，JSON 会把 int 键变成字符串，
  然后撞进 `"i%dxp%d" % (ci, cp)` 直接抛异常）。
- `frozen_assign()` 逐字复现 `cluster.py:852-875`。
- **强制自检**：把它跑在内核刚聚过的那批 features 上，必须**逐条逐键**复现内核自己的
  `assigns`；不通过就 `raise`、不写结果。**实测：2000 条 × 10 键全等，PASS。**
- **hold-out 无泄漏**：`mixexp.build(0.0)` 的 4000 条干净 A 按 `SEED=20261109` 确定性对半切，
  2000 条学结构、2000 条当流（两者 trace_id 交集断言为空）；B 取 R8（3000 条可用），
  沿用 mixexp 的 `_src` / `session_id="x8-"` 改标，A、B 会话天然不相交。
- `FEAT.annotate_sessions` 对 learn 集与每个 stream **分别**跑（R1 是按窗口到达贴标签，
  会话不跨边界）。

**实测结果（6 臂；冻结量 `geo_cut = 414.30943`、`sigma2 = 0.0101801`、`flag_rate = 0.005`、
学结构时 `n_cells = 8`、`novelty_rate = 0.013`）**

| 臂 | 污染 | k_B | n | **`nov_all`** | `nov_A` | **`nov_B`** | **R2 触发** | **B 被吸收** | `n_cells` | `cell_size_min` | `cell_size_max` |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `clean-holdout` | 0% | 0 | 2000 | 0.0110 | 0.0110 | — | False | — | **8** | **29** | **630** |
| `poll-05pct` | 5% | 105 | 2105 | 0.0603 | **0.0110** | **1.0000** | False | **0 / 105** | **8** | **29** | **630** |
| `poll-20pct` | 20% | 500 | 2500 | 0.2088 | **0.0110** | **1.0000** | False | **0 / 500** | **8** | **29** | **630** |
| `poll-25pct` | 25% | 667 | 2667 | **0.2583** | **0.0110** | **1.0000** | **True** | **0 / 667** | **8** | **29** | **630** |
| `poll-30pct` | 30% | 857 | 2857 | 0.3077 | **0.0110** | **1.0000** | **True** | **0 / 857** | **8** | **29** | **630** |
| `poll-40pct` | 40% | 1333 | 3333 | 0.4065 | **0.0110** | **1.0000** | **True** | **0 / 1333** | **8** | **29** | **630** |

**结论 1 · ★外来流量被 100% 隔离进弃权桶，分类学根本没有被压扁。**
`nov_B = 1.0000` 六臂全等、`B_absorbed = 0`；`n_cells` / `cell_size_min` / `cell_size_max`
**六臂逐格全等**（8 / 29 / 630）—— 因为 B 一条都没进 cell。
`nov_A = 0.0110` 也六臂逐格全等 ⟹ **干净流量的贴标签完全不受扰动**，
基线污染为零（`worst_p50_shift = None`，`baseline_contamination` 空）。
**⟹ §6.5.7 残留风险表第 1、2 行作废：不存在「无人检测的塌缩」，因为不存在塌缩。**
slimcap 的 `n_cells` 8 → 4 是 **R2（从零重聚类）** 的产物，不是 R1 的。

**结论 2 · ★机制与我的预测相反（自证伪 #20）。**
我在 `freezeexp.py` 的 docstring 里预言：`geo(x) = (d²_2nd − d²_own)/(2σ²)`
在「深入自己的簇」时无界增长，所以外来轨迹离所有质心都远 ⟹ geo 很大 ⟹ **自信地被吸收**。
**实测恰好相反**：

| | p10 | p50 | p90 | `frac_below_geo_cut` |
|---|---|---|---|---|
| `geo_A`（六臂全等） | **534.55** | **644.20** | **744.63** | 0.0045 |
| `geo_B`（20% 档） | 20.07 | **100.95** | **192.46** | **1.0000** |

B 的中位 margin 比 A **低 6.4 倍**，且 **A 的 p10（534.55）远高于 B 的 p90（192.46）⟹ 零重叠**，
冻结的 `geo_cut = 414.31` **正好落在这条缝里**。
**我错在把「离质心远」当成「margin 大」**：σ² = 0.010180 极小，margin 由外来点相对
**干净质心构型的角度歧义度**主导，不由距离主导。远而方向明确 ⟹ 高 margin；
远而落在两个质心之间 ⟹ 低 margin。**R8 相对 R1 是后者。**

**结论 3 · ★冻结把 `geo_cut` 从「分位数」变成了「绝对边界」—— 这才是它有效的真正原因。**
从零重聚类时 `geo_cut` 是当前池 `flag_rate` 分位数（`cluster.py:843-850`）——
**率匹配、自归一**：无论灌进多少外来流量，它最多只能标记 `flag_rate`（= 0.005）的比例，
所以 slimcap 里 B 会自己成簇而不是弃权。**冻结之后它是干净时代定下的绝对阈值**
⟹ 外来流量的 margin 全在它之下 ⟹ **全部弃权**。
**同一个量，在 R1 与 R2 两种语义下行为完全相反。这是本轮最值钱的机制发现。**

**结论 4 · ★真正的风险不是「静默塌缩」，是一道 ~24.2% 的悬崖。**
`nov_all` 有闭式：`(k + 0.011 × 2000) / (2000 + k)`（六臂逐格吻合：k=105→0.0603、
500→0.2088、667→0.2583、857→0.3077、1333→0.4065）。
令它 = 0.25（`novelty_rate` 门禁上界 = R2 触发带上界，`LIFECYCLE.md` §3.3）
⟹ **k = 637 ⟹ 污染率 24.2%**。

- **悬崖以下**：完美隔离、良性，而且**可见** —— 弃权桶是 F3 的一等公民
  （`MODULES.md` F3，标 `novelty_rate` 与 `coverage`），20% 无法归类是极其显眼的信号。
  **⟹ 「静默」这个前提是假的：可见性早就有了，既不需要 `foreign_ratio`，也不需要 T。**
- **悬崖以上**：`novelty_rate > 0.25` → **R2 触发** → 在脏流量上从零重聚类 →
  **这才是 slimcap 的 `n_cells` 8 → 4 真正发生的时刻**。而每次 R2 都**必产 lineage**
  （`LIFECYCLE.md` §3.2-a：lineage 是「R2 的三个必须处理的后果」之一），会明确报「合并」。
  **⟹ 塌缩若发生，一定被 lineage 报告，不是静默的。**

**⟹ T 项在两个 regime 里都用不上**：悬崖以下没有变化可趋势化（六臂 `n_cells` 恒 8、
`cell_size_*` 恒 29/630 ⟹ **趋势线是一条恒定平线**）；悬崖以上 lineage 已经报了。**T 否决。**

**★而且我为 T 预注册的判据本身也是错的（自证伪 #21）。** 我提 T 时写的规则是
「若 `novelty_rate` 越过 0.25 ⟹ lineage 兜得住 ⟹ 选 A；若不越过 ⟹ 静默失真成立 ⟹ 选 B」。
实测 20% 档**不越过**（0.2088），按该规则应选 B —— 但同一批数据显示 20% 档
**根本没有失真**（cells 恒 8）。规则后半句隐含了「失真会随时间累积」这个**错误模型**：
**结构冻结时失真不累积，它压根不发生**。规则的两个分支都不成立 ⟹ **规则无效**，
正确答案（A）不在它覆盖的范围里。这与 `foreign_ratio`（#19）是**同一类错误**：
先写下结论、再去找支撑它的测量，而没有先检查结论所依赖的模型。

**结论 5 · ★★新增一条 load-bearing 工程要求（这才是本实验真正的产出，待决 U 项）**
上面全部良性结论**都以「R1 真的冻结结构」为前提**，而**内核今天不支持冻结**。
**⟹ 如果 B3/B4 图省事每天直接重跑 `cluster_views`，那每一天都是一次 R2**：
slimcap 的 `n_cells` 8 → 4 会每天发生一次，lineage 每天报一堆「合并」，
趋势图跨版本不可比、校准每天作废。**「R1 必须冻结结构」因此从文档措辞升级为强制实现要求**：

- **B3** 必须持久化并复用冻结状态：`cents_i` / `med_p` / `sigma2` / `geo_cut` /
  `single_i,p` / `memcons_i,p` / `_sig_ctx` / `cl` / `pl` / `cent_list` / `threshold`
  （即 `structure_version` 的实际内容物）。
- **B4** 必须提供「只贴标签」的执行路径，不得在 R1 里调 `cluster_views`。
- **验收判据（可直接抄进 M1 出口验收）**：把 `platform/freezeexp.py` 的自检搬过去 ——
  冻结贴标签在**学结构那批数据上重放**，必须**逐条逐键**复现内核 `cluster_views` 的输出
  （本实验实测 2000 条 × 10 键 PASS）。`frozen_assign()` 就是这条路径的参考实现。

**结论 6 · 顺带为两个既有决定补上了新的实测背书**
- **§6.5.6「弃权桶完全不动」是对的，而且比原本以为的更重要**：100% 的隔离工作
  是弃权桶做的。删掉 `foreign_ratio` **零代价**，因为弃权桶已经完美分离外来流量
  （geo 零重叠、`nov_B = 1.0`）。
- **用户最初的判断被实测支持**：「别的 agent 报进来是业务自己用错了，不该我们处理」——
  **平台通过什么都不做，已经正确处理了它**：外来流量自行进入一个租户看得见的桶。

---

## 7. ★聚类算法：方法论文档与已交付内核的分歧记录（答辩必问）

**分歧是真实存在的，而且此前 `platform/` 四份文档里一个字都没记。本节补上。**
触发：用户提问「为什么需要业务确认 `pattern_count`，我们用 HDBSCAN 相较于 k-means、GMM
的优点不就是不需要预设簇数吗」——**这个前提对方法论文档是对的，对已交付内核是错的。**

### 7.1 文档说什么 vs 内核做什么

| | 《方法论设计》文档 | 已交付内核（`kernel/cluster.py`） |
|---|---|---|
| 意图视图降维 | §5.2.3：**UMAP 降到 5-15 维**（原文第 726 行：「直接在 1024 维余弦空间上跑 HDBSCAN 效果差（维度灾难 + 密度定义失真）」） | **无降维**，直接在原始句向量上算欧氏距离 |
| 意图视图聚类 | §5.2.4：**HDBSCAN**，并给了「选 HDBSCAN 而非 K-Means / GMM 的理由」对照表（第 742-748 行：需预设簇数 是/是/**否**） | **k-means++ 播种的 Lloyd 算法**（`cluster.py:217`），k 在 `range(2, kmax+1)` 上扫描（`:762`），由 k-neutral silhouette 选 |
| 执行视图向量化 | §5.3 路线 A：span_key + 1/2/3-gram **sublinear TF-IDF** + L2 + cosine | **2026-11-26 起与文档一致**（E3，§7.8）：`pattern_tokens` + `fit_pattern_vectorizer`；此前为 1/2-gram 集合编辑距离——一条当时**没被记录**的分歧，现已对齐 |
| 执行视图聚类 | §5.2.5 路线 A：n-gram TF-IDF + **层次聚类** | **average-linkage UPGMA**（`cluster.py:511`）—— **与文档一致** |
| 融合 | §5.4：**共识聚类**（co-association 矩阵 → 再聚类） | **一致**（`cluster.py:772 _consensus`），8 次 bagged run |
| 噪声 / 弃权 | HDBSCAN 原生 `label=-1` | novelty 缓冲区（`cluster.py:862`），判据是**共识边际**，不是密度 |

**根本原因是硬约束**：内核是**纯 stdlib Python** —— 全部 import 只有
`math` `random` `json` `re` `bisect`（实测 `rg "^(import|from) " kernel`），
装不了 `hdbscan` / `umap-learn` / `sklearn` / `numpy`。**UMAP 与 HDBSCAN 都不可用。**

**这个分歧早就被登记过，但只记在一个不起眼的地方**：`bench/contract.py:59-63` 把它列为
**SUBSTITUTION** —— 文档契约里的 `cluster_strength`（HDBSCAN 的成员强度）
「has no analogue in a consensus-partition clustering」，改用 bagged co-association 边际替代。

**辩护要点**：文档自己在 §5.4（第 893 行）就论证了**承重的是共识层，不是 base learner**：
「T4 拿不到多数票就单独成簇…**这就是"证据不足就不合并"的保守策略，也是它比单次 HDBSCAN
稳健的根本原因**」。⟹ base learner 换成 k-means + UPGMA 之后，共识层的语义
（`cons = (a-b)/max(a,b)`、票数下限、弃权缓冲区）**一字未改**。

### 7.2 ★「不需要预设簇数」这个优点我们保留了 —— `pattern_count` 不是 k

**`pattern_count` 喂的是 k 的上限，不是 k 本身。**

- 意图视图：k 在 `range(2, kmax+1)` 上**逐个试**，用 k-neutral silhouette 选（`cluster.py:762-766`）。
- 执行视图：切高在 `HEIGHT_GRID`（0.05~0.85 共 17 档）上**逐个试**，同一个统计量选
  （`select_cut_height`，`cluster.py:440`）。
- 最终模型阶次 = **8 次 bagged run 的 k 中位数**，共识树在**恰好实现该 k** 的高度上切。
  `cluster.py:13-15` docstring 原文：「the model order is the **median k over the runs** …
  so `consensus_threshold` does **NOT** decide how many task classes exist」。

`pattern_count` 只出现在**一个地方**：

```python
n_dec    = n_declared_patterns or K_MAX_PATTERN_ABS                        # cluster.py:794
kmax_pat = max(2, min(K_MAX_PATTERN_ABS, n_dec + K_MAX_PATTERN_HEADROOM))   # :795, headroom = 2
```

⟹ 它是**单边正则**：「最多找 n+2 种模式」。数据里真的更少，silhouette 自然会选更少。

### 7.3 ★那为什么这个上限需要业务先验？因为 cap 是 binding constraint（代码原文 + 实测）

`cluster.py:48-54` 的注释是**这个字段存在的全部理由**：
> 「the cut-selection statistic is **monotone toward finer partitions** once its k-bias is removed
> (see `silhouette_dm`), which **makes the cap the binding constraint** — leaving it at a loose
> global 8 let the heavily corrupted and foreign-ontology regimes **shatter 3 declared workflows
> into 9-12 clusters**.」

**实测确认（脏流量侧）**（`platform/tierexp.py`，20% 污染档，`n_declared_patterns=0` → cap 落到 8）：
`n_pattern_clusters` **4 → 10**、`novelty_rate` **0.009 → 0.046（5 倍）**。

**★2026-11-11 补齐干净流量侧：原文「干净流量上这个字段确实可有可无」已作废。**
`platform/capexp.py` 跑完 8 个干净档 × {cap 5, cap 8}（16 arm，1587 s），
保真核对 **8/8 与已发表 `reports/<rid>/metrics.json` 逐字吻合**（`platform/capreport.py` 表 1）：

| 干净档 | `n_pattern_clusters` 5→8 | `n_cells` 5→8 | `novelty_rate` 5→8 | `ari_pattern` 5→8 | `f1_pool` 5→8 |
|---|---|---|---|---|---|
| R1 | 5→6 | 6→8 | 0.0138→0.0140 | 0.9976→**0.9418** | 0.8279→0.8279 |
| **R2** | 3→**8** | 9→**21** | 0.0083→**0.1062（13×）** | 0.9912→**0.7908** | 0.8625→**0.8171** |
| **R3** | 4→6 | 10→12 | 0.2867→**0.3370（破门）** | 0.9866→0.8889 | 0.6827→0.6553 |
| R4 | 4→8 | 13→14 | 0.1492→0.1600 | 0.9879→0.9381 | 0.7303→**0.6861** |
| R5 | 5→6 | 10→12 | 0.0070→0.0077 | 0.9804→0.9276 | 0.8123→**0.8161** |
| R6 | 5→5 | 6→6 | 0.0150→0.0150 | 0.9949→0.9949 | 0.7677→0.7677 |
| R7 | 5→7 | 8→10 | 0.0080→**0.0408（5×）** | 0.9891→0.9850 | 0.8407→**0.7985** |
| **R8** | 3→**7** | 9→**18** | 0.0233→**0.0933（4×）** | 0.9723→**0.8550** | 0.8281→**0.7880** |

⟹ **cap 8 在干净流量上并不免费**：`f1_pool` **6 降 / 2 平 / 1 升**（均值 0.7940 → 0.7696），
`n_cells` 均值 **8.9 → 12.6（+42%）**，R2/R8 分别有 **5 / 7 个 cell 跌破 `KAPPA=30`**
并把基线等级从 `{L3:9}` 拉低到 `{L2:5,L3:16}` / `{L2:7,L3:11}`，
**并硬破 1 个门禁**（R3 `novelty_rate` 0.337 > 上限 0.30）。
**唯一完全不受影响的指标是 `topk15_precision`**（见 §7.4）—— 这恰恰是运维唯一会看的那个数。

**★但「干净档不受影响」和「只有脏流量会碎」都已作废**；正确的表述是：
**cap 是一个真实的双向张力，两侧各自损害不同的指标**（§7.4 的完整曲线）。

### 7.4 ★★「过切分便宜、欠切分不可恢复」—— 这条注释被实测修正了（2026-11-11）

`cluster.py:468-472` 的注释给出了判据：
> 「Residual ties break toward the **finer** cut: **over-splitting a workflow is cheap**, because a
> small cell is shrunk toward its intent and global levels by the credibility weight and its
> baseline stays sound; **under-splitting is not recoverable anywhere downstream**, since a cell
> that silently mixes two workflows has a **bimodal conditional distribution** — precisely the
> failure this design exists to avoid.」

> **★上面那张表与下面这段论证已作废，不要再引用。** 它把一条**代码注释**当成了判据，
> 而注释不是证据。`platform/asymexp.py` 把 cap 从 2 扫到 8（6 个点 × 8 个干净档 = 48 次全流程
> 重跑，配合 `capexp.py` 已有的 cap 5 / cap 8），实测结论是：**这条不对称只在
> `ari_pattern` 一个指标上成立，在检测指标上方向恰好相反。**

#### 7.4.1 完整 cap 曲线（8 个干净档的均值，`platform/asymreport.py`）

真实 pattern 数在 8 档上**都是 3**（`reports/<rid>/metrics.json → clustering.n_true_patterns`）。
cap 通过既有形参设定：`n_declared_patterns = cap − 2`（cap 2 需传 `-4`，因为 `0 or 8` 会回落，
见 `asymexp.py` docstring）。

| cap | 切分普查 | `n_pattern_clusters` 均值 | `ari_pattern` 均值 | `f1_pool` 均值 | `novelty` 均值 | `n_cells` 均值 | `topk15` 均值 | `mean_G` | **门禁破口** |
|---|---|---|---|---|---|---|---|---|---|
| **2** | UNDER × 8 | 2.00 | **0.5742**（最低） | **0.8098**（最高） | 0.0615 | **5.00**（最少） | 0.99167 | 0.95436 | **1**（R1 `ari_pattern` 0.549 < 0.60） |
| 3 | EXACT × 7 / UNDER × 1 | 2.88 | 0.6904 | 0.7962 | 0.0711 | 6.50 | 0.99167 | 0.95265 | **0** |
| 4 | EXACT × 2 / OVER × 6 | 3.75 | 0.8878 | 0.7897 | 0.0722 | 8.13 | 0.99167 | 0.95248 | **0** |
| **5** | EXACT × 2 / OVER × 6 | 4.25 | **0.9875**（最高） | 0.7940 | 0.0639 | 8.88 | 0.99167 | 0.95400 | **0** |
| 6 | EXACT × 2 / OVER × 6 | 5.13 | 0.9624 | 0.7867 | 0.0708 | 9.63 | 0.99167 | 0.95271 | **1**（R3 `novelty` 0.337 > 0.30） |
| **8** | OVER × 8 | 6.63 | 0.9153 | **0.7696**（最低） | **0.0968**（最高） | **12.63**（最多） | 0.99167 | **0.94760**（最低） | **1**（同上） |

#### 7.4.2 三条从曲线里读出的结论（每条都是实测，不是推演）

1. **★`topk15_precision` 对 cap 完全不敏感**：六个 cap、八个档，均值**恒等于 0.99167**，
   逐格全等（R4 恒 0.93333，其余恒 1.000）。
   ⟹ **运维唯一会看的那条榜单，与这个字段毫无关系。** 这单独一条就足以否定
   「业务必须确认它」——它保护不到任何面向运维的结果。
2. **不对称是"分指标"的，不是"分方向"的**：
   - **欠切分（cap 2）损害的是分类学保真度**：`ari_pattern` 掉到 0.5742（八档里 R1 直接破门），
     但它的 **`f1_pool` 最高（0.8098）、`n_cells` 最少（5.0）、`mean_G` 最高（0.95436）**。
   - **过切分（cap 8）损害的是检测与弃权**：**`f1_pool` 最低（0.7696）、`mean_G` 最低、
     `n_cells` 最多（12.63，是 cap 2 的 2.5 倍）、`novelty` 最高**，并破 R3 的 novelty 门禁。
   - ⟹ 注释说的「under-splitting is not recoverable anywhere downstream」**在下游检测指标上
     被证伪**：cap 2 的 f1 在 **8 档里有 6 档是全场最高**（R1/R3/R4/R5/R6/R7）。
     它不可恢复的地方是**分类学**，不是**检测**。
3. **cap 5 是唯一的甜区，而且它正是已发表基准的配置**：
   六个 cap 里**只有 3 / 4 / 5 是 0 门禁破口**；这三者中 **cap 5 的 `ari_pattern` 均值最高
   （0.9875）**、`f1` 仅次于 cap 2/cap 3、`mean_G` 与 cap 2 并列最好、`n_cells` 比 cap 8 少 30%。
   而 `bench/runner.py:213` 传的就是 `len(required_steps) = 3` → **cap 5**。
   ⟹ **推荐值不需要任何人来填，它已经被 8 份 scorecard、22 条不变量、8/8 复现校验背书过了。**

#### 7.4.3 ★诚实缺口：基准数据集测不出注释所依据的那个机制

注释的因果链是「欠切分 → 一个 cell 静默混两种工作流 → **条件分布双峰** → 下游不可恢复」。
实测里**这条链的后半段没有出现**：f1 反而在欠切分时更好。最可能的解释是——
**基准数据集里同一 intent 下的 3 个 pattern，其被建基线的度量分布并不双峰**
（它们的差异主要在动作序列，不在 latency/token/cost 的分布形状）。
⟹ **这不是"注释错了"，而是"现有基准无法验证这条注释"**，与 §7.5(b) 的白化盲区是同一类问题：
数据集被调平过，于是某一类生产风险在基准上不可见。
**真实流量上双峰完全可能出现，那时 cap 偏低的代价会远大于这里测到的。这一条必须写进答辩口径。**

### 7.5 ★诚实缺口，以及一个由此暴露的生产风险（本轮新发现）

**(a) 我们从未在自家数据上跑过 HDBSCAN 对照基准。**
`bench/contract.py` 只登记了「概念替换」，**没有**登记「性能对比」。
答辩被问「为什么不用 HDBSCAN」时，诚实的回答是**「纯 stdlib 依赖约束 + 共识层才是承重结构」**，
**不是**「我们测过 HDBSCAN 更差」。

**(b) ★更严重：基准数据集的几何被主动调平过，因此它测不出意图视图在生产上的主要风险。**
`bench/generate.py:117-129` 记录了 v3.0.0 的实测：

| 几何 | `ari_iso`（各向同性 oracle） | `ari_wht`（**白化** oracle） | `ari_km`（**一次朴素 k-means**） |
|---|---|---|---|
| v3.0.0，2 意图，overlap 0.88 | 0.4574 | **0.9967** | **0.0974** |
| v3.0.0，4 意图，overlap 0.30 | 1.0000 | 1.0000 | 0.6970 |

机制写在 `generate.py:121-127`：各维尺度对比 22 倍 ⟹ **参与率 `PR = (Σs²)² / Σs⁴` 只有
23~32 维（共 384 维）** ⟹ 原文「unwhitened k-means was solving a **~30-dim problem wearing a
384-dim costume**」。**信息全在（白化 oracle 0.9967），但未白化的欧氏距离读不到（k-means 0.0974）。**

**当时的处置是把数据集调到 k-means 能读的几何**（`generate.py:147`：AMP 10.0 / 对比 3.5 倍 /
PR ~106-140），而**不是**给内核加白化。这个选择本身站得住，理由写在 `generate.py:62-66`：
`sigma_e` 驱动的难度是「无监督视图结构上读不到的那种难度」，所以难度改由 `intent_ambiguity` 注入，
让 oracle 与 k-means **一起**下降，天花板才是诚实的界。

**但副作用是**：shipped 基准上 `ari_km == ari_iso == 1.0000`，
**白化的收益在当前数据集上恒等于 0** ⟹「要不要加白化」这个问题**在现有基准上无法验证**。

**生产上的真实风险**：真实句向量（384 / 1024 维）的**各维尺度对比是未知的**，
完全可能落在 v3.0.0 那种 `PR ≈ 30` 的几何上。那时意图视图会**静默退化**到 ARI 0.0974 量级，
而**表面上看不出问题**：聚类照样出簇、`novelty_rate` 也不报警 ——
因为它退化的是**划分质量**，不是**稳定性**。而 consensus 层只看稳定性。

**候选缓解（都还没做，M0 未批不动手）**：
1. **给意图视图加白化**：按维 pooled 标准差归一化后再算欧氏距离。**纯 stdlib 可实现**，
   而且 `cluster.py:611 pooled_var()` **已经在算逐维 pooled 方差**了 —— 机器已有一半。
   代价：改内核 ⟹ `code_hash` 变 ⟹ ~~8 份 `SAMPLE.md` 必须重生成~~
   **★已更正（§7.7）：只需重跑 8 档刷新 `reports/*`（约 12~15 min），`SAMPLE.md` 不受影响**
   （它由 `spec_hash`/生成器驱动，不内嵌 `code_hash`）。
2. **新增一个「敌对几何」regime**（**不替换**现有 8 档）：高对比度、`PR ≈ 30`，
   期望未白化 k-means 失败、白化后恢复。**这是唯一能验证缓解 1 的办法**，
   属于 `bench-gen-v4` 级别的数据集改动。
3. **★M2 真实数据接入后立刻量一次 PR**：一行诊断代码，在真实 embedding 上算 `(Σs²)² / Σs⁴`。
   **若 `PR ≪` 维度数，缓解 1 从「可选」变成「必须」。**
   **这是三条里最便宜的，且不依赖任何待决决策 —— 建议排为 M2 的第一件事。**


### 7.6 ★★决策：删除 L1 的 `pattern_count`，cap 降为 L2 平台常量（2026-11-11）

**用户提问原文**：「所以业务写 `pattern_count` 宁可写多了也不要写少了？这个配置项能不能去掉啊，
听起来很不靠谱啊」——**判断正确，采纳。** **七条**理由，前四条是结构性的，后三条是实测的
（★第七条于 2026-11-11 由 `platform/slimcap.py` 补入，见 §6.5.4，**是七条里最强的一条**）：

| # | 理由 | 性质 |
|---|---|---|
| 1 | **饱和**：`kmax_pat = max(2, min(8, n+2))` ⟹ `n = 1..5 → cap 3..7`，**`n ≥ 6` 与不填完全等价（都是 cap 8）**。一个"安全设置"与"不设置"无法区分的旋钮不是旋钮，是陷阱 | 结构 |
| 2 | **唯一可达的信息性设置全是向下收**，而 §7.4 实测：**向下（cap 2）正是唯一能打破已发表 `ari_pattern` 门禁的方向**（R1 0.549 < 0.60）。⟹ 业务的一次手误**更可能制造唯一的硬失败，而不是避免它** | 结构 + 实测 |
| 3 | **违反已批准的分层原则**（决策 3：「L1 声明『什么是对的』（业务判断），L2 声明『从哪儿读到它』（平台技术）」）。「该找几个簇」是**建模超参**，不是业务对错的判断 ⟹ 属 L2。用户已逐个删掉 `required_steps` / `actions` / `optional_steps` / `root_action` / `kind_map` / `tool_catalog` / `mandatory_checkpoints`，**`pattern_count` 是最后一个越界字段** | 结构 |
| 4 | **「平台提案 → 业务确认」是装饰性的**：提案本身就来自平台跑的一次探索性聚类，**平台已经知道答案了**。人工点头只增加一次往返和一个手误面，信息量为零 | 结构 |
| 5 | **它保护不到任何面向运维的结果**：`topk15_precision` 在六个 cap、八个档上**逐格全等**（§7.4.2-1） | 实测 |
| 6 | **推荐值已被现有基准背书**：cap 5 是 0/42 门禁破口、`ari_pattern` 均值最高（0.9875）的那个点，**且正是全部 8 份已发表 scorecard 使用的配置**（§7.4.2-3） | 实测 |
| 7 | **★cap 8 在干净流量上就把弃权率抬高 10 倍**，而且**只在真正发布的那个本体上才看得见**：`slim-00pct` 下 `novelty_rate` cap 8 = **0.08025** vs cap 5 = **0.008**；同一个对比在 `capexp` 的 **FULL** 本体上只有 0.01375 → 0.014（几乎无差）。⟹ 前六条把 cap 5 说成「污染/碎裂时才需要付的代价」，**第七条证明它是干净流量也要付的常态代价**（§6.5.4） | 实测 |
| 8 | **★钉 cap 5 顺手解决了租户内噪声**：SLIM × cap5 在 20% 污染下 `n_pattern_clusters` 10 → **4**、`novelty_rate` 0.04625 → **0.009**（干净 0.008）、overall `fpr_pool` 0.00597 → **0.00027**（恰好等于干净对照）。⟹ 这个常量还顶掉了原 C2「告警流排除」的全部职能（§6.5.3） | 实测 |

**处置**：
- **L1 删除 `pattern_count`**；业务方 Tier 1 回到**只有 `forbidden_actions` 一项必填**。
- **cap 机制保留**（§7.3 实测证明 cap 8 不免费），但**降为 L2 平台常量**：
  `PATTERN_CAP_NDEC_DEFAULT = 3`，由 B4 执行壳传给既有形参
  `cluster_views(n_declared_patterns=3)` → `min(8, 3+2) = 5`。
  **零内核改动 ⟹ `code_hash` 不变 ⟹ 不用重跑 8 份报告 ⟹ 22 条不变量与 8 份 scorecard 全部照旧。**
  （★原句写的是"8 份 `SAMPLE.md` 不用重生成"，已按 §7.7 更正：`SAMPLE.md` 本来就与 `code_hash` 无关；
  改内核真正要重做的是 `reports/*`。结论方向不变——零内核改动仍然省掉了那一步。）
- **`K_MAX_PATTERN_ABS = 8` 继续作为硬安全上限**，不参与日常取值。

#### 7.6.1 ★被我提出又被我自己实测否决的替代方案：数据驱动的「支撑度下限」

**动机**：既然 cap 是 binding constraint，能不能用一个**从数据算出来的**约束替代这个魔数？
最自然的候选是给 pattern 簇加一条**最小质量下限 S**（每个簇至少 S 条轨迹），
因为 `select_cut_height` 在容差带内**取最细的切**（`cluster.py:506` `best_h = min(h ...)`），
加一条下限就能把过细的切否掉，且 S 可以取 `KAPPA = 30` 这个下游已有的可信度拐点，无需业务输入。

**`platform/supexp.py` 实测否决**（通过 spy 捕获 `cluster_views` 真实构造的距离矩阵后离线重放；
自校验 = 重放必须复现内核选中的**切高**，8/8 通过）：

| 档 | `u`（唯一动作序列数） | cap 8 原生 k | S=10 | S=15 | S=20 | S=25 | S=30 | S=40 | S=50 |
|---|---|---|---|---|---|---|---|---|---|
| R1 | 83 | 6 | **2** | **2** | **2** | **2** | **2** | **2** | **2** |
| R2 | 69 | 7 | 7 | 3 | 3 | 3 | 3 | 3 | 3 |
| R3 | 85 | 6 | **2** | **2** | **2** | **2** | **2** | **2** | **2** |
| R4 | 89 | 8 | **2** | **2** | **2** | **2** | **2** | **2** | **2** |
| R5 | 80 | 6 | **2** | **2** | **2** | **2** | **2** | **2** | **2** |
| R6 | 84 | 5 | 3 | 3 | 3 | 3 | 3 | 3 | 3 |
| R7 | 70 | 7 | **2** | **2** | **2** | **2** | **2** | **2** | **2** |
| R8 | 34 | 7 | **2** | **2** | **2** | **2** | **2** | **2** | **2** |

相对下限（`S = ρ · 总质量`，ρ ∈ {0.025, 0.05, 0.075, 0.10}）行为**完全相同**：除 R2/R6 外全部塌到 2。
**⟹ 任何非零下限都在 8 档里的 6 档造成欠切分（k=2 < 真值 3），即径直撞进 §7.4 实测出的
"唯一会破门禁"的那个方向。**

**机制**：pattern 簇的质量分布**极度不均衡**（一个主导大簇 + 一串长尾小簇），
所以一条**最小**质量约束不是"修剪长尾"，而是**否掉每一个中间切分**、
一路穿透到最粗的可容许划分。**一个把结果推向不可恢复方向的约束，比没有约束更糟。**
**已否决，不要再提。**

#### 7.6.2 残留风险（必须记，不能因为字段删了就当不存在）

cap 5 是一个**先验**。若某租户真实工作流数 > 5，就会被欠切分，而
**生产环境算不出 `ari_pattern`（没有 ground truth），所以这个失败是静默的**。
需要的守卫是一个 **L2 代理诊断**，而不是一个 L1 字段：**检测 cell 内部条件分布是否双峰**
（注释所依据的正是这个机制，见 §7.4.3）。
⚠ **而 §7.4.3 已经说明：现有基准无法验证这个诊断，因为基准里同 intent 的 pattern 本就不双峰。**
⟹ 这条与 §7.5(b) 的 PR 诊断同属"接了真实数据才能做"的一类，登记为待决 **P / Q**。

---

### 7.7 ★更正：「改内核 = 重生成 8 份 SAMPLE.md」是错的（2026-11-11，本轮发现）

本轮之前，`platform/` 四份文档里有 **8 处**把"改内核"的代价写成了"重生成 8 份 `SAMPLE.md`"
（含我本轮新写的 4 处）。**这是把两条互不相干的版本链混成了一条。**

| 链 | 哈希 | 由什么驱动 | 改了要重做什么 |
|---|---|---|---|
| **代码链** | `code_hash`（`bench/runner.py:60-61` `CODE_DIRS=["kernel","ontology"]` + 4 个 `bench/` 文件） | **内核 / 本体 / bench 运行器的任何一个字节，包括注释** | **重跑 8 档刷新 `reports/<rid>/metrics.json` + `report.md`**（只有它们内嵌 `code_hash`），`bench.scorecard --check` 才不再报 `code_hash mismatch`；外加手工更新 `README.md:387`/`:402` 的散文引用。**单档全流程实测约 90 s ⟹ 8 档约 12~15 min，纯机械** |
| **数据链** | `spec_hash` + `gen_version` | **生成器 `bench/generate.py`** | `bench/coverage.py:699` 原文：「`spec_hash` 变动 → **240 MB 重生成** → 所有跑分、**8 份 `SAMPLE.md`**、`COVERAGE.md`、README 五个区块」 |

**实测依据**：
- `data/bench_v1/R1/SAMPLE.md:52` 只有 `spec_hash=007a872125bac9bb` 与 `gen_version=bench-gen-v3.1.0`，
  **没有 `code_hash`**。
- 全仓搜 `2064664e6aa5fb46`（当前 `code_hash`）命中 **18 个文件：8 份 `metrics.json` + 8 份 `report.md`
  + `README.md` + `platform/ROADMAP.md`，一份 `SAMPLE.md` 都没有**。
- `bench/scorecard.py:76-80` 的两跳校验也只比 `spec_hash`（报告 vs 数据集 `meta.json`）与
  `code_hash`（报告 vs live），**从不读 `SAMPLE.md`**。

**⟹ 结论：改内核注释/代码的代价比我此前写的小得多**——是"重跑 8 份报告"（十几分钟、可脚本化），
**不是**"重生成 240 MB 数据集 + 8 份样本手册"。后者只有改**生成器**才需要。
下面 8 处已按此更正；被更正的原句一律保留删除线，不要再引用。

---

### 7.8 ★决策：执行视图向量化对齐方法论路线 A（2026-11-26，E3）

**此前状态**：§7.1 的分歧表只记了意图视图（UMAP/HDBSCAN → 无降维 k-means），
执行视图的**向量化**分歧一直没被记录——方法论文档 §5.3 路线 A 写的是
「span_key 1/2/3-gram sublinear TF-IDF + L2 + cosine」，而已交付内核用的是
1/2-gram 集合上的编辑距离。E3（`platform/EMBEDDING_REMEDIATION_PLAN.md`）把这一层对齐了。

**落地形态**（`kernel/cluster.py`，stdlib-only，`code_hash 2064664e6aa5fb46 → d229ab802e5a01bf`）：

- `span_key = agent::operation::tool`，缺失字段**显式降级**（`kind`/`action` 顶替、tool 为 `-`），
  永不捏造；token 配方注册表 `PATTERN_TOKEN_RECIPES`：默认 **`action:v1`**（等价旧行为域），
  `span_key:v1` / `span_key:v1-no-tool` 实现为**指纹化可选配方**，待 E4 在真实 Langfuse
  数据上预检查 agent/operation/tool 字段质量后再启用。
- 1/2/3-gram sublinear TF-IDF（`tf'=1+ln tf`、`idf=ln((1+N)/(1+df))+1`）、L2、cosine、
  UPGMA 不变；**saliency 乘子保留**（`SIG_WEIGHT=3.0`）——这是相对方法论的工程增强，
  按 §2.2 的要求做了全因子 A/B（`platform/tfidfexp.py`，8 regime × 配方 × saliency 开关）：
  纯 TF-IDF ari_p ≤0.88，`action+sal` 与旧方案持平（R8 有界回归 0.861 vs 0.972，门禁 0.55）。
  **富 token 配方在 bench 上被实测否决**（≤0.47，根因是生成器 tool 采样使 span_key n-gram
  跨轨迹不共享、cosine 饱和），不是实现错误。
- `cluster_info` 新增 `pattern_top_ngrams`（簇级 top-5 n-gram 解释）、`pattern_token_recipe`、
  `structural_fingerprint`（构造配置 SHA-256[:16]，**不含**数据导出的 idf）。
- **结构指纹进冻结状态 + R1 门**：`_tfidf_ctx` 纳入 `FROZEN_STATE_KEYS`；R1 复用前
  `_assert_frozen_structural_compatible` 比对 frozen 指纹与当前代码指纹，缺失或不符抛
  `EncoderContractError`——向量化构造的任何改动强制走新 R2，不静默复用不兼容结构。
  旧版冻结状态**可加载**（向后兼容），但门禁拒绝复用。
- **代价执行完毕**：全矩阵重跑 8/8 ALL-PASS（ari_p 0.862–0.998），`matrixcheck` 逐叶子
  枚举差异后 `reports/` 重发布，`scorecard --check` IN SYNC、8/8 溯源 PASS；活引用
  （`r2_lineage_validation.py`、§4.6 发布校验命令、前端 hash 显示）已同步。
- **备案的矩阵级权衡**：cosine 的弃权尾部与编辑距离不同，R1 novelty 率 0.0138 → 0.0902
  （缓冲区反而更干净：多数真实类占比 0.85 → 0.97），R1 全量 F1 0.828 → 0.816，均在门禁内。

---

### 7.9 ★决策：意图编码器 bge-m3 离线集成（2026-11-27，E2）

**首个运行时模型资产**。此前意图视图的 `embedding` 只是数据字段（bench 合成 /
Langfuse metadata 透传），E2 把平台侧编码器落地为可生产的离线组件
（`platform/app/intent_encoder.py`；`kernel/` 保持纯标准库，重依赖全部隔离在平台层）。

- **后端选型（证据驱动）**：huggingface.co 直连不可达、hf-mirror/pypi 可达、
  `torch 2.14.0+cpu` 预装 → **sentence-transformers 6.3.0** dense-only
  （bge-m3 model card 文档化路径）。否决 FlagEmbedding：同出一源但稀疏/ColBERT
  首版非目标，引入更大 API 面；否决 ONNX：官方导出未经我方验收，torch 已在役。
- **资产治理按 INTRANET_HANDOFF §9.3 全项落地**：注册表
  `platform/config/model_assets.json`（入库）钉 revision + 10 文件 SHA-256；
  权重 2.27GB 在 `platform/var/models/bge-m3/`（不入库）；加载前逐文件 hash 校验，
  **不符即拒绝加载并中止服务启动**——"看似成功的降级"在编码器上同样禁止。
- **缓存设计**：独立 SQLite/WAL 文件（可弃置），key 绑定
  `模型指纹 | 输入构造版本(intent-text:v1) | 编码配置版本(st-dense-l2:v1) | 文本`——
  跨模型/跨预处理误命中**构造上不可能**，替代"缓存版本号靠人记得 bump"的脆弱约定。
  provenance 新增 `cache_fingerprint`。
- **输入构造的显式推迟**（防止静默缺口）：方法论 §5.2.1 的 `[CTX]`（session 前轮
  摘要）所需数据不在 trace 契约 / Langfuse 列表接口中，捏造违反缺失置空铁律 →
  E2 保持 `intent-text:v1`（原始 intent_text）；结构化输入待 E4 预检查验证
  session 数据可得性后引入，且必须 bump `INTENT_INPUT_VERSION` + 触发新 R2。
- **bench 隔离**：`is_benchmark` 路径永不经过 encoder（bench 轨迹自带合成
  embedding 是契约）；`code_hash` 语义不变——编码器在平台层，不进 kernel。
- **验收实测**：离线加载 9.5s、同输入同配置逐位一致（diff=0）、CPU 4 线程
  9.1 texts/s（batch 32）、缓存命中 32 条 0.053s；E2 测试 20/20（真实权重集成
  在无权重环境自动跳过）。
- **被拒方案**：运行时在线调用 embedding 服务（违反内网离线非目标）；
  权重入库或进发布包（2.27GB，且 §9.3 要求独立模型包治理）；
  缓存放进主库 schema（可弃置数据不该触发 DDL 迁移评审）。

### 7.10 ★决策：生产运行加载 active 本体 YAML + 显式降级（2026-11-27，E4）

**问题**：生产 R2 历史上永远走 `build_dynamic_ontology`（零价格、零约束），
`ontology_versions` 里发布的 YAML 只被校验、从不被消费；R1 的 active 结构
`state_json` 解析失败时静默降级为全量重训（`except ValueError: frozen_state=None`）——
两处都是"看似成功"的静默退化。

- **覆盖而非替换**：`ontology_from_yaml` 以动态发现为底层（反映真实 span 词汇），
  YAML 治理键（`ONTOLOGY_GOVERNANCE_KEYS`，17 项）逐项覆盖；未钉住的键进
  `missing` 清单并标记 Run `degraded`。**理由**：本体 YAML 是治理声明（价格、
  禁止动作、SLO），动作词汇必须跟随真实数据，纯 YAML 替换会把未声明动作挡在门外。
- **`unit_price` 通道级合并（显式决策）**：发布校验只要求 prompt/completion
  非负，内核 `ingest.normalize` 却要求全价格通道（`tool_call` 等）。YAML 未钉的
  通道继承动态零值默认——不把发布校验与内核契约的缺口转嫁成运行时 KeyError。
- **无效 YAML = 失败，不是降级**：YAML 不可解析或 id 不匹配 → Run 直接失败
  （配置错误，可行动）；只有"没有 active YAML"或"YAML 不完整"才标 `degraded`。
  配置错误降级会制造"看似成功"。
- **R1 解析失败 = 409 + Run failed**：拒绝复用坏结构并指引触发新 R2；
  静默重训会伪造一个结构版本（原问题的真正危害不是浪费算力，是污染结构谱系）。
- **`degraded` 三处落地**：`cohort_runs.degraded_json`（schema v12）、运行步骤
  payload、`metrics.json` + Run API。bench 分支永不写该键——bench 字节不受
  平台侧降级语义影响（reprocheck 8/8 验证）。
- **被拒方案**：YAML 全量替换动态发现（见上）；`unit_price` 严格校验拒绝缺通道
  YAML（会把存量 tier0 种子 YAML 全部打成非法，迁移成本高于合并语义收益）；
  预检查新项独立成端点（扩大 API 面，放进既有 `/precheck` 即可）。

### 7.11 ★决策：意图簇 k 选择新增 `stability` 模式，平台配置启用、内核默认不动（2026-11-28，阶段 A 弃权率治理）

**问题**：E5 真实 Cloud 数据弃权率 53%。根因链（逐环节实测）：87/99 条弃权轨迹为
正常轨迹且全部位于同 gt intent 子簇边界 → 逐包 silhouette 在 k=2..6 平坦（差距在
小数点后三位）→ argmax 退化为噪声 → `_consensus` 的包间中位 k 双稳（偶数
`r_runs=8` 时中位可落到没有任何包投过的 k）→ novelty 通道误标正常轨迹。
已证伪杠杆：训练窗放大（n=2000 弃权 0.034~0.471 随样本/种子非单调摆动）；
`r_runs` 调大/调奇（9 与 24 均不收敛且成本 ×3）；novelty 阈值拨盘（n=2000 无影响、
n=1000 牺牲异常捕获）。

- **机制**：`kernel/cluster.py` 新增 `intent_k_mode`。默认 `"bag-median"` 保持
  **字节不变**（fixture hash 前后一致；`intent_k_mode`/`intent_k_stability` 两键仅
  非默认模式发射）。`"stability"` 模式让每个包对每个 k 出标签、按平均共识度 S(k)
  选 k——无新增阈值量、同分取大 k，消除"中位落票外 k"的双稳。
- **效果（离线 3 种子 × n=1000/2000 六跑）**：弃权 1.0%~4.4%（原 3%~74%），
  簇纯度 1.0 不回退。
- **生产确认（2026-11-30，真实 Cloud 11-12 全天窗 n=2000）**：R2 训练
  （`r2TrainingLimit=2000` 全量无抽稀，run-a741a537cd694695）弃权率
  **1.4%**（E5 基线 53%），cell 意图纯度 1.0000，k=2（S 全表随结构留痕）。
  同数据同处理的离线双模式 A/B：bag-median k=4 弃权 36.0% vs stability
  k=2 弃权 1.4%，两边 top-5 告警均 5/5 TP——**模式切换不回退告警质量**。
- **落地形态 = 平台配置，不动内核默认（用户裁定 2026-11-28）**：
  `platform/config/performance.yaml` 新增 `intentKMode: stability`，经
  `load_performance_config` 校验 → `RunEngine.intent_k_mode` → `run_production`
  → `cluster.cluster_views`。**理由**：bench 八 regime 全表 S(k) 证据显示
  stability 在 gt 真细分的 regime 上反而并簇（R2/R8 ARI 1.0→0.743、R4→0.929、
  R3 0.752→0.587）——bench 的可分性足够好，bag-median 的票决机制在那里是对的；
  弃权病根是生产真实数据的平 silhouette，修复只应作用于生产路径。bench 已发布
  指标零扰动（默认模式 scores.jsonl 8/8 字节一致实测）。
- **被拒方案**：① 内核默认切 stability（bench R2/R4/R8 账面 ARI 下降，且惩罚了
  没有病的路径）；② 混合规则"最细且 S(k) ≥ max−ε 的 k"——被 S(k) 全表证伪：
  R1 S₃=0.924 与 R2 S₃=0.815 之间不存在可分离的 ε（R8 还会误选 k=5）；
  ③ 见上"已证伪杠杆"三条。
- **provenance**：非默认模式时 `cluster_info` 携带 `intent_k_mode` 与逐 k
  `intent_k_stability`，随冻结结构入 `structure_versions.state_json`，R1 复用
  不影响（打分只贴标签，不重选 k）。

### 7.12 ★决策：Langfuse 摄取按观测 id 确定性去重（2026-11-30，阶段 B）

**问题**：Cloud v2 observations 分页接口会把同一观测 id 返回多次（实测 160 个
重复 id，非时间字段字节相同、仅 `startTime`/`endTime` 不同）。重复观测进入
`observations[traceId]` 列表后：若重复的是 root，则 `len(roots)!=1` 被判
incomplete 静默丢轨迹；若是普通 span，则同一 span 在轨迹中出现两次——两种
结果都随分页到达顺序变化，**摄取不确定**（同一窗口两轮拉取可得到不同轨迹集）。

- **规则**：按观测 id 分组。非时间字段（除 `startTime`/`endTime` 外的 canonical
  JSON）存在冲突 → 判数据完整性冲突，**整条轨迹按 incomplete 处理**（沿用既有
  incomplete 通道，显式计数而非静默）；否则按
  `(startTime, endTime, canonical-json)` 升序取首条——与分页到达顺序无关，
  摄取结果字节确定。
- **可观测性**：`traversal` 新增 `duplicate_observation_ids` 与
  `conflict_trace_ids` 计数，经 `sourceTraversal` 进 Run 报告。
- **被拒方案**：① 后到达覆盖先到达（依赖分页顺序，不确定）；② 时间字段也纳入
  冲突判定（Cloud 实测重复 id 的时间字段本就不同，会把正常重复全判冲突）；
  ③ 在 kernel `ingest.normalize` 层去重（分层错误：重复是传输层现象，且那时
  已丢失观测 id 与原始载荷，无法判定冲突）。
- **边界说明**：去重发生在轨迹组装与采样之前，`max_traces` 截断语义不变；
  `traces`/`observations` 计数口径不变（观测总数仍含重复出现次数）。

---

### 7.13 ★决策：R2 成本模型按 bge-m3 重校准 + 训练采样器精确命中上限（2026-12-02）

**问题一（成本模型失真）**：`r2FullCostPerTraceSeconds: 0.022` /
`r2TrainingQuadraticCostSeconds: 0.020` 是 bge-m3 接入前拟合的，不含编码
耗时。实测（生产 `run_steps` 分步计时，CPU 跑 bge-m3）：单条全链路（拉取 +
冷编码 + 评分 + 持久化 + 写回）0.77–1.14 s/条，结构学习二次项
0.0032–0.0060（n=420/221 两点）。旧模型把 440 条窗口预估为 3882s > 3600s
预算，触发 auto_budget 只训 221 条，而实际全量跑完仅需约 17 分钟——降采样
发生得过早，白白损失结构学习质量。

- **新参数**：`r2FullCostPerTraceSeconds: 1.2`（保守取实测上沿，覆盖网络
  波动）、`r2TrainingQuadraticCostSeconds: 0.006`（保守取两点中的高值）。
  1 小时预算的全量训练口径从 ~424 条升到 ~680 条。`config.py` 缺省值同步，
  避免配置缺失时静默回落到 bge-m3 前的口径。
- **机器相关**：参数是本机实测，迁移目标硬件必须用
  `platform/scripts/performance_baseline.py` 重新拟合（内网接管清单已含
  M5.0 基线复跑）。

**问题二（步长采样器取整副作用）**：旧采样器 `traces[::ceil(n/limit)]` 在上限
仅略低于总数时把训练集腰斩（n=440、limit=423 → stride=2 → 221 条），比预算
允许的少训 202 条。

- **新规则**：等间距索引 `(i * (n-1)) // (limit-1)`（i=0..limit-1）。n>limit
  时严格递增，恰好取满 limit 条、含首尾、无重复、保序、纯函数确定。步长
  采样是为大幅度缩减设计的，边界情形失真；等间距选取在所有缩减比例下都
  精确。
- **被拒方案**：① 保留步长采样但 ceil 改 round（仍可能少取，且语义随比例
  漂移）；② 成本模型加固定开销项 f（两点拟合出 f≈195s 与 k≈0.002，数据
  不足无法区分固定项与次二次项，保守起见沿用纯二次结构并把系数取高）；
  ③ 把编码耗时从预算口径剔除（编码占 R2 墙钟大头，剔除后预算失去
  "1 小时"语义）。
- **回归锚点**：`test_lifecycle.py::test_r2_training_plan_bge_m3_calibration_keeps_440_full`
  锁定 440 条窗口必须保持 auto_full；`test_performance_baseline.py` 新增
  边界用例锁定 440/423 取满 423 条。

---

### 7.14 ★★决策：R1/R2 职责拆分——R1 纯检测、R2 纯训练（2026-12-03，用户拍板）

**背景**：§7.13 重校准后仍有一个结构性不合理——R2 的 1 小时预算覆盖"拉取 +
编码 + 训练 + 全窗口评分 + 写回"整段，窗口越大留给训练的预算越少，训练样本
随窗口递减（≥3000 条时退化到 2 条，结构学习形同虚设）。用户裁定：**R1 就是
检测任务，R2 就是训练任务**，两者彻底分开。

**目标语义**：

- **R2 = 纯训练 Run**：加载时间窗轨迹 → 采样 → **只对训练样本编码** → 结构
  学习 → 落新结构版本（cells/lineage 由训练样本的归属构建）→ 完成时激活。
  不再对全窗口评分、不产生告警、不写回 Langfuse。训练样本的评分行作为
  结构学习证据保留在 `trace_scores`（样本规模，非窗口规模），仅用于结构
  质量核查，不进告警流、不进生命周期检测指标。
- **R1 = 纯检测 Run**：始终使用**最近已完成**的结构版本评分全窗口（告警、
  写回在此发生）。R2 运行中时用前一结构——active 翻转只发生在 R2 完成的
  持久化阶段，天然满足；无 active 结构的 R1 请求直接拒绝（409
  `no_active_structure`），不再隐式训练（此前 R1 无结构时会在内核里隐式
  训练并落新版本，违反职责分离）。
- **训练预算独立口径**：`r2AutoBudgetSeconds` 从"整段 R2 预算"改为"仅训练段
  预算"，默认 **7200s（2 小时，用户指定；后续调整只改配置）**。自动策略的
  训练样本上限变为窗口无关的恒定值：解 `full_cost·n + training_cost·n² ≤
  budget`，当前参数（1.2 / 0.006）下 2h → **~1000 条恒定**，窗口 ≤1000 全量、
  >1000 恒定训 1000 条，不再递减。配置化是硬要求（用户明确"后面可能还会
  调整"）：前端生命周期页的预算文案改为从配置接口动态读取，不写死。
- **生命周期指标源**：`noveltyRate` / `alertRate` / `elapsedHours` 改为只看
  **最近成功 R1**（R2 无窗口分数）。决策树其余不变：cold_start → R2；
  novelty/alert 阈值（来自 R1 弃权/告警率）→ R2（世界变了→重训）；R1 心跳
  间隔到期 → R1。首个 R2 完成后因无 R1 历史会立即补一个 R1（elapsed 为
  None），检测不空窗。`_accumulated_novelty_traces` 同样只统计 R1 弃权。
- **告警时效**：检测节奏由 R1 心跳（intervalHours）承担，这是拆分后告警
  延迟的上限来源；需要更实时就调小 intervalHours，与训练节奏解耦。
- **兼容**：历史 R2 的窗口分数、告警、lineage 全部不改写；`run_type` 仍是
  区分依据，前端对新旧 R2 同样渲染（旧的有窗口分数，新的只有训练样本）。
  `verify_langfuse_pack.py` 等分数对账工具限定 R1，传 R2 给出明确报错。

**被拒方案**：① R2 后自动链一个 R1（用户明确 R1 按自身节奏用最近结构，不
要隐式耦合；且串行执行器下链式 Run 与下一心跳 R1 功能重复）；② R2 完全不
落 `trace_scores`（丢弃训练证据会让结构质量无法核查，cells/lineage 也得另
建数据通道，改动面与风险都更大）；③ 预算口径保留整段但加训练下限（没有
解决"R2 既训练又检测"的职责混淆，大窗口 R2 墙钟仍不可预期）。

**回归锚点**：R2 无窗口分数/无告警/无写回；训练样本在窗口 440/1000/5000 下
分别为 440/1000/1000；R1 无 active 结构 → 409；生命周期指标只读 R1（R2
完成后指标不变）；R1 复用最近完成结构（`structure_version_id` 等于当时
active）。frontend 生命周期页预算文案动态化。

### 7.15 记录：拉取配额截断与 R2 训练采样的排序语义为 trace ID 字典序——暂不修改，未来方向为时间优先（2026-12-03，用户决定）

**现状语义（两处，均为确定性但非时间序）**：

- **配额截断**（`langfuse_source.py:147,161`）：Langfuse 源组装轨迹按
  `sorted(trace_id)` 字典序排列，`traces[:max_traces]` 截断 ⟹ 窗口超过
  `projectDefaultMaxTracesPerRun`（默认 200 万）时保留的是 **ID 字典序前
  200 万条**，不是时间最近/最早的 200 万条。注意截断发生在**全量翻页之后**，
  超配额不省拉取消耗。trace ID 为随机十六进制，被丢弃段在时间上呈随机分布。
- **R2 训练采样**（`engine.py:111`）：`select_r2_training_traces` 在上述
  ID 序列表上取等间距下标（含端点）⟹ 训练样本是 **ID 空间等间距**，不是
  时间等间距。因 ID 与时间统计不相关，期望上近似时间均匀；但窗口内流量
  有脉冲时，各时段在样本中的占比跟随其轨迹占比，不保证每个时间段都有代表。

**暂缓修改的理由（用户拍板）**：现状完全确定性、同窗口重跑选中同一样本，
满足可复现/可审计红线；业务规模未触及 200 万配额；1000 条 ID 序采样在
统计上近似时间均匀，暂够用。

**未来修改方向（备注，届时优先"时间最新"语义）**：

1. 配额截断改为按 `ts_start` **降序**保留最近 N 条（`langfuse_source.py`
   `_map_trace` 已产出 `ts_start`，`:299`）；
2. R2 采样前按 `ts_start` 排序，使等间距采样等于时间均匀覆盖窗口起止。

两处都在平台层，`code_hash`（kernel/ontology/bench 闭包）不受影响；但会
改变选中的轨迹集合 ⟹ R1 检测覆盖与 R2 产出的结构版本都会变，属契约级
变更，届时需补测试并同步 `USAGE_GUIDE.md` / `openapi.yaml` 注释。

### 7.16 ★决策：R2 成本系数改为部署期显式环境标定 + 三系数模型（2026-12-03，用户拍板）

**背景**：§7.14 拆分后首日实测暴露系数失真——1000 条训练 Run 的
`algorithm` Step 实测 604s，模型估算 7200s（高估约 12 倍；旧系数是整段
R2 含拉取/写回的保守上沿）。且用户即将迁移内网服务器（CPU/内存均强于
开发笔记本），系数与硬件强相关，必须机制化重标定。

**实测结论（开发笔记本，8 核 i7 / Python 3.11，`calibrate_r2_cost.py`，
n=200..30000，大档位用会话保持克隆扩量）**：

| n | 训练耗时 | 峰值内存 |
|---|---|---|
| 200 | 126s | 8.9 MB |
| 500 | 407s | 25.5 MB |
| 1000 | 339s | 32.1 MB |
| 2000 | 368s | 45.0 MB |
| 4000 | 324s | 83.8 MB |
| 8000 | 442s | 165.1 MB |
| 16000 | 451s | 329.0 MB |
| 30000 | 584s | 616.6 MB |

编码严格线性（bge-m3 冷编码 0.163 s/条）；训练在 n≥500 进入平台期
（~400s 固定开销 + ~0.008 s/条微弱漂移），**到 30000 无平方爆炸**；
内存严格线性（0.021 MB/条）。2h 预算的真实瓶颈是编码线性项：该机器
2h 可训约 4 万条。

**目标语义**：

- 成本模型升级为**三系数**：`fixed + full_cost·n + training_cost·n² ≤
  r2AutoBudgetSeconds`，新增配置 `r2TrainingFixedSeconds`（两系数模型
  无常数项，拟合大区间会在 440~2000 条的日常窗口低估成本 4 倍以上，
  护栏在小端失效——这是模型形态问题，不是调参问题）。
- 笔记本标定值（`performance.yaml`）：`fixed=500`（实测平台期上沿保守
  取值）/ `full=0.18`（编码 0.163 + 训练漂移 ~0.008 取整）/
  `quadratic=1e-5`（**护栏而非拟合值**，约束未实测的更大窗口）⟹
  2h 预算上限 **18404 条**（窗口无关恒定）。区间内检验：n=440 估 581s
  （实测 ~530s）、n=30000 估 14900s 超预算（护栏正确拉回）。
- 标定脚本 `platform/scripts/calibrate_r2_cost.py`：本地 bench 轨迹驱动
  （无 Langfuse 依赖，内网可跑）；编码（每次重复全新缓存=冷编码）与训练
  （完整 `run_production` R2 模式）分开计时；三系数最小二乘拟合；计时
  不含 tracemalloc（其分配追踪开销会污染 CPU 密集负载 ~40%+），内存另
  跑单独 rep；超 bench 规模用 `--scale` 会话保持克隆；报告+建议值，
  **不写配置**，审阅后手工改 YAML 并在 `DEPLOYMENT.md` 登记。

**被拒方案**：① 服务启动时自动校准（每次重启系数可能漂移 ⟹ 训练上限
与结构版本不可预期，损害可审计红线，且拖慢启动）；② 单点实测直接折算
（一个点解不出多个未知数）；③ 脚本自动回写 `performance.yaml`（绕过
人工审阅与登记）；④ 保留两系数模型按大区间拟合（小窗口护栏失效，见
上）；⑤ 两系数纯线性激进取值（a=0.25 → 上限 ~28000，小端低估 3-4 倍，
用户看到数据后否掉）。

**回归锚点**：三系数拟合对合成数据精确还原 fixed/a/b；引擎口径
`solve 440→auto_full、18404→auto_full、18405→auto_budget(18404)、
100000→auto_budget(18404)`（窗口无关恒定）；`solve_budget(0.18,1e-5,
7200,500)==18404`；预算 ≤ fixed → 最小训练集 2 条；冒烟路径
`--encoder none --sizes 40 80 --reps 1` 产出合法报告 schema。
`BgeM3IntentEncoder.replace_cache()` 为校准专用公开方法，生产路径不
调用。

---

### 7.17 ★★决策：opencode 高告警率修复四件套——F1 适配器映射 / F2 loop_grouping
本体旋钮 / F3 traceable floor 本体化 / F4 编码器分块落盘（2026-12-09，用户批准）

**背景**：内网 2 天 opencode 数据告警率 87.1%；本地复现 89.3%
（`platform/var/repro_2days/`，Day1 1951 条 R2 训练 + Day2 1748 条 R1 检测，
bge-m3 + tier0 本体）。门组合普查（无截断）：t2_untraceable 661、t0_result_broken
381、loop 237、unfinished 44；按 severity 取主因：untraceable 840、runaway 651。

**根因（三条独立缺陷 + 一条平台缺陷）**：

1. **映射缺陷（平台层）**：opencode 插件把工具名报在 metadata 键 `tool`（不是
   `tool_name`），参数对象放在 TOOL 观测的 `input`（导出/ API v2 序列化为 JSON
   **字符串**）。旧 `_map_span` 只认 `tool_name`/`tool_params` 两个 metadata 键
   ⟹ 55665 个 tool span 的身份字段覆盖率 **0%**，kernel 侧 `tool_params=None`
   又使 loop 分组退化为 (parent, action)。
2. **loop 误报（kernel 语义与 opencode 形态冲突）**：opencode 每个 assistant
   message 下挂多个 `opencode.generation`（llm kind）子 span，同 parent 同
   action ≥4 个即达 runaway 阈值（实测单 parent 下最多 53 个，全部为正常多轮
   对话）。而 bench_v1 的 loop 真值恰有两种依赖形态：R1 的**无参 guard 重复**
   （`verify` ×4–6，loop 真值靠 `"null"` 参数哈希分组）和 R8 的 **llm 工作流步骤
   重复**（`correlate_events` ×4–6）。⟹ 任何无条件 kernel 侧排除都会灭掉一边，
   两轮实测对比：排除「`tool_params=None` 的 span」→ R1 loop recall 1.0→0.857；
   排除「llm kind」→ R8 loop recall 1.0→0.81。
3. **traceability 强门槛（kernel 语义与业务形态冲突）**：`number_traceable`
   validator 隐式默认 `min_ratio=1.0`；更严重的是 scorer 的 t0_result_broken
   门硬编码 `TR_FLOOR=0.5`、**无视本体 validators**——业务即使声明弱阈值也逃不掉
   t0 否决。而代码评审类答案的数字来自 LLM 对 diff 内容的理解（diff 流经 llm
   span 的 input），kernel 的溯源池只收 tool/retrieval 的 **output** ⟹ tr 中位
   仅 0.1~0.2，100% 轨迹低于旧 0.5 门槛。
4. **R2 OOM（平台层）**：`encode()` 把一次 run 全部 cache-missing 文本塞进单个
   `model.encode`；CPU SDPA 对 1951 条一次性申请 4.78 GB，16 GB 机器 OOM，
   5.5 小时预热全丢（`run-a78153b1b9044a05` 失败记录）。

**修复**：

- **F1** `platform/app/langfuse_source.py::_map_span`：`tool_name` 回退链
  metadata `tool_name` → metadata `tool` →（type=TOOL 时）观测 `name`；
  `tool_params` 在 metadata 缺失且 type=TOOL 且 input 为 JSON 对象（dict 或可解析
  的 object 字符串）时取 input，否则显式降解 None（非 TOOL 观测的 input 永不被
   reinterpret 为参数；不满足「不捏造缺失字段」红线的方向全部拒绝）。
- **F2** `kernel/features.py::loop_count_for(spans, exclude_kinds=frozenset())`
  （extract 默认不排除，语义不变）+ `detect.l4_contract` 新增本体旋钮
  `loop_grouping` validator（spec `exclude_kinds=llm;process`，分号分隔）：
  声明时按策略重算 loop，经 struct 增传 `loop_count`/`loop_exclude_kinds`，
  score 一律改用 struct 生效值。默认（未声明）= 旧行为。
- **F3** `number_traceable` validator spec 增 `floor=`（缺省 `TR_FLOOR=0.5`）；
  **本体未声明该 validator 时 traceable_viol 与 t0 门均不生效**（tier0 零约束
  语义：无声明契约即无违约）；floor 经 struct 传值，score 不再持有硬编码门槛。
- **F4** `intent_encoder.encode()` 按 `FLUSH_CHUNK=64` 分块 encode + `put_many`
  增量落盘：峰值内存有界，后续块失败不丢已完成块。

**bench 字节门禁（kernel 改动红线）**：8/8 regime ALL-PASS 且
`metrics.json`（除 `code_hash`/`wall_s`/`timings`）与 `scores.jsonl` 和已提交
`reports/` **逐字节一致**（第三轮复核跑
`--out platform/var/bench_verify_final`）。bench ontA/ontB 声明
number_traceable 且不带 floor（取缺省 0.5 = 旧硬编码值）、不声明 loop_grouping
（取默认不排除）⟹ 零漂移。

**复现验证**（业务 YAML：v2，`number_traceable min_ratio=0.25,floor=0.2` +
`loop_grouping exclude_kinds=llm;process`；R2 14.5 min + R1 8.7 min）：

| 指标 | 修复前 | 修复后 |
|---|---|---|
| 告警率（Day2 1748 条） | 89.3% | **31.3%**（547 条，abstain 88） |
| loop_runaway 门 | 237 | **0** |
| t0_result_broken | 381 | 203 |
| t2_untraceable_number | 661 | 29 |
| t1_unfinished | 44 | 44 |
| 主因 Top3 | untraceable 840 / runaway 651 | untraceable 230 / bash:dur 208 / unfinished 47 |

tool_name/tool_params 覆盖率 0% → 100%（55665/55665、55664/55665，唯一例外
显式 None）。F1 新增 6 个平台测试（opencode 形态 / JSON 字符串 input / 非对象
input 降解 / metadata 优先级 / 非 TOOL 不受影响 / 缺失仍 None）；F4 新增分块
落盘回归测试。平台全量 unittest 通过。

**剩余告警定性（抽样）与终态复测（2026-12-09 第二轮，用户选定）**：

- **t0/t2 溯源类 232 条（13.3%）**：答案数字在 tool 输出中找不到出处。根因是
  方法论边界：评审答案的数字源于 diff 内容（llm input 侧），kernel 溯源池只收
  tool/retrieval output。v2（min_ratio=0.25,floor=0.2）下这类告警一个都压不掉
  ——**声明了该 validator 就必然结构性误报**。
- **终态 = 业务本体 v3 移除 `number_traceable`**（只改 YAML、零代码，F3 的
  「未声明即不生效」语义直接兑现）：复现实测告警率 31.3% → **18.5%**（324/1748），
  硬门只剩 t1_unfinished=44，溯源规则证据清零；`traceable_number_ratio` 降级为
  纯统计指标（L1/L2 与 O 维 graded 通道仍在，弱信号保留在分数中、不再驱动告警）。
- **bash:dur 209 条（12.0%，终态主因）**：长时 bash span 的统计离群（构建/分析
  脚本分钟级属正常），弱信号类，保留。
- **unfinished 44~45 条（2.5%）**：会话无显式终止步骤 + missing_field_ratio 极高
  （z≈50，插件字段缺失），保留观察。

**被拒方案（全部实测否决）**：

- F2 初版「无条件跳过 `tool_params=None` 的 span」：R1 的 guard loop 真值全灭
  （recall 1.0→0.857），且 2138/4000 条 R1 记录的 S 漂移。
- F2 二版「无条件排除 llm kind」：R8 的 `correlate_events` loop 真值全灭
  （recall 1.0→0.81）。
- score 直接读 ontology 取 floor：破坏「score 只经 struct 消费契约」的分层
  （与 `unfinished` 等既有通道一致的做法是 struct 传值）。
- t0 门保留硬编码 `TR_FLOOR`：validators 对该门形同虚设，业务校准无效。
- 在适配器把 llm input 回填为 tool_params：违反「不捏造缺失字段」红线，且
  opencode 的 llm 观测 input 是提示词不是参数。

---

### 7.18 ★决策：意图编码器设备可配置（默认 CPU，内网 GPU 设 `cuda:0`，2026-12-10 用户拍板）

**背景**：内网主机有 8 块 NVIDIA V100。R2 耗时几乎全在编码线性项（CPU 冷编码
0.163 s/条，opencode 2 天窗口预热实测 327.7 分钟）；聚类/detect/score 是
kernel 标准库 CPU 工作，GPU 无法加速。冷缓存 R2 在 CPU 上是小时级，V100 单卡
批推理预期 50–200 texts/s，把冷启动压到分钟级。

**定案**：

- `TRAJ_ENCODER_DEVICE` env（默认 `cpu`；只支持 `cpu` / `cuda` / `cuda:<n>`），
  经 `configure_engine_from_env` → `load_intent_encoder` → `SentenceTransformer(
  device=...)`。单进程单卡即可，不做 8 卡池。
- **设备门控放构造函数**：`cuda:N` 但 torch 为 CPU-only 或索引越界 ⟹ 抛
  EncoderContractError 且**服务启动失败**——沿用「无静默降级」红线，绝不
  静默回退 CPU。
- **缓存指纹隔离**：CPU 与 CUDA matmul 在 ~1e-6 浮点级不同；`device` 非 `cpu`
  时进 `encode_config`（参与缓存指纹），GPU 向量与历史 CPU 向量存不同 key，
  同一缓存池不可能混两种数值基。`cpu` 设备的指纹与升级前逐字节一致（
  `encode_config` 不含 `device` 键），CPU 存量缓存升级不重算。
- Run provenance：`model_assets_json.intent_encoder` 新增 `device` 字段。

**被拒方案**：

- 8 卡 `encode_multi_process` 池化：单卡对当前数据量已足（opencode 2 天窗口
  distinct 文本仅 ~721），池化要重构懒加载 + 编码锁的模型生命周期，改动/风险
  与收益不匹配。
- 离线预热脚本（GPU 灌缓存、服务仍 CPU）：只能预处理已入库文本，未来新
  intent 文本仍会走 CPU 现算 miss 路径，治标不治本。
- device 无条件进 `encode_config`（含 `cpu`）：缓存指纹全量旋转、CPU 存量
  缓存报废，不必要。
- fp16/半精度推理加速：向量的数值基改变且对聚类无需求，保持 float32。

**影响**：仅平台层（`platform/app/intent_encoder.py` / `encoder.py`），
kernel 与 `code_hash` 闭包不变；bench 八档与 `reports/` 无需任何重跑。
内网侧动作：装 CUDA 版 torch wheel → 设 `TRAJ_ENCODER_DEVICE=cuda:0` →
重启服务（首次冷启动是 GPU 编码）。

---

## 8. 待决清单

| # | 议题 | 状态 | 备注 |
|---|---|---|---|
| A | ~~cohort 选择器概念~~ | **已定稿** | 1:1 之后简化，见 §5.3 |
| B | ~~范式扫描~~ | **已删除** | 被 §6 的零阈值准入自检取代，F5 实测支持 |
| C | 凭据放 L0 而非本体 YAML | **待用户点头** | 理由是版本学（§3.3）；明文本身遵从决策 2 |
| C2 | ~~§6.3 把 `foreign_ratio > 0` 的轨迹排除出告警流~~ | **已作废（2026-11-11，§6.5 实测）** | 原依据「不排除则 5% 污染即跌破 0.80 门禁」是在 **FULL 本体**（声明 `required_steps`）上测的；该字段已删。`platform/slimcap.py` 在真正的 SLIM 本体上重测：**六臂 `topk(15) precision` 恒为 1.0**（§6.5.2），且钉 cap 5 已把 20% 污染吸收到与干净对照不可区分（§6.5.3）。**运行期 misrouted 桶 / B7 独立通道 / F4 第三栏一并删除**；~~`foreign_ratio` 降为 B1 预检的一个建议数字（§6.5.6）~~ **★第三次修订：`foreign_ratio` 判据本身亦已删除，预检 9 项 → 8 项（§6.5.7）** |
| D | 6 个 metadata 字段的埋点要求能否强加给租户 | 待确认 | §4.3 |
| E | 5 类 `kind` 与 10 类 observation `type` 的映射 | 待确认 | §4.1；SPAN/CHAIN/EVENT 需 name 规则 |
| F | org-scoped key 在 UI 何处铸造、Cloud 各档是否都开放 `POST /projects` | **待实测** | F1 的唯一未验证点 |
| G | 前端模块清单在多租户下重排 | 待做 | 原清单产出于前提修正前，缺租户层；§6.4 已给出增删 |
| G2 | 近邻范式（同 agent 换几个工具）在混流量下的行为 | **未测** | F5 只覆盖结构互异范式；唯一值得补 regime 的点 |
| H | REST 接口清单 | **阻塞中** | 形状由 §4 映射表决定，顺序不可颠倒 |
| I | `ontology_id` 一致性断言 + 补成第 23 条不变量 | 待做 | §3.4-c；改 `bench/invariants.py` 不在 hash 闭包内，可随时做 |
| J | 适配器必须处理的四个陷阱 | 待做 | `fields` 字段组 · `isRootObservation` · 两处静默截断 · Legacy API 11-16 下线 |
| K | ~~部署形态~~ | **已定稿（2026-11-11，两次）** | 一套部署只对接一个 Langfuse 实例 ⟹ `base_url`/`profile` 部署级、接入流程 9 步→8 步、注册表单无 profile 选项。**第二次简化**：profile 由**启动参数 `--profile`** 选定，`platform.yaml` 删除，运行时只做**一次 `health` 版本核对**（不做逐端点探测、不做周期重探）。见 `MODULES.md` §1.2.1 / §1.5 |
| K2 | ~~「capabilities 填错会静默算错」~~ | **已证伪（2026-11-11）** | 逐个开关推演：能力错配一律表现为 **404**（响亮），不是静默。真正的静默失效来自 `field_groups` / `expandMetadata` / `usage_key_map`，归 **B1 适配度预检**。推演表见 `MODULES.md` §1.5 |
| M | 意图视图**未白化** k-means 在真实 embedding 几何上的退化风险 | **★新发现，未处置** | §7.5(b)。基准几何被调平过（`ari_km == ari_iso == 1.0000`）⟹ **现有 8 档测不出这个风险**。最便宜的一步：M2 接真实数据后立刻量一次 `PR = (Σs²)²/Σs⁴` |
| N | 是否给意图视图加**逐维白化** | **待 M 的实测结果** | §7.5 缓解 1。`cluster.py:611 pooled_var()` 已在算逐维 pooled 方差，纯 stdlib 可实现；代价是 `code_hash` 变 ⟹ **重跑 8 档刷新 `reports/*`（约 12~15 min，§7.7 已更正：不涉及 `SAMPLE.md`）**。**在新增「敌对几何」regime 之前无法验证收益** |
| O | 方法论文档声明 HDBSCAN + UMAP，内核实为 k-means + UPGMA | **已记录（§7.1），文档不改** | 方法论设计文档属**冻结交付物**不得修改；分歧已由 `bench/contract.py:59` 登记为 SUBSTITUTION。**答辩口径见 §7.1「辩护要点」** |
| P | ~~L1 `pattern_count` 字段~~ | **已删除（2026-11-11，实测否决）** | §7.6。cap 机制**保留**并降为 L2 常量 `PATTERN_CAP_NDEC_DEFAULT = 3`（→ cap 5，与已发表基准同配置，`code_hash` 不变）。六条理由中两条是 `capexp.py` / `asymexp.py` 的实测。**「平台提案→业务确认」流程一并作废**（B1/B10/F1 相关条目已同步） |
| Q | 数据驱动「支撑度下限」替代 cap | **已否决（实测）** | §7.6.1。任何非零下限都在 8 档里的 6 档把 k 塌到 2（真值 3），径直撞进唯一会破门禁的方向。**不要再提** |
| R | 生产如何发现「租户真实工作流数 > 5 而被静默欠切分」 | **已定：推迟到 M2 之后，与 S 一起做（2026-11-11 用户决定）** | §7.4.3 / §7.6.2。生产算不出 `ari_pattern`（无 ground truth），需要一个 **L2 代理诊断**（cell 内条件分布双峰检测）。⚠ **现有基准无法验证它** —— 基准里同 intent 的 pattern 本就不双峰（f1 在欠切分时反而更好，8 档里 6 档如此）。与 §7.5(b) 的 PR 诊断同属「接了真实数据才能做」 |
| S | ★`cluster.py:468-472`「过切分便宜、欠切分不可恢复」需按实测改写 | **已定：本轮不改内核，推迟到 M2 之后与 R 一起做（2026-11-11 用户决定）** | §7.4。该注释在 `code_hash` 闭包内，改它 = 断 hash ~~+ 重生成 8 份 `SAMPLE.md`~~ → **★按 §7.7 更正：只需重跑 8 档刷新 `reports/*`（约 12~15 min）+ 手工改 `README.md:387`/`:402` 两处散文**。因为**只改注释**，重跑后所有指标值应逐一不变、只有 hash 行变（这一点必须验证，不能假设）。**结论本身已由 `asymexp.py` 48 次全流程重跑修正**，文档侧已记录；内核注释是否同步改写请用户决定 |
| L | ~~v1 映射器在 v4 开发环境里不可达 ⟹ 只能靠 fixture 验证~~ | **已关闭（2026-11-12）** | 首版只支持 Cloud v4 + 自托管 v4，读取统一走 Observations v2；自托管 v3 与 legacy v1 适配器延后，无 fixture 硬截止 |
| T | ~~★F3 显示 `cell_size_min` / `cell_size_max` 的**跨 run 趋势**~~ | **已否决（2026-11-11，`platform/freezeexp.py` 实测）** | §6.5.8。提出它时依据的模型（「外来轨迹被吸进干净 cell、静默压扁分类学」）**是错的**：R1 冻结结构下外来流量 **100% 进弃权桶**（`nov_B = 1.0000`、`B_absorbed = 0/1333`），`n_cells` 六臂恒 **8**、`cell_size_min/max` 恒 **29/630** ⟹ **趋势线是一条恒定平线，不可能跳变**。而塌缩真正发生的地方（污染 > **~24.2%** 触发 R2）**必产 lineage** 并报「合并」。**两个 regime 都用不上它。** 附带修正：这两个数并不在聚类制品里（只有 `n_cells` 在 `metrics.json`） |
| U | ★★**R1 必须真的冻结结构**（load-bearing，不是文档措辞） | **新增强制项，排进 M1 出口验收** | §6.5.8 结论 5。`bench/runner.py:210` 永远从头调 `cluster_views`，`kernel/` 里**没有** `structure_version` ⟹ 若 B3/B4 每天直接重跑，**每一天都是一次 R2**，slimcap 的 `n_cells` 8 → 4 就会每天发生一次、lineage 每天报一堆「合并」。B3 必须持久化冻结状态（质心 / medoid / `sigma2` / `geo_cut` / singleton 集 / `memcons`），B4 必须提供「只贴标签」路径。**验收判据**：`platform/freezeexp.py` 的自检 —— 冻结贴标签在学结构那批数据上重放，必须**逐条逐键**复现内核 `cluster_views` 的输出（实测 2000 条 × 10 键 PASS） |
| V | 拉取配额截断与 R2 训练采样的排序语义（trace ID 字典序 → 时间优先） | **暂缓（2026-12-03 用户决定：记录不改）** | §7.15。届时方向：截断按 `ts_start` 降序取最近 N 条、R2 采样按 `ts_start` 排序成时间等间距。平台层改动，`code_hash` 不变，但选中集合变 ⟹ 结构版本变，需补测试 |

### 8.1 ★M2 批次（2026-11-11 用户决定：S 与 R 都不在本轮动，攒到真实数据落地后一起做）

**三件事共享同一个前置条件，也共享同一次重跑成本，所以合批是对的：**

| 项 | 为什么必须等 M2 | 落地后要做什么 |
|---|---|---|
| **M**（§7.5(b) 未白化 k-means 的 PR 诊断） | 需要**真实句向量**才能量 `PR = (Σs²)²/Σs⁴`；基准几何被调平过（`ari_km == ari_iso == 1.0000`），在基准上量恒为 0 | 一行诊断代码。**建议仍排为 M2 的第一件事**（它不依赖任何待决决策） |
| **R**（欠切分的 L2 代理诊断） | 需要**真的双峰的 cell** 才能验证检测器有效、而不是空转。基准里同 intent 的 3 个 pattern 差在动作序列、不差在时延/token 分布，合并后是**宽但单峰** ⟹ 今天写完只会报「无可检」，无法区分"有效"与"惰性" | cell 内条件分布双峰检验（dip test，或 1 成分 vs 2 成分拟合优度）；触发则抬该租户的 cap 并走 R2 重聚类 |
| **S**（改写 `cluster.py:468-472` 注释） | 单独改它要**独付一次** `code_hash` 断裂 + 重跑 8 档刷新 `reports/*`（约 12~15 min，§7.7）。若 M/R 的结论最终也要动内核，这次重跑就白付了 | 与 M/R 的内核改动**合并成一次** `code_hash` 变更；重跑后必须验证「只改注释 ⟹ 所有指标值逐一不变、只有 hash 行变」，不能假设 |

**⟹ 本轮对 S / R 一律不动手。** 但 S 的**结论本身已经生效**：`platform/` 四份文档里的不对称论断
已按 `asymexp.py` 的实测改写（§7.4）。**在 M2 之前读到 `kernel/cluster.py:468` 那段注释时，
以 §7.4 的实测表为准，不要以注释为准** —— 注释说的「欠切分下游任何地方都不可恢复」
已被实测限定为「不可恢复的是分类学保真度，不是检测」。

---

**可立即开工、不需要任何用户决策、也不需要 Langfuse key 的第一块代码**：
`TraceSource` 抽象 + `JsonlTraceSource`（读 `data/bench_v1/*/traces.jsonl`），
把基准注册为平台内部租户，让它走与生产完全相同的代码路径。

~~同时把 §6.1 的 `foreign_ratio()` 落成准入自检。~~
> **★这半句已作废，历经两次修订后彻底删除（2026-11-11，§6.5.7）。**
> 演进：v1「落成准入自检」（隐含运行期排除）→ v2「落成 B1 预检的一个建议项，零运行期效果」
> → **v3「不落」**。`foreign_ratio` 不进入生产代码库，参考实现只留在
> `platform/mixexp.py` / `platform/slimcap.py` 两个 post-hoc 实验脚本里。
> ⟹ **`TraceSource` + `JsonlTraceSource` 现在是本文档尾部唯一一块「可立即开工」的代码。**
