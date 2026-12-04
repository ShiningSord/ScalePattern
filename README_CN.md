# ScalePattern — ASAP7 开源代码与数据

> **Language / 语言**: [English](README.md) | **简体中文**

**ScalePattern** 通过**符号压缩模式（Symbolic Squish Pattern, SSP）**将自然语言设计规则手册（DRM）的语义解析与离散网格上的**精确整数 CP-SAT**版图求解解耦，从而大规模自动生成紧贴边界且几何多样的 `PASS` / `VIOLATION` GDSII 测试版图库。本开源仓库提供基于公开 **ASAP7** 7nm 预测工艺（`79` 页 DRM、`200` 条规则中评测 `179` 条、`0.5 nm` DBU、`52.0%` 多层规则、`39.7%` 复合条件规则）的完整求解、版图导出、Calibre 验证与实验复现代码及数据；上游离线先验构建与 LLM 规划提示词流水线未包含在本公开仓库中。

本仓库提供以下内容：
- 四个模型底座（`GPT-6.1 Terra`、`DS-Flash`、`GPT-6 Luna`、`Qwen3.6`）的全部 **700** 份 ASAP7 符号压缩模式（SSP），以及 24 规则 $K$ 缩放 SSP 集合（`batch0_24rules/`）与 353 用例求解器消融极性/用例清单（`batch1_353cases.json`）；
- **精确整数 CP-SAT 边界优先求解器**（353 消融用例平均耗时 `0.76 s/规则`）与 **$L_1$ 随机目标几何多样化**（$K$ 缩放）引擎；
- 自动化的 **CP-SAT → GDSII** 转换及纯网格几何合法性检查脚本（`0.5 nm` DBU）；
- 自动化的 **Calibre Golden DRC 与 131 规则 $\pm 1\text{ DBU}$ 边界标尺（Boundary Oracle）**验证脚本，随包直接提供自包含单文件 **ASAP7 参考 Calibre SVRF 规则文件**（`data/asap7/deck/asap7.svrf`，含 `258` 个 `RULECHECK` 检查块，覆盖全部 `179` 条评测规则与高层金属继承检查；公开的 ASAP7 1p7 设计规则手册 PDF 可直接从 [The-OpenROAD-Project/asap7](https://github.com/The-OpenROAD-Project/asap7) 获取）；
- 全部 **41,322** 个预生成的 ASAP7 GDSII 版图（**37,766** 个 ScalePattern $K=10$ 版图 + **3,556** 个 Codex Direct $N=10$ 基线版图），封装为带 SHA-256 校验的 `.tar.gz` 压缩包；
- 论文公开的 ASAP7 汇总 Token 与离线先验构建分摊审计数据（GPT-6 Luna `1.58k` tokens/有效 GDS，较 Direct Luna `15.9k` 降低 `10.0×`；Terra `1.45k` 较 Direct Terra `10.7k` 降低 `7.4×`；`84.57M` Token 离线构建在 `100×` 复用周期下分摊至 `1.56k`）；
- 一键复现脚本，用于从磁盘回读 GDS 并严格校验全部 ASAP7 实验指标（`Table I–II`、`Fig. 9`、`Fig. 10(a)`、`Fig. 11`、`Fig. 13(a)–(b)`、`Fig. 15(a)–(b)`、`30-Mutant` 变异检出、`131` 规则 $\pm 1\text{ DBU}$ 边界标尺、`Primary 1-Pair` 工具对照与模板消融）。

---

## 快速开始（一键复现）

### 环境配置

建议在 macOS 或 Linux 上使用 **Python 3.11** 及以上版本：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

核心依赖（`requirements.txt`）：
- `ortools==9.14.6206`（CP-SAT 整数规划求解器）
- `gdstk==1.0.0`（GDSII 版图写出与回读解析）
- `jsonschema>=4.18,<5`（SSP 与求解结果 Schema 校验）

可选安装为可编辑包（安装后可直接运行 `scalepattern` 命令）：

```bash
python -m pip install -e .
```

### 运行一键复现

```bash
./scripts/reproduce_all.sh
```

默认模式依次执行以下三个步骤：
1. **解压并校验全部 41,322 个 GDSII 版图**（`scripts/unpack_gds.py` → `artifacts/gds/`），校验 6 个 `.tar.gz` 压缩包及全部单个 `.gds` 文件的 SHA-256 校验和。
2. **运行在线精确整数 CP-SAT ($K=10$) → GDSII 冒烟求解验证**（`scripts/run_cpsat_to_gds.py --k 10 --smoke --verify-signatures`），从四个模型底座各抽取代表性 SSP 现场求解并导出 `264` 个版图，验证 100% 纯网格合法性及与随包附带 GDS 完全一致的 `topology_signature`、`gds_signature` 和 `gds_gaps`。
3. **重算几何指标并校验全部实验图表**（`scripts/reproduce_asap7_tables.py --check`），从磁盘回读全部 `0.5 nm` 网格 GDSII 文件，在终端打印 **Table II** 并校验：
   - **Table I & II**：`179` 条评测规则（`Simple 33 / Medium 61 / Hard 85`）、`77.8%–79.8%` Calibre 0-DBU 边界命中率（`38–46` 条全紧贴边界规则，对比 Codex `28.5%–28.7%`）、`26.48–36.23` 5% 间距分离有效 GDS/规则，以及在线 Token 开销（Codex `10.7k` / `15.9k` 对比 ScalePattern `1.45k` / `1.45k` / `1.58k` / `1.35k`）；
   - **Fig. 9 & Fig. 10(a) 与 Sec. IV-F**：按复杂度分层的严格规则通过率 $\bar{V}$ 与 5%-分离多样性（Terra 在 Hard 层级实现 `5.25×` 提升：`34.51` vs `6.58`/规则）、ASAP7 成本–多样性 Pareto 前沿，以及 Sec. IV-F 规划吞吐（三个较强底座为 `5.02–5.44 s/有效 GDS`，较 Direct `13.76–16.38 s` 提速 `2.74×–3.14×`；Qwen3.6 为 `19.17 s`，外加 `3.8–11.3` CP-SAT CPU 工时秒/有效 GDS）；
   - **Fig. 11**：全部 10 个定性展示的 Calibre 验证版图（`M6.S.1`、`ACTIVE.W.3`、`LIG.S.1` 含 `3.5/15.0 nm` `L<=36` 豁免与 `18.0 nm` 主检查、`LIG.GATE.S.10` 走廊 `4.5/5.0 nm` 与斜角 `3.0x4.0 -> 5.00 nm`、`WELL.A.1B` `1-DBU²` L 型空洞分裂 `5832.00` vs `5831.75 nm²`，以及 `V1.S.3` 紧贴边界样本 `sample_001` Disjoint M2 与 `sample_000` L-M2 `30.00 nm`）；
   - **Fig. 13(a)–(b)**：先验与拓扑扩展累加消融（`Primary 1-Pair` $\bar{V}$ `74.9% -> 83.8% -> 87.2%`、`2.31×` 有效版图扩展、`34.0k -> 31.9k` tokens/规则、`15` 条跨规则引用规则 `1/15 -> 9/15 -> 13/15`）以及求解器后端对比（连续求解取整网格合法率 `90.9%` vs 精确整数 CP-SAT `100.0%`，边界优先优化将 0-DBU 由 `42.7%` 提升至 `73.3%`，仅 `0.76 s/规则`）；
   - **Fig. 15(a)–(b)**：24 规则 $K$ 缩放曲线（`Fixed-3` `106` 有效 / `101` 5%-分离 → `K=12` `447` (`4.22×`) / `283` (`2.80×`)）及 `84.57M` Token 离线构建分摊曲线（`100×` 周期收敛至 `1.56k`，较 Direct Terra `10.7k` 节省 `6.9×`）；
   - **Sec. IV-E 对照与 131 规则 Oracle / 30-Mutant**：`Codex (Luna) + SSP Tool` 单对对照（`69.8%` $\bar{V}$、`70.7%` 0-DBU、`133.6k`）及 `shared_113_subset` 模板负面对照（`66.4% -> 48.7%`）。
   完整结果报告输出至：
   - `artifacts/reports/asap7_reproduction.md`
   - `artifacts/reports/asap7_reproduction.json`

> **关于 Token 审计数据**：在线 API 总量与一次性离线构建总开销无法从静态 SSP/GDS 文件反向推导，因此论文发表的汇总 Token 与分摊审计数据整理于 `data/asap7/calibre_evidence/asap7_token_and_amortization.json`，并在验证阶段与 GDS 回读计数的有效版图数量逐项交叉核对。
>
> **关于 $K=12$ 在线重放波动**：在单次求解时间上限下于不同 CPU 或进程数重跑 24 规则 `batch0` $K=12$ 缩放时，准入版图数量可能因搜索竞争出现 $\pm 1\text{–}2$ 个的轻微波动；随包冻结的 `447` 准入 / `283` $5\%$-分离 / `184` $10\%$-分离计数与正文结果严格一致。
>
> **关于导出准入与直接生成基线原始版图**：`scalepattern/gds/admission.py` 是 ScalePattern 的纯网格几何导出准入检查（全部 `37,766` 个 ScalePattern GDS 通过率为 `100%`），而 Codex Direct `.tar.gz` 压缩包保留模型直接输出的所有原始 GDS（含 GPT-6 Luna 的 `14` 个自相交非法文件），以便不经过滤直接送入 Calibre 评测。

如需在本地全量重求解全部 700 份 ASAP7 SSP（$K=10$）（全部 700 份 SSP / 3,424 个候选的总单线程 CP-SAT 工时约为 73 CPU 小时，建议使用 `--workers` 开启多进程）：

```bash
./scripts/reproduce_all.sh --full-solve --workers 8
```

---

## Calibre 验证（可选）

本仓库已**随包直接附带**工程师构建的 **ASAP7 研究与基准参考自包含单文件 Calibre `.svrf` 规则文件**（`data/asap7/deck/asap7.svrf`；共 `258` 个可执行 `RULECHECK` 检查块，采用 `0.5 nm` 规则网格并针对 Calibre `v2017.4_35.25` 验证，覆盖全部 `179` 条评测规则与高层金属继承检查；仅用于学术研究与基准复现，并非 ASU/晶圆厂官方签核规则）。需要公开 **ASAP7 1p7 设计规则手册（DRM）** PDF 的用户可直接前往 OpenROAD / ASU 官方 ASAP7 仓库获取：<https://github.com/The-OpenROAD-Project/asap7>。

若本地或远程主机具备授权的 Calibre 环境，`scripts/run_calibre_verify.py` 和 `scripts/reproduce_all.sh` 将**默认直接调用随包附带的** `data/asap7/deck/asap7.svrf`（仍可通过 `--deck FILE` 或 `--calibre-deck FILE` 手动覆盖路径）。运行边界标尺时，脚本会在临时目录中即时生成 131 条可微扰规则的 $\pm 1\text{ DBU}$ 边界测试 Deck，不会向仓库写入临时 `.svrf` 文件。

```bash
# 本地运行 Calibre Golden + 131 规则 ±1 DBU 边界标尺验证（默认使用随包附带的 data/asap7/deck/asap7.svrf）
python3 -B scripts/run_calibre_verify.py \
  --backbone gpt61_terra \
  --rule WELL.W.1 \
  --boundary-oracle

# 通过 SSH 在远程 Calibre 服务器上执行（同样支持 `--deck /path/to/custom.svrf` 覆盖）
python3 -B scripts/run_calibre_verify.py \
  --ssh-host <your-calibre-host> \
  --calibre-bin /path/to/calibre \
  --backbone gpt61_terra \
  --boundary-oracle

# 在一键复现中启用在线 Calibre 验证（默认使用随包附带的 ASAP7 Deck）
./scripts/reproduce_all.sh --calibre --boundary-oracle
./scripts/reproduce_all.sh --boundary-oracle --ssh-host <your-calibre-host>
```

---

## 仓库结构与包含数据

```text
.
├── README.md                              # 英文说明文档
├── README_CN.md                           # 中文说明文档（本文件）
├── LICENSE                                # Apache 2.0 开源协议
├── NOTICE                                 # ASAP7 上游 BSD 3-Clause 声明
├── pyproject.toml                         # Python 包配置文件（scalepattern）
├── requirements.txt                       # 固定版本的 Python 依赖列表
├── scalepattern/                          # 核心 Python 包
│   ├── cli.py                             # 统一命令行入口（`python3 -m scalepattern ...`）
│   ├── config/                            # ASAP7 配置、Schema 标识与单位校验
│   ├── solver/                            # 精确整数 CP-SAT 边界优先求解器、几何校验与 L1 K 缩放
│   ├── gds/                               # CP-SAT -> GDSII 导出、纯网格准入与几何签名计算
│   ├── calibre/                           # 自动化 Golden DRC 与 ±1 DBU 边界标尺运行器
│   └── eval/                              # 统一评测指标与基准报告生成模块
├── data/asap7/                            # ASAP7 基准数据与实验结果
│   ├── rules/                             # 200 条规则索引、179 条评测集、复杂度分层、层映射及 K=10 契约
│   ├── deck/                              # 自包含单文件 ASAP7 参考 Calibre 规则文件（`asap7.svrf`）
│   ├── ssps/                              # 4 个模型的 700 份 K=10 SSP、24 规则 K 缩放 SSP 及 353 用例极性/用例清单
│   ├── gds_bundles/                       # 6 个带 SHA-256 校验的 .tar.gz 压缩包（共 41,322 个 GDS，约 1.6 MiB）
│   └── calibre_evidence/                  # Golden DRC 命中、131 规则 ±1 DBU 边界标尺、30-Mutant、消融与汇总 Token JSON
├── scripts/                               # 独立运行与一键复现脚本
│   ├── reproduce_all.sh                   # 一键端到端复现脚本
│   ├── unpack_gds.py                      # 解压并校验全部 41,322 个 GDS 的 SHA-256
│   ├── run_cpsat_to_gds.py                # 从已保存 SSP 执行精确整数 CP-SAT（K 缩放）-> GDSII 转换
│   ├── run_calibre_verify.py              # 可选的在线 Calibre Golden 与 ±1 DBU 边界验证
│   └── reproduce_asap7_tables.py          # 从 GDS 与证据重新计算指标并校验基准报告
└── tests/                                 # 单元测试与集成测试（共 50 项测试）
```

### 包含的 ASAP7 数据概览

| 数据类别 | 路径 | 内容说明 |
| --- | --- | --- |
| **规则库与图层映射** | `data/asap7/rules/` | `79` 页 DRM 索引（`200` 条总规则、`179` 条评测规则：`Simple 33 / Medium 61 / Hard 85`，`52.0%` 多层、`39.7%` 复合条件；公开 1p7 DRM 可由 OpenROAD ASAP7 仓库直接下载）；`36` 组 GDS 图层映射与 $K=10$ 求解契约。 |
| **参考 Calibre Deck** | `data/asap7/deck/` | 自包含单文件 ASAP7 研究/参考 Calibre SVRF 规则文件（`asap7.svrf`，SHA-256 `d4c06d2c...`，共 `258` 个 `RULECHECK` 检查块，在 `0.5 nm` 网格上覆盖全部 `179` 条评测规则及高层金属继承检查）。 |
| **预生成 SSP** | `data/asap7/ssps/` | `700` 份 SSP JSON（`gpt61_terra`: `173`、`ds41_flash` / `DS-Flash`: `176`、`gpt6_luna`: `174`、`qwen36_35b` / `Qwen3.6`: `177`）；另含 `batch0_24rules/`（24 规则 $K$ 缩放基准）与 `batch1_353cases.json`（174 规则 / 353 用例求解器消融极性/用例清单）。 |
| **ScalePattern $K=10$ 版图库** | `data/asap7/gds_bundles/scalepattern_k10_*.tar.gz` | 共 `37,766` 个预生成 GDSII 版图（`gpt61_terra`: `8,064` [`7,868` 有效]；`ds41_flash`: `10,430` [`10,064` 有效]；`gpt6_luna`: `9,286` [`8,715` 有效]；`qwen36_35b`: `9,986` [`7,726` 有效]）。 |
| **Direct $N=10$ 基线版图库** | `data/asap7/gds_bundles/direct_n10_*.tar.gz` | 共 `3,556` 个基线 GDSII 版图（`codex_gpt61_terra`: `1,790` [`1,728` 有效]；`codex_gpt6_luna`: `1,766` [`1,538` 有效]）。 |
| **验证、Token 与消融证据** | `data/asap7/calibre_evidence/` | Calibre Golden 命中记录、`131` 规则 $\pm 1\text{ DBU}$ 边界标尺结果、`30-Mutant` 检出结果、`asap7_token_and_amortization.json`（汇总 Token 与 `84.57M` 离线分摊）、先验/求解器/工具/模板消融与 24 规则 $K=0\dots 12$ 缩放曲线。 |

---

## 分步使用示例

### 解压并校验 GDSII 版图包

```bash
python3 -B scripts/unpack_gds.py
```

### 从已保存 SSP 运行精确整数 CP-SAT ($K$ 缩放) → GDSII 转换

```bash
# 跨四个模型底座的快速求解与签名一致性校验（约 <2 秒）
python3 -B scripts/run_cpsat_to_gds.py --k 10 --smoke --workers 4 --verify-signatures

# 指定模型底座与单条规则进行 K=10 求解与签名校验
python3 -B scripts/run_cpsat_to_gds.py --backbone gpt61_terra --rule ACTIVE.W.3 --k 10 --verify-signatures

# 全量重求解全部 700 份 SSP
python3 -B scripts/run_cpsat_to_gds.py --k 10 --all --workers 8 --verify-signatures

# 重放 24 规则 K=0..12 几何多样化缩放基准
python3 -B scripts/run_cpsat_to_gds.py --batch0-smoke --k 12 --workers 4
```

### 重新计算并校验基准实验报告

```bash
python3 -B scripts/reproduce_asap7_tables.py --check
```

### 使用 `scalepattern` CLI 对已保存或自定义 SSP 执行求解与导出

```bash
# 列出全部 200 条 ASAP7 规则
python3 -B -m scalepattern rules

# 从随包已保存的 SSP 运行精确整数 CP-SAT (K=10) 求解、导出 GDS 并查看状态
python3 -B -m scalepattern solve --run runs/demo --backbone gpt61_terra --rule WELL.W.1 --k 10
python3 -B -m scalepattern export --run runs/demo
python3 -B -m scalepattern status --run runs/demo

# 或直接对本地自定义 SSP JSON 文件运行求解与导出
python3 -B -m scalepattern solve --run runs/custom --ssp path/to/ssp.json --k 10
python3 -B -m scalepattern export --run runs/custom

# 通过 CLI 复现全部 ASAP7 实验图表
python3 -B -m scalepattern reproduce --check
```

---

## 测试

运行完整测试集（共 50 项单元测试与集成测试，涵盖整数 DBU 边界编译、精确整数 CP-SAT 边界优先求解、$L_1$ 随机目标采样、GDS 导出与纯网格准入校验、空候选列表拦截、Bash 3.2 脚本兼容性、随包 ASAP7 SVRF Deck 完整性与标尺一致性校验、合成 Deck 上的 $\pm 1\text{ DBU}$ 微扰测试、本地与 SSH 模拟 Calibre 执行、仓库打包规范检查及完整基准/Token/图表报告校验）：

```bash
python3 -B -m unittest discover -s tests -v
```

---

## 开源协议与致谢

- 本仓库源代码与复现脚本基于 **Apache License 2.0** 协议发布（见 [`LICENSE`](LICENSE)）。
- 随附的 ASAP7 规则元数据、预生成 SSP 及参考 SVRF 校验规则基于公开学术工艺 **ASAP7 predictive 7nm PDK**（L. T. Clark 等，*Microelectronics Journal* 53, 2016），遵循其上游 **BSD 3-Clause** 声明（见 [`NOTICE`](NOTICE)）。
