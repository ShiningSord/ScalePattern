# ScalePattern — ASAP7 Open-Source Artifact

> **Language / 语言**: **English** | [简体中文](README_CN.md)

**ScalePattern** decouples natural-language Design Rule Manual (DRM) interpretation via **Symbolic Squish Patterns (SSPs)** from **exact integer CP-SAT** layout synthesis on the discrete database-unit (DBU) grid to generate diverse, boundary-tight `PASS` / `VIOLATION` GDSII test pattern libraries at scale. This repository provides the open-source **ASAP7** 7nm predictive PDK verification and reproduction package (`79`-page DRM, `179` evaluated rules out of `200`, `0.5 nm` DBU, `52.0%` multi-layer, `39.7%` compound-condition), enabling independent execution of all saved SSPs through the exact integer CP-SAT solver, GDSII export, Calibre verification, and full benchmark table/figure reproduction. Upstream offline prior-construction and LLM planning prompt pipelines are omitted from this artifact.

What this repository provides:
- All **700** ASAP7 Symbolic Squish Patterns (SSPs) across four LLM backbones (`GPT-6.1 Terra`, `DS-Flash`, `GPT-6 Luna`, `Qwen3.6`), together with the 24-rule $K$-scaling SSP set (`batch0_24rules/`) and 353-case solver-ablation polarity/case manifest (`batch1_353cases.json`);
- The **exact integer CP-SAT boundary-first solver** (`0.76 s/rule` across 353 ablation cases) and **$L_1$ random-target geometric diversification** ($K$-scaling) engine;
- Automated **CP-SAT → GDSII** conversion with pure-grid geometry admission checks (`0.5 nm` DBU);
- Automated **Calibre Golden DRC** and **131-rule $\pm 1\text{ DBU}$ boundary-oracle** verification scripts backed by our **bundled self-contained flattened ASAP7 reference Calibre SVRF deck** (`data/asap7/deck/asap7.svrf`, `258` `RULECHECK` blocks covering all `179` evaluated rules plus inherited upper-metal checks; users can obtain the public ASAP7 1p7 DRM PDF directly from [The-OpenROAD-Project/asap7](https://github.com/The-OpenROAD-Project/asap7));
- All **41,322** pre-generated ASAP7 GDSII layouts (**37,766** ScalePattern $K=10$ + **3,556** Codex Direct $N=10$ baseline layouts) packaged as SHA-256-verified `.tar.gz` bundles;
- Published ASAP7 aggregate online token and offline prior amortization audits (`1.58k` tokens/valid GDS on GPT-6 Luna, `10.0×` cheaper than Direct Luna's `15.9k`; `1.45k` on Terra vs `10.7k` Direct Terra = `7.4×`; `84.57M`-token offline prior build amortized to `1.56k` at `100×` cycles);
- A one-click reproduction pipeline verifying all ASAP7 manuscript metrics (`Table I–II`, `Fig. 9`, `Fig. 10(a)`, `Fig. 11`, `Fig. 13(a)–(b)`, `Fig. 15(a)–(b)`, 30-mutant detection, 131-rule $\pm 1\text{ DBU}$ boundary oracle, `Primary 1-Pair` tool-augmented control, and template negative control).

---

## Quick Start (One-Click Reproduction)

### Environment Setup

Python **3.11** or newer on macOS or Linux is recommended.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Core dependencies (`requirements.txt`):
- `ortools==9.14.6206` (CP-SAT integer solver)
- `gdstk==1.0.0` (GDSII export & polygon readback)
- `jsonschema>=4.18,<5` (SSP & solve-result schema validation)

Optional editable install (registers the `scalepattern` console command):

```bash
python -m pip install -e .
```

### Run One-Click Reproduction

```bash
./scripts/reproduce_all.sh
```

The default run executes three stages:
1. **Unpack and verify all 41,322 GDSII layouts** (`scripts/unpack_gds.py` → `artifacts/gds/`), checking SHA-256 checksums for all 6 `.tar.gz` archives and every individual `.gds` file.
2. **Run a live exact integer CP-SAT ($K=10$) → GDSII smoke solve** (`scripts/run_cpsat_to_gds.py --k 10 --smoke --verify-signatures`), solving representative SSPs across all four backbones (`264` exported layouts) and verifying 100% pure-grid admissibility and exact geometric signature match (`topology_signature`, `gds_signature`, `gds_gaps`) against the bundled GDSII files.
3. **Recompute metrics and verify benchmark reports** (`scripts/reproduce_asap7_tables.py --check`), reading back all `0.5 nm`-grid GDSII layouts to print **Table II** and verify:
   - **Table I & II**: `179` evaluated ASAP7 rules (`Simple 33 / Medium 61 / Hard 85`), `77.8%–79.8%` 0-DBU boundary attainment (`38–46` all-tight rules vs `28.5%–28.7%` Codex), `26.48–36.23` verified `5%`-separated GDS/rule, and online token cost (`10.7k` / `15.9k` Codex vs `1.45k` / `1.45k` / `1.58k` / `1.35k` ScalePattern);
   - **Fig. 9 & Fig. 10(a) & Sec. IV-F**: complexity tier $\bar{V}$ and `5%`-separated diversity breakdown (`5.25×` Hard-tier diversity advantage on Terra vs. Direct Terra), ASAP7 cost-diversity Pareto frontier, and Sec. IV-F planning throughput (`5.02–5.44 s/valid GDS` on Terra/DS-Flash/Luna, `2.74×–3.14×` faster than Direct's `13.76–16.38 s`; `19.17 s` on Qwen3.6, plus `3.8–11.3` CP-SAT worker-s/valid GDS);
   - **Fig. 11**: all 10 verified qualitative ScalePattern GDSII geometries across `M6.S.1`, `ACTIVE.W.3`, `LIG.S.1` (`3.5/15.0 nm` `L<=36` exemption + `18.0 nm` main check), `LIG.GATE.S.10` (`4.5/5.0 nm` corridor + `3.0x4.0 -> 5.00 nm` corner), `WELL.A.1B` (`1-DBU²` L-void split `5832.00` vs `5831.75 nm²`), and `V1.S.3` (`sample_001` Disjoint M2 & `sample_000` L-M2 `30.00 nm`);
   - **Fig. 13(a)–(b)**: cumulative offline priors & expansion ablation (`Primary 1-Pair` $\bar{V}$ `74.9% -> 83.8% -> 87.2%`, `2.31×` valid GDS/rule expansion, `34.0k -> 31.9k` tokens/rule, `15` cross-referenced rules climbing `1/15 -> 9/15 -> 13/15`) and solver backend comparison (`90.9%` post-grid validity for continuous+round vs `100.0%` exact integer CP-SAT, lifting 0-DBU from `42.7%` to `73.3%` at `0.76 s/rule`);
   - **Fig. 15(a)–(b)**: 24-rule $K$-scaling (`Fixed-3` `106` valid / `101` 5%-sep → `K=12` `447` (`4.22×`) / `283` (`2.80×`)) and `84.57M`-token offline prior amortization (`1.56k` at `100×` cycles, `6.9×` cheaper than Direct Terra `10.7k`);
   - **Sec. IV-E controls, 131-rule oracle, & 30-mutant detection**: `Codex (Luna) + SSP Tool` single-pair control (`69.8%` $\bar{V}$, `70.7%` 0-DBU, `133.6k`) and `shared_113_subset` template negative control (`66.4% -> 48.7%`).
   Reports are written to:
   - `artifacts/reports/asap7_reproduction.md`
   - `artifacts/reports/asap7_reproduction.json`

> **Note on Token Audits**: Online LLM totals and the one-time offline prior total cannot be re-derived from static JSON/GDS files alone, so published aggregate token and amortization receipts are released in `data/asap7/calibre_evidence/asap7_token_and_amortization.json` and cross-checked against recomputed valid GDS counts during verification.
>
> **Note on Live $K=12$ Replay Variance**: Re-solving all 24 `batch0` SSPs at $K=12$ under per-solve wall-time limits may vary by $\pm 1\text{–}2$ admitted layouts across CPUs and worker counts; the bundled `447` admitted / `283` $5\%$-separated / `184` $10\%$-separated counts match the frozen manuscript run.
>
> **Note on Export Admission vs. Raw Baseline Streams**: `scalepattern/gds/admission.py` enforces ScalePattern's pure-grid geometric export gate (`100%` pass across all `37,766` ScalePattern GDS), whereas the Codex Direct `.tar.gz` bundles preserve raw model-emitted GDS (including `14` self-intersecting invalid streams on GPT-6 Luna) for direct Calibre evaluation without filtering.

To also re-solve all 700 ASAP7 SSPs at $K=10$ locally (full single-thread CPU time across all 700 SSPs / 3,424 candidates is ~73 CPU-hours, so multi-process execution is recommended):

```bash
./scripts/reproduce_all.sh --full-solve --workers 8
```

---

## Calibre Verification (Optional)

Our engineer-built **ASAP7 research/reference Calibre `.svrf` rule deck** (`data/asap7/deck/asap7.svrf`) is **directly included** as a self-contained flattened deck (`258` executable `RULECHECK` blocks on a `0.5 nm` grid covering all `179` evaluated rules plus upper-metal inheritance; target engine Calibre `v2017.4_35.25`; research/reference scope only, not an official foundry/ASU signoff deck). Users who also want the public **ASAP7 1p7 Design Rule Manual (DRM)** PDF can obtain it directly from the official OpenROAD / ASU ASAP7 repository: <https://github.com/The-OpenROAD-Project/asap7>.

If you have a licensed Calibre installation (locally or over SSH), both `scripts/run_calibre_verify.py` and `scripts/reproduce_all.sh` use the bundled `data/asap7/deck/asap7.svrf` by default (you can still pass `--deck FILE` or `--calibre-deck FILE` to override). Temporary $\pm 1\text{ DBU}$ perturbed decks for the 131 perturbable rules are generated on the fly in scratch space without writing temporary `.svrf` files into the repository.

```bash
# Local Calibre Golden + 131-rule ±1 DBU boundary oracle (defaults to bundled data/asap7/deck/asap7.svrf)
python3 -B scripts/run_calibre_verify.py \
  --backbone gpt61_terra \
  --rule WELL.W.1 \
  --boundary-oracle

# Remote execution over SSH (also supports `--deck /path/to/custom.svrf` override)
python3 -B scripts/run_calibre_verify.py \
  --ssh-host <your-calibre-host> \
  --calibre-bin /path/to/calibre \
  --backbone gpt61_terra \
  --boundary-oracle

# End-to-end reproduction including live Calibre verification (bundled deck used by default)
./scripts/reproduce_all.sh --calibre --boundary-oracle
./scripts/reproduce_all.sh --boundary-oracle --ssh-host <your-calibre-host>
```

---

## Repository Structure & Included Data

```text
.
├── README.md                              # English documentation
├── README_CN.md                           # Chinese documentation
├── LICENSE                                # Apache License 2.0
├── NOTICE                                 # ASAP7 BSD 3-Clause upstream attribution
├── pyproject.toml                         # Package configuration (scalepattern)
├── requirements.txt                       # Pinned Python dependencies
├── scalepattern/                          # Core Python package
│   ├── cli.py                             # Unified CLI (`python3 -m scalepattern ...`)
│   ├── config/                            # ASAP7 registry, schema identity, and unit checks
│   ├── solver/                            # Exact integer CP-SAT boundary-first solver, validation, & L1 K-scaling
│   ├── gds/                               # CP-SAT -> GDSII export, pure-grid admission, signatures
│   ├── calibre/                           # Automated Golden & ±1 DBU boundary-oracle Calibre runner
│   └── eval/                              # Unified metrics & benchmark report generation
├── data/asap7/                            # ASAP7 benchmark data and experiment results
│   ├── rules/                             # 200-rule index, 179-rule cohort, complexity tiers, layer map, K=10 contract
│   ├── deck/                              # Self-contained flattened ASAP7 reference Calibre deck (`asap7.svrf`)
│   ├── ssps/                              # 700 K=10 SSPs across 4 backbones, 24-rule K-scaling SSPs, & 353-case polarity/case manifest
│   ├── gds_bundles/                       # 6 SHA-256-verified .tar.gz bundles (41,322 GDS total, ~1.6 MiB)
│   └── calibre_evidence/                  # Golden DRC hits, 131-rule ±1 DBU oracle, 30-mutant, ablation & token JSONs
├── scripts/                               # Standalone & one-click workflows
│   ├── reproduce_all.sh                   # One-click end-to-end reproduction
│   ├── unpack_gds.py                      # Unpack & SHA-256-verify all 41,322 GDS layouts
│   ├── run_cpsat_to_gds.py                # Saved SSP -> CP-SAT (K-scaling) -> GDSII conversion
│   ├── run_calibre_verify.py              # Optional live Calibre Golden & ±1 DBU verification
│   └── reproduce_asap7_tables.py          # Recompute metrics & verify benchmark reports
└── tests/                                 # Unit and integration tests (50 tests)
```

### Summary of Included ASAP7 Artifacts

| Artifact Group | Path | Contents |
| --- | --- | --- |
| **Rules & Layer Map** | `data/asap7/rules/` | `79`-page DRM index (`200` total rules; `179` evaluated: `Simple 33 / Medium 61 / Hard 85`, `52.0%` multi-layer, `39.7%` compound-condition; public 1p7 DRM downloadable from OpenROAD ASAP7); `36` GDS layer/datatype pairs; $K=10$ solve contract. |
| **Reference Calibre Deck** | `data/asap7/deck/` | Self-contained flattened ASAP7 research/reference Calibre SVRF deck (`asap7.svrf`, SHA-256 `d4c06d2c...`, `258` `RULECHECK` blocks covering all `179` evaluated rules + upper-metal inheritance on a `0.5 nm` grid). |
| **Pre-Generated SSPs** | `data/asap7/ssps/` | `700` SSP JSONs (`gpt61_terra`: `173`, `ds41_flash` / `DS-Flash`: `176`, `gpt6_luna`: `174`, `qwen36_35b` / `Qwen3.6`: `177`), plus `batch0_24rules/` (24-rule $K$-scaling benchmark) and `batch1_353cases.json` (174-rule / 353-case solver-ablation polarity/case manifest). |
| **ScalePattern $K=10$ GDS** | `data/asap7/gds_bundles/scalepattern_k10_*.tar.gz` | `37,766` verified GDSII files (`gpt61_terra`: `8,064` [`7,868` valid]; `ds41_flash`: `10,430` [`10,064` valid]; `gpt6_luna`: `9,286` [`8,715` valid]; `qwen36_35b`: `9,986` [`7,726` valid]). |
| **Direct $N=10$ Baseline GDS** | `data/asap7/gds_bundles/direct_n10_*.tar.gz` | `3,556` baseline GDSII files (`codex_gpt61_terra`: `1,790` [`1,728` valid]; `codex_gpt6_luna`: `1,766` [`1,538` valid]). |
| **Verification, Token & Ablation Evidence** | `data/asap7/calibre_evidence/` | Calibre Golden target-check hits, `131`-rule $\pm 1\text{ DBU}$ boundary-oracle results, `30`-mutant detection results, `asap7_token_and_amortization.json` (published aggregate tokens & `84.57M`-token prior amortization), solver/prior/tool/template ablations, and 24-rule $K=0\dots 12$ scaling curve. |

---

## Step-by-Step Usage

### Unpack and Verify Bundled GDSII Libraries

```bash
python3 -B scripts/unpack_gds.py
```

### Run Exact Integer CP-SAT ($K$-Scaling) → GDSII Conversion from Saved SSPs

```bash
# Fast smoke solve across all 4 backbones with signature check (<2 s)
python3 -B scripts/run_cpsat_to_gds.py --k 10 --smoke --workers 4 --verify-signatures

# Solve one specific rule for a chosen backbone
python3 -B scripts/run_cpsat_to_gds.py --backbone gpt61_terra --rule ACTIVE.W.3 --k 10 --verify-signatures

# Solve all 700 saved SSPs at K=10
python3 -B scripts/run_cpsat_to_gds.py --k 10 --all --workers 8 --verify-signatures

# Replay the 24-rule K-scaling benchmark (K=0..12)
python3 -B scripts/run_cpsat_to_gds.py --batch0-smoke --k 12 --workers 4
```

### Recompute and Verify Benchmark Reports

```bash
python3 -B scripts/reproduce_asap7_tables.py --check
```

### Solve Saved or Custom SSPs via `scalepattern` CLI

```bash
# List all 200 ASAP7 rules
python3 -B -m scalepattern rules

# Solve a bundled SSP (K=10), export GDS, check status, and reproduce reports
python3 -B -m scalepattern solve --run runs/demo --backbone gpt61_terra --rule WELL.W.1 --k 10
python3 -B -m scalepattern export --run runs/demo
python3 -B -m scalepattern status --run runs/demo

# Or solve a custom SSP JSON directly
python3 -B -m scalepattern solve --run runs/custom --ssp path/to/ssp.json --k 10
python3 -B -m scalepattern export --run runs/custom

# Reproduce all ASAP7 tables and figures via the CLI
python3 -B -m scalepattern reproduce --check
```

---

## Testing

Run the full 50-test unit and integration suite covering integer-DBU boundary compilation, exact integer CP-SAT solving, $L_1$ random-target sampling, GDS export and admission, empty-candidate rejection, Bash 3.2 script safety, bundled ASAP7 SVRF deck integrity, synthetic $\pm 1\text{ DBU}$ deck perturbation, mocked local/SSH Calibre execution, packaging hygiene, and complete benchmark/token/figure verification:

```bash
python3 -B -m unittest discover -s tests -v
```

---

## License & Acknowledgments

- Code and reproduction scripts are released under the **Apache License 2.0** ([`LICENSE`](LICENSE)).
- Bundled ASAP7 rule metadata, saved SSPs, and our research/reference SVRF rule expressions build upon the public **ASAP7 predictive 7nm PDK** (L. T. Clark et al., *Microelectronics Journal* 53, 2016) under its **BSD 3-Clause** upstream notice ([`NOTICE`](NOTICE)).
