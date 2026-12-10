# 内网部署记录（活文档）

> 状态：随工程开发持续补充，不在当前阶段一次性编写完整部署手册。
> 目标：当平台进入内网部署时，本文能回答「需要哪些组件、哪些版本、如何初始化数据、如何启动、如何验证」。
> 内网迁移、凭据隔离、发布包迁移与 AI 工具/模型接管总流程见
> [`INTRANET_HANDOFF.md`](INTRANET_HANDOFF.md)。

## 1. 部署范围

| 项 | 首版决策 | 记录状态 |
|---|---|---|
| Langfuse | Cloud v4 或自托管 v4 | 已定；自托管 v3 延后 |
| 平后端 | FastAPI `0.115.6` + Uvicorn `0.34.0` | M1 最小闭环已实现 |
| 前端 | Node.js `24.x` + Vite `6.0.7` + React `18.3.1` + ECharts `5.6.0` | M1 最小闭环已实现 |
| 数据库 | SQLite（内置于 Python 3.11） | 当前契约：23 张表，schema v12 |
| Embedding | 待定 | 选型后记录模型名、版本、维度、输入截断规则与哈希 |

## 2. 持续记录规则

后续每个开发阶段涉及以下内容时，必须同步更新本文：

1. **三方件与版本**：数据库、Web 框架、驱动、序列化库、前端构建工具、图表库等。
2. **数据库初始化**：建表 DDL、迁移脚本、索引、约束、初始化数据。
3. **模型资产**：embedding 模型名、版本、维度、缓存策略、输入长度限制、产物哈希。
4. **启动与配置**：`--profile`、`--base-url`、环境变量、profile 文件、租户档案。
5. **验证命令**：部署后连通性检查、版本核对、M1 基准位级复现、核心接口冒烟测试。
6. **升级影响**：组件或模型变更对 `code_hash`、`structure_version`、历史分数可比性的影响。

## 3. 当前已确定事项

- 首版 profile 仅包含 `cloud-v4` 与 `selfhosted-v4`。
- 一套平台部署只对接一个 Langfuse 实例。
- `Organization = 租户`，`Project = 本体`，一个 project 只承载一类 agent 轨迹。
- 基准数据集不导入 Langfuse，通过 `JsonlTraceSource` 作为平台内部租户接入。
- M0 已冻结 `platform/contracts/openapi.yaml`、`platform/contracts/schema.sql`、
  `platform/config/endpoints.yaml` 与两份 v4 profile。
- M1 后端运行依赖：
  - Python `3.11.x`
  - `fastapi==0.115.6`
  - `uvicorn[standard]==0.34.0`
  - `PyYAML==6.0.3`
  - 运行期传递依赖：`pydantic==2.14.3`、`starlette==0.41.3`
- M1 前端依赖：
  - Node.js `24.19.0`（内网可按 `>=24 <25` 准备）
  - `vite==6.0.7`
  - `react==18.3.1`
  - `react-dom==18.3.1`
  - `echarts==5.6.0`
  - TypeScript `5.7.2`
  - 锁文件：`frontend/package-lock.json`
- M1 启动：
  ```powershell
  python -m pip install -r requirements.txt
  python -m uvicorn platform.app.service:app --host 127.0.0.1 --port 8000
  ```
  或使用启动参数封装：
  ```powershell
  python -m platform.app.cli run --profile selfhosted-v4 --base-url http://langfuse.internal --db platform/var/traj-engine.db
  ```
- M1 前端启动：
  ```powershell
  cd frontend
  npm install
  npm run dev
  ```
  开发代理默认指向 `http://127.0.0.1:8000`。
  生产构建：
  ```powershell
  cd frontend
  npm run build
  ```
- M1 数据库初始化：
  - 默认库：`platform/var/traj-engine.db`
  - 建表语句：`platform/contracts/schema.sql`
  - 应用启动时自动执行；本地运行产物目录已 gitignore
  - 推荐部署前显式执行：
    `python -m platform.app.cli init --db platform/var/traj-engine.db`
- M1 已验证：
  - 5 个 YAML 契约解析通过
  - SQLite DDL 建表 23 张通过
  - R1 全量 4000 条 Run 成功
  - `reports/R1/scores.jsonl` 位级复现通过
  - 前端 `npm run build` 通过
- M2 新增后端源（无新增三方件）：
  - `LangfuseTraceSource` 使用 Python 标准库 `urllib.request` 访问
    `GET /api/public/v2/observations`，通过 `platform/config/endpoints.yaml`
    与 v4 profile 装配 URL 和请求参数。
  - `LangfuseOTLPTraceIngestor` 使用 Python 标准库访问
    `POST /api/public/otel/v1/traces`，携带
    `x-langfuse-ingestion-version: 4`；仅用于开发环境播种与连通性自检。
  - 配置加载支持仓库根目录 `.env`，可设置
    `LANGFUSE_BASE_URL`、`LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY`；
    `.env` 已被 gitignore，真实凭据不得入库。
  - 本阶段验证命令：`python -m unittest discover -s platform/tests -v`
- M2 真实 Cloud v4 冒烟：
  ```powershell
  python platform/scripts/langfuse_v4_smoke.py --profile cloud-v4 --wait-seconds 10
  ```
  脚本会写入一条固定 `trace_id`、3 个 span 的开发轨迹，等待异步 ingestion
  落库后按时间窗读回，输出 kind/action/tool/model/token 映射结果。
  已实测通过：`agent`、`tool`、`llm` 三类 span 均保留，工具名、模型名与
  prompt token 可读回。
- M2 真实 Project 生产 Run 冒烟：
  ```powershell
  python platform/scripts/langfuse_production_smoke.py --profile cloud-v4 --project-name development_env --minutes 30 --limit 20
  ```
  脚本会注册/复用租户与 Tier 0 本体，从 Langfuse 拉取时间窗内轨迹，执行
  生产算法壳并落库。已实测 `run-1a703e4a8c584836` 成功：20 条轨迹、1 个
  cell、冷启动降级 true、`code_hash=2064664e6aa5fb46`。
  该脚本仅用于开发验收，不是业务方日常入口。
- M2 千条级基准导入与非冷启动验证：
  ```powershell
  python platform/scripts/langfuse_benchmark_import.py --profile cloud-v4 --regime R1 --count 1000 --batch-size 50 --wait-seconds 30 --spread-seconds 3600 --id-offset 400000000000
  python platform/scripts/langfuse_production_smoke.py --profile cloud-v4 --project-name development_env --minutes 120 --limit 1000 --id-offset 400000000000 --id-count 1000
  ```
  第一条命令写入 1000 条基准轨迹并读回校验；第二条命令只分析该 ID 段，
  避免混入同项目中的历史导入数据。已实测 `run-35339336f1e24ab4`：
  1000 条轨迹、5 个 cell、冷启动 false、40 条告警、85 条弃权、平均分
  89.9738。
  Cloud OTLP ingestion 为异步落库；子观测可能先于根观测可见，因此读回
  路径会跳过并统计 incomplete traces，等待后再执行 Run。
- M2 后续 R1 行为：首跑或兼容旧结构时会生成/重建冻结结构；之后同一本体
  的 R1 Run 复用 `structure_versions` 中当前 active 版本，不再新建结构。
- 本地 1000 条 R1 基准复验：首跑 R2、复跑 R1，逐条
  `trace_id / cell / novelty` 完全一致，`code_hash=2064664e6aa5fb46`。
- M2 新增 REST 能力：
  - `POST /api/v1/tenants`：注册 Langfuse org/project 与项目 API key。
  - `POST /api/v1/ontologies`：创建 Tier 0/Tier 1 本体占位。
  - `POST /api/v1/ontologies/{id}/prechecks`：拉取近 7 天样本并执行适配度预检（E4 起 15 项）。
  - `GET /api/v1/ontologies/{id}/versions/current`：查看当前不可变本体版本。
  - `POST /api/v1/runs` 支持 `source=langfuse`，按时间窗发起真实数据 Run。

