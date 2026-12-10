# 业务方使用指南（活文档）

> 状态：随产品能力逐步补充。面向业务接入方与值班人员，不要求理解算法内核。
> 原则：业务方只需要知道如何接入、如何发起分析、如何解读结果、何时需要人工复核。
> 内网部署与开发工具接管不属于业务方日常操作，见
> [`INTRANET_HANDOFF.md`](INTRANET_HANDOFF.md)。

## 1. 你会得到什么

- 每条 agent 轨迹的自动质量评分。
- 异常轨迹清单及原因归因。
- 聚类结果与簇内基线，用于解释「同一条轨迹在不同任务类别下的好坏标准不同」。
- 少量需要人工复核的低置信样本。

## 2. 接入前准备

| 事项 | 业务方需要做什么 | 当前状态 |
|---|---|---|
| Langfuse Organization | 创建或确认 Organization，并提交给平台 | 已定 |
| Langfuse Project | 一个 Project 只对应一个业务 agent 本体 | 已定 |
| 轨迹上报 | 业务 agent 将轨迹上报到对应 Project | 已定 |
| 本体信息 | Tier 0 可零填写；Tier 1 只需补充业务红线 | 已定 |

## 3. 日常使用流程

1. 在前端选择一个业务本体。
2. 选择时间窗，发起一次分析 Run。
3. 查看聚类结果、异常清单、告警清单与弃权样本。
4. 对平台筛出的低置信样本进行人工复核。
5. 复核结果回流，用于后续校准。

## 3.0 新业务接入（前端生产控制台）

进入前端「业务接入」页面后按以下步骤操作：

1. 业务方在当前平台对接的 Langfuse 实例中创建独立 Project，并取得该
   Project 的 `public key` / `secret key`。
2. 在页面填写业务显示名、Organization ID、Project ID、两个 key、
   本体显示名和单 Run 最大轨迹数。
3. 点击「校验连接」。平台会调用当前 profile 对应的 Langfuse health 与
   projects 接口，确认服务版本、key 有效性和 Project 归属。
4. 点击「注册业务 Project」。平台在本地数据库中原子创建租户记录、
   Tier 0 本体记录和不可变本体 v1。
5. 注册完成后进入「生命周期」页面，为本体启用 R2 冷启动训练；训练
   生成冻结结构后，日常 R1 Run 复用该结构刷新基线。

> 注意：前端「业务接入」页面不填写 Langfuse base URL 或 profile。
   Langfuse 实例由平台启动参数决定，业务方只提交自己 Project 的身份与 key。

## 3.1 当前 M1 可用能力

- 通过前端或 REST 发起基准数据集 Run。
- 在前端查看 Run 状态与执行步骤。
- 在前端查看聚类 cell、轨迹分数、告警与弃权列表。
- 在前端查看单轨迹五维分数与扣分证据。
- 查看 Run 的校准结果。

发起 Run 的最小请求示例：

```http
POST /api/v1/runs
Content-Type: application/json

{
  "tenantId": "tenant-benchmark",
  "ontologyId": "ontology-benchmark-ontA",
  "source": "jsonl",
  "sourceRef": "R1",
  "runType": "R1",
  "windowStart": "2026-01-01T00:00:00Z",
  "windowEnd": "2026-12-31T23:59:59Z",
  "samplingRate": 1.0
}
```

M3.4 calibration usage: [`M3_4_CALIBRATION.md`](M3_4_CALIBRATION.md).

## 3.2 当前 M2 可用能力

- 通过 `POST /api/v1/tenants` 注册 Langfuse Organization/Project 与项目 API key。
- 通过 `POST /api/v1/ontologies` 创建业务本体记录。
- 通过 `POST /api/v1/ontologies/{id}/prechecks` 拉取近 7 天样本，执行 15 项
  适配度预检：样本量、trace 唯一性、根节点、父子闭合、时间戳、usage 与 cost
  覆盖率、本体 metadata 覆盖、action 覆盖率与命名稳定性、intent 文本覆盖率、
  embedding 模型可用性、embedding 维度一致性、span key 富身份（agent/operation）
  质量、ontology 价格有效性。
- 预检结果会给出 `passed` / `warning` / `failed` 与逐项指标，用于判断数据是否足够
  启动首跑；`failed` 项意味着按当前数据发起的 Run 必然失败或产出无意义结构，
  应先修复数据源再启动。
- 平台开发自检可通过 `platform/scripts/langfuse_v4_smoke.py` 验证当前
  Langfuse v4 项目的写入、异步落库、读回与内核契约映射；该脚本面向平台开发，
  不是业务方日常操作入口。
- Tier 0 本体已由平台自动合成并发布，业务方不需要下载或上传文件。
- 当前可通过 REST 用 `source=langfuse` 指定时间窗发起真实轨迹分析 Run；
  Run 结果包含轨迹分数、聚类 cell、异常/弃权标记与扣分证据。
- 样本量低于 `COLD_START_MIN_TRACES=1000` 时，Run 会明确标记冷启动降级：
  可以查看分数与排序，但不会产出正式告警。
