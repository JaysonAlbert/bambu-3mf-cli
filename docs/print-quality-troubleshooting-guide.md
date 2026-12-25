# 拓竹 P3C 打印质量排查与调参手册：支撑底面炒面、悬垂斜坡与公差测试卡诊断

> **适用设备与基线**：`Bambu Lab P3C`（0.4mm 多喷嘴闪切、`256×256×260mm`、纹理 PEI 板 `Textured PEI Plate`）+ **Bambu Studio 英文界面**  
> **沉淀日期**：2026-12-24（基于停车场环形坡道、内凹圆弧支撑件及紫色 PLA 综合公差测试卡实拍诊断）  
> **关联规范与工具**：[slicing-sop-and-pitfalls.md](slicing-sop-and-pitfalls.md) · [bambu_3mf.py](../scripts/bambu_3mf.py)

---

## 一、支撑接触面 / 环形斜面底面出现“炒面/面条感”排查与解法

### 1. 现象与物理根因（为什么贴热床很平，一碰支撑就拉丝炒面？）

- **硬件与首层排除**：实拍验证（同件贴热床的大面积底盘极其平整光滑）表明，热床调平、Z 偏移与正常首层挤出并无异常，问题 100% 出在**支撑接触面与圆弧悬垂的物理特性**。
- **核心矛盾：`Top Z distance`（顶部 Z 间隙）导致的“半空挤出”**：
  - 贴热床打印第 1 层时，喷嘴会将熔融耗材压扁在刚性面板上充分融合；
  - 但同材质支撑若直接压紧会与模型焊死无法拆除，切片软件默认在支撑顶面和模型底面之间留出 **`0.20mm` 空气缝隙**（刚好一整层高）；
  - 结果模型底面第 1 层实质是“凌空挤出”，线材呈独立圆柱状“面条”，彼此无法压平融合。
- **为什么“圆弧凹槽”和“停车场环形斜坡路面”最容易翻车？**
  - **圆弧弦切拉脱**：喷嘴在半空走圆弧时，未贴牢的熔融热丝受拉扯张力会直接“拉直抄近道”，一旦脱轨就会带崩上面几层变成一团乱丝。
  - **缓斜面台阶落差**：支撑是一层层台阶状堆叠的，与缓斜面之间的真实垂直间距忽大忽小，叠加悬垂卷边后成片粗糙。
- **常见误区辨析：Brim（裙边） vs Raft（底筏） vs 假贴床**：
  - **纯 Brim** 仅贴在热床第 1 层模型最外圈，**不垫在模型底面下方**，不会造成大面积底面炒面（最多在撕掉后留下最外圈毛刺，用修边刀 NB1100 刮平即可）。
  - 觉得“有 Brim 底层也炒面”的三大真凶：
    1. **假贴床 / 微台阶底面**：仅外圈一细条触底带 Brim，内侧其实悬空 0.4–1mm 走了桥接或小支撑；
    2. **底边带圆角（Fillet）**：圆角最底部切线接近 0° 水平悬垂，易翻卷起毛；
    3. **误开 Raft（底筏）**：`Raft layers > 0`，导致整个模型垫在支撑垫片上悬空打印。

---

### 2. 三套落地方案（按优先级排序，全部为 Bambu Studio 英文菜单路径）

#### 方案 A（强烈推荐 · P3C 多头机降维打击）：异质料「0 间隙」支撑接触面

普通单喷嘴机器混打 PLA + PETG 支撑需要大量冲刷废料且易串料变脆；**P3C 拥有物理独立多喷嘴，可实现 0 污染 + 几乎 0 废料的异质零间隙支撑**，能把支撑底面与环形斜坡底面打到接近热床的平整度，拆支撑轻轻一掰整片脱落。

- **适用配对**：主体 PLA + 支撑接触面用 **PETG**（或反之）；亦可使用官方 `Support for PLA/PETG`。
- **英文界面配置步骤**：
  1. `Process (Global) → Support → Filament for Supports`：
     - `Support/raft base`（支撑主体）：保持 **`Default`**（继续用主体同料，底座牢固且减少换头）；
     - `Support/raft interface`（支撑接触面）：选择 **PETG** 所在喷嘴。
  2. `Process (Global) → Support → Advanced`（软件弹窗推荐 0 间隙时可直接确认，或手动核对）：
     - `Top Z distance`：**`0`** mm
     - `Top interface layers`：**`2`** 或 **`3`**（曲面 / 深凹槽优先 `3`，更易整片剥离）
     - `Top interface spacing`：**`0`** mm（形成完全实心的平整托面）
  3. `Process (Global) → Others → Prime tower`：**开启**（用于多头异质接触面切换时喷嘴建压，耗料极少但防接触面缺料）。
  - *热床温度提示*：按主体材料走（PLA 保持 `55°C`），PETG 仅打印在半空接触面不触底，完全不受热床温度影响。