## 3.1 M3 Score 写回部署记录

- 无新增数据库表、三方件或 embedding 模型；复用 SQLite 表
  `run_steps` 记录写回结果。
- 新增后端源：
  - `LangfuseScoreWriter` 使用 Python 标准库访问
    `POST /api/public/scores`。
  - endpoint 与批量大小由 `platform/config/endpoints.yaml` 的
    `endpoints.scores.create` 与 `limits.scoresCreateBatchSize` 配置。
- 写回内容：每条 trace 三个 Score
  （`traj-engine-total-score` / `traj-engine-alert` /
  `traj-engine-abstain`），批量默认 100，自动重试 429/5xx。
- 失败语义：默认 `score_writeback` failed 不影响 Run succeeded；
  `writebackStrict=true` 时升级为 Run failed。
- 验证命令：
  ```powershell
  python -m unittest discover -s platform/tests -v
  python platform/scripts/langfuse_production_smoke.py --profile cloud-v4 --project-name development_env --minutes 240 --limit 1 --id-offset 400000000000 --id-count 1 --write-scores
  ```
- 真实 Cloud v4 已验证：直接写回 1 条 trace 的 3 个 Score，
  返回 `accepted=3 / rejected=0`。同一脚本的完整读-算-写链路在当前
  代理环境下读取阶段可能挂起；这是开发网络问题，不代表 Scores API
  写回失败。

### 3.1.1 M3 人工复核队列部署记录

- 新增数据表：`review_queue_items`，记录 Run、trace score、Langfuse
  queue item 与人工复核导入结果的映射。建表语句在
  `platform/contracts/schema.sql`，应用启动时自动创建。
- 新增后端源：`LangfuseAnnotationQueueClient`，使用 Python 标准库访问：
  - `GET/POST /api/public/score-configs`
  - `GET/POST /api/public/annotation-queues`
  - `GET/POST/PATCH /api/public/annotation-queues/{queueId}/items`
  - `GET /api/public/v3/scores`
  所有 URL 均由 `platform/config/endpoints.yaml` 装配。
- 平台自动创建的复核资产：
  - 队列：`traj-engine-review`
  - categorical config：`traj-engine-human-verdict`
  - text configs：`traj-engine-human-label`、`traj-engine-human-comment`
- 无新增三方件、无 embedding 模型；人工结论最终落在 SQLite 表
  `human_reviews`。
- 真实 Cloud v4 验证记录：
  - queue id：`cmwdd9lhj000uad0khg1zb4zn`
  - queue item id：`cmwdd9uzi005rad0el1kr4rh5`
  - 已推入 1 条 trace、写入 1 条 `ANNOTATION` verdict Score、
    将 item 置为 `COMPLETED`，并可通过 Scores v3 按 `queueId + traceId`
    读回。

### 3.1.2 M3 告警预算部署记录

- 新增数据表：`alert_decisions`，记录每个 Run 内每条原始告警的
  优先级、全局排名、根因组、组内排名、状态与解释原因。建表语句在
  `platform/contracts/schema.sql`，应用启动时自动创建。
- 新增配置文件：`platform/config/alerts.yaml`。
  - `budgetPerRun`：每个 Run 的正式告警数，默认 5。
  - `maxPerGroup`：当前固定为 1，同组只放行一条代表告警。
  - `weights`：优先级各分量权重，当前实现读取配置用于展示，
    计算公式与配置保持一致。
- 无新增三方件、无 embedding 模型；计算在 Python 标准库内完成。
- Run 持久化后自动执行 `alert_budget` 步骤并写入 `alert_decisions`。
- REST：
  - `GET /api/v1/runs/{runId}/alerts`
  - `GET /api/v1/runs/{runId}/alert-candidates`
  - `GET /api/v1/runs/{runId}/alerts/summary`
  - `GET /api/v1/config/alerts`

M3.4 calibration deployment: [`M3_4_CALIBRATION.md`](M3_4_CALIBRATION.md).
- 前端路由：`#/runs/{runId}/alerts`。
- 1000 条真实 Cloud Run 验证：
  - 原始告警 40
  - 根因组 21
  - 正式告警 5
  - 预算外候选 16
  - 同组去重 19

## 3.2 M4 生命周期部署记录

- 新增数据表：
  - `lifecycle_schedules`：保存每个本体的调度策略、分析窗口、阈值与写回开关。
  - `lifecycle_evaluations`：保存每次评估的决策、原因、指标与创建的 Run。
  建表语句在 `platform/contracts/schema.sql`，应用启动时自动执行。
- 新增后端模块：`platform/app/lifecycle.py`，只依赖 Python 标准库与现有
  SQLite 存储层；无新增三方件、无 embedding 模型。
- 新增 REST：
  - `GET/PUT /api/v1/ontologies/{id}/lifecycle`
  - `POST /api/v1/ontologies/{id}/lifecycle/evaluate`
  - `GET /api/v1/ontologies/{id}/lifecycle/evaluations`
- 生命周期触发 Run 时复用现有 `POST /runs` 作业链路，并用
  `lifecycle:{ontologyId}:{evaluationBucket}:{scheduleUpdatedAt}` 作为幂等键；
  同一评估桶内重复触发会复用已创建的 Run。
- R2 结构演化复用 `cell_lineage` 表，无额外迁移。
- 前端新增路由 `#/lifecycle`；依赖仍是现有 React/Vite/TypeScript 栈。
- 验证命令：
  ```powershell
  python -m unittest platform.tests.test_lifecycle platform.tests.test_algorithm.ProductionAlgorithmTest.test_engine_creates_r2_structure -v
  cd frontend
  npm run build
  ```

### 3.2.1 M4.1 受控 R2 对账部署记录

- 无新增数据表、三方件或 embedding 模型。
- `GET /api/v1/runs/{runId}/lineage` 通过 SQL JOIN 补充新旧 cell 的
  `cellKey` 和 `size`。
- 前端新增 `#/runs/{runId}/lineage`，依赖现有 React/Vite/TypeScript 栈。
- 新增验证脚本：`platform/scripts/r2_lineage_validation.py`。
- 本地基准验收命令：
  ```powershell
  python platform/scripts/r2_lineage_validation.py --source benchmark --limit 40 --db platform/var/r2-lineage-validation.db
  ```
- 真实 Cloud v4 验收命令（需先配置 `LANGFUSE_PUBLIC_KEY` 与
  `LANGFUSE_SECRET_KEY`）：
  ```powershell
  python platform/scripts/r2_lineage_validation.py --source langfuse --profile cloud-v4 --project-name development_env --minutes 2880 --id-offset 400000000000 --id-count 1000
  ```
- 验收项：两个 R2 Run 成功、结构版本新增两个、第二个结构 active、
  第一个 Run 分数摘要不变、lineage 非空且 overlap 在 `(0, 1]`、
  kernel hash 不变。
- 本地基准实测（2026-11-13，40 条 R1 轨迹）：全部检查通过；
  生成 2 个结构版本、9 条 `continued` lineage，第一个 Run 分数摘要为
  `8034d5948a0b6bff80527971d60745ac5a7980648ee5ca4405d2742131d1e198`。
- 真实 Cloud v4 受控 R2 尝试在当前代理环境下读取 Langfuse 长时间无响应，
  已中断；与既有 M3 记录的 Cloud readback 网络问题一致，待网络恢复后执行。
- 真实 Cloud v4 复验通过（2026-11-13）：
  - `firstRunId=run-581704123cc249ee`
  - `secondRunId=run-991e8373bdf8442f`
  - `firstTraceCount=274`
  - `lineageEdgeCount=3`，全部为 `continued`
  - `firstScoreDigest=491ebf2a4a87f89bdfe9bbc33499b0fb0ec58f84a0881ac60b5a7c9025b9a5f4`
  - `structureVersionsBefore=7`，`structureVersionsAfter=9`
  - 全部检查项通过，`code_hash=2064664e6aa5fb46`
