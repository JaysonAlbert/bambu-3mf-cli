---
name: bambu-3mf
description: "审查、对比、提取、安全修改并 CLI 验证拓竹（Bambu Lab P3C / Bambu Studio）`.3mf` 3D 打印切片配置文件。当用户上传或提及 `.3mf` 文件、询问切片参数/耗材配色/填充/裙边/支撑/风扇是否需要调整、对比修改前后的 `.3mf`、提取盘面预览图与内嵌装配说明书，或合并多盘模型时使用。禁止再临时手写 `python3 -c 'import zipfile...'` 解析 `.3mf`。"
---

# bambu-3mf — 拓竹 P3C `.3mf` 审查与调参工作流

## 工具入口（零依赖 CLI，跨电脑复用）

所有 `.3mf` 常规解析、对比、提取、安全改参和切片验证均由内置 CLI 承担，**禁止再临时手写一次性 Python zipfile/xml 脚本**：

- **主工具**：`scripts/bambu_3mf.py`（若已 `pip install -e .` 也可直接调用 `bambu-3mf`）
- **多盘合并工具**：`scripts/merge_3mf_plates.py`（或 `bambu-merge-plates`）
- **完整避坑红线**：`docs/slicing-sop-and-pitfalls.md`
- **打印质量排查与调参手册**：`docs/print-quality-troubleshooting-guide.md`

## 固定环境基线

- **打印机**：`Bambu Lab P3C 0.4 nozzle`（多喷嘴闪切、`256×256×260mm`、纹理 PEI `Textured PEI Plate`）
- **软件界面**：给出界面操作步骤时使用准确英文菜单名（如 `Process (Global) → Strength → Sparse infill → Sparse infill pattern`），用户为中文界面时可中英对照。

## 标准命令速查

### 1. 一键审查 `.3mf` 与飞前检查（最常用）
```bash
python3 scripts/bambu_3mf.py inspect "<path/to/file.3mf>"
# 仅看某盘、附加几何/修改器覆盖/间距审计，或输出 JSON：
python3 scripts/bambu_3mf.py inspect "<path/to/file.3mf>" --plate 1 --geometry --json
```
自动检查项：
- 机型预设是否为 `P3C`（防 P1S/X1C 预设无法发送到 P3C）
- 填充是否为 `Grid`（高速刮喷嘴风险）或 `Gyroid`（共振噪音提醒，日常优先 `Cross Hatch`）
- PLA 槽位是否残留 PETG 高温（>235°C / 热床 >65°C，支持 P3C 每槽 2 项的 `nozzle_temperature` 数组）、左侧辅助风扇是否 ≥50%（大底面/薄壁防翘边）及 `slow_down_layer_time` 是否偏短（细立柱/飞檐防过热变疙瘩）
- 误开 `raft_layers > 0`、墙顺序 `Outer/Inner`（圆弧悬垂拉直风险）、`auto_brim` 风险、对象级支撑 `Top Z distance` 与异质 0 间隙建议 / 同材质接触面稀疏检查、多色件槽位映射、`modifier_part` 修改器计数与 `different_settings_to_system` 状态
- `--geometry`：纯标准库几何、底面积、高细比、悬垂面积、修改器 XY 覆盖率、底面 XY 间距检查
- 自动识别三角面逐面涂色（`paint_color`）及原生支持已切片 **`.gcode.3mf`**（无需重切即可核验内嵌 G-code 耗时、克重、有效参数与高风险件 Layer 1 Brim）

### 2. 语义对比两个 `.3mf`（用户保存修改后复查）
```bash
python3 scripts/bambu_3mf.py diff "<old.3mf>" "<new.3mf>"
```

### 3. 提取盘面预览图与内嵌装配说明书（配合看图/读 PDF）
```bash
python3 scripts/bambu_3mf.py extract "<path/to/file.3mf>" --out "<scratch_dir>" --all
```

### 4. 安全修改 `.3mf`（自动防 Bambu Studio GUI 静默重置）
自动将修改的工艺键写入 `different_settings_to_system[0]`、耗材键写入 `different_settings_to_system[1..N]`：
```bash
# 示例 1：改 Cross Hatch + 槽 4 辅助风扇降 0% + Plate 1 obj 2 改内外双裙边
python3 scripts/bambu_3mf.py patch "<in.3mf>" -o "<out.3mf>" \
  --infill crosshatch --aux-fan 0 --slot 4 --plate 1 --object 2 --brim outer_and_inner

# 示例 2：精细小件/测试卡调优（Arachne + 降喷嘴温至 210°C + 最小层冷却时间 8s + 单料加密支撑接触面）
python3 scripts/bambu_3mf.py patch "<in.3mf>" -o "<out.3mf>" \
  --wall-generator arachne --nozzle-temp 210 --layer-time 8 \
  --support-top-z 0.17 --support-interface-layers 3 --support-interface-spacing 0.22

# 示例 3：瘦高件防倒防粘连（Cross Hatch + 仅热床支撑 + 孔补偿 + 对象级关支撑防吞 Brim + 组内扩距并平移）
python3 scripts/bambu_3mf.py patch "<in.3mf>" -o "<out.3mf>" \
  --infill crosshatch --support-plate-only --xy-hole 0.08 \
  --plate 1 --object 8 --brim outer_only --brim-width 5 --obj-set enable_support=0 \
  --spread-object-parts 8:1.65,1.15 --move-object 8:-22,0

# 示例 4：一键异材 0 间隙支撑（自动展平本机耗材预设并补齐槽位 + Normal Snug + 3 层接触面 + 开擦料塔）
python3 scripts/bambu_3mf.py patch "<in.3mf>" -o "<out.3mf>" \
  --infill crosshatch --support-snug --support-interface-preset "Bambu PETG HF @BBL P3C"
```
> **红线提醒**：脚本改完 `.3mf` 后**禁止**再调用 `BambuStudio --export-3mf`（会清空 `different_settings_to_system`）；提醒用户通过 **`File → Open Project`** 打开并附界面验真路径。

### 5. 从 STL 模板注入生成 `.3mf`（`build`）与 A/B 切片对比（`compare-slice`）
```bash
# 从 STL + 模板 .3mf 自动排盘贴床生成可切片项目
python3 scripts/bambu_3mf.py build --template base_p3c.3mf \
  --stl part_a.stl --stl part_b.stl:2 -o assembled.3mf --infill crosshatch

# 多方案无头切片对比（输出耗时/克重/换料/冲刷/Brim 对比表）
python3 scripts/bambu_3mf.py compare-slice "<in.3mf>" --plate 1 \
  --variant "tree_single:--infill crosshatch --support-plate-only" \
  --variant "snug_petg:--infill crosshatch --support-snug --support-interface-preset 'Bambu PETG HF @BBL P3C'"
```

### 6. 本机真实 `--datadir` 切片验真（仅限安装有 Bambu Studio 的本机）
```bash
python3 scripts/bambu_3mf.py slice-check "<path/to/file.3mf>" --plate 1
```
自动探测 Windows（`%APPDATA%\BambuStudio`）或 macOS（`~/Library/Application Support/BambuStudio`）真实预设目录，验证 0 报错、0 碰撞告警，并逐件空间核验 G-code Layer 1 Brim 与各对象支撑层范围。无客户端的云端容器环境跳过本步，仅执行 `inspect / diff / extract / patch`。

## 扩展原则

若后续发现新的高频 `.3mf` 检查项或改参需求（出现 ≥ 2 次），直接扩充 `scripts/bambu_3mf.py` 子命令与飞前规则并同步更新本 `SKILL.md` 与单元测试，不回退到手写一次性脚本。
