# 定时恢复保障：凭件排程与营业线裁决

## 结论先行

1. **先救补水线，再救发车线。** 这不是按文件名判断，而是由两份已验真记录之间的数据依赖证明：
   - `cases/staged/water/stock.json`：`water.ready = 12`  crate；
   - `cases/staged/dispatch/pickups.json`：`R01` 的 `water`、`units = 2`、`status = collected`；
   - 数据门 `water_pickup_reconciliation`：`12 >= 2`，通过。
   - 因此 `water`（补水清册）可单独启用；`dispatch`（发车清册）必须等待补水服务及其数据边完成。
2. **“十点恢复”不能只写在计划里。** 本演练以 2026-12-02 08:00 为第 0 拍，`1 拍 = 5 分钟`，并把介质等候、换盘、校验、装载计入工位占用。正常案演算结果为发车链 **09:15 完成**，相对 10:00 关门有 9 拍（45 分钟）余量，才形成可售时限证据。
3. **一拖多订单选择“分阶段先行”为主营运线。** 正常单的补水段可在 08:30 先交付，发车段在依赖满足后接续；这比把两条服务压在一个独占连续窗里更符合真实依赖和工位利用。连续留位保障仍完整实现，只卖给明确要求全程连续且接受独占规则的客户。
4. **资源或依赖不成立时，不签发原十点保障。** 遗漏补水依赖、唯一工位被合法已售订单占用、留位窗受保护、或第二工位失效，都会由调度器给出阻断码和可重新报价时刻，而不是重复承诺同一时限。

## 已核验的两份快照

| 服务线 | 现成记录 | 快照 ID | `verify` | 落盘哈希 |
|---|---|---|---|---|
| 补水清册 | `examples/stock.json` | `c20abfe3cc53d06cf8816dbebee8eddc5b52437d50f22a4fa5395a00fde21243` | `stock.json: true` | `cac04658…d027d` |
| 发车清册 | `examples/pickups.json` | `542f39e38a22bd3f08c7b6f688f6bbbf288a6cb9e8c005f132acdfe1e6bd8aff` | `pickups.json: true` | `7cb077af…a0a3` |

复现命令：

```sh
python3 prepare_evidence.py
python3 recovery_desk.py demo
python3 -m unittest discover -s tests -v
```

完整模拟回执写入 `cases/runs/desk-run.json`；本次确定性运行 ID 为 `RUN-cdd8635aed06`。

## 正常案：两部分服务的先后边

服务拍数固化在 `desk_scenario.json`：

- 补水线：等候 1 + 换盘 1 + 校验 2 + 装载 2 = **6 拍（30 分钟）**。
- 发车线：等候 2 + 换盘 1 + 校验 3 + 装载 3 = **9 拍（45 分钟）**。

| 阶段 | 工位 | 开始 | 完成 | 关门 | 核验 |
|---|---:|---:|---:|---:|---|
| `T-WATER` 补水清册 | B1 | 08:00 | 08:30 | 08:30 | MET，可单独启用 |
| `T-DISPATCH` 发车清册 | B2 | 08:30 | **09:15** | 10:00 | MET，依赖 `T-WATER` |

调度器在补水完成前不会启动发车；补水占用 B1 后，发车按负载均衡选择空闲的 B2。两份快照均验真、齐全且已试落盘，因此该单可按分阶段线出售：客户先拿到 08:30 的补水可运行结论，再拿到 09:15 的完整发车恢复。

## 四个关键变异与最终 pair

### 1. 遗漏补水数据依赖：发车保障阻断

案件 `missing-water-dependency` 中，发车快照本身仍验真，`CAB-LOAD` 装载柜也正常，但订单图没有补水前置任务/数据边。

结果：

```text
REJECTED_PREFLIGHT
DEPENDENCY_MISSING: 发车清册恢复 硬依赖 补水清册恢复；遗漏该数据依赖时不得发车
```

没有生成执行步骤或保障凭证。这说明快照完整只证明 custody 真实性，不证明营运依赖已经补齐。

### 2. 完整依赖恢复后，工位属于另一合法已售订单

案件 `resource-conflict`：

- B2 因换盘机构失去可用资源而 `outage`；
- B1 已由合法已售订单 `O-SOLD-LEGACY` 的 `G-LEGACY-1000` 连续占用 `08:00–10:00`（tick 0–24）；
- 新单 `O-CONFLICT-NEW` 要求同样的 10:00 时限和完整补水→发车链，链长 15 拍。

调度结果：

```text
REJECTED_OR_REQUOTE
NO_FEASIBLE_CONTINUOUS_WINDOW
最早可行完成：2026-12-02 11:15（tick 39，即 B1 在 10:00 后连续执行 15 拍）
```

因此不能把原“十点恢复”在同一占机资源上再发一次；值班台只能拒绝固定十点要求，或按 11:15 重新报价并取得客户确认。

### 3. 留位窗的闲置格不得借给其他客户

案件 `reserved-no-lending`：