- 生产 Run 现在会消费本体当前激活版本的 YAML（动作单价、禁止动作、SLO 锚点等
  治理约束）。若本体没有激活的 YAML 版本，或 YAML 未钉住全部治理键，Run 会带
  `degraded` 标记（Run 详情、Run Steps 与 metrics.json 可见），其中 `missing`
  列出缺失的治理键；这不阻断 Run，但相应维度（如成本）按零约束口径计算。
  YAML 本身无法解析或与本体 id 不匹配时 Run 直接失败，不会降级运行。
- 每个本体的第一次正式 Run 会学习并冻结聚类结构；后续 R1 Run 会复用该
  结构，只给新轨迹贴标签并刷新簇内基线，保证跨 Run 的 cell 口径可比。
  若激活结构已损坏（状态不可解析），R1 Run 会返回 409
  `frozen_structure_unusable` 并置为失败，按提示触发一次新 R2 即可重建结构；
  平台不会静默改用全量重训来"看似成功"地完成该 Run。
- 结果维度评估依赖 trace 级 `answer_facts`、`answer_numbers`、
  `golden_answer`、`golden_facts` 等可选元数据；业务侧上报时应尽量携带。
  缺失时平台不会伪造数据，但结果符合度相关证据会降级，部分可判定问题
  可能无法进入告警流。

## 3.3 当前 M3 可用能力

- 发起 `source=langfuse` 的 Run 时，可以传 `writebackToLangfuse=true`，
  平台会把评分结果写回该业务 Project 的 Langfuse Scores。
- 每条轨迹会生成三个原生 Score：
  - `traj-engine-total-score`：0~100 的总分，metadata 内携带五维分数、
    cell、runId、codeHash。
  - `traj-engine-alert`：布尔值，1 表示该轨迹进入平台告警流。
  - `traj-engine-abstain`：布尔值，1 表示当前结构无法可靠归类，需要复核。
- 写回是独立 Run 步骤：算法评分成功但写回失败时，默认 Run 仍为
  succeeded，可在 Run Steps 中查看 `score_writeback` 失败原因；
  需要“写回失败即 Run 失败”时传 `writebackStrict=true`。
- 业务方可以在 Langfuse 原生 UI 中按 Score 名筛选平台评分，并结合
  trace 详情查看分数与 metadata。具体联动步骤：
  1. 在 Langfuse Console 进入对应 Project 的 **Scores** 页，按
     `traj-engine-total-score` / `traj-engine-alert` / `traj-engine-abstain`
     三个 Score 名筛选（例如筛 `traj-engine-alert = 1` 即全部告警轨迹）；
  2. 点击 Score 关联的 trace 进入 trace 详情，Score 面板可看到总分，
     metadata 中携带五维分数、cell 与 runId；
  3. 拿 runId 回到平台前端 `#/runs/{runId}` 对照同一轨迹的扣分证据，
     两边 trace ID 一一对应，不存在二次映射。
- 前端发起 Run 时可选择「Langfuse Project」数据源，并勾选
  「评分写回 Langfuse Scores」。

## 3.3.2 本体版本升级

- 在前端「发起分析 Run」页点击「本体版本管理」。
- 页面会显示当前生效版本和全部历史版本。
- 点击「复制当前版本」后，平台会把 YAML 中的版本号自动改为下一个版本；
  业务方只需修改需要变更的字段。
- 发布前平台会校验：
  - YAML 格式有效。
  - `id` 与当前本体一致。
  - `unit_price.prompt` / `unit_price.completion` 是非负数字。
  - Tier 1 本体必须包含 `forbidden_actions`。
  - 不会重复发布完全相同的 YAML。
- 勾选「发布后立即设为当前版本」可以直接激活；也可以先发布，之后在
  版本列表中点击「设为当前」。
- 版本发布后不可修改；激活新版本只影响后续 Run，历史 Run 的本体版本、
  分数和证据保持不变。

### 3.3.1 人工复核队列

- Run 成功后，在 Run 概览点击「推送告警/弃权到复核队列」。
- 平台会把该 Run 中尚未推送的告警或弃权轨迹推入 Langfuse 原生
  `traj-engine-review` 队列，每条队列 item 指向一个 trace。
- 复核人在 Langfuse UI 中打开队列 item，填写三个人工 Score：
  - `traj-engine-human-verdict`：Agree / Disagree / Uncertain。
  - `traj-engine-human-label`：可选，问题标签。
  - `traj-engine-human-comment`：可选，补充说明。
- 完成队列 item 后，回到平台点击「同步 Langfuse 人工复核」。
  平台会把已完成 item 的人工结论导入本地 `human_reviews`。
- 同步结果会显示导入条数和待复核条数；同一条队列 item 只会导入一次。

### 3.3.2 告警工作台

- Run 成功后，在 Run 概览点击「查看告警」进入告警工作台。
- 「正式告警」是当次 Run 在预算内放行的 top-K 告警，值班优先处理。
- 「候选异常」包括两类：
  - 超出预算的根因组代表告警。
  - 同一 cell、同一根因下被去重的重复告警。
- 每条告警展示优先级、总分、主根因、组内序号和可解释原因；
  点击「下钻」可以查看五维分数与扣分证据。
