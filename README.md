# bambu-3mf-cli

Zero-dependency Python CLI & AI Agent Skill for **inspecting, diffing, extracting, safely patching, merging plates, and real-datadir CLI slice-checking** Bambu Studio `.3mf` files — tuned for **Bambu Lab P3C** (and compatible with general Bambu Studio `.3mf` projects).

零第三方依赖的 Python CLI 与 AI Agent Skill，用于 **审查、对比、提取、防 GUI 重置安全改参、多盘合并与真实 `--datadir` 切片验真** 拓竹 Bambu Studio `.3mf` 文件（针对 **Bambu Lab P3C** 多头机实战踩坑调优，通用兼容其他拓竹机型）。

---

## Key Features / 核心能力

- **Pre-flight Audit (`inspect` / `--geometry`)**
  - Printer preset mismatch, `Grid` / `Gyroid` infill checks, leftover PETG high temps on PLA slots, high PLA auxiliary fan warping check, short `slow_down_layer_time`, accidental `raft_layers > 0`, `Outer/Inner` wall order overhang risk, heterogeneous PLA+PETG zero-Z-distance support checks, and `different_settings_to_system` GUI-reset detection.
  - Pure-stdlib `--geometry` audit: world BBox, bed contact area, `min_z` seating, transform determinant (mirror check), overhang areas (`>45°` / `>60°`), `modifier_part` XY coverage %, and pairwise XY spacing for Brim collision risks.
  - Multi-nozzle P3C `nozzle_temperature` parsing (`2 * slot_count` array layout supported accurately).
- **Semantic Diff (`diff`)**: Compare settings, filaments, and plate layouts between two `.3mf` versions.
- **Asset Extraction (`extract`)**: Extract `Metadata/plate_*.png` previews and `Auxiliaries/` embedded assembly guides/photos.
- **Safe Patching (`patch`)**:
  - Automatically registers modified process keys in `different_settings_to_system[0]` and filament keys in `different_settings_to_system[1..N]` to **prevent Bambu Studio GUI from silently resetting them**.
  - Supports `--infill`, `--support-plate-only`, `--xy-hole`, `--wall-generator`, `--nozzle-temp`, `--layer-time`, `--aux-fan`, object-scoped `--brim` / `--wall-loops` / `--obj-set enable_support=0`, and layout helpers `--spread-object-parts` (scales sibling `modifier_part`s in lockstep) & `--move-object`.
- **Real Slicer Verification (`slice-check`)**:
  - Auto-detects Bambu Studio CLI & user preset `--datadir` on both **Windows** (`%APPDATA%\BambuStudio`) and **macOS** (`~/Library/Application Support/BambuStudio`).
  - Spatially parses generated G-code to verify **per-part Layer 1 Brim** (catching silent Brim suppression when `enable_support=1`) and **per-object Support Z-ranges**.
- **Multi-Plate Merging (`merge_3mf_plates.py` / `bambu-merge-plates`)**: Exact AABB single-plate packing with same-color clustering and optional top-down preview PNG (`pip install ".[preview]"`).

---

## Install / 安装方式

### Option 1: Direct Run (Zero Dependencies)

Requires Python 3.9+. No `pip install` needed:

```bash
git clone https://github.com/JaysonAlbert/bambu-3mf-cli.git
python3 bambu-3mf-cli/scripts/bambu_3mf.py --help
```

### Option 2: Editable Install (Adds `bambu-3mf` & `bambu-merge-plates` commands)

```bash
git clone https://github.com/JaysonAlbert/bambu-3mf-cli.git
cd bambu-3mf-cli
pip install -e .
# Optional Pillow for merge_3mf_plates.py --preview PNG:
pip install -e ".[preview]"
```

---

## Quick Start / 常用命令

```bash
# 1. Inspect a .3mf with P3C pre-flight checks & pure-Python geometry/modifier audit
python3 scripts/bambu_3mf.py inspect model.3mf --plate 1 --geometry

# 2. Semantic diff between two .3mf files
python3 scripts/bambu_3mf.py diff original.3mf tuned.3mf

# 3. Extract plate previews and embedded assembly guides
python3 scripts/bambu_3mf.py extract model.3mf --out ./extracted --all

# 4. Safely patch (GUI-reset protected) + lock Brim + disable support on small-base object + spread parts
python3 scripts/bambu_3mf.py patch input.3mf -o output.3mf \
  --infill crosshatch --support-plate-only --xy-hole 0.08 \
  --plate 1 --object 8 --brim outer_only --brim-width 5 --obj-set enable_support=0 \
  --spread-object-parts 8:1.65,1.15 --move-object 8:-22,0

# 5. Real Bambu Studio CLI slice & spatial Layer 1 Brim/Support verification
python3 scripts/bambu_3mf.py slice-check output.3mf --plate 1

# 6. Merge multi-plate .3mf into one plate (optional --preview requires Pillow)
python3 scripts/merge_3mf_plates.py --input multi.3mf --output single.3mf --preview layout.png
```

---

## AI Agent Skill Setup / 配合 AI Agent 使用

This repository includes a ready-to-use Agent Skill at [`skills/bambu-3mf/SKILL.md`](skills/bambu-3mf/SKILL.md) (compatible with Codex, Claude Code, Antigravity, etc.):

```bash
mkdir -p ~/.agents/skills
ln -sfn "$PWD/skills/bambu-3mf" ~/.agents/skills/bambu-3mf
```

---

## Documentation / 文档沉淀

- [Slicing SOP & 6 Hard Pitfalls (中文)](docs/slicing-sop-and-pitfalls.md) — `different_settings_to_system` GUI-reset trap, `By object` multi-color packing, `auto_brim` & `enable_support=1` Brim-suppression pitfalls, `Cross Hatch` vs `Grid`, `modifier_part` rules, and heterogeneous PLA+PETG support.
- [Print Quality Troubleshooting Guide (中文)](docs/print-quality-troubleshooting-guide.md) — Diagnosing support-interface spaghetti, curved overhangs, cooling on enclosed PLA, and tolerance-card tuning.

## Tests / 运行单元测试

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