- `O-RESERVED-HOLDER` 购买 B1 的 08:00–10:00 连续留位窗；补水链实际 08:00–08:30 完成；
- 调度器仍把 B1 保护到窗口末端 tick 24，而不是只保护实际作业区间；
- 已获准分阶段的 `O-LEND-PHASED` 想在 09:20–10:00 借 B1 跑 6 拍补水阶段，但 B2 不可用。

结果：

```text
O-RESERVED-HOLDER: ACCEPTED_RESERVED，exclusive_hold_until_tick=24
O-LEND-PHASED: BLOCKED，NO_FEASIBLE_PHASE_WINDOW
```

这正是“留位保障从承诺时独占工位；当天闲置格不能再借其他客户”的可执行约束。

### 4. 承运商连续窗 × 站点两窗口分阶段

案件 `carrier-station-ok` 引入演练回执 `cases/drill-receipts.json`：`DRILL-20261202-0800` 证明 B1 在 **08:40（tick 8）** 实际腾空，早于计划 09:00（tick 12）。

**承运商 `O-CARRIER-CONT`（只买一个连续恢复窗，指定使用提前腾空的 B1）：**

| 环节 | 开始时刻 | 完成时刻 | 回执 |
|---|---:|---:|---|
| 补水·介质等候 | 08:40 | 08:45 | RC-0001 |
| 补水·换盘 | 08:45 | 08:50 | RC-0002 |
| 补水·校验 | 08:50 | 09:00 | RC-0003 |
| 补水·装载 | 09:00 | 09:10 | RC-0004 |
| 发车·介质等候 | **09:10** | 09:20 | RC-0005 |
| 发车·换盘 | 09:20 | 09:25 | RC-0006 |
| 发车·校验 | 09:25 | 09:40 | RC-0007 |
| 发车·装载 | **09:40** | **09:55** | RC-0008 |

保障 `G-CARRIER_STATION_OK-O-CARRIER-CONT`：关门 10:00，实证完成 09:55，余量 1 拍（5 分钟），连续无断档。

**站点 `O-STATION-PHASED`（已准入分阶段；只在两个窗口各拿一个阶段，不需要连续窗）：**

| 阶段 | 工位 | 窗口 | 实际开始 | 完成 | 关门 |
|---|---:|---:|---:|---:|---:|
| `S-PHASE-1-WATER` 补水 | B2 | 08:00–08:40 | **08:00** | 08:30 | 08:40 MET |
| `S-PHASE-2-DISPATCH` 发车 | B2 | 10:00–10:45 | **10:00** | 10:45 | 10:45 MET |

两个阶段之间允许有 90 分钟间隔；第二阶段仍受第一阶段依赖约束，所以必须等补水阶段成功。

在竞争变体 `carrier-station-contention` 中把 B2 设为失效：

- 承运商仍按上表在 B1 于 08:40 开台、09:55 完成；
- 站点第一窗口 08:00–08:40 内，B1 被演练占用到 08:40，B2 已失去资源，因此第一阶段**没有可开时刻**：`NO_FEASIBLE_PHASE_WINDOW`；
- 第二阶段因前置阶段未成功而得到 `DEPENDENCY_UNMET`。

这里“另一单欠缺”是**第一窗口内的合法工位容量**，不是分阶段准入资格：站点已获阶段准入，但资源不足时不能凭空开阶段。

## 值班台查询方式

```sh
python3 recovery_desk.py query \
  --run cases/runs/desk-run.json \
  --case carrier-station-ok \
  --order O-CARRIER-CONT

python3 recovery_desk.py query \
  --run cases/runs/desk-run.json \
  --case carrier-station-ok \
  --order O-STATION-PHASED
```

查询会列出每个操作的开始/结束时刻、工位、回执号、阶段门和保障凭证；被阻断订单返回退出码 `1`，可直接用于值班台核单。

## 实现文件

- `snapshot.py`：原有 SHA-256 快照采集、校验、安全落盘工具，未改变其行为。
- `prepare_evidence.py`：从两份现成 `examples` 记录重建两个证据束并断言快照 ID。
- `desk_scenario.json`：时钟、拍长、证据 ID、服务拍数、工位、已售占用、客户合同和七个演练案件。
- `recovery_desk.py`：证据/数据门核验、依赖审计、留位与分阶段调度、执行回执、SLA 查询和自检。
- `tests/test_recovery_desk.py`：8 个 unittest，覆盖正常先后、漏依赖、资源冲突、留位禁借、最终 pair 时刻、竞争短缺和合同准入。
- `cases/drill-receipts.json`：演练实发回执及 B1 提前腾空事实。
- `cases/runs/desk-run.json`：完整确定性排程与模拟回执。

> 说明：时刻来自题目要求的仿真“工位拍”演算；`1 拍 = 5 分钟`和各操作拍数是 `desk_scenario.json` 中可调整的演练参数。代码产出的是桌面演习中的 `EXECUTED_IN_SIMULATION` 回执，不代表真实库房已经完成恢复。
