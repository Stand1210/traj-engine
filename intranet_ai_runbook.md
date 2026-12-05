# 内网部署执行手册（写给接手的 AI 编程助手 + 核对它的工程师）

> 读者假设：屏幕前操作的是内网一台**能力较弱的 vibe coding AI 工具**，
> 它背后有一名不改代码、只核对结果的迁移工程师。每一站三段：
>
> - **🤖 提示词** —— 工程师直接粘贴给 AI 的任务描述，护栏已写好，照抄。
> - **👀 核对项** —— AI 声称完成后工程师亲自确认的客观项（命令原始输出、
>   文件是否存在、退出码）。**AI 说"完成"不算完成，核对项全过才算。**
> - **⚠️ 危险动作** —— 该站 AI 常见且必须拦下的自作主张。
>
> 本手册所有命令均来自仓库既有文档口径（`AGENTS.md`、
> `platform/INTRANET_HANDOFF.md`、`platform/DEPLOYMENT.md`、
> `platform/USAGE_GUIDE.md`），无自创命令、无自创组件。事实有疑以
> `INTRANET_HANDOFF.md` 为准。

---

## 第 0 站 · 接管上下文（不做任何操作）

**🤖 提示词**（即 `INTRANET_HANDOFF.md` §2 的官方首个提示词，逐字使用）

```text
你是本仓库的接手开发助手。请先阅读 AGENTS.md、platform/INTRANET_HANDOFF.md、
platform/DESIGN.md、platform/DEPLOYMENT.md 和 platform/USAGE_GUIDE.md。
遵守其中的硬性规则，不要引入生成式判官或未记录的模型依赖。
开始任务前先复述你的理解、改动范围和将运行的验证命令。
```

**👀 核对项**：听 AI 复述理解，对照下表。右列说法一旦出现 = 接管失败，
让它重读，**不要开始后续站点**（出处 `INTRANET_HANDOFF.md` §9.2）：

| 正确理解 | 接管失败的信号 |
|---|---|
| 全链路无 LLM、无在线模型服务 | "需要接入外部大模型/加个 AI 判官" |
| embedding 是离线 bge-m3 本地推理，可选启用 | "embedding 需要联网调用" |
| 一个 Project 对接一个 Langfuse v4 实例 | 想恢复 mixed-agent 检测或 `foreign_ratio` |
| 改动必须有对应测试并跑完整门禁 | 想"先改内核再补测试"或绕过测试 |
| 凭据只在内网 secret / 部署机 `.env` | 想把任何 key 写进代码/文档/YAML |
| 存储是 Python 内置 SQLite | 提到 Postgres/Redis/alembic 等仓库不存在的组件 |

**⚠️ 危险动作**：AI 没读完文档就基于"常识"虚构栈。本仓库没有 ORM 迁移
工具——建库靠 `python -m platform.app.cli init` +
`platform/contracts/schema.sql`（契约口径见 handoff §3）。

---

## 第 1 站 · 检出代码并验证基线

**🤖 提示词**

```text
第一步只做一件事：确认仓库完整检出。执行 git log -1 --oneline 和
git status，把两条命令的原始输出贴给我。禁止修改任何文件、禁止安装、
禁止初始化数据库。
```

**👀 核对项**：`git log -1` 的 commit 与云端工程师给你的交接基线 hash
一致；`git status` 干净。迁移方式二选一：Git bundle 或发布包，
**不混用手工拷贝**（handoff §4）。

**⚠️ 危险动作**：发现"好像少文件"就去公网补齐。缺文件先停下核对。
另注意：**发布包不含** `.env`、`platform/var/`、`node_modules/`、真实
租户档案、基准数据——第 4 站标定脚本需要基准数据（`data/bench_v1/`），
走发布包迁移时必须先单独建立受控数据资产，否则跳过标定就违规。

---

## 第 2 站 · 安装依赖（钉死版本）

**🤖 提示词**

```text
第二步：安装依赖。仓库根有 requirements.txt（FastAPI 0.115.6、Uvicorn
0.34.0、PyYAML 6.0.3、torch 2.14.0、sentence-transformers 6.3.0、
transformers 5.24.1 等，全部钉死版本）。内网 PyPI 镜像地址【工程师填】
（离线 wheelhouse 则告诉我目录）。执行 python -m pip install -r
requirements.txt，完成后把安装输出与 python -m pip check 结果贴给我。
前端依赖执行 npm --prefix frontend ci（npm 镜像地址【工程师填】）。

禁止：改 requirements.txt、升降级任何钉死版本、安装清单外的包、改
package.json 或绕过 package-lock.json。装不上就贴原始报错停下。
```

