# 拓竹 P3C `.3mf` 检查、修改与远程打印避坑手册（跨 AI / 跨电脑通用 SOP）

> **适用范围**：所有协助处理拓竹 P3C `.3mf` 切片文件的 AI Agent（Antigravity / Claude Code / Codex / Cursor 等）及人工复核。  
> **最后更新**：2026-12-24（新增红线 6：支撑底面防炒面、PLA 封箱散热与精细纹理调参规范，详见 [print-quality-troubleshooting-guide.md](print-quality-troubleshooting-guide.md)）

## 0. 标准工具链入口（强制优先调用）

- **统一审查 / 对比 / 提取 / 安全改参 / 切片验真 CLI**：`python3 scripts/bambu_3mf.py`（支持 `inspect` / `diff` / `extract` / `patch` / `slice-check`）
- **多盘合并脚本**：`python3 scripts/merge_3mf_plates.py`
- **Agent Skill**：`skills/bambu-3mf/SKILL.md`（可软链至 `~/.agents/skills/bambu-3mf`）

> 遇到任何 `.3mf` 审查、对比或改参任务，**必须直接调用 `bambu_3mf.py`**，禁止重新手写临时 `python3 -c 'import zipfile...'` 脚本；发现新高频需求时直接向 `bambu_3mf.py` 追加规则或子命令。

---

## 1. 固定设备与软件环境基线（新会话直接复用，无需反复询问）

- **打印机**：`Bambu Lab P3C`（`0.4mm` 喷嘴、多喷嘴闪切、`256×256×260mm`、常用纹理 PEI 板 `Textured PEI Plate`）
- **切片软件界面语言**：**Bambu Studio 英文界面**（给出界面操作路径时，**必须提供英文菜单路径**，例如 `Process (Global) → Strength → Sparse infill → Sparse infill pattern`）
- **典型打印场景**：经常在**人不在家时远程开机一次性打完一盘**——因此**防炒面、防撞头、防 Brim 粘连**优先级高于极限提速。

---

## 2. 必须牢记的 6 条硬坑与防踩红线

### 红线 1：用脚本或 CLI 修改 `.3mf` 后，Bambu Studio GUI 静默重置全局参数（最高频大坑）

- **现象**：`.3mf` 里的 `Metadata/project_settings.config` 明明改成了 `gyroid` / `by object` / `enable_prime_tower=0`，CLI 切片也生效了，但用户一在 Bambu Studio 界面打开，参数全部掉回默认的 `Grid` / `By layer` / 开启擦料塔（甚至导致旧擦料塔压在模型上报 `Prime Tower is too close to others`）。
- **根因（两类）**：
  1. **空 `different_settings_to_system` 坑**：当 `print_settings_id` 匹配本机系统预设名（如 `0.20mm Standard @BBL P3C`）时，若 `project_settings.config` 中 `different_settings_to_system[0]` 为空字符串 `""`（特别注意：**运行 `BambuStudio --export-3mf` 刷新缩略图会自动塞入空的 `different_settings_to_system: ["", "", "", ""]` 和 `inherits_group: ["", "", "", ""]`**），GUI 打开时会直接拿本机系统预设把修改过的全局工艺全部覆盖还原。
  2. **打开方式坑**：若用户把新 `.3mf` 拖进**已打开项目**的窗口并误点 `Import geometry only`（仅导入几何体），所有全局工艺参数也会被忽略。
- **强制规范**：
  1. 凡脚本修改了全局工艺字段（如 `sparse_infill_pattern`、`print_sequence`、`enable_prime_tower`），**必须**把修改过的键名用分号 `;` 写入 `different_settings_to_system[0]`（例：`["enable_prime_tower;print_sequence;sparse_infill_pattern", "", "", ""]`），且**禁止在写入后再调用 `BambuStudio --export-3mf` 覆盖它**。
  2. 验证 `.3mf` 时，CLI 必须显式传入本机真实预设目录 `--datadir "$HOME/Library/Application Support/BambuStudio"`（macOS）模拟真实 GUI 预设解析，**不能只跑无 `--datadir` 的裸 CLI**。
  3. 交付 `.3mf` 给用户时，必须：
     - 提醒使用 **`File → Open Project`**（或关闭旧窗口双击打开）；
     - 附上 **英文界面的 10 秒验真清单**（让用户一眼核对 `Strength → Sparse infill pattern`、`Others → Print sequence`、`Others → Prime tower`、`Objects → Brim type`）。
  4. **终极人机防线（推荐用户本机配置一次、拓竹账号云同步到所有电脑）**：在 Bambu Studio 里保存一份个人自定义工艺预设（如 `0.20mm P3C-Safe-Gyroid`），登录同一拓竹账号后换电脑自动同步。

