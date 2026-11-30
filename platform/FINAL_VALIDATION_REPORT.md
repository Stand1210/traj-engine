# 终验报告：Cloud 数据构造与效果验收（2026-11-30）

> 内网迁移前最终门禁。验证目标：① embedding 模型（bge-m3）在生产链路
> 真实生效且意图视图质量达标；② 端到端识别效果（告警召回/误报/弃权率）
> 达到预期且不低于历史基线。数据与方法与历史验证轮一致
> （`langfuse_verification_pack.py` + `verify_langfuse_pack.py`），结果可横向对比。

## 1. 验证数据构造

- 命令：`langfuse_verification_pack.py --profile cloud-v4 --regime R1
  --normal-count 180 --anomaly-count 20 --batch-size 50 --wait-seconds 90
  --spread-seconds 1800 --id-offset 700000000000`
  （id-offset 500M/600M 历史批次已用，本批 700M 避免 trace id 冲突）。
- Manifest：`platform/var/verification/langfuse-pack-1796031665.json`。
- 注入 200 条（180 正常 + 20 已知异常），异常类型覆盖 error、
  hallucinated_number、illegal_action、latency_spike、loop、missing_step、
  token_bloat、truncated、unfinished 等；时间戳散布
  2026-11-30 09:11–09:42 UTC。
- 写入回读：accepted 200 / readback 200，无丢失。

## 2. 运行配置

- Run：`run-017660835196404d`（R1，窗口 09:05–09:50 UTC，200 trace，
  09:44:45–09:46:34，succeeded）。
- 复用激活冻结结构 v17（`structure-0b1534c4dc8b44a5`，阶段 C 自动 R2
  训练于复活数据，`intent_k_mode=stability`）：R1 结构兼容校验
  （编码器契约 + 执行视图指纹）通过，`frozen_structure=true`，
  k_intent=3、k_pattern=4 与结构一致。
- 摄入路径经阶段 B 确定性去重；弃权治理按阶段 A `stability` 模式生效。

## 3. embedding 模型有效性

Run provenance（`metrics.json` `model_assets`）完整记录：

| 字段 | 值 |
|---|---|
| model_name | BAAI/bge-m3 |
| revision | 5617a9f61b028005a4858fdac845db406aefb181 |
| dimension | 1024 |
| backend | sentence-transformers==6.3.0 (torch==2.14.0+cpu, transformers==5.24.1) |
| normalization | l2；truncation tokenizer-right:8192；max_tokens 8192 |
| fingerprint | e06d2e2362d5bb75；cache_fingerprint f603dc91c7523df3 |
| embedding_source | encoder（平台离线编码，非 trace 自带） |
| contract | intent-encoder-contract-v1 |

质量证据：

- **弃权率 2.5%**（5/200）：E5 旧链路 53% → 阶段 A 修复后生产确认 1.4%
  → 本次 2.5%，处于稳定性模式预期区间（离线实测 1%~5%）。
- **结构复用门通过**：R1 未触发 `frozen_structure_unusable`，说明
  编码器契约与指纹链完好；无 degraded 标记、无降级运行。
- **意图簇口径一致**：R1 贴标签后意图簇数=3，与冻结结构 k=3 一致，
  无异常扩簇。

## 4. 端到端识别效果

对账报告：`platform/var/verification/result-run-017660835196404d.json`。

| 指标 | 本次（11-30） | 基线 R1（11-18） | 基线 R2（11-18） |
|---|---|---|---|
| 异常召回 | **0.75（15/20）** | 0.65（13/20） | 0.45（9/20） |
| 正常误报 | 1（candidate，非正式告警） | 0 | 0 |
| 弃权异常 | 1 | 0 | 5 |
| 漏检 | 4 | 7 | 6 |

- 告警预算执行：命中 16 → 正式告警 5（预算 5）+ 候选 10 + 同组去重 1；
  15 条检出异常全部进入告警流（正式或候选），唯一正常误报为候选态
  （score 68.60），未占用正式告警位。
- 漏检明细（4 条）：`hallucinated_number`（92.80 分，单维异常未越 cell
  基线）、`latency_spike`（91.67 分，同上）、`token_bloat`（66.00 分，
  低分但未命中告警规则）、`missing_step`（96.63 分）；另 1 条
  `missing_step` 弃权（60.27 分）。
- 结论：**召回 0.75 高于两轮历史基线（0.65/0.45），弃权显著收敛
  （5→1），误报可控（1 条候选，0 条正式）**。漏检集中在"分数不低但
  单维越界不足"的类型，属检测阈值的已知保守取向，可在试点校准阶段
  用复核标签调节，不构成本次门禁阻断。

## 5. 门禁判定

| 门禁项 | 结果 |
|---|---|
| embedding 模型真实生效（provenance 全字段 + encoder 来源） | ✅ |
| 意图视图质量（弃权率 ≤5%、结构复用门通过、无降级） | ✅（2.5%） |
| 识别召回不低于历史基线 | ✅（0.75 > 0.65/0.45） |
| 误报受控（正式告警零误报） | ✅ |
| 无静默降级/无伪造字段 | ✅（弃权显式计数、degraded 为空） |

**判定：通过，可进入内网迁移。** 遗留项：4 条漏检类型的阈值调优转入
M7 试点校准流程处理。