- 复验命令示例：
  ```powershell
  python platform/scripts/r2_lineage_validation.py --source langfuse --profile cloud-v4 --project-name development_env --window-start 2026-11-12T08:00:00Z --window-end 2026-11-12T09:30:00Z --id-offset 400000000000 --id-count 1000 --limit 1000 --page-size 100
  ```

### 3.3 M4.2 生命周期调度部署记录

- 新增数据表：
  - `scheduler_locks`：单实例租约锁，默认租约 120 秒。
  - `scheduler_scans`：每轮调度扫描审计与看门狗结果。
  建表语句在 `platform/contracts/schema.sql`。
- 新增配置文件：`platform/config/scheduler.yaml`。
  - `intervalSeconds=60`
  - `leaseSeconds=120`
  - `queuedTimeoutSeconds=900`
  - `runningTimeoutSeconds=86400`
- 无新增三方件、无 embedding 模型；调度器使用 Python 标准库线程。
- 启动命令：
  ```powershell
  python -m platform.app.cli --profile cloud-v4 --scheduler
  ```
  自托管环境可改为：
  ```powershell
  python -m platform.app.cli --profile selfhosted-v4 --base-url http://langfuse.internal --scheduler
  ```
- REST：
  - `GET /api/v1/scheduler/status`
  - `POST /api/v1/scheduler/evaluate-all`
- 前端路由复用 `#/lifecycle`，新增调度器状态与手动全量扫描入口。
- 验证：
  ```powershell
  python -m unittest platform.tests.test_scheduler -v
  cd frontend
  npm run build
  ```

### 3.4 M4.3 自动 R2 护栏部署记录

- 数据库变更：`lifecycle_schedules` 新增列
  `r2_min_novelty_traces INTEGER NOT NULL DEFAULT 50`。
  - 新库由 `platform/contracts/schema.sql` 创建。
  - 旧 SQLite 库在后端初始化连接时自动 `ALTER TABLE` 补列，默认值 50。
- 无新增数据表、无新增三方件、无 embedding 模型变更。
- 配置入口：
  - REST：`PUT /api/v1/ontologies/{id}/lifecycle` 的 `r2MinNoveltyTraces`。
  - 前端：生命周期页「R2 最小 novelty 轨迹数」。
- 该值表示自当前 active 结构生成后，成功 Run 中去重累计的 novelty 轨迹数
  门槛；0 表示关闭护栏。

### 3.5 M5.0 性能基线部署记录

- 新增脚本：`platform/scripts/performance_baseline.py`。
- 无新增数据库三方件、无新增数据表、无 embedding 模型变更。
- RunEngine 新增 `var_root` 参数；默认仍使用 `platform/var/runs`，生产行为不变。
- 压测临时文件位于 `platform/var/perf-*`，脚本结束后自动删除。
- 性能报告默认输出到 `platform/var/performance-baseline.json`，该目录已被
  `.gitignore` 忽略。
- 首轮实测与瓶颈分析见 `platform/M5_0_PERFORMANCE_BASELINE.md`。

### 3.6 M5.1 R2 抽样训练部署记录

- 配置文件：`platform/config/performance.yaml`。
  - `r2TrainingLimit: 0`：0 表示自动策略，正整数表示手动训练上限。
  - `r2AutoBudgetSeconds: 3600`：自动策略的 R2 耗时预算。
  - `r2FullCostPerTraceSeconds: 1.2` / `r2TrainingQuadraticCostSeconds: 0.006`：
    2026-12-02 按 bge-m3（CPU）生产 `run_steps` 分步计时重校准：全链路单条
    0.77–1.14 s（拉取+冷编码+评分+持久化+写回），结构学习二次项
    0.0032–0.0060（n=420/221），均保守取上沿；1 小时预算的全量训练口径
    ~680 条（校准前 ~424 条）。机器相关，目标硬件部署时必须用
    `calibrate_r2_cost.py` 重新标定（§3.19）。训练采样为确定性等间距选取，恰好
    取满训练上限且含首尾（2026-12-02 前为步长采样，上限接近总数时会过度
    缩减，见 DESIGN.md §7.13）。
- 生命周期配置表新增 `r2_training_limit` 字段，页面支持自动 / 手动两种模式。
- 自动策略在加载时间窗轨迹后决策：预计不超过 1 小时使用全量结构学习；
  超过预算则按剩余预算推荐训练样本数。全量轨迹仍使用冻结结构完成检测和评分。
- 无新增数据库三方件、无新增 embedding 模型变更。
- 10,000 条实测：R2 299.149s，R1 293.025s，SQLite 88,051,712 B，
  峰值内存 221,447,153 B。
- 100,000 条前仍需完成流式读取与分批持久化，避免一次性内存放大。

### 3.7 M5.2 流式评分部署记录

- `platform/config/performance.yaml` 新增：
  - `persistBatchSize: 500`
  - `scoreBatchSize: 1000`
- 无新增数据库表、无新增三方件、无 embedding 模型变更。
- RunEngine 直接流式写 `scores.jsonl`，数据库持久化按 `persistBatchSize`
  分批提交；Langfuse Score 回写改为迭代器消费。
- 实测 10,000 条峰值内存 197,650,611 B；100,000 条 R2 耗时
  4,560.980 s、峰值内存 1,934,930,761 B。
- 100,000 条内存未达 500 MB 目标，剩余瓶颈在内核 `detect_all` 全量
  `stage` 与 `feature_rows`；在“不改 kernel”的红线下无法继续压缩。

### 3.8 Project 轨迹配额部署记录

- `tenants` 表新增一列：
  - `max_traces_per_run INTEGER NOT NULL DEFAULT 2000000`
    （2026-12-03 用户决策由 100000 上调至 2,000,000；存量租户需经配额接口
    或 `store.update_project_quota` 同步，数据库默认值只影响新租户）
- 旧 SQLite 库在后端初始化启动时自动 `ALTER TABLE` 补列。
- 配置入口：`platform/config/performance.yaml` 的
  `projectDefaultMaxTracesPerRun`。
- REST 入口：
  - `POST /api/v1/tenants` 可在注册时覆盖默认限额。
  - `PATCH /api/v1/tenants/{tenantId}/quota` 可更新限额。
- 无新增三方件、无 embedding 模型变更。
- 每日 Run 数与并发 Run 数限制暂不实现。

### 3.9 R3 本体升版部署记录

- 无新增数据表、无新增三方件、无 embedding 模型变更。
- 复用既有 `ontologies.current_version` 与 `ontology_versions` 表。
- REST 新增：
  - `GET /api/v1/ontologies/{id}/versions`
  - `POST /api/v1/ontologies/{id}/versions`
  - `POST /api/v1/ontologies/{id}/versions/{version}/activate`
- 发布写入不可变 `ontology_versions`；激活仅更新
  `ontologies.current_version`。
- 历史 Run 的 `ontology_version_id` 不迁移、不改写，新 Run 使用激活后的
  当前版本。
- 前端新增 `#/ontologies/{id}/versions` 页面。

### 3.10 生产接入控制台部署记录

- 新增后端源：`platform/app/langfuse_admin.py`。
  - `LangfuseAdminClient` 使用 Python 标准库访问
    `GET /api/public/health` 与 `GET /api/public/projects`。
  - 端点仍来自 `platform/config/endpoints.yaml`，后端源不写 URL 字面量。
- 后端启动时读取当前 profile 与 `.env` 中的平台 key，调用 health 接口，
  并把返回的 Langfuse server 版本写入 `startup_records.langfuse_version`。
  - 网络失败不阻塞服务启动；记录 `skipped=1` 与失败原因。
  - 当前 Cloud v4 实测返回 `4.81.0`。