---

### 红线 2：多盘纯单色件合盘打时，优先评估「分色组包 + `By object`（仅换 1 次色）」

- **现象**：下载的模型原本按颜色分两盘，每个零件本身都是纯单色（无单件多色），但直接合并成一盘并保持默认 `By layer`（按层打印），会触发几百次逐层切头 + 生成 15g+ 擦料塔。
- **决策优先级**：
  1. **人在家方便铲板**：直接拆回按颜色分盘（0 换色、0 擦料塔）。
  2. **人不在家必须一盘打完**：
     - 先评估 **按颜色组装（Assemble）成 2 个大对象组 + 前后分排留足龙门避让区（P3C `extruder_clearance_dist_to_rod = 56mm`、`max_radius = 92mm`，实操建议前后隔离带 ≥ 80–100mm）+ `Print sequence: By object` + 关闭擦料塔（`enable_prime_tower = 0`）**；
     - **为什么 `By object` 时要关擦料塔**：① 擦料塔会被当作额外立柱占用防撞区，导致 `Prime Tower is too close to others`；② 全盘仅换 1 次色，且后打的黑色组自带 5mm 外侧 Brim，切完色后的第一圈 Brim 天然完成喷嘴建压与擦嘴，无需额外擦料塔。
     - 矮组放前排先打、高组放后排后打，并用 BambuStudio CLI 跑完整切片 + 碰撞检测（`conflict_check` 0 警告、0 报错、`filament_sequence` 仅 1 次换色）；
     - 只有当模型尺寸确实无法在 `256×256` 上通过 `By object` 防撞检测时，才退回 `By layer` 走 P3C 多喷嘴闪切（同时切片核实 `Flushed` 冲刷废料接近 0g，确认未退化为单喷嘴狂吐料）。

---

### 红线 3：禁止相信默认 2mm 自动布局间距与 `auto_brim`

- **现象**：
  - Bambu Studio 自动布局默认把零件间距压到 `2.0mm`，一旦加 `5mm` Brim 必然粘连；
  - 实测 `auto_brim` 对瘦高件（如高 22–60mm、底面 79–271mm²）和极小底面件（底面 24–48mm²）**经常一个 Brim 都不生成**，远程盲打极易脱落炒面。
- **强制规范**：
  1. 底面积 `< 150 mm²` 或高细比偏高（如高度 `> 20mm` 且底面窄）的零件，必须显式设置对象级 **`brim_type = outer_only`** + **`brim_width = 5`**（英文界面：`Objects → Others → Bed adhesion → Brim type: Outer brim only / Brim width: 5`）。
  2. 有 Brim 的相邻零件之间，模型 3D 间距拉开到 **≥ 12–15mm**（确保双侧 5mm Brim 加起来 10mm 后仍有干净缝隙）。
  3. 验真时直接解析切片 G-code 的 Layer 1 `; FEATURE: Brim`，实测确认所有目标高风险件确实生成了 Brim 且首层挤出路径 0 粘连。
  4. **隐蔽坑补充（2026-12 80mm 手机支架实战验证）**：当全局开启树状支撑（`enable_support = 1`）时，某些无需支撑的瘦高小底面件即使手动锁了 `outer_only` Brim，Bambu Studio 仍可能静默吞掉其全部 Brim——对无需支撑的对象显式设对象级 **`enable_support = 0`**（`bambu_3mf.py patch ... --object <id> --brim outer_only --brim-width 5 --obj-set enable_support=0`），即可立即恢复完整外侧 Brim。

---

### 红线 4：P3C 高速打印默认把 `Grid` 网格填充改为 `Cross Hatch`（首选）或 `Gyroid`

- **原因**：
  - P3C 默认空移 `1400 mm/s`、加速度 `20000 mm/s²`，`Grid`（网格）同层十字交叉挤出易刮擦喷嘴，对瘦高/小底面零件有撞倒风险；
  - `Gyroid`（螺旋体）虽然同层不交叉，但在 P3C `20000 mm/s²` 高加速度下会因高频 S 型抖动产生较大震动和噪音（Bambu Studio 会弹 `significant vibration and noise` 警告）。
- **规范**：
  - 远程盲打或含瘦高件时，全局 `Strength → Sparse infill → Sparse infill pattern` **首选 `Cross Hatch`（交叉直线）**——同层不交叉、绝不刮喷嘴、不共振、噪音小、速度更快；
  - 若确实需要 `Gyroid` 的各向同性强度，同时把 `Speed → Acceleration → Sparse infill` 从 `100%` 降到 `50%`（或 `6000 mm/s²`）。