- 平台默认每个 Run 放行 5 条正式告警；该值可通过
  `platform/config/alerts.yaml` 调整。

## 3.4 当前 M4 可用能力：生命周期

- 进入前端「生命周期」页面，选择一个业务本体后可保存调度策略。
- R1 周期：到周期时间后用当前固定结构重新贴标签，并刷新簇内基线；
  适合日常运行，不会每天改变聚类定义。
- R1 复用前会做**结构兼容校验**（编码器契约 + 执行视图向量化指纹）：
  平台内核升级若改变了向量化构造，旧冻结结构的指纹与当前代码不符，
  R1 会被拒绝并报「结构不兼容」错误——这是有意设计，此时应触发一次
  R2 生成新结构版本，而不是复用旧结构。
- R2 触发：冷启动、手动强制、弃权率超过阈值或告警率超过阈值时，
  创建新的结构版本；适合业务范式发生变化的场景。
- **R1/R2 职责分离（2026-12-03 起，DESIGN.md §7.14）**：
  - R2 是**纯训练 Run**：只对训练样本编码并做结构学习，产出新结构版本
    （cells/lineage 来自训练样本归属）。不再对全窗口评分、不产生告警、
    不写回 Langfuse；Run 详情的轨迹页展示的是训练样本（结构学习证据）。
  - R1 是**纯检测 Run**：始终使用**最近已完成**的结构版本对全窗口评分，
    告警与写回都在 R1 发生。R2 运行中时用前一个结构。
  - R1 在没有任何已完成结构时会被拒绝（409 `no_active_structure`），
    先触发一次 R2 即可。
  - 训练样本上限只由训练预算决定（见 §6.2），与窗口大小无关，不再随
    窗口增大而缩减。
- 「评估并按策略触发」只做一次判断：未到周期且未超过阈值时不会创建 Run；
  命中策略时会创建 R1 或 R2 Run，并可跳转到 Run 详情。
- 每次评估都会留下一条历史记录，包含决策、触发原因、窗口内轨迹数、
  弃权率、告警率和创建的 Run。
- 强制 R2 会生成新结构版本，并记录新旧 cell 的延续、拆分或合并关系；
  历史分数不会被改写。

### 3.4.1 查看 R2 结构演化

- 在 Run 概览点击「查看演化」，或访问 `#/runs/{runId}/lineage`。
- 页面顶部显示当前 Run 类型、结构版本和 lineage 关系数。
- 关系含义：
  - 延续：旧 cell 基本完整进入同一个新 cell。
  - 拆分：旧 cell 的成员进入多个新 cell。
  - 合并：多个旧 cell 的成员进入同一个新 cell。
  - 新生 / 消亡：当前实现主要覆盖前三种；没有重叠成员时不会生成边。
- overlap 表示旧 cell 中被延续到目标新 cell 的样本比例，越接近 100%
  表示结构越稳定。
- R1 复用结构，不会生成 lineage；只有 R2 才会出现结构演化关系。

### 3.4.2 生命周期调度器

- 后台调度器不是默认开启；运维部署时需要给后端增加 `--scheduler`
  启动参数，或设置 `TRAJ_SCHEDULER=1`。
- 调度器每轮做两件事：
  1. 看门狗：超过阈值的 `queued` / `running` Run 标记为 failed，并记录
     `watchdog` Run Step。
  2. 生命周期评估：对所有启用调度本体按 R1/R2 策略触发。
- 前端「生命周期」页可以查看：
  - 启用调度数量。
  - 调度锁状态。
  - 最近一次扫描状态、看门狗处理数、评估数和创建 Run 数。
- 「调度扫描全部本体」按钮执行与后台调度器相同的一轮扫描；若另一实例
  正在执行，会返回 `lock_held` 并跳过。
- 巡检要点（阶段 C 实测）：启动后必须确认 `GET /api/v1/scheduler/status`
  的 `threadAlive=true`——服务不带 `--scheduler` 启动时调度线程完全不存在，
  唯一的信号是扫描时间停滞，不会在 Run 侧产生任何报错。生命周期配置 PUT
  是全量替换语义，部分字段更新会把未提交字段重置为默认值（实测曾把
  `writebackToLangfuse`/`r2AlertRateThreshold` 冲掉），改动前应先 GET 全量、
  改后回读核对。

### 3.4.3 自动 R2 novelty 样本护栏

- 生命周期配置中的「R2 最小 novelty 轨迹数」用于防止少量偶发弃权轨迹
  直接触发结构重建，默认 50；设为 0 表示关闭。
- 评估历史中的「累计 novelty」列显示：
  `自当前 active 结构生成后，成功 Run 中去重累计的 novelty 轨迹数 / 配置阈值`。
- 当最新 Run 的 novelty 率超过阈值但累计数量不足时：
  - 决策会显示 `skipped`，原因是 `novelty_below_minimum`。
  - 若 R1 周期已到期，会先创建 R1 继续积累样本。
- 当累计数量达标且 novelty 率仍超过阈值时，才会自动创建 R2。

### 3.4.4 意图编码器（E2，离线 bge-m3）