- REST 新增：
  - `POST /api/v1/langfuse/connection/check`：校验 key 与 Project 归属。
  - `POST /api/v1/onboarding/register`：校验通过后原子创建租户、
    Tier 0 本体与本体 v1。
- 前端新增 `#/onboarding` 生产接入控制台：
  - 填写 Langfuse org/project/key 与本体信息。
  - 支持连接校验、注册、查看已接入业务、进入本体版本管理。
  - Run 发起页新增租户/本体选择、R1/R2/R3 类型选择、时间窗输入，
    并区分「基准数据集 R1~R8」与「Langfuse Run 标识」。
- 无新增数据库表、三方件或 embedding 模型；复用 `tenants`、
  `ontologies`、`ontology_versions`、`startup_records`。

### 3.11 轨迹门禁明细部署记录

- 数据库变更：`trace_scores` 新增可空列 `gates_json TEXT`。
  - 新库由 `platform/contracts/schema.sql` 创建。
  - 旧 SQLite 库在后端初始化连接时自动 `ALTER TABLE` 补列。
  - `gates_json` 记录内核硬门禁命中项与乘数，例如
    `{"loop_runaway": 0.35, "t1_unfinished": 0.25}`。
- 无新增数据表、无新增三方件、无 embedding 模型变更。
- REST：`GET /api/v1/runs/{runId}/traces/{traceId}` 新增返回
  `gates` 与 `gateDeduction`。
- 前端轨迹详情页新增「硬门禁命中明细」，逐项展示门禁、触发条件、
  乘数与累计 G。

### 3.12 E2 意图编码器（bge-m3）部署记录

- **首个运行时模型资产**（2026-11-27）：离线 `BAAI/bge-m3`，revision
  `5617a9f61b028005a4858fdac845db406aefb181`，仅 dense embedding。
- **新增三方件**（`requirements.txt` 钉版，仅平台层；`kernel/` 保持纯标准库）：
  `torch==2.14.0`、`sentence-transformers==6.3.0`、`transformers==5.24.1`、
  `tokenizers==0.23.3`、`safetensors==0.8.0`、`huggingface-hub==2.5.0`、
  `numpy==2.4.6`、`scipy==1.17.1`、`scikit-learn==1.9.1`。
  Windows PyPI 的 torch wheel 即 CPU 版；内网主机从离线 wheelhouse 安装。
- **模型权重**：10 文件约 2.27GB，部署到 `platform/var/models/bge-m3/`
  （`platform/var/` 不入库、不进发布包）；SHA-256 清单入库于
  `platform/config/model_assets.json`，加载前逐文件校验，
  **缺失或不符拒绝加载并中止服务启动**（错误信息含修复指引）。
- **运行时配置**（env，随 `cli.py serve` 传入）：
  - `TRAJ_INTENT_ENCODER`：注册表条目名（如 `bge-m3`）；不设置则保持
    E1 行为（轨迹自带 `embedding` 字段，缺失即 Run 失败）。
  - `TRAJ_MODEL_ROOT` / `TRAJ_EMBEDDING_CACHE` / `TRAJ_ENCODER_BATCH_SIZE`
    （默认 32）：可选覆盖。
  - `TRAJ_ENCODER_DEVICE`（默认 `cpu`）：推理设备。内网 GPU 主机装 CUDA
    版 torch 后设 `cuda:0` 即用单卡跑 bge-m3（单进程单卡，不用 8 卡池）。
    请求 `cuda:N` 但该设备不存在（含 CPU-only torch 或索引越界）时**服务
    启动即失败并给出修复指引，绝不静默回退 CPU**。设备名只支持
    `cpu` / `cuda` / `cuda:<n>`，非法值同样失败。
- **GPU 向量口径**（2026-12-10 起）：CPU 与 CUDA 的 matmul 在 ~1e-6 浮点级
  不同；`device` 非 `cpu` 时参与 embedding 缓存指纹（`encode_config.device`），
  即 GPU 向量与历史 CPU 向量**存储在不同 key 下，永不可能混用**；`cpu`
  设备的指纹保持旧版本逐字节不变，升级不触发 CPU 缓存重算。部署内选一个
  设备后不再切换即可；Run provenance 的 `model_assets_json.intent_encoder`
  新增 `device` 字段记录当时设备。
- **embedding 缓存**：`platform/var/embedding-cache.db`（独立 SQLite/WAL，
  可随时删除，代价仅为重算）；缓存 key 绑定模型指纹 + 输入构造版本 +
  编码配置版本，跨模型/跨预处理不可能误命中。
- **资源实测**（开发机，CPU 4 线程）：离线加载 9.5s；短文本批推理
  9.1 texts/s（batch 32）；缓存命中 32 条 0.053s；常驻内存约 2.5GB
  （**不要在同一进程加载第二个实例**）。
- **对既有库的影响**：无 DDL 变更；`cohort_runs.model_assets_json`
  provenance 新增 `cache_fingerprint` 字段（JSON 内嵌，无需迁移）。
  旧空 embedding 冻结结构仍按 E1 门禁拒绝 R1 复用，需触发新 R2。
- **GPU 加速预期**（2026-12-10 决策）：R2 耗时几乎全在编码线性项
  （0.163 s/条 CPU 冷编码，opencode 2 天窗口预热 327 分钟）；V100 单卡
  批推理预期 50–200 texts/s，冷启动从小时级降到分钟级。8 卡 `encode_multi_
  process` 池化与离线预热方案被否（改动大/需运维衔接，DESIGN §7.18）。

### 3.13 E6 内网部署治理记录（2026-11-28）

**离线模型包组成与分发**：

- 包内容：10 个文件共 2.14 GiB（`pytorch_model.bin` 2.27GB + 9 个配置/分词文件），
  目录布局与 `platform/config/model_assets.json` 的 `weights` 键一一对应；
  稀疏/ColBERT/ONNX 线性层有意不含（dense-only，见注册表 `notes`）。
- 分发方式：整体拷贝 `platform/var/models/bge-m3/`（U 盘/内网共享/对象存储均可），
  目标机放置路径任意，以 `TRAJ_MODEL_ROOT` 指向；默认路径为注册表 `cache_dir`。
- 入库纪律：权重永不入 Git / 发布包 / 本体 YAML；SHA-256 清单入库于注册表。

**hash 校验（两道，均已实测）**：

1. 部署前人工校验（运维脚本，E6 新增）：
   ```powershell
   python -m platform.scripts.verify_model_assets --root <模型包目录>
   ```
   逐文件比对 SHA-256，输出资产指纹（当前 `e06d2e2362d5bb75`），
   缺失/不符退出码 1 并列出文件；全部通过退出码 0。
2. 服务启动门禁（E2 已有，E6 实测两种失败）：权重缺失 →
   `model weight file is missing: <path>; restore the offline model package...`；
   hash 不符（伪造 `pytorch_model.bin` 实测）→
   `model weight hash mismatch: <path> expected=... actual=...; refusing to load,
   re-install the approved offline model package`。两者均 `Application startup failed`，
   服务不进入服务状态。

**版本清单（内网交付基线）**：

| 组件 | 版本/标识 |
|---|---|
| Python | 3.11.x（开发机实测 3.11.0） |
| 平台三方件 | `requirements.txt` 钉版（FastAPI 0.115.6、uvicorn 0.34.0、PyYAML 6.0.3、torch 2.14.0、sentence-transformers 6.3.0、transformers 5.24.1、tokenizers 0.23.3、safetensors 0.8.0、huggingface-hub 2.5.0、numpy 2.4.6、scipy 1.17.1、scikit-learn 1.9.1） |
| 数据库 schema | v12（`schema_migrations` 表；`platform/contracts/schema.sql` 同步） |
| 内核 | `code_hash=d229ab802e5a01bf`（E3）；encoder 契约 `intent-encoder-contract-v1` |
| 模型资产 | `BAAI/bge-m3` revision `5617a9f61b028005a4858fdac845db406aefb181`，指纹 `e06d2e2362d5bb75`，1024 维 |
| 前端 | `frontend/package.json` 0.1.0；Node.js 24（实测 v24.19.0）+ npm 11 构建，`frontend/dist` 7.3MB |
| Langfuse | v4（Cloud us 区或自托管）；v3 API 已于 2026-11-16 下线，平台走 v2 Observations |