**👀 核对项**：`pip check` 报 `No broken requirements found.`；Python
3.11.x（`python --version`）；Node `>=24 <25`（`node --version`）。
镜像实际地址由工程师按纪律补录 `DEPLOYMENT.md`，AI 不代笔。

**⚠️ 危险动作**：为"解决冲突"动版本钉——冲突说明镜像缺货，属迁移问题
不属代码问题。torch 用 **CPU wheel**：代码硬编码
`SentenceTransformer(..., device="cpu")`（`platform/app/intent_encoder.py:209`），
**GPU 化不在部署范围，属代码变更，须回传云端走正常改动流程**。

---

## 第 3 站 · 放置离线模型包并校验

**🤖 提示词**

```text
第三步：校验工程师已用外部介质拷入的 bge-m3 模型包（10 个文件，约
2.27GB）。执行：
python -m platform.scripts.verify_model_assets --root <工程师给的模型包目录>
退出码必须为 0，贴完整输出，并指出输出的资产指纹是否等于
e06d2e2362d5bb75。

禁止：修改 platform/config/model_assets.json（入库只读清单）；禁止任何
下载/生成/补全权重文件的行为。校验失败只允许报告哪个文件缺失或 hash
不符，然后停下等人工重拷。
```

**👀 核对项**：退出码 0；资产指纹与 handoff §5 记录一致。缺文件/篡改
的失败分支留给第 7 站验收时**故意**演练。模型包放默认位置时可省
`--root`（缺省 `platform/var/models/bge-m3`），或用 `$env:TRAJ_MODEL_ROOT`
指向任意目录（PowerShell；Linux 换 `export`）。

**⚠️ 危险动作**：hash 不符时提议"重新生成清单/跳过校验"。校验器与
服务启动门禁同一套 SHA-256 口径，绕过 = 违反 AGENTS.md 纪律。

---

## 第 4 站 · R2 成本系数标定（**启动服务之前**）

这是全手册最重要的一站：出厂系数标定于云端开发笔记本，不重标定则
训练上限不反映内网真实算力（handoff §7 第 7 项，DESIGN.md §7.16）。

**🤖 提示词**

```text
第四步：在本机重标定 R2 成本系数。脚本离线运行、不访问 Langfuse、
不修改任何配置。仓库根执行：

$env:TRAJ_INTENT_ENCODER = "bge-m3"
python platform/scripts/calibrate_r2_cost.py --sizes 200 500 1000 2000 4000 --reps 3 --output platform/var/r2-cost-calibration-intranet.json

（Linux 用 export。想调整档位/加 --scale/缩减采样，先说明理由征得我
同意。）

跑完把报告 JSON 中这三组内容原样转述：建议系数
r2TrainingFixedSeconds / r2FullCostPerTraceSeconds /
r2TrainingQuadraticCostSeconds、预算推导的训练上限、预计峰值内存。

禁止：根据报告修改 platform/config/performance.yaml；禁止改脚本本体；
禁止未经我同意缩减采样。
```

**👀 核对项**：JSON 报告存在；三个建议系数为正且非 nan；训练上限数量
级合理。报告带回云端：由云端工程师人工更新 `performance.yaml` 并在
`DEPLOYMENT.md` §3.19 追加"内网标定验收"条目。**AI 在这条链路只许跑
脚本、只许读报告。**

**⚠️ 危险动作**：AI 照报告直接改配置——配置更新是人工收尾项。

---

## 第 5 站 · 空库初始化 + 前端构建 + 配置

**🤖 提示词**

```text
第五步：初始化。命令固定：
python -m platform.app.cli init --db platform/var/traj-engine.db
npm --prefix frontend run build

凭据与环境由工程师在部署机 .env / 内网 secret 系统配置：你不生成、
不猜测、不写入任何 key；profile 固定 selfhosted-v4，内网 Langfuse 基础
地址只用启动参数 --base-url 传入（地址【工程师填】），不写死进代码。
需要我提供的信息一次列成问题清单问我，除此之外不执行别的命令。
```

**👀 核对项**：`cli init` 建的是**空 SQLite 库**；`frontend/dist` 已
生成。特别确认：外网 `platform/var/traj-engine.db` **没有被拷进来当
生产库**（外网库含外网运行数据、租户凭据与历史 Run，禁止直拷，
handoff §8）。历史 Run 迁移是单独立项，不在本流程顺手做。

**⚠️ 危险动作**：生成"旁路开关/跳过校验模式"——本仓库刻意没有此类
开关；把 Cloud profile 留作默认。

---

## 第 6 站 · 启动 + 冒烟

**🤖 提示词**