- 生产 Run 的意图 embedding 有两种来源：
  1. **平台编码器**（推荐）：启动后端时设置 `TRAJ_INTENT_ENCODER=bge-m3`，
     服务启动即离线加载本地权重（约 9.5s），对每个意图文本生成 1024 维
     embedding；可选 `TRAJ_MODEL_ROOT` / `TRAJ_EMBEDDING_CACHE` /
     `TRAJ_ENCODER_BATCH_SIZE` 覆盖默认路径与批量；
     `TRAJ_ENCODER_DEVICE`（默认 `cpu`）可把推理切到 GPU：主机装好 CUDA 版
     torch 后设 `cuda:0` 即可单卡加速 R2 的编码环节（R2 冷缓存时全速，
     聚类/detect 仍走 CPU）。设备不存在（含 CPU-only torch、索引越界）时
     **服务启动即失败**，绝不静默回退 CPU；换设备后首次 R2 冷启动由所选
     设备重算缓存（GPU 向量与 CPU 向量分键存储、不会混用）。
  2. **轨迹自带**：trace metadata 中的 `embedding` 字段。
- 两者都不可用时 Run **直接失败**（不会"看似成功"地跑完全程）；
  编码器权重缺失或 hash 不符时**服务启动即失败**，错误信息含修复指引。
- 编码结果写入每次 Run 的模型资产溯源（模型名、revision、指纹、缓存指纹），
  前端 Run 详情可见。
- embedding 缓存可安全删除（`platform/var/embedding-cache.db`），
  代价仅是重算；换模型或改输入构造不会误命中旧缓存（key 绑定指纹）。
- bench 基准 Run 不经过编码器（基准轨迹自带合成 embedding，属契约行为）。
- **运维要点（E5/E6 实测）**：
  - 启动前可用 `python -m platform.scripts.verify_model_assets --root <模型包目录>`
    人工校验离线模型包（退出码 0 才算通过）；冷启动至健康约 45s 属正常。
  - ~~训练样本较小时弃权率可能较高，扩大训练窗会下降~~（该归因已被阶段 A
    实测证伪）。弃权率高的真根因是意图 silhouette 平坦时 k 选择双稳；
    自阶段 A 起生产默认 `intentKMode: stability`（`performance.yaml`），
    实测弃权率降至 1%~5%。若仍见高弃权率，先检查该配置是否被覆盖，再考虑
    触发新 R2；弃权 trace 不进入 cell，但低分/规则类告警不受影响。
    根因链见 `DESIGN.md` §7.11。
  - Run 的 `degraded` 字段列出本体 YAML 未钉住的治理键；出现时应补全并
    重新激活 YAML（E4 起 YAML 缺项不再静默零约束）。
  - 停用编码器后必须触发新 R2 重建结构，否则 R1 会显式失败（防止静默降级，
    属预期行为）；回滚矩阵见 `DEPLOYMENT.md` §3.13。
  - Langfuse 摄取自阶段 B 起按观测 id 确定性去重：同一窗口重复拉取结果字节
    一致；Run 报告 `sourceTraversal` 中的 `duplicate_observation_ids` 是接口
    侧重复计数（正常现象），`conflict_trace_ids` 大于 0 才是数据完整性问题
    （对应轨迹按 incomplete 显式丢弃，可数可审计）。
- **本体业务旋钮（§7.17，两个可被消费的 validators）**：
  - `number_traceable`（答案数字溯源契约）：`min_ratio`（默认 1.0，低于即硬性
    违规）与 `floor`（默认 0.5，低于即 t0_result_broken 否决门）。**整项不声明
    ⟹ 溯源判据与 t0 门不生效**（tier0 零约束语义）。
  - `loop_grouping`（runaway loop 分组策略）：`exclude_kinds` 分号分隔。给每个
    assistant message 挂多个 LLM 子 span 的 agent 框架（opencode 类）应填
    `llm;process`，否则正常多轮对话会被误判 runaway loop。
  - 变更走「发布新本体版本 → 人工审阅 → 触发新 R2 重建结构 → R1 验证」
    （与既有本体变更流程一致，见 §3.3）。
  - 内网 opencode 2 天数据标定参考（2026-12-09，`min_ratio=0.25,floor=0.2` +
    `exclude_kinds=llm;process`）：告警率 89.3% → 31.3%，loop_runaway 门清零。
    详见 `DESIGN.md` §7.17。
- **内网 opencode 项目落地步骤（2026-12-09 标定，★终态 = 方案 B，已复现验证）**：
  1. 在「业务接入/本体管理」发布新本体版本，于既有 YAML 增补（其余键不动）：
     ```yaml
     validators:
       - id: v_loop_grouping
         kind: loop_grouping
         target: process
         spec: exclude_kinds=llm;process
     ```
     ★**不要声明 `number_traceable`**：复现证明该契约与代码评审类 workload
     存在方法论边界（答案数字源自 diff 内容，不经 tool/retrieval output），
     声明后无论阈值多宽都会产生结构性误报。
  2. 人工审阅后激活该版本（发布即不可变，激活前可核对 diff）。
  3. 触发一次新 R2（训练窗口 ≥1 天）重建结构版本——本体变更不重建结构时
     R1 沿旧结构运行，新旋钮不生效。
  4. R1 验证预期（2 天窗口 1748 条实测）：告警率 ~87% → **~18.5%**；
     `loop_runaway` 与 t0/t2 门为 0，唯一硬门 `t1_unfinished`（~2.5%）；
     剩余主因 bash:dur / unfinished 等统计离群类。
  - 标定过程留档（复现三级跳 89.3% → 31.3% → 18.5%，中间档
    `min_ratio=0.25,floor=0.2` + loop_grouping 为 31.3%）：`DESIGN.md` §7.17。