**资源实测（开发机 CPU，2026-11-28；E2 值见 §3.12）**：

- 冷启动至 `/api/v1/health` 可用：**44.5s**（含 torch 导入、权重 hash 校验与加载、
  schema 迁移检查；无 encoder 时约 5s）。
- 编码吞吐：真实意图文本 4.9 texts/s（batch 32，200 条）；E2 短文本 9.1 texts/s。
  规划容量时按 5 texts/s/实例保守估算。
- 内存：服务常驻 RSS 1.35GB，Run 期间峰值 2.0GB（单实例单编码器；
  不要同进程加载第二实例）。
- 磁盘：模型包 2.2GiB；SQLite 68MB（5.5 万行级历史）；embedding 缓存 5.5MB/232 条
  （约 24KB/条，万条约 240MB，可设上限或定期清理，删除仅代价重算）。

**冷启动端到端验收记录（本机按文档执行）**：`cli run` 冷启动 44.5s 健康 →
`cli smoke` passed → 真实 Cloud R1（50 trace）succeeded、非 degraded。
失败门禁两项（上文）同次实测。

**回滚矩阵**：

| 场景 | 路径 | 结果保障 |
|---|---|---|
| 应用整体回滚 | §4.4 通用流程（发布标签 + DB 备份） | 历史 Run/结构不可变，直接可用 |
| 停用 encoder（保留新代码） | `TRAJ_INTENT_ENCODER` 置空重启 | 已实测：无 encoder 的 R1 对 v15 结构显式失败并报修复指引（不静默降级）；需各本体触发一次无 encoder R2 重建结构；trace 自带 embedding 的项目不受限 |
| 结构版本回退 | 不支持手工 reactivate 旧结构（旧结构无指纹/维度不符，门禁拒绝） | 正确路径是目标配置下触发新 R2；旧结构记录保留只读 |
| 本体 YAML 回退 | `POST /api/v1/ontologies/{id}/versions/{version}/activate` 重新激活旧版本 | 已实测 v3→v2→v3；只影响后续 R2，R1 本体来自冻结结构不受影响 |
| 模型包回退/更换 | 替换目录 + `verify_model_assets` + 重启；换模型必须更新注册表并触发新 R2 | 缓存 key 绑定指纹，不会误命中旧模型结果 |

### 3.14 阶段 A 弃权率治理：intentKMode 部署记录（2026-11-28）

- 背景：E5 遗留弃权率 53%，根因为平 silhouette 下 bag-median 中位 k 双稳
  （完整根因链与证伪杠杆见 `DESIGN.md` §7.11）。
- `platform/config/performance.yaml` 新增：
  - `intentKMode: stability`：R2 训练时意图簇 k 的选择模式。允许值
    `bag-median`（内核默认，bench 冻结行为）与 `stability`（按逐包共识稳定度
    S(k) 选 k，生产修复值）。非法值启动即 `ValueError`。
- 生效范围：**仅 R2 训练聚类**；R1 复用冻结结构只贴标签、不重选 k，不受该键
  影响。切换模式后需对各本体触发一次新 R2 使结构按新模式重建。
- 无 schema 变更、无新增三方件、无 embedding 模型变更；`code_hash` 随
  `kernel/cluster.py` 变更升版，bench 默认模式产物经实测字节不变
  （scores.jsonl 8/8 sha 一致，matrixcheck 差异仅为 report.md 头部
  code_hash 行，按流程再发布）。
- 回滚：`intentKMode` 改回 `bag-median` 重启 + 触发新 R2；旧结构记录保留只读。

### 3.15 阶段 B：Langfuse 摄取确定性去重（2026-11-30）

- 背景：Cloud v2 observations 接口会重复返回同一观测 id（实测 160 个，仅
  `startTime`/`endTime` 不同），导致摄取结果随分页顺序不确定（root 重复 →
  轨迹被判 incomplete 丢失；span 重复 → 同一 span 出现两次）。
- `platform/app/langfuse_source.py`：按观测 id 分组去重，非时间字段冲突判
  incomplete（显式计数），否则按 `(startTime, endTime, canonical-json)` 取
  首条；`traversal` 新增 `duplicate_observation_ids`/`conflict_trace_ids`。
- 无 schema 变更、无新增三方件、无 embedding 模型变更；`code_hash` 不覆盖
  `platform/app/`，bench 无需再发布。
- 验证：`test_langfuse_source.py` 13/13（含页序无关确定性、冲突判
  incomplete、冲突丢整条轨迹三例）；真实 Cloud 同窗两轮拉取字节一致
  （见 `platform/var/b1_dedup_verify.log`）。

### 3.16 阶段 C：演示环境数据复活与调度巡检（2026-11-30）

- **数据复活**：`platform/scripts/langfuse_benchmark_import.py --regime R1
  --count 1000 --id-offset 1024 --spread-seconds 21600` 向 Cloud 导入 1000 条
  R1 合成轨迹（id 自 0x400 起，避免与历史批次 0/256/512/768 冲突），
  时间戳散布当天 00:41–06:42 UTC；导入后 1000/1000 回读一致
  （`platform/var/c1_import.log`）。
- **调度器根因与恢复**：调度线程仅在 `--scheduler` 或 `TRAJ_SCHEDULER=1`
  时启动。此前多次重启（含维护窗口）均未带旗标，服务本身正常但调度完全
  停摆——**不产生任何报错**，唯一可观测信号是
  `GET /api/v1/scheduler/status` 的 `threadAlive=false` 与
  `scheduler_scans` 最新时间停滞。带 `--scheduler` 重启后恢复，巡检确认
  `threadAlive=true`、扫描按 60s 间隔推进、watchdog 失败数为 0（积压
  清理前）。该检查项已写入 `USAGE_GUIDE.md` §3.4.2 巡检要点。
- **巡检观测序列（均符合设计）**：
  1. 恢复后首轮评估 `created_r2`（alert_rate_threshold，
     run-fb7de9fd15374288）→ 新结构 v17 自动激活、v16 退役；
  2. 正常 `skipped/not_due` 交替；
  3. 临时 `intervalHours=0.05` 触发 `created_r1`（interval_due，
     run-c5fc8dff28394aa8，succeeded，52 命中/5 发出）；
  4. 2026-11-30T07:57:16Z 全量 PUT 恢复生命周期配置
     （`intervalHours=12`、`r2AlertRateThreshold=0.05`、
     `writebackToLangfuse=true`、`r2TrainingLimit=0`，GET 回读核对一致）；
  5. 07:57:55 扫描按护栏 `created_r2`（alert 率 5.2% ≥ 0.05，
     run-3f24ff4791cc4b86）。
- **发现 1（0.05h 间隔引发建 Run 风暴，处置完毕）**：`intervalHours=0.05`
  期间评估桶每 3 分钟翻转（`evaluationBucket = floor(now/interval)`），
  幂等键随之变化 → 每 3 分钟新建一个 R1；Langfuse 拉取实测 ~11.5 min/Run
  且执行器串行 → 队列积压 → 看门狗 901s 超时批量判 failed（4 例，均带
  error 与 watchdog 步骤，**非静默失败**）。处置：取消/看门狗终结全部
  积压 Run，`intervalHours` 恢复 12h 后停止。教训：**演示环境临时调小
  间隔必须同步评估执行耗时与看门狗超时**。