---

### 红线 5：识别 `modifier_part`（修改器）与原模型微小非流形边，避免误判与破坏

- **修改器（`subtype="modifier_part"`）**：
  - 在「准备」界面显示为半透明黄色几何体（例如 `改层纹用` 圆柱/方块，用来局部改 `concentric` 同心圆顶面），**不是多色耗材**；
  - 用脚本算包围盒、间距、悬空面积时**必须排除 `modifier_part`**，但移动/旋转/合并对象时**必须与主网格施加完全相同的刚性变换**，保证相对位置分毫不差。
- **非流形边提示（如 `1 non-manifold edge / reversed faces`）**：
  - 修改 3MF 后若出现网格警告，必须对比原始 `.3mf` 中对应 `3D/Objects/*.model` 的边流形统计与所有 `transform` 矩阵行列式（确保 `det > 0` 未误引入镜像翻转），分清是原模型自带瑕疵还是修改引入。

---

### 红线 6：支撑底面炒面、圆弧悬垂与 PLA 封箱过热防坑（2026-12-24 实测沉淀）

完整图文因果拆解与测试卡复盘见 [print-quality-troubleshooting-guide.md](print-quality-troubleshooting-guide.md)，日常切片强制牢记 4 点：

1. **曲面凹槽 / 环形斜坡优先用 P3C 异质 0 间隙支撑**：利用 P3C 物理独立多喷嘴 0 污染优势，主体 PLA 时仅将 `Support → Filament for Supports → Support/raft interface` 设为 **PETG**（或官方支撑料），配 `Top Z distance = 0`、`Top interface layers = 2–3`、`Top interface spacing = 0` + 开启 `Prime tower`，彻底根治半空面条感与圆弧拉直炒面。
2. **单料支撑与圆弧防拉直底线**：不换异质料时，选 `Normal (auto) + Snug`、`Top Z = 0.16–0.18mm`、`Top interface layers = 3`、`Top interface spacing = 0.20–0.25mm`；确认 `Order of walls = Inner/Outer`（严禁 `Outer/Inner`）、开启 `Slow down for overhangs`（后两档 `15–30mm/s`），斜坡区配合 `Variable layer height` 压细至 `0.10–0.12mm`。
3. **切片前 5 秒查“假贴床”与误开 Raft**：在 `Preview → Line Type` 检查 Layer 1–5 是否误现绿色 Support / 蓝色 Overhang；确认 `Support → Raft → Raft layers = 0`。
4. **PLA 精细件 / 细高立柱 / 飞檐防过热糖葫芦**：封箱打 PLA 务必**前门留缝或揭顶盖**；精细件在 `Filament Settings → Cooling` 将 `Layer time` 提至 `8s`、`Min print speed` 降至 `15–20mm/s`、喷嘴温度由 `220°C` 降至 `205–210°C`；细瓦片/小字切 `Wall generator = Arachne` + `0.12mm Fine`（高频微缩件换 `0.2mm` 喷嘴）。

---

## 3. AI 交付 `.3mf` 前的 6 步强制验收 Checklist

每次协助审查或修改 `.3mf` 后，交付前必须逐条打勾：

- [ ] **完整性**：零件数量、左右独立件、缩放比例、贴床高度（`min_z ≈ 0.000mm`）、原作者局部调优（墙层数、同心圆修改器、免支撑设定）无丢失。
- [ ] **填充与防倒**：全局 `sparse_infill_pattern = crosshatch`（首选，免震动噪音）或 `gyroid`（配合降填充加速度至 50%）；瘦高/小底面件显式 `outer_only` 5mm Brim；G-code Layer 1 实测 Brim 生效且彼此净距 > 0。
- [ ] **换色效率**：优先 2 组 `By object`（仅换 1 次色、0 擦料塔）；若无法满足防撞再退回 `By layer` 并确认 P3C 双喷嘴 `Flushed ≈ 0g`。
- [ ] **防 GUI 重置**：`different_settings_to_system[0]` 已完整登记所有修改过的全局工艺键，且之后未再被 `--export-3mf` 清空。
- [ ] **真实环境切片**：已通过本机 `BambuStudio CLI`（带真实 `--datadir`）完成切片，退出码 `0`、0 碰撞告警。
- [ ] **英文界面验真指南**：回复中附带英文菜单路径（`Strength` / `Others` / `Objects` / `Preview`）及预计时间、用料、换色次数，方便用户 30 秒肉眼确认。