- **内网 GPU 启用步骤（2026-12-10，意图编码器切到 V100；可直接转交部署侧）**：
  目的：把 R2 的编码环节（耗时大头，CPU 冷编码 0.163 s/条、2 天窗口预热 327 分钟）
  切到单块 V100 上，预期冷启动降到分钟级。单进程单卡即可，8 卡不必用满。
  1. 安装 CUDA 版 torch（替换部署 venv 里的 CPU wheel；版本须满足
     `sentence-transformers==6.3.0` 的要求）：
     ```bash
     # 从离线 wheelhouse 或内网 PyPI 镜像取与目标 CUDA 版本匹配的 torch wheel
     pip uninstall -y torch
     pip install --no-index --find-links <wheelhouse> torch  # CUDA 版
     python -c "import torch; assert torch.cuda.is_available(), 'CUDA 不可用'; \
       print(torch.__version__, torch.cuda.device_count())"
     ```
     注意：模型权重包（`platform/var/models/bge-m3/`，10 文件 2.27GB）与
     注册表指纹（`platform/config/model_assets.json`）不变，无需重新分发。
  2. 启动命令增加环境变量（沿用既有 `cli run` 启动式样，DEPLOYMENT §3.4）：
     ```bash
     TRAJ_INTENT_ENCODER=bge-m3 TRAJ_ENCODER_DEVICE=cuda:0 \
       python -m platform.app.cli run --profile selfhosted-v4 \
       --base-url http://langfuse.internal --db platform/var/traj-engine.db --scheduler
     ```
     `TRAJ_ENCODER_DEVICE` 只接受 `cpu` / `cuda` / `cuda:<n>`；填了不可用设备
     （含 CPU-only torch、索引越界）服务**启动即失败并报修复指引**，不会静默
     回退 CPU。GPU 可选调大批量：`TRAJ_ENCODER_BATCH_SIZE=128`。
  3. 重启服务后触发一次 R2：首次 R2 由 GPU 冷编码（GPU 向量和历史 CPU 向量
     分键存储，不会混用；embedding 缓存是丢弃性文件，重算即为全部代价）。
  4. 验证：Run 详情的模型资产溯源里 `intent_encoder.device` 应为 `cuda:0`；
     冷编码吞吐预期 50–200 texts/s（CPU 基准 9.1 texts/s）。
  口径提醒：切到 GPU 后该部署的 `structure_version` 与 CPU 基线**不可比**
  （向量数值基不同），但同设备内重复运行是确定性的。决策与被拒方案记录：
  `DESIGN.md` §7.18。

## 4. 结果解读

| 页面内容 | 业务含义 | 判断动作 |
|---|---|---|
| 高分轨迹 | 执行符合预期，时延与成本处于同类任务理想区间 | 无需处理 |
| 低分轨迹 | 结果、过程、时延或成本至少一个维度偏离同类基线 | 查看证据下钻 |
| 告警轨迹 | 满足告警规则且置信度足够 | 值班处理 |
| 正式告警 | 通过优先级排序、同根因去重和预算裁剪后的 top-K | 值班优先处理 |
| 候选异常 | 未进入正式告警流，但算法判定值得观察 | 定期巡检或复盘 |
| 弃权轨迹 | 当前结构无法可靠归类 | 等待积累样本或触发重聚类 |

## 5. 补充说明

### 5.1 页面入口与截图

平台前端由后端单进程托管，访问服务根路径即可（如 `http://<host>:<port>/`）。
顶部固定三个主入口，进入某个 Run 后出现该 Run 的子页签：

| 入口 | 路径 | 用途 |
|---|---|---|
| 运行工作台 | `#/` | 发起分析 Run、查看 Run 列表与状态 |
| 业务接入 | `#/onboarding` | 注册新业务 Project（校验连接 → 注册租户） |
| 生命周期 | `#/lifecycle` | 配置调度策略、查看评估历史、手动触发扫描 |
| Run 概览 | `#/runs/{runId}` | 状态、结构版本、覆盖轨迹数、推送复核队列 |
| 聚类 | `#/runs/{runId}/cells` | 双视图聚类散点与 cell 列表 |
| 演化 | `#/runs/{runId}/lineage` | R2 结构演化（延续/拆分/合并） |
| 轨迹 | `#/runs/{runId}/traces` | 轨迹分数列表（每页 100 条，页脚「加载更多」翻页，标题行显示总数与已加载数）与单轨迹下钻 |
| 告警 | `#/runs/{runId}/alerts` | 告警工作台（正式告警/候选异常） |
| 校准 | `#/runs/{runId}/calibration` | 复核标签覆盖与校准触发 |