- **发现 2（看门狗判 failed 的 Run 仍留在内存执行队列，观察记录不改语义）**：
  看门狗只改数据库状态，不会把任务从进程内 `ThreadPoolExecutor` 队列摘除：
  run-dd371308 / run-cba76a53 均被看门狗判 failed 后仍被调度执行（后者
  08:15 实际开跑）；run-eb41732177fc419b 因此排在 ~1 小时的积压之后。
  处置：重启服务清空内存队列（DB 侧先把 running/queued 的 Run 经 cancel
  终结，避免孤儿状态）；重启后调度线程需继续带 `--scheduler` 启动。
  另实测 cancel 与看门狗时序：run-510f6297 被看门狗先判 failed（随后
  cancel 409 拒绝），run-3f24ff4791cc4b86 在 901s 超时前被成功取消——
  两者独立、无覆盖交叉。
- **发现 3（幂等槽占用，设计内）**：同一 `(evaluationBucket, updated_at,
  run_type)` 幂等槽内，被取消/失败的 Run 仍占用该槽——本例中 07:57 创建
  的 R2 被取消后，同桶内 alert 护栏不再创建新 R2（08:16:58 扫描返回幂等
  命中）。如需在桶内重跑，走 `POST /api/v1/runs` 手动触发（新幂等键）。
- **Score 写回复验（实测通过）**：07:57 前各自动 Run 的 `writebackToLangfuse`
  曾被部分 PUT 冲为 false（PUT 全量替换语义，警告已写入 USAGE_GUIDE
  §3.4.2）；恢复 true 后经手动 R1（run-bc80f465034045bf，
  `writebackToLangfuse=true`，24h 同窗，1000 trace，52 命中/5 发出）
  验证写回路径生效——`score_writeback` 步骤 succeeded，
  accepted 3000/3000、rejected 0、30 批。
- 无代码、无 schema、无依赖变更；本节为运维巡检记录。

### 3.17 阶段 E：文档易用性补全与验收脚本加固（2026-11-30）

- `USAGE_GUIDE.md` §5 待补充清单全部落地：页面入口表 + 6 张生产控制台实测
  截图（`docs-assets/usage-guide/`，含运行工作台/业务接入/生命周期/Run
  概览/聚类/告警工作台）；常见错误码表（全部 REST `detail.code` 与处置）；
  Tier 1 红线 `forbidden_actions` 填写示例与要点；人工复核操作规范
  （verdict 口径、reviewer 标识、节奏、同步纪律）；告警处置建议
  （按根因类别、候选异常用法、误报模式化）。§3.3 补 Langfuse Scores 页
  筛选与 trace 联动三步（Langfuse 控制台侧截图需业务方自行截取，依赖其
  Console 账号权限）。
- `platform/scripts/release_acceptance.py` 超时加固（高负载偶发超时根因：
  就绪等待沿用 30s `--timeout`，而 E6 实测编码器冷启动至健康约 44.5s，
  内网 `TRAJ_INTENT_ENCODER=bge-m3` 环境下必然偶发超时）：
  - 新增 `--ready-timeout`（默认 120s）：服务健康就绪等待专用上限，
    就绪轮询单次请求超时 1s → `min(5s, ready-timeout)`；
  - 新增 `--install-timeout`（默认 900s）：`--create-venv` 的 venv 创建与
    pip install 专用上限（原与 30s 命令超时共用，安装必然超时）；
  - `--timeout` 保持 30s 语义不变（init/smoke 等子命令）；新增参数均有
    正数校验；`run_release_acceptance` 新增 `ready_timeout` /
    `install_timeout` 关键字参数，旧调用签名兼容。
- 测试：`test_release_acceptance.py` 4/4（含端到端起包冒烟与新增参数
  校验两例）。
- 无 schema 变更、无新增三方件、无 embedding 模型变更。

### 3.18 R1/R2 职责拆分与训练预算 2h（2026-12-03，DESIGN.md §7.14）

- 行为变更（用户决策）：
  - **R2 改为纯训练 Run**：只对训练样本编码并做结构学习，落新结构版本
    （cells/lineage 来自训练样本归属）；不再评分全窗口、`alert_budget`
    与 `score_writeback` Step 标记 `skipped`
    （`training_run_detection_deferred_to_r1`）。训练样本的评分行保留在
    `trace_scores` 作为结构学习证据，不进告警流。
  - **R1 为唯一检测通道**：始终复用最近已完成的 active 结构；无 active
    结构时 `POST /runs` 拒绝（409 `no_active_structure`），不再隐式训练。
  - 写回器只对 R1 装配；调度器经同一 `create_run` 路径，行为一致。
- 生命周期指标源：`noveltyRate`/`alertRate`/`elapsedHours` 与
  `_accumulated_novelty_traces` 改为只统计**最近成功 R1**（R2 无窗口
  分数）。决策树不变：cold_start/阈值 → R2；心跳到期 → R1；首个 R2
  完成后因无 R1 历史立即补一个 R1，检测不空窗。
- 配置：`r2AutoBudgetSeconds` 语义从"整段 R2 预算"改为"仅训练段预算"，
  默认值 3600 → **7200**（`config.py` 缺省同步）；自动策略训练样本上限
  变为窗口无关的恒定值（当前参数 1.2/0.006 下 ~1000 条），不再随窗口
  递减。生命周期 GET/PUT 响应新增只读字段 `r2AutoBudgetSeconds`，前端
  预算文案动态渲染（用户要求预算后续可调，禁止写死）。
- 前端：R2 Run 概览增加"训练 Run"说明条；生命周期页训练策略文案按新
  语义与动态预算更新。
- 工具：`verify_langfuse_pack.py` 限定 R1，对 R2 给出明确报错（对账口径
  是窗口分数，R2 只有训练样本分数）。
- 兼容：历史 R2 的窗口分数、告警、lineage 不改写；新旧 R2 共存渲染。
- 无 schema 变更、无新增三方件；kernel 未动（bench 字节门禁不受影响）。

### 3.19 R2 成本系数环境标定工具与三系数模型（2026-12-03，DESIGN.md §7.16）

- 背景：§3.18 当日实测 1000 条训练 Run 的 `algorithm` Step 仅 604s，而
  成本模型估算 7200s（高估约 12 倍）——旧系数来自整段 R2（含拉取/写回）
  的保守上沿，拆分后口径偏松；且内网服务器算力与内存均强于开发笔记本，
  系数必须在目标环境重标定。
- 新增脚本：`platform/scripts/calibrate_r2_cost.py`。
  - 本地基准轨迹驱动，**无 Langfuse 依赖**（内网启动前可跑）；
  - 编码与训练分开计时：编码每次重复用全新 EmbeddingCache（冷编码），
    训练走完整 `run_production`（R2 模式、复用 bench 自带 embedding）；
  - 三系数最小二乘拟合 `fixed + a·n + b·n²`；计时 rep 不开 tracemalloc
    （分配追踪开销曾使 500 档虚高 ~50%），内存单列一个 rep 测量；
  - 超 bench 规模（4000 条）用 `--scale` 会话保持克隆扩量；
  - 输出报告 JSON（测点/拟合系数/按预算解出的上限/预估峰值内存/建议
    YAML 值/拟合告警）；**脚本不写配置**，审阅后手工改 YAML 并在本节
    登记。
  - `BgeM3IntentEncoder` 新增公开方法 `replace_cache()`（仅校准使用，
    生产路径不调用）。
- **模型形态变更（用户拍板）**：成本模型升级为三系数，新增配置项
  `r2TrainingFixedSeconds`——实测训练成本是"固定开销 + 线性"（到
  n=30000 无平方爆炸），两系数模型无常数项会在日常小窗口低估成本。
  `resolve_r2_training_plan` 解 `fixed + a·n + b·n² ≤ budget`；预算不
  覆盖固定开销时回落最小训练集 2 条。
- 决策（用户拍板）：**显式标定，不做服务启动自动校准**——避免每次重启
  系数漂移导致训练上限与结构版本不可预期；标定是部署/迁移的一次性动作，
  纳入 `INTRANET_HANDOFF.md` 接管清单。
