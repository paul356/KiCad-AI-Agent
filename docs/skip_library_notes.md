# skip 库使用笔记与已知限制

本文档记录在 kicad-mcp 开发过程中发现的 [skip](https://github.com/psychogenic/skip) 库的限制和变通方案，供未来向 skip 提交 PR 时参考。

---

## 1. `hierarchical_label` 缺少专用集合类

### 问题描述

skip 为 `label` 和 `global_label` 注册了专用集合类（`LabelCollection`、`GlobalLabelCollection`），这两个属性在 schematic 对象上**始终存在**，支持 `.new()` 方法创建新元素。

但 `hierarchical_label` **未注册**专用集合类，导致以下行为不一致：

| 情况 | `sch.label` / `sch.global_label` | `sch.hierarchical_label` |
|------|----------------------------------|--------------------------|
| 文件中 0 个 | 返回空集合 ✅ | `AttributeError` ❌ |
| 文件中 1 个 | 返回集合（可迭代）✅ | 返回单个 `ParsedValue`（不可迭代）❌ |
| 文件中 2+ 个 | 返回集合（可迭代）✅ | 返回可迭代结构 ✅ |

### 受影响的代码

- `skip/eeschema/schematic/schematic.py` 中的 `dedicated_collections_for` 字典
- `skip/eeschema/label.py` 中缺少 `HierarchicalLabelWrapper` 和 `HierarchicalLabelCollection` 类
- `skip/element_template.py` 中缺少 `hierarchical_label` 模板

### 变通方案（kicad-mcp 中的实现）

**创建**：通过 `sch.new_from_list()` 手动传入 sexp 列表：

```python
from sexpdata import Symbol
import uuid

hier_tmpl = [
    Symbol('hierarchical_label'), text,
    [Symbol('shape'), Symbol(shape)],
    [Symbol('at'), x, y, angle],
    [Symbol('effects'), [Symbol('font'), [Symbol('size'), 1.27, 1.27]],
     [Symbol('justify'), Symbol(justify)]],
    [Symbol('uuid'), Symbol(str(uuid.uuid4()))]
]
lbl = sch.new_from_list(hier_tmpl)
```

justify 由 `angle` 推导（0/90→`left`、180/270→`right`），见 `docs/plugin/tool_contract.md`。

**迭代**：使用如下辅助函数安全迭代：

```python
def _iter_schematic_labels(sch, attr_name):
    try:
        coll = getattr(sch, attr_name)
    except AttributeError:
        return []
    try:
        return list(coll)
    except TypeError:
        return [coll]  # 只有 1 个时 skip 返回单个 ParsedValue
```

### 建议的 PR 修复

1. 在 `label.py` 中添加：
   ```python
   class HierarchicalLabelWrapper(BaseLabelWrapper): ...
   class HierarchicalLabelCollection(BaseLabelCollection):
       def _new_instance(self):
           return HierarchicalLabelWrapper(
               self.parent.new_from_list(ElementTemplate['hierarchical_label']))
   ```
2. 在 `element_template.py` 中添加 `hierarchical_label` 模板
3. 在 `schematic.py` 的 `dedicated_collections_for` 和 `dedicated_wrapper_type_for` 中注册

---

## 2. 单元素时返回裸 `ParsedValue` 而非集合（通用问题）

### 问题描述

skip 的多个集合属性在只有 **1 个元素**时返回单个 `ParsedValue`，而有 2+ 个元素时返回可迭代集合。这不一致，需要调用方自行判断类型。

已在以下场景发现此问题：

- **`sch.hierarchical_label`**（见第 1 条）
- **`table.lib`**（sym-lib-table 文件中只有一个库条目时）

### 变通方案

```python
import skip.sexp.parser as _sp
raw = table.lib
libs = [raw] if isinstance(raw, _sp.ParsedValue) else raw
```

### 建议的 PR 修复

所有集合属性应统一返回列表或专用集合类型，而不是在单元素时"退化"为裸 `ParsedValue`。

---

## 3. 单引脚 symbol 的 `sym.pin` 迭代失败

### 问题描述

对于单引脚 symbol（如电源符号 VCC/GND、PWR_FLAG、TestPoint 等），`sym.pin` 迭代时 skip 不返回 `SymbolPin` 对象，而是退化为原始 `ParsedValue` 的子节点（引脚编号字符串和 UUID），导致 `pin.number` / `pin.location` 抛 `AttributeError`。

根本原因与第 2 条相同：单元素时 skip 不创建集合包装。

### 变通方案（`skip_helpers.py`）

先尝试正常路径，若无结果则 fallback 到手动读取 `lib_symbol` 中的引脚定义并自行做旋转/镜像变换：

```python
results = []
for pin in sym.pin:
    try:
        results.append(PinWorldCoords(str(pin.number), ...))
    except AttributeError:
        continue

if not results:
    # fallback: 从 sym.lib_symbol.pin 手动计算世界坐标
    ...
```

### 建议的 PR 修复

`sym.pin` 应始终返回 `SymbolPin` 对象的集合，无论引脚数量多少。

---

## 4. `SymbolPin.location` 使用库坐标系（非原理图坐标系）

### 问题描述

`SymbolPin.location.rotation` 返回的角度使用**库编辑器坐标系**：

- +Y 朝上（库坐标）
- 角度为逆时针（CCW）
- 角度方向是从导线出口指向元件体（即 stub 方向，非导线出方向）

而 kcaa 需要的 wire-exit 方向（元件体 → 导线出口）使用**文件 CCW 约定**
（屏幕 +Y 朝下，0=right, 90=up, 180=left, 270=down）。

### 变换公式

kcaa 在 `skip_helpers._pin_world_from_lib` 中取 stub 反向（不依赖 skip
的角度输出）：

```python
angle_exit = (angle_lib + 180) % 360
```

验证：
- J3 右侧引脚（sym 旋转 0°）：lib=180° → `(180+180)%360 = 0°`（→ 右）✓
- R1 pin1（sym 旋转 180°）：lib=90° → `(90+180)%360 = 270°`（↓ 下）✓

### 建议的 PR 修复

`SymbolPin.location` 应提供原理图坐标系下的角度，或提供一个 `schematic_rotation` 属性。

---

## 5. `ElementTemplate` 缺少 `hierarchical_label` 条目

### 问题描述

`skip/element_template.py` 中的 `ElementTemplate` 字典只有：
- `wire`
- `global_label`
- `label`
- `text`
- `junction`

缺少 `hierarchical_label`，导致无法通过标准方式创建。

### 建议的 PR 修复

在 `ElementTemplate` 中添加：

```python
'hierarchical_label': [
    Symbol('hierarchical_label'), 'HLABEL',
    [Symbol('shape'), Symbol('input')],
    [Symbol('at'), 0, 0, 0],
    [Symbol('effects'), [Symbol('font'), [Symbol('size'), 1.27, 1.27]],
     [Symbol('justify'), Symbol(justify)]],
    [Symbol('uuid'), Symbol('HIERUUID')]
],
```

justify 由 `angle` 推导（0/90→`left`、180/270→`right`），见 `docs/plugin/tool_contract.md`。

---

## 6. `AtValue.rotate90degrees` 旋转方向与 KiCad 相反

### 问题描述

`skip/at_location.py` 的 `AtValue.rotate90degrees()` 每步执行：

```python
new_x = self.y
new_y = -1 * self.x    # (x, y) → (y, −x)
```

该矩阵在库坐标系（+Y 向上、数学 CCW）中是 **顺时针** 90°；而 KiCad 的符号/引脚旋转是 **逆时针**（CCW，`(x,y) → (−y, x)`）。对 **90°/270°** 放置的符号，引脚世界坐标系统性错误；**0°/180°** 时两种方向等价（两遍 90° 结果相同），因此只覆盖 0°/180° 的验证与测试不会暴露此问题。

### 影响范围

- `skip/eeschema/schematic/symbol.py` 的 `SymbolPin.location`（主路径：`while ... rotate90degrees()` 循环后 `par.x + rel.x, par.y - rel.y`）
- `kcaa/utils/skip_helpers.py` fallback 的同一循环（单引脚电源符号路径）

两处同源，误差均为 `(2·y_lib, 2·x_lib)`。**角度不受影响**：`rotation` 字段只是数值累加（每步 `+90`），两种方向的步数相同，因此 `(540−angle)%360` 的输出仍然正确；错误的是位置。

### 实测证据

ODrive v3 工程 `two_ax_PCB.kicad_sch`，U2A（`unit 1` @ (101.6, 93.8022, 90°)）pin52 = PC11：

- 库定义：`(-78.74, 5.08, 270°)`
- KiCad 真实世界坐标（磁盘导线精确匹配）：**(96.52, 172.54)**
- skip 输出：**(106.68, 15.0622)**，偏差 `(+10.16, −157.48) = (2·5.08, 2·(−78.74))`

验证方法：对该图全部 64 个引脚（unit A 55 + unit B 9），用 4 种候选 90° 变换计算世界坐标并与磁盘全部导线端点集合比对，只有 KiCad 正确矩阵（库 CCW90 再 y-flip，净 `(−y, −x)`）命中 64/64，其余候选 0~1 命中。

### 修复方向

- **不要用 `rotate90degrees()` 计算位置**。kcaa 已有正确的参考实现：`kcaa/utils/symbol_geometry.py::_rotate_lib_point`（库 y-up CCW 四方向分支表），`lib_bbox_to_world` 的完整四步（mirror → CCW 旋转 → 平移 → y-flip）与之配套。
- `sym_pin_world_coords` 两条路径统一自算位置（经 `_rotate_lib_point`），角度逻辑（`(540−angle)%360`）保持不变。
- 建议向 skip 上游提 PR：修正 `rotate90degrees` 为 CCW，或在 `SymbolPin.location` 内改用正确矩阵。

---

## 7. 多单元符号：`Symbol.pin` 的 `symbol[unit - 1]` 索引错误导致引脚串单元

### 问题描述

`skip/eeschema/schematic/symbol.py` 的 `Symbol.pin` 在判断符号是多单元后这样取本单元引脚：

```python
lib_sym_pins = self.lib_symbol.symbol[self.unit.value - 1].pin
```

`LibSymbol.symbol` 是 **文件中所有** 子符号的列表，顺序为书写顺序。KiCad 生成的库符号通常先写共享图形子符号 `<NAME>_0_<style>`，再写各单元子符号；因此 `unit - 1` 完全对不上：

| 实例 unit | `symbol[unit-1]` | 实际内容 | 结果 |
|---|---|---|---|
| 1 | `ECC83_0_1` | 单元 0 共享图形（无引脚） | wrapper 为空 → 旧 fallback 枚举全库 9 个引脚 |
| 2 | `ECC83_1_0` | 单元 1 的 style-0 子符号（无引脚） | 同上 |
| 3 | `ECC83_1_1` | **单元 1** 的 3 个引脚 | 输出单元 1 的 A/G/K |

旧 fallback 用 `sym.lib_symbol.pin`（整个库符号）并按当前实例锚点摆放，于是 unit 1/2 各拿到 9 个“幽灵引脚”，且 `netlist_parser` 以 `(ref, number)` 建索引时后写覆盖前写，最终引脚位置取决于遍历顺序（issue #377 中 nets 25 vs `kicad-cli` 13）。

### KiCad 子符号命名语义

库/嵌入库中的子符号名为 `<NAME>_<unit>_<style>`：

| 字段 | 语义 |
|---|---|
| `unit = 0` | 所有单元共享（`_0_0` 为所有单元、所有 body style 共享；`_0_1` 为所有单元 style 1 共享） |
| `style = 0` | 所有 body style 共享（De Morgan 变体使用 style 2） |
| `unit = U, style = B` | 仅单元 U、body style B |

因此放置实例 `(unit U) (body_style B)`（缺省 `U=1, B=1`）的引脚集 = 所有 `unit ∈ {0, U}` 且 `style ∈ {0, B}` 的子符号引脚之并集。引脚号在同一库符号内唯一；若选中子符号出现重复编号，按 KiCad 的 jumper 语义去重（首次出现保留）。

### 变通方案（`skip_helpers.py`）

`sym_pin_world_coords` 优先使用 skip 已解析的 per-unit 子符号（`lib_symbol.symbol`），不手工按索引猜：

- `_symbol_unit(sym)`：读 `sym.unit.value`；缺失/不可解析/`< 1` 时按 KiCad 缺省值 1 处理，同时返回 `known=False`。
- `_symbol_body_style(sym)`：读 `sym.body_style.value`；缺失时取 1（KiCad 对普通符号会省略该 token）。
- `_lib_unit_pins(lib_sym, unit, style)`：解析每个子符号名的 `_<unit>_<style>` 后缀，按 `allowed_styles` 公式筛选（见“已知限制”）；style 2 仅当 `body_styles` 中存在**原样小写** `demorgan` token 时参与（区分大小写，多值列表逐个比较）。该实现规则只对 **KiCad 自己写出的库**承诺与 `kicad-cli` 等价——KiCad 永远只写单个、不带引号的小写 token；手工编辑形式（大写、引号、多 token、其它取值）行为未承诺，实测偏差见“已知限制”。名字无法解析时返回 `None`，不猜索引。
- 只有 `None`（库条目没有可解析的 per-unit 子符号，例如手工构造对象）才退回旧的 wrapper / 全库引脚路径；此时警告写明降级原因（“cannot determine the unit … per-unit filtering skipped” 或 “cannot scope … to unit N … using all M pins”），单引脚符号（VCC/GND/PWR_FLAG/TestPoint）仍只产出一个引脚且不告警。

### 测试与 golden

- 夹具：`tests/unit/utils/fixtures/multi_unit_three.kicad_sch`（`Fixture:SPLIT3`，`SPLIT3_0_0` 共享图形 + `SPLIT3_1_1`/`_2_1`/`_3_1` 各 3 引脚，三个实例不同锚点，真实导线 + 标签）。
- 夹具：`tests/unit/utils/fixtures/multi_unit_style0.kicad_sch`（`Fixture:STYLE0`，`(body_styles demorgan)`；`STYLE0_0_0` 的 unit-0/style-0 引脚 `COM`、`STYLE0_1_0` 的 unit-1/style-0 引脚 `VCC`，以及 `_1_1`/`_2_1`/`_1_2`；实例 U1 unit1 style1、U1 unit2 style1、U2 unit1 style2 各带导线与标签。`COM` 覆盖 unit 0，`VCC` 覆盖“unit 特定 + style 0”并同时出现在 style1 与 De Morgan style2）。
- golden：`tests/unit/utils/fixtures/multi_unit_three.netlist`、`multi_unit_style0.netlist`，均由 **KiCad 10.0.6** 的 `kicad-cli` 生成：

  ```bash
  kicad-cli sch export netlist --format kicadsexpr \
      -o multi_unit_three.netlist multi_unit_three.kicad_sch
  kicad-cli sch export netlist --format kicadsexpr \
      -o multi_unit_style0.netlist multi_unit_style0.kicad_sch
  ```

  `multi_unit_three` 期望 3 个网 `UA/UB/UC`，成员分别为 U1 的 `1/2/3`、`4/5/6`、`7/8/9`。`multi_unit_style0` 期望 11 个网：`COM_A`/`COM_B` 都含 `U1 pin 1`、`COM_C` 含 `U2 pin 1`；`VCC_A` 含 `U1 pin 8`（unit1/style1）、`VCC_B` 含 `U2 pin 8`（unit1/style2），unit2 无 pin 8。CLI 节点集合 U1 = `{1,2,3,4,5,8}`、U2 = `{1,6,7,8}`（style 2 只取 `_1_2` 的 6/7）。
- golden 的 `(source ...)` 只保留文件名、`(date ...)` 固定为 `1970-01-01T00:00:00`，避免本机路径泄漏和每次导出产生 diff；`test_golden_netlist_has_no_local_paths` 守卫两者。
- 声明检查回归：`test_parser_matches_kicad_cli_when_declaration_not_recognised` 在临时副本删除声明或改成 `DEMORGAN`，两种情形都断言 9 网且 U2 仅 `{1,8}`（这两种形式与 CLI 实测一致；手工多 token 形式不在兼容范围，见“已知限制”）；`74LS00`/`74LS132` 两个官方符号通过 skip 的 `ParsedValue`/`LibSymbol` 直接喂给 `_lib_unit_pins`，验证有声明时 style 2 参与、删除声明后不参与。
- 真实 demo：`ecc83-pp.kicad_sch` 的 `U1` 三个单元应为 `{6,7,8}`（A/G/K）、`{1,2,3}`（A/G/K）、`{4,5,9}`（F1/F2/F1），加热丝引脚尖端 `(60.96,86.36)`/`(63.5,86.36)`/`(66.04,86.36)`；测试在 `KICAD_APP_PATH` 不存在时跳过。

### 已知限制

- **body style ≠ 1**：`allowed_styles` 公式：body style 1 → `{0,1}`；body style 2 且存在原样小写 `demorgan` token → `{0,2}`；其它值 → `{0}`（含 style 2 未声明、`DEMORGAN` 等，只保留 style 0 引脚）。实例省略 `(body_style ...)` 时视为 1。未声明时 `_N_2` 子符号不参与选择，只保留 style 0 引脚（实测：删除声明或改成 `DEMORGAN` 后，CLI 与 parser 都是 9 网、unit 2 仅 `{1,8}`）。KiCad 10.0.6 官方库中不存在“有 `_N_2` 却无声明”的符号（32/32 均声明）。
- **手工编辑的 `body_styles` 形式（非兼容目标）**：以下三类都不是 KiCad 会写出的形式，实测行为仅记录、不作为兼容承诺：
  - 带引号的 `(body_styles "demorgan")`：skip 在 `ParsedValue.value` 层归一成 `demorgan`，parser 判为已声明；`kicad-cli` 判为未声明（9 网、U2 `{1,8}`）。
  - 大写 `(body_styles DEMORGAN)`：两边都判为未声明（9 网、U2 `{1,8}`）。
  - 多 token 且没有小写 `demorgan`（如 `(body_styles other DEMORGAN)`、`(body_styles other other)`）：`kicad-cli` 判为已声明（11 网、U2 `{1,6,7,8}`），parser 按实现规则判为未声明（9 网、U2 `{1,8}`）；`(body_styles alt)` 则两边都判为未声明。
  这些形式 KiCad 自己不会产出，故不作为兼容目标。
- **共享 unit-0 引脚与 `(ref, pin)` 键**：`_lib_unit_pins` 会在每个 unit 的 `pins` 里返回 unit-0 共享引脚（与 `kicad-cli` 一致：`multi_unit_style0` 的 `/COM_A` 和 `/COM_B` 都含 `U1 pin 1`）。`apply_nets()` 照搬导出的成员列表，所以 `nets` 里同一个 `(ref, pin)` 仍会出现在多个网中；但 `_build_point_to_net` 现在为每个放置落点各注册一次（同坐标去重），不再后写覆盖单一坐标，并按落点所在的导线/标签判定网名。判定顺序：组内所有成员引脚导出的网名合起来只有一个时直接采用；导出多个网名时，仅当该组保留下来的那一个声明名（本地/全局/层次标签、电源符号名或图纸引脚名；每组保留先声明的名字，仅当后来的名字是 `GND`/`VCC`/`VDD`/`VSS`/`VEE` 之一时才被其覆盖；电源符号排在标签之后声明，所以只有这五个关键字压得过标签，`+3V3`、`PGND` 这类压不过）的叶名与候选之一匹配时才按该声明名判定；否则（例如组内没有任何声明名，或组内声明名与候选都不匹配）退回 `pin_net` 的 last-wins——取组内出现在 `pin_net` 里的 `(ref, pin)` 最小者在该映射里的值（例如图纸符号引脚会进几何组却不在导出网中，故被跳过），而该映射按导出顺序后写覆盖——因此同一 `(ref, pin)` 的多个落点可能报同一个网名；最后，若成员引脚一个网都未导出，则只用该组保留下来的声明名（可能没有）。
- **子符号名不可解析时整体回退（三种实测行为）**：若有任一子符号名不匹配 `<NAME>_<unit>_<style>`，`_lib_unit_pins` 对整个符号返回 `None`，进入 legacy 路径：
  - 有可用 wrapper：直接返回 wrapper 引脚（`skip_helpers.py` 的 `if results: return results`），**无告警**；但 wrapper 本身来自 skip 的 `symbol[unit - 1]` 索引，可能选到别的单元的引脚，所以“不丢引脚”并不成立（实测：畸形兄弟符号 + 可用 wrapper → 1 引脚、零告警）。
  - 无 wrapper 且库定义有多个引脚：落到 raw-lib 兜底，发 `cannot scope the raw lib definition ... using all N pins` 告警（实测 2 个库引脚 → 1 条 warning）。
  - 无 wrapper 且库定义仅 1 个引脚：raw-lib 兜底只写 `resolved 1 pin(s) ... (single-pin symbol)` debug，无告警。
- **选中集合为空**：`unit_pins == []` 时返回 0 引脚且只写 debug（`unit N (body style B) of X has no pins`）。对越界 unit / 未定义 body style 符合 KiCad 语义（不回退成“所有引脚”），但畸形文件不会告警。
- **非 KiCad 结构**：子符号可解析、同时顶层 `symbol` 直接挂引脚时，`unit_pins == []` 的提前返回会丢掉顶层引脚；KiCad 不产生这种文件。
- 本条只修引脚几何。demo `ecc83-pp.kicad_sch` 修复后 nets 20（修复前 25），仍不等于 `kicad-cli` 的 13；差值来自两个**范围外既有问题**，与多单元引脚无关：(a) 自定义 `lib_id` 的电源符号（如 `ecc83-pp:GND`，reference `#PWR0n`）不参与命名网合并（#376）；(b) `(mirror y)` 的 `CP` 电容 C1 引脚 1/2 世界坐标互换（本次改动前后完全一致，属独立 mirror 语义问题）。

---

## 参考

- skip 仓库：https://github.com/psychogenic/skip
- kcaa 坐标系约定总览：`docs/coordinate-systems.md`
- kicad-mcp 中的实现：
  - `kcaa/tools/symbol_edit_tools.py` — `add_label_to_schematic`、`list_labels_in_schematic`、`delete_label_from_schematic`
  - `kcaa/utils/skip_helpers.py` — `sym_pin_world_coords`（单引脚 fallback + 坐标系变换）
  - `kcaa/utils/symbol_index_reader.py` — `table.lib` 单元素兼容处理
  - `kcaa/utils/skip_compat.py` — UTF-8 编码兼容（Windows）
- KiCad `.kicad_sch` 格式中 `hierarchical_label` 实例：`(hierarchical_label "NAME" (shape input) (at x y angle) (effects ...) (uuid ...))`