#### 方案 B（纯单料不换耗材时的精调）：加密接触面 + 降悬垂速 + 稳托型支撑

只想用单一 PLA 打完、但又含大段凹槽或斜坡时，按以下参数可缓解 60%–70%：

| 参数模块（英文路径） | 推荐设定 | 作用说明 |
| :--- | :--- | :--- |
| `Support → Type / Style` | **`Normal (auto)` + `Snug`** | 比 `Tree` 树状支撑托得更均匀，避免圆弧处落点稀疏拉直 |
| `Support → Advanced → Top Z distance` | **`0.16`–`0.18` mm**（0.20mm 层高） | 适度收窄缝隙防面条感（<0.15mm 易难拆，建议先切小角试拆） |
| `Support → Advanced → Top interface layers` | **`3`** layers | 默认 2 层易塌陷不平，3 层能让接触面更平整 |
| `Support → Advanced → Top interface spacing` | **`0.20`–`0.25` mm** | 从默认 `0.5mm` 加密，让圆弧悬垂有密集落脚点 |
| `Speed → Overhang speed` | 勾选 **`Slow down for overhangs`**<br>后两档 **`15–30 mm/s`**，`Bridge` **`25–35 mm/s`** | 防止半空拐弯时拉扯张力把热丝拉直成弦 |
| `Quality → Walls and surfaces → Order of walls` | **`Inner/Outer`**（严禁 `Outer/Inner`） | 先内后外，确保圆弧外墙有内墙可攀附 |
| 顶部工具栏 `Variable layer height` | 在斜坡/大悬垂区压低至 **`0.10–0.12mm`** | 每层外扩距离减半，大幅减少斜坡阶梯落差与炒面 |
| `Filament Settings → Cooling` | 悬垂风扇 **`100%`** + 开前门/掀顶盖 | 加速悬垂瞬时定型，防向上卷边被喷嘴刮烂 |

#### 方案 C（切片前 5 秒排雷 + 建模避坑）

1. 切片后切到 **`Preview`** → `Line Type`，拖滑块查看 **Layer 1 ~ Layer 5**：
   - 若原本以为贴床的底面出现 **绿色（Support）** 或 **蓝色（Overhang / Bridge）**，说明存在“假贴床”，用顶部工具栏 **`Lay on Face`** 重新选真平面贴床，或将 Z 轴下沉 0.2mm 切平。
2. 核对 `Support → Raft → Raft layers = 0`，避免误开底筏。
3. 自建模（Blender / CAD）时，底面贴床外缘优先用 **45° 斜倒角（Chamfer）** 替代 **圆角（Fillet）**，可彻底免支撑。

---

## 二、综合公差测试卡实测诊断（2026-12-24 紫色 PLA 复盘）

针对带 `30°–90°` 悬垂板、细立柱阵列、微型中式亭子与推拉公差尺的综合极限测试卡，明确区分 **0.4mm 喷嘴物理极限** 与 **可调优问题**：

### 1. 逐项诊断表

| 测试区域与现象 | 结论判定 | 根因分析 |
| :--- | :--- | :--- |
| **`30°–90°` 悬垂斜面**<br>`30°–60°` 工整；`70°` 边缘起毛卷边；`80°–90°` 炒面 | **大部分正常** | 该卡角度为“偏离竖直方向角度”，`90°` 即纯水平悬空。`0.4mm` 喷嘴 + `0.20mm` 层高无支撑的健康红线在 **60°–65°**，`80°–90°` 炒面属正常物理极限；`70°` 轻微上翘可通过加强冷却改善。 |
| **细立柱阵列**<br>最细列（`0.6–0.8mm`）歪扭；较粗高柱下半段光滑、上半段变“糖葫芦/融化疙瘩” | **细列正常，粗高柱过热可调好** | 最细列高细比超过塑料刚度极限，打印时会随喷嘴弹性晃动；但**较粗高柱在上半段突然变形**是典型**局部散热不足 + 最小层时间过短**——打到高层只剩细柱与屋顶，上一层 PLA 尚未硬化就被喷嘴反复蹭软挤压。 |
| **微型亭子屋顶细节纹理模糊 + 拉丝起痘** | **物理分辨率上限 + 偏热/略过挤出** | ① 指甲盖大小亭子的瓦片纹与底板小字接近甚至小于 `0.4mm` 喷嘴线宽，叠加 `0.20mm` 层高阶梯效应必然发糊；<br>② 屋顶伴随细拉丝与局部堆料，提示温度略高（高速默认 `220°C` 偏热）、流量略高或耗材微受潮。 |
| **房檐飞檐高棱不光滑、翘起毛糙** | **可明显优化（与高立柱同源）** | 飞檐同时叠加“大悬垂 + 极小截面”，箱内散热不足导致尖端向上热翘曲，喷嘴逐层经过持续刮蹭恶化。 |

---