- 无 schema 变更、无新增三方件；kernel 未动（bench 字节门禁不受影响）。
- **标定验收 #1（2026-12-03，开发笔记本 8 核 i7 / Python 3.11）**：
  档位 n=200/500/1000/2000/4000/8000/16000/30000 × 2 reps（≥8000 用
  `--scale` 克隆）；编码 0.163 s/条（冷 bge-m3，严格线性）；训练进入
  平台期 ~330-580s（固定开销主导，无平方爆炸）；内存 0.021 MB/条线性。
  报告：`platform/var/r2-cost-calibration-laptop{,-scale,-4000}.json`
  （var 不入库）。写入配置：`r2TrainingFixedSeconds: 500` /
  `r2FullCostPerTraceSeconds: 0.18` / `r2TrainingQuadraticCostSeconds:
  0.00001`（平方项为护栏非拟合值）⟹ 2h 预算训练上限 **18404 条**
  （窗口无关恒定；区间内保守约 2 倍余量）。

### 3.20 Langfuse 数据源 429 尊重服务端 retryAfterSeconds（2026-12-04）

- 背景：40200 条窗口 R2 实测（`run-2ac6164c278b4090`）在
  `load_source` 阶段失败——Cloud v4 observations 接口限流
  `limit=30`，客户端原重试只做 0.1s 起步指数退避，3 次尝试在同一个
  限流窗口内耗尽后放弃；修复后重试（`run-e86b145b2c52409f`）又遭遇
  开发代理 ~30s 瞬时隧道故障（504），默认网络重试预算（3 次 × 0.1s
  起步 ≈ 1.5s）同样不够。
- 变更（仅 `platform/app/langfuse_source.py` 与 `service.py`，平台层
  不影响 `code_hash`）：
  - `_request` 收到 429 时解析响应体 `details.retryAfterSeconds` 并
    优先按该值等待（封顶 120s）；响应体无该字段时回落指数退避，退避
    时长统一封顶 120s；
  - Run 路径（`create_run`，手动与 scheduler 共用）数据源重试预算提至
    `max_retries=15, retry_backoff_seconds=2.0`（退避封顶 120s，单页约
    20 分钟容忍度），可扛过分钟级代理/网络抖动（开发代理实测 flap 2-15
    分钟隧道 504）；precheck 等短调用保持默认。
- 测试：`test_langfuse_source.py` 新增 3 例（尊重 hint / hint 封顶 /
  无 hint 回落退避），`test_langfuse_source + test_scheduler` 20/20 OK。
- 无 schema 变更、无新增三方件。
- **加固验收（2026-12-04）**：40200 条窗口 R2 Run
  `run-385bebdd15a2429f` succeeded。期间代理多次分钟级 flap 均被重试
  吸收。`load_source` 21876s（含代理重试等待）、`algorithm` 982s、
  `persist` 36s，总 22894s；training plan：`strategy=auto_budget`、
  `fullTraceCount=40200`、`effectiveTrainingLimit=18404`、
  `estimatedTrainingSeconds=7199.8`（预算 7200s）。algorithm 实测
  982s 远低于估算，因训练样本含会话保持克隆、embedding 缓存命中率
  高（唯一 intent 文本约 4000 条），属保守方向偏差。
- **opencode 高告警率修复验收（2026-12-09，F1/F2/F3/F4，决策与拒案见
  `DESIGN.md` §7.17）**：
  - kernel 变更（`features.loop_count_for` + `loop_grouping` 本体旋钮、
    `number_traceable.floor` + 未声明即整体不生效、score 经 struct 消费生效值）：
    bench 8/8 regime ALL-PASS，且 `metrics.json`（除 `code_hash`/`wall_s`/
    `timings`）与 `scores.jsonl` 对已提交 `reports/` **逐字节一致**
    （复核跑 `--out platform/var/bench_verify_final`）。kernel `code_hash`
    随本轮提交轮换，`ontology/base.py` 的 ontA/ontB 未改动（不带 floor、
    不声明 loop_grouping ⟹ 取缺省 = 旧行为）。
  - 平台变更（`langfuse_source` tool_name/tool_params 回退链、
    `intent_encoder` `FLUSH_CHUNK=64` 分块落盘）：`test_langfuse_source`
    22/22、`test_intent_encoder` 23/23 OK；无 schema 变更、无新增三方件。
  - 复现验证（内网 opencode 2 天导出，业务本体 v2：
    `number_traceable min_ratio=0.25,floor=0.2` +
    `loop_grouping exclude_kinds=llm;process`）：Day2 1748 条告警率
    89.3% → 31.3%，loop_runaway 门 237 → 0；R2 14.5 min + R1 8.7 min
    （embedding 缓存热）。剩余告警构成与继续压降的待决项见 §7.17 末段。
  - **终态复测（2026-12-09 第二轮，业务本体 v3：移除 `number_traceable`、
    仅保留 `loop_grouping exclude_kinds=llm;process`）**：Day2 1748 条告警率
    **18.5%**（324 条），硬门只剩 t1_unfinished=44，t0/t2 与溯源规则证据清零，
    tr 降级为纯统计指标；R2 16.2 min + R1 9.2 min。证明「移除 number_traceable
    只改业务本体 YAML、零代码」且内网预期告警率 ~87% → ~18.5%。

## 4. M6.0 生产交付与验收闭环

### 4.1 一键初始化、升级与启动

- 数据库版本记录新增 `schema_migrations` 表：
  - `version INTEGER PRIMARY KEY`
  - `applied_at TEXT NOT NULL`
- 当前版本为 `12`（E4 起；`schema_migrations` 逐版本记录）；`init` 与 `upgrade`
  都会执行幂等建表和补列迁移。
- DB 路径统一由 `TRAJ_DB_PATH` 或 CLI `--db` 控制；未配置时仍为
  `platform/var/traj-engine.db`，兼容既有部署。
- 首次部署：
  ```powershell
  python -m pip install -r requirements.txt
  python -m platform.app.cli init --db platform/var/traj-engine.db
  python -m platform.app.cli run --profile cloud-v4 --db platform/var/traj-engine.db --scheduler
  ```
  自托管 v4 替换 profile 并配置 base URL：
  ```powershell
  python -m platform.app.cli run --profile selfhosted-v4 --base-url http://langfuse.internal --db platform/var/traj-engine.db --scheduler
  ```
- 版本升级：
  ```powershell
  python -m platform.app.cli upgrade --db platform/var/traj-engine.db
  ```
  应用包升级后先执行 `upgrade`，再重启服务；旧命令
  `python -m platform.app.cli --profile ...` 保持兼容并等价于 `run`。

### 4.2 前端构建与静态资源部署

- 构建版本：Node.js `>=24 <25`，锁文件 `frontend/package-lock.json`。
  ```powershell
  npm --prefix frontend ci
  npm --prefix frontend run build
  ```
- 产物：`frontend/dist`；将整个目录发布到静态服务器。
- 后端本身也内置 SPA 静态资源回退：启动 `platform.app.service` 后，
  `/` 与非 API 路径会读取 `frontend/dist/index.html`，`/assets/...`
  会返回对应静态文件。内网试点可直接使用单进程模式。
- 反向代理需把 `/api/` 转发到后端，其余路径回退到 `index.html`。
  Nginx 示例：
  ```nginx
  server {
    listen 80;
    root /opt/traj-engine/frontend/dist;

    location /api/ {
      proxy_pass http://127.0.0.1:8000/api/;
      proxy_set_header Host $host;
      proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }

    location / {
      try_files $uri /index.html;
    }
  }
  ```

### 4.3 部署后冒烟验收

- 后端启动后执行：
  ```powershell
  python -m platform.app.cli smoke --base-url http://127.0.0.1:8000 --expected-profile cloud-v4
  ```