```text
第六步：启动与冒烟，执行并归档每步原始输出：
python -m platform.app.cli run --profile selfhosted-v4 --base-url <内网Langfuse地址> --db platform/var/traj-engine.db --port 8000
python -m platform.app.cli smoke --profile selfhosted-v4 --base-url http://127.0.0.1:8000

常驻方式听工程师指定，不要自行发明。禁止为通过 smoke 修改任何校验、
测试或业务代码；失败只贴报错。
```

**👀 核对项**：smoke 通过；工程师浏览器打开 `http://127.0.0.1:8000/`
见生产控制台；`/api/v1/health` 正常；配置/连通性页显示**内网 v4 而非
Cloud**——最常见带病点。

---

## 第 7 站 · 人工验收清单（对照 handoff §7"人工检查"逐项过）

```text
第七步：逐项执行验收清单（我口述给你），每项记录"命令 + 原始输出"。
任何一项过不了就停下贴报错，禁止修改代码或删检查项让它变绿。
```

1. `http://127.0.0.1:8000/` 控制台可打开；
2. `/api/v1/health` 返回正常；
3. Langfuse 连通性、版本、profile = 内网 v4；
4. 新建/导入租户后：轨迹读取、Run、Scores 写回、复核队列同步走通；
5. 注册生命周期后调度进程保持运行，R1/R2 历史可持久化；
6. **故意移除任一权重文件后启动必须失败且报错含修复指引**（验收红线，
   不得跳过，验完恢复）；冷启动至健康约 45s 为开发机口径，内网记下
   实际秒数即可；
7. R2 系数已在内网标定（第 4 站）且报告留档。

---

## 第 8 站 · 完整门禁（只读验证）

**🤖 提示词**

```text
第八步：跑完整门禁，三份输出完整存档：
python -m compileall -q platform
python -m unittest discover -s platform/tests -v
npm --prefix frontend run build

失败处理：环境原因（缺包/缺权重/端口占用）修环境重跑；凡需要改动任何
仓库文件才能通过的情形，立即停止并整理失败用例与报错给我上报云端。
禁止改断言、跳过用例、修改源码让测试变绿。
```

**👀 核对项**：unittest 全绿；unexpected failure = 0；个别用例因环境
自动 skip 属正常（如真实权重集成用例在无权重环境 skip），记录数量与
原因供云端确认。前端构建通过、dist 更新。

**⚠️ 危险动作**：AI 用 pytest 替换 unittest（仓库口径是 unittest，
见 AGENTS.md 命令表），或"顺手"重构测试目录。

---

## 第 9 站 · 带回云端的结果包（工程师人工）

1. 第 7 站各项 + 第 8 站三门禁的完整输出存档；
2. `platform/var/r2-cost-calibration-intranet.json` 与三系数建议表；
3. AI 执行中所有**超出提示词范围**的动作记录（哪怕它说"顺手"——这是
   排查隐性改动的唯一线索）；
4. 内网 Langfuse 实际地址、pip/npm 镜像地址（云端按纪律补录
   `DEPLOYMENT.md`，仓库不留凭据）。

---

## 附录 A · 术语卡（给工程师）

| 术语 | 一句话 |
|---|---|
| Langfuse | 轨迹观测平台。云端开发连公网 Cloud v4；内网必须连自托管 v4。页面显示 Cloud = 配置残留 |
| profile `selfhosted-v4` | 连内网 Langfuse 的连接档案；地址只用 `--base-url` 传，不进代码 |
| Run / R1 / R2 | 一次分析任务及两档生命周期；R2 有成本系数推导的单次训练上限，第 4 站标的就是它 |
| 门禁 | `AGENTS.md` 的验证纪律（编译/unittest/前端构建/基准五道门禁），全离线内网可跑 |
| 发布包 | `cli release` 产物；不含 var、.env、node_modules、真实租户、基准数据 |
| 基准数据 | `data/bench_v1/`，第 4 站标定脚本依赖；发布包方式迁移需单独建立 |

## 附录 B · 红线速查（打印贴屏幕边上）

1. **改代码才能过的验收 = 停下上报**，不是改代码。
2. `model_assets.json`、`requirements.txt`、`package-lock.json`、
   `performance.yaml`、`schema.sql`：AI 只读；改动须云端结论。
3. 密钥不进 Git、不进对话、不进日志、不进文档。
4. 权重靠外部介质拷贝；外网 `platform/var/` 永不进生产库。
5. 站点顺序不可打乱，核对项全过才算完成，AI 自述"成功"不算。
6. 一切事实以 `AGENTS.md` → `INTRANET_HANDOFF.md` → `DESIGN.md` →
   `DEPLOYMENT.md` → `USAGE_GUIDE.md` 的读取顺序为准；本手册只是编排，
   与文档冲突时以文档为准并上报差异。