### 2. 三步立竿见影的调参清单（专治测试卡暴露的 3 类可优化缺陷）

1. **第一优先：降箱温 + 拉长层冷却时间 + 精细件降温（救高立柱 & 飞檐 & 70° 卷边）**
   - **物理散热**：封箱机 P3C 打印 PLA 时，**前门留缝或掀开顶盖**，防止箱温升高超过 PLA 软化点（55–60°C）。
   - **切片冷却**（`Filament Settings → Cooling`）：
     - `Part cooling fan` 保持 **`100%`**；
     - 勾选 **`Slow printing down for better layer cooling`**；
     - 将 **`Layer time`** 从默认 `4–6s` 提高到 **`8s`**，`Min print speed` 降至 **`15–20 mm/s`**。
   - **喷嘴降温**（`Filament Settings → Filament → Nozzle`）：
     - 打慢速精细小件时，将喷嘴温度从 `220°C` 下调至 **`205°C–210°C`**，显著压制拉丝与小尖端融化起瘤。
2. **第二优先：开启精细纹理组合（救屋顶瓦片 & 细小浮雕字）**
   - `Quality → Wall generator`：切换为 **`Arachne`**（自动变窄挤出线宽保留细瓦片与小字，避免 `Classic` 丢细节）。
   - **层高**：从 `0.20mm Standard` 切到 **`0.12mm Fine`**（或使用 `Variable layer height` 局部压细斜屋面）。
   - `Quality → Line width`：`Outer wall` 从 `0.42mm` 略微收细至 **`0.38mm`**。
   - *硬件分水岭*：若后续高频打印微缩建筑 / 手办，直接上 **`0.2mm` 喷嘴** 是质的飞跃。
3. **第三优先：耗材防潮与流量校准（救顶面溢料纹 & 细拉丝）**
   - **烘干防潮**：环境空气潮湿时，拆封较久的 PLA 若出现拉丝增多、表面发毛或噼啪声，**50°C 烘干 4–6 小时**并回密封箱。
   - **流量校准**：非原厂 PLA 走 `Generic PLA` 时，在 Bambu Studio 顶部 **`Calibration`** 跑一次 **`Flow Dynamics`** + **`Flow Rate`**，常见可将 `Flow ratio` 从 `0.98` 微调至 **`0.95–0.96`**。
4. **公差数据入账**：实测推拉公差尺的最小顺滑刻度（如 `0.15mm` / `0.20mm`），记录到自己的耗材与公差台账中，作为后续卡扣与机械孔位的基准间隙。

---

## 三、P3C 常见场景参数速查表

| 打印场景 | 关键设置（Bambu Studio 英文路径） |
| :--- | :--- |
| **有大面积支撑 / 环形斜坡 / 内凹圆弧** | **首选 P3C 异质接触面**：PLA + PETG `Support/raft interface`，`Top Z distance = 0`，`Top interface layers = 2–3`，`Top interface spacing = 0`，开 `Prime tower`<br>**单料备选**：`Normal (auto) + Snug`，`Top Z = 0.16–0.18mm`，`Interface layers = 3`，`Spacing = 0.20–0.25mm`，开悬垂降速 + `Inner/Outer` |
| **含细高立柱 / 飞檐 / 尖角（PLA）** | **前门留缝或揭顶盖**；`Cooling → Layer time = 8s`、`Min print speed = 15–20mm/s`；喷嘴降温至 `205–210°C` |
| **微缩建筑 / 小浮雕字 / 高细节件** | `Wall generator = Arachne` + `0.12mm Fine`（或可变层高）+ `Outer wall = 0.38mm`；高频需求直接换 `0.2mm` 喷嘴 |
| **日常玩具 / 远程盲打防炒面** | 遵循 [slicing-sop-and-pitfalls.md](slicing-sop-and-pitfalls.md)：`Cross Hatch` 填充 + 高细件显式 `Outer brim only 5mm` + 左侧辅助风扇 `0–20%` + `Raft layers = 0` |

---

## 四、已落地的 `bambu_3mf.py` 自动化防呆检查

上述排查规则已集成到 [scripts/bambu_3mf.py](../scripts/bambu_3mf.py)：
- `inspect` 自动检测：**误开 Raft（`RAFT_ENABLED`）**、**`Outer/Inner` 墙顺序悬垂风险（`WALL_ORDER_OUTER_FIRST`）**、**支撑接触面密度与异质 0 间隙建议（`SUPPORT_HETEROGENEOUS_ZERO_Z` / `SUPPORT_INTERFACE_SPARSE` / `SUPPORT_TOP_Z`）**、**PLA 最小层冷却时间偏短（`PLA_LAYER_TIME_SHORT`）**。
- `patch` 新增一键调参选项：`--support-interface-layers`、`--support-interface-spacing`、`--wall-generator`、`--nozzle-temp`、`--layer-time`（均自动登记 `different_settings_to_system`，防止 GUI 重置）。