![运行工作台](docs-assets/usage-guide/01-run-workbench.png)

![业务接入](docs-assets/usage-guide/02-onboarding.png)

![生命周期](docs-assets/usage-guide/03-lifecycle.png)

![Run 概览](docs-assets/usage-guide/04-run-overview.png)

![聚类](docs-assets/usage-guide/05-cluster-cells.png)

![告警工作台](docs-assets/usage-guide/06-alert-workbench.png)

### 5.2 常见错误码

平台 REST 错误统一返回 `{"detail": {"code": "<code>", "message": "..."}}`。
下表覆盖业务方可能遇到的全部错误码：

| code | HTTP | 含义 | 处置 |
|---|---|---|---|
| `tenant_already_exists` | 409 | 该 Organization/Project 已注册 | 直接用现有租户发起 Run；信息有误联系平台管理员 |
| `invalid_onboarding_request` | 400 | 注册入参不合法（含配额非法） | 按 message 修正字段后重试 |
| `langfuse_connection_failed` | - | 校验连接失败：Langfuse 不可达或 key/Project 不匹配 | 核对两个 key 与 Org/Project ID 归属后重新校验 |
| `tenant_not_found` | 404 | 租户不存在 | 先完成业务接入注册 |
| `invalid_tenant_quota` | 400 | 单 Run 轨迹上限非法 | 配额必须为正整数 |
| `ontology_not_found` | 404 | 本体不存在 | 检查 ontologyId 或先创建本体 |
| `ontology_version_not_found` | 404 | 本体版本不存在 | 版本号从 1 起，查看版本列表确认 |
| `invalid_ontology_version` | 400 | 本体 YAML 校验失败 | 按 message 修正 YAML（见 §3.3.2 校验清单） |
| `ontology_version_not_published` | 400 | 本体尚未发布任何版本 | 先在版本管理发布 v1 |
| `langfuse_precheck_failed` | 502 | 预检拉取 Langfuse 样本失败 | 确认 key 有效且 Project 近期有轨迹后重试 |
| `lifecycle_not_configured` | 404 | 本体未配置生命周期策略 | 在生命周期页保存调度策略 |
| `no_active_structure` | 409 | 没有任何已完成的结构版本，R1 拒绝检测 | 先触发一次 R2 训练 Run（§3.4） |
| `invalid_lifecycle_config` | 400 | 生命周期配置非法 | 按 message 修正；注意 PUT 是全量替换语义（§3.4.2） |
| `lifecycle_evaluation_failed` | 400 | 生命周期评估失败 | 查看服务日志与评估历史定位 |
| `invalid_source_ref` | 400 | `source=jsonl` 时 sourceRef 必须是 R1–R8 | 仅平台开发用，业务方用 `source=langfuse` |
| `sampling_rate_must_be_positive` | 400 | 采样率必须为正 | 传 1.0 或 (0,1] 的小数 |
| `project_quota_exceeded` | 429 | 超出单 Run 轨迹上限 | 缩小时间窗或显式降低 limit（§6.4） |
| `invalid_run_request` | 400 | Run 请求不合法（如 R2 训练上限非法） | 按 message 修正 |
| `idempotency_conflict` | 409 | 同幂等键的 Run 已存在 | 换幂等键或直接查看已有 Run |
| `frozen_structure_unusable` | 409 | 激活结构无法解析，R1 拒绝复用 | 触发一次新 R2 重建结构（§3.2） |
| `run_not_found` | 404 | Run 不存在 | 检查 runId |
| `run_not_cancelable` | 409 | Run 已终态，不能取消 | 无需处理；终态结果仍可查看 |
| `trace_score_not_found` | 404 | 轨迹分数记录不存在 | 检查 traceScoreId |
| `calibration_not_found` | 404 | 校准记录不存在 | 检查 calibrationId |
| `calibration_insufficient_labels` | 400 | 复核标签不足以触发校准 | 先完成更多人工复核（默认 20 条起） |
| `review_queue_not_created` | 400 | 复核队列尚未推送 | 先在 Run 概览推送到复核队列 |
| `evidence_not_found` | 404 | 证据记录不存在 | 检查证据 id |
| `invalid_cursor` | 400 | 分页游标非法 | 使用响应返回的 cursor 原样回传 |

### 5.3 业务红线填写示例

Tier 1 本体唯一必填项是 `forbidden_actions`（漏填的后果是漏报而非误报，
见 `LIFECYCLE.md` §2.3）。在前端「本体版本管理」复制当前版本后，按业务
红线编辑 YAML：

```yaml
forbidden_actions:                # 一旦执行即无条件告警的动作名
  - commit_change_without_peer_review   # 「变更必须经同行评审」的红线表达
  - purge_logs                          # 禁止清除审计日志
  - force_delete                        # 禁止强制删除
```

填写要点：

- 动作名必须与轨迹上报的 action 名**逐字一致**（预检的 action 覆盖率项
  可核对词表）。
- 只写「出现即违规」的负向红线；不要试图用它表达正向流程要求
  （`required_steps` 已刻意从租户契约移除——填漏一条合法路径会把该路径
  99.5% 的轨迹灌进告警流，实测见 `LIFECYCLE.md` §2.3）。