- 冒烟覆盖：
  - `GET /api/v1/health`
  - `GET /api/v1/config/profile`
  - `GET /api/v1/startup-records/current`
  - `GET /api/v1/tenants?limit=1`
  - `GET /api/v1/ontologies?limit=1`
- 该脚本只验证平台本地契约，不访问 Langfuse，也不要求业务 key。
  真实数据链路仍使用既有 `langfuse_production_smoke.py`。

### 4.4 升级与回滚

- 升级前备份：
  ```powershell
  Copy-Item platform/var/traj-engine.db platform/var/traj-engine.db.bak
  ```
- 回滚步骤：
  1. 停止后端进程与调度器。
  2. 恢复应用包到上一个发布标签。
  3. 恢复 `traj-engine.db.bak`。
  4. 启动后端并重跑 `smoke`。
- `cohort_runs`、`trace_scores`、`ontology_versions`、
  `structure_versions` 均按不可变历史记录设计；普通应用升级不回写历史
  分数。若未来迁移发生存储格式变更，必须新增映射表并保留原记录。
- **E3 内核升级（`code_hash=d229ab802e5a01bf`，2026-11-26）的部署影响**：
  执行视图向量化切换为 span_key + 1/2/3-gram TF-IDF，冻结结构新增
  `structural_fingerprint` 与 `_tfidf_ctx`。升级前生成的历史冻结结构
  **不含指纹，R1 复用会被结构兼容门拒绝**（`EncoderContractError`，
  不静默复用）。升级后需对每个启用调度的本体**各触发一次 R2** 重建
  冻结结构，随后 R1 恢复正常；无 DDL 变更、无新增三方件、无新增
  模型资产，SQLite 库可直接沿用。
- **E4 生产链路修复（2026-11-27）的部署影响**：schema v11 → v12，
  幂等 ALTER 三处——`structure_versions` 增 `embedding_dim` /
  `structural_fingerprint`（存量行从 `state_json` 自动回填，解析失败的
  行保持 NULL，R1 兼容门本就拒绝这些结构）、`cohort_runs` 增
  `degraded_json`。升级后生产 R2 开始消费 `ontology_versions` 的
  active YAML（价格/禁止动作/SLO 锚点等治理键）；未发布或未激活
  本体版本的本体，其 Run 会带 `degraded` 标记（见 Run API 与
  metrics.json）而非静默零约束运行——上线后应检查首批 Run 的
  `degraded` 字段并按需补全 YAML。R1 对损坏的 active 结构现在返回
  409 并置 Run failed（此前会静默全量重训），调度方需按错误信息
  触发新 R2。预检扩到 15 项（新增 intent 文本/embedding 可用性与
  维度/span key 富身份/action 命名稳定性/cost 覆盖/价格有效性）。
  无新增三方件、无新增模型资产。
- **E2/E6 编码器与结构回滚（2026-11-28 实测成文）**：encoder 是配置层组件，
  停用（置空 `TRAJ_INTENT_ENCODER` 重启）不破坏数据——无 encoder 的 Run 对
  encoder 时代结构会显式失败并输出修复指引（不静默降级），各本体触发一次
  无 encoder R2 即可恢复；结构版本不支持手工 reactivate 旧版（门禁拒绝无指纹/
  维度不符结构），正确路径一律是新 R2；本体 YAML 可经 activate 端点回退版本，
  仅影响后续 R2。完整矩阵见 §3.13。

### 4.5 待补充清单

- [ ] PostgreSQL 迁移脚本（首版明确不做）
- [x] Embedding 模型清单与版本记录 → §3.12（E2 已落地：bge-m3 离线包 +
  `platform/config/model_assets.json`）
- [ ] 认证与租户凭据加密（首版明确不做）

### 4.6 M6.1 发布包构建与完整性校验

- 发布前必须先构建前端：
  ```powershell
  npm --prefix frontend run build
  python -m unittest discover -s platform/tests -v
  ```
- 构建发布包：
  ```powershell
  python -m platform.app.cli release --version 0.1.0
  ```
  默认输出 `platform/var/releases/traj-engine-0.1.0.zip`。包内包含：
  - 后端源代码、脚本、DDL、OpenAPI 契约与配置模板
  - `bench/`、`kernel/` 与 `ontology/` 源代码
  - `frontend/dist/` 静态构建产物
  - `DEPLOYMENT.md` 与 `USAGE_GUIDE.md`
  - `release-manifest.json`：发布版本、Git commit、schema 版本、内核
    `code_hash`、每个文件的 size 与 SHA256
- 发布包不包含 `.env`、`node_modules`、`platform/var`、真实租户档案和
  240 MB 基准数据集，避免凭据、运行数据与不必要的体积进入内网包。
- 交付后校验：
  ```powershell
  python -m platform.app.cli release-verify --package platform/var/releases/traj-engine-0.1.0.zip --expected-kernel-code-hash d229ab802e5a01bf
  ```
  校验会检查 zip 完整性、manifest 格式、文件清单、逐文件 size 与 SHA256，
  并可比对内核 `code_hash`。
- 无新增数据库表、无新增三方件、无 embedding 模型变更。

### 4.7 M6.2 发布包离线验收

- 新增脚本：
  ```powershell
  python platform/scripts/release_acceptance.py `
    --package platform/var/releases/traj-engine-0.1.0.zip `
    --work-dir platform/var/release-acceptance `
    --profile cloud-v4 `
    --port 18080
  ```
- 验收步骤：
  1. 先执行 `release-verify` 校验包完整性。
  2. 解压到空的 `--work-dir`。
  3. 在解压目录内执行 `init` 创建 SQLite。
  4. 在解压目录内启动 `run`，只使用包内代码与配置。
  5. 等待 `/api/v1/health` 返回 `ok`。
  6. 调用包内 `smoke` 并校验 profile。
  7. 停止临时服务并输出 JSON 结果。
- 默认使用当前 Python 环境，适合 CI 和快速验收。内网首次部署可加
  `--create-venv`，脚本会在解压目录创建 `.venv` 并安装包内
  `requirements.txt`；如内网无法访问公网 PyPI，需预先提供内部镜像。
- `--work-dir` 必须为空目录，避免把历史运行数据误当作本次验收结果。
- 验收不访问 Langfuse，不需要业务 key；真实数据链路仍用
  `langfuse_production_smoke.py`。
- 无新增数据库表、无新增三方件、无 embedding 模型变更。

### 4.8 M6.3 单进程前端托管与验收

- 启动命令与后端一致，无需额外静态服务器：
  ```powershell
  python -m platform.app.cli run --profile cloud-v4 --port 8000
  ```
- 访问 `http://127.0.0.1:8000/` 即为前端页面；`/api/` 仍由同一 FastAPI
  服务处理。前端刷新或访问前端路由时回退到 `index.html`，静态资源按文件返回。
- 该模式适合内网试点、演示和小规模部署。多实例或需要独立缓存时，可继续
  使用 4.2 的 Nginx 分离部署模式。
- 离线验收在 M6.2 基础上新增前端检查：
  1. `GET /` 必须返回非空 `text/html`。
  2. 解析 `index.html` 中的本地 `src` / `href` 引用。
  3. 逐个请求静态资源并要求返回成功。
- 隔离环境验收命令：
  ```powershell
  python platform/scripts/release_acceptance.py `
    --package platform/var/releases/traj-engine-0.1.0.zip `
    --work-dir platform/var/release-acceptance `
    --create-venv
  ```
- 该阶段无新增数据库表、无新增三方件、无 embedding 模型变更。

## 5. M0 契约验证

```powershell
python -c "import yaml; yaml.safe_load(open('platform/contracts/openapi.yaml', encoding='utf-8'))"
python -c "import sqlite3, pathlib; con=sqlite3.connect(':memory:'); con.executescript(pathlib.Path('platform/contracts/schema.sql').read_text(encoding='utf-8'))"
```