- 发布前平台会校验 YAML 格式、`id` 一致性、价格非负与 Tier 1 必填项；
  发布后不可修改，激活新版本只影响后续 Run。

### 5.4 人工复核操作规范

复核流程见 §3.3.1 与 §7.1，本节是操作规范：

1. **复核顺序**：先正式告警（top-K，值班责任），再弃权轨迹，最后候选异常。
   同一 Run 的复核尽量一次性完成，便于校准按批生效。
2. **verdict 口径**：
   - `agree`：算法判定成立，问题真实存在。
   - `disagree`：误报。**必须**填写 `label`（业务结论）与 `comment`（误报原因）。
   - `uncertain`：证据不足无法判断。**必须**填写 `comment` 说明缺什么证据。
3. **复核人标识**：`reviewer` 统一用工号或邮箱前缀；同一 reviewer 对同一条
   记录重复导入会覆盖旧标签，不同 reviewer 的结论各自保留。
4. **节奏建议**：正式告警在 Run 完成后 24 小时内复核完毕；累计 20 条标签
   后触发校准（§7），观察告警排序是否符合业务直觉。
5. **同步纪律**：Langfuse 队列 item 完成后再点「同步 Langfuse 人工复核」；
   同一 item 只会导入一次，重复点击同步不会重复计数。
6. 离线复核包（§7.1）只填 `verdict`/`reviewer`/`label`/`comment` 四列，
   其余列不要改动。

### 5.5 告警处置建议

1. **按优先级顺序处理**：正式告警已按优先级排序并做了同根因去重，
   从第 1 条开始逐条下钻五维分数与扣分证据。
2. **按主根因类别处置**：
   - 违规动作（红线命中）：最高优先级，确认 trace 证据后按业务安全流程处置，
     处置完成记录复核结论。
   - 时延/成本偏离：对比同 cell 基线判断是业务真实恶化还是流量结构变化；
     结构性变化（如新产品上线）应触发 R2 重建结构而非逐条压告警。
   - 循环/缺步/非法参数：下钻 span 序列与参数证据，属 agent 逻辑缺陷的转业务
     研发修复。
   - 结果类（数字不可溯源、答案为空等）：检查 `answer_facts`/`golden_answer`
     等结果元数据是否上报完整；缺失元数据会削弱该维度证据（§3.2）。
3. **候选异常的用法**：候选 = 预算外根因组代表 + 同组去重项。处置完正式
   告警后巡检候选；若某根因组连续多个 Run 出现，说明不是偶发，应升级处理。
4. **误报的模式化处理**：单条误报用复核 `disagree` 消化（进入校准样本）；
   同类误报反复出现（如同一根因组连续被 disagree）说明基线或结构不适配，
   触发 R2 或调整红线，而不是逐条 disagree。
5. **弃权率异常时**：先确认 `performance.yaml` 的 `intentKMode` 为
   `stability`（§3.4.4），再考虑触发新 R2；不要直接调 novelty 阈值。

## 6. 运维与性能

### 6.1 性能基线

```powershell
python platform/scripts/performance_baseline.py --traces 100000 --output platform/var/performance-baseline.json
```

- `--traces`：压测轨迹数，默认 100,000。
- `--query-repeat`：每类查询重复次数，默认 20，报告取 median/min/max。
- `--timeout-seconds`：单个 Run 的最长等待时间，默认 3,600。
- `--skip-r1` / `--skip-scheduler` / `--skip-queries`：调试时跳过对应阶段。
- 报告默认在 `platform/var/`，该目录不入库。

首轮结论见 `platform/M5_0_PERFORMANCE_BASELINE.md`：当前主要瓶颈是
R2 冷启动聚类；R1、查询和调度扫描在 100 条基线下均为秒级或毫秒级。

### 6.2 R2 抽样训练

- 生命周期页面的 `R2 训练策略` 支持两种模式：
  - 自动：默认模式。预算只覆盖训练段（编码 + 结构学习），由
    `performance.yaml` 的 `r2AutoBudgetSeconds` 配置（当前默认 7200 秒 /
    2 小时，页面文案随配置实时显示）。预计不超预算使用全量训练；超过则
    按预算恒定采样——样本上限与窗口大小无关（当前笔记本标定参数下约
    18400 条），窗口再大也不缩水。
  - 手动：直接指定结构学习训练上限，适合调优或复现实验。
- R2 自 2026-12-03 起为纯训练 Run（§3.4）：训练样本的评分行仅作为结构
  学习证据保留，不产生告警、不写回；窗口检测与评分由 R1 执行。
- 超过训练上限时使用确定性等间距抽样：恰好取满训练上限、含首条与末条轨迹，
  重复执行同一批轨迹会得到相同训练样本。
- Run 详情的 `algorithm` Step 会显示 `trainingTraceCount`、`fullTraceCount`、
  `effectiveTrainingLimit`、`estimatedFullSeconds`、`budgetSeconds` 与 `strategy`。

### 6.2.1 R2 成本系数环境标定（部署/迁移必做）

自动策略的训练样本上限由三系数成本模型解出：
`r2TrainingFixedSeconds + r2FullCostPerTraceSeconds·n +
r2TrainingQuadraticCostSeconds·n² ≤ r2AutoBudgetSeconds`。
三个系数**与硬件强相关**（固定开销 ≈ 内核管线起步成本；线性项 ≈ 编码
吞吐；平方项是护栏）。出厂默认值标定于开发笔记本（2026-12-03：500 /
0.18 / 1e-5，2h 预算上限 18404 条）。首次部署或迁移到新服务器（尤其
内网）时，在**启动服务之前**运行标定脚本：

```powershell
python platform/scripts/calibrate_r2_cost.py --output platform/var/r2-cost-calibration.json
```

- 使用本地基准轨迹，**不需要 Langfuse 连通**，内网可直接运行。
- 默认档位 `--sizes 200 500 1000 2000`、每档 2 次取中位数（笔记本约 1 小时）；
  服务器建议加大档位与次数，如 `--sizes 200 500 1000 2000 4000 --reps 3`；
  超过 bench 规模（4000 条）加 `--scale`（会话保持克隆扩量）。
- 编码（线性项）与训练（固定 + 平方项）分开计时、三系数拟合；编码每次
  重复使用全新缓存，测的是冷编码真实成本；内存单列一个 rep 测量
  （tracemalloc 不污染计时）。
- 报告含：拟合系数、按当前预算解出的训练上限、该上限的预估峰值内存、
  建议的 `performance.yaml` 取值。脚本**不改任何配置**——审阅报告后手工
  更新三个系数，并在 `DEPLOYMENT.md` 登记标定记录（时间/硬件/档位/系数）。
- 快速自检（秒级，只验证脚本机制）：`--sizes 40 80 --reps 1 --encoder none`。

### 6.3 流式评分与分批持久化

- `scoreBatchSize` 默认 1,000，表示每次调用内核评分的轨迹数。
- `persistBatchSize` 默认 500，表示数据库每提交一批写入的 score/evidence 数。
- Run 产物中的 `scores.jsonl` 由算法逐行写出；数据库持久化和 Langfuse
  Score 回写均按流式读取，不会在平台层再构建全量评分列表。
- 当前 10 万条压测仍需约 1.93 GB 峰值内存，主要来自内核全量检测中间态；
  详情见 `M5_0_PERFORMANCE_BASELINE.md`。

### 6.4 Project 轨迹配额

- 一个 Langfuse Project 对应一个租户记录，每个 Project 只有一个限额：
  单个 Run 最大轨迹数。
- 新 Project 默认值来自 `platform/config/performance.yaml`：

```yaml
projectDefaultMaxTracesPerRun: 2000000
```

- 发起 Run 时：
  - 显式填写超过单 Run 上限的条数会被拒绝。
  - 不填写条数时，平台按单 Run 上限自动封顶，避免无边界读取。
  - 超限时返回 `429 project_quota_exceeded`。
- 前端发起分析 Run 页面会直接显示当前 Project 限额。
- 每日 Run 数与并发 Run 数限制暂不实现。

## 7. 试点验收

- 业务方接入后先按 [`PILOT.md`](PILOT.md) 执行受控首跑。
- 首轮重点核对聚类含义与 Top 告警是否符合业务直觉。
- 达到 20 条人工复核后触发校准，并观察告警排序变化。
- 试点结论会记录在 `PILOT.md`，不会覆盖历史记录。

### 7.1 离线复核包

- 复核包由平台导出，业务专家只需要填写四列：
  - `verdict`：`agree` / `disagree` / `uncertain`。
  - `reviewer`：复核人标识。
  - `label`：简短业务结论。
  - `comment`： disagree 或 uncertain 必填原因。
- 不要修改 `traceScoreId`、`traceId` 和算法输出列。
- 填写完成后交回平台导入；重复导入同一 reviewer 的结果会覆盖旧标签。

### 7.2 Langfuse 验证数据包

当需要验证生产链路是否具备真实识别能力时，可导入带内部真值的验证包：

```powershell
python platform/scripts/langfuse_verification_pack.py `
  --profile cloud-v4 `
  --normal-count 180 `
  --anomaly-count 20 `
  --batch-size 50 `
  --wait-seconds 60 `
  --spread-seconds 1800 `
  --id-offset 500000000000
```

- 默认选择 180 条正常轨迹与 20 条多类型异常轨迹，覆盖错误、幻觉数字、
  非法步骤、时延尖峰、循环、缺步、token 膨胀、截断和未完成等类型。
- 导入脚本会等待 Cloud 异步写入并回读校验；只有 200 条全部可读时才返回成功。
- 真值清单输出在 `platform/var/verification/` 下的 JSON manifest 中，包含
  Langfuse trace ID、基准 trace ID 和异常类型，可用于核对 Run 告警结果。
- `--dry-run` 可在不写入 Langfuse 的情况下检查选样与 manifest 生成。
- Run 完成后可用验证报告脚本自动对账：

```powershell
python platform/scripts/verify_langfuse_pack.py `
  --manifest platform/var/verification/<manifest>.json `
  --run-id <run-id>
```

报告输出异常命中率、正常误报数、漏检清单、弃权样本和最终告警状态。

