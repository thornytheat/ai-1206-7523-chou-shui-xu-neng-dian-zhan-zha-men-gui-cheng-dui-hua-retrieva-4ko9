# 抽水蓄能电站闸门规程对话检索与厂房权限失效系统 规格契约

## 1. 数据契约与字段定义

### 1.1 人员权限主体 (`OperatorPrincipal`)
- `operator_id`: 字符串主键（如 `op_shift_lead_a`）
- `clearance_level`: 密级枚举 `L1_TRAINEE (1) < L2_OPERATOR (2) < L3_SHIFT_LEAD (3) < L4_CHIEF_ENG (4)`
- `allowed_zones`: 授权厂房区域集合（`UPPER_INTAKE`、`UNDERGROUND_PH_A`、`UNDERGROUND_PH_B`、`LOWER_TAILRACE`、`GIS_SWITCHYARD` 或 `*`）
- `allowed_units`: 授权机组集合（`UNIT-1..UNIT-4` 或 `*`）
- `active_permits`: 有效安全工作票编号集合
- `deny_tags`: 显式禁止操作风险标签集合（如 `EMERGENCY_DROP`、`ISOLATION_OVERRIDE`）

### 1.2 规程版本记录 (`DirectiveRevisionNode`)
- `directive_id`: 规程唯一编号
- `edition_no`: 单调正整数版号
- `status`: `ACTIVE` | `SUPERSEDED` | `REVOKED` | `OBSOLETE` | `DRAFT`
- `supersedes_ids`: 被替代的旧版规程编号元组
- `effective_from` / `effective_until`: ISO-8601 时间戳（支持 `Z` 与 `±HH:MM`），统一折算为 UTC 整型秒；生效判断严格遵循左闭右开 `[start_utc, end_utc)`

### 1.3 演练核对单与分项裁定 (`DrillChecklist` / `ChecklistAdjudicationResult`)
- 演练核对单 (`DrillChecklist`) 含 `drill_id`、`checklist_no`、`send_at_utc`（送出/裁定时刻，必填）与非空 `items[]`；每个 `DrillChecklistItem` 含 `item_no`、`item_id`、`title`、`instruction` 与可选 `cited_directive_id`。
- 裁定一律以 **送出时刻 `send_at_utc`** 为时钟重新读取当前版本库快照（含编制后并发发布），逐事项执行：版本存在性 → 接收人 ACL（区域/机组/密级/工作票/风险标签）→ 半开窗口与修订仲裁 → 逐句溯源（数值参数子集 + 词项覆盖阈值 `GroundingPolicy`）。
- 单项结论 `verdict` 为 `DELIVERABLE` 或 `REJECTED`；整单结论 `overall_decision` 为 `FULLY_DELIVERED` / `PARTIALLY_DELIVERED` / `NOT_DELIVERABLE`，允许同单部分事项交付，禁止整单一刀切退回。
- 台账记录一次裁定：`cited_directives` 仅含可交付事项引用，`blocked_directives` 含被拒事项引用（与 cited 去重不交集）；哈希链与既有 `HoistCiteLedgerService` 完全一致。
- **跨密级换版时间门控**：新替代版在其 `effective_from` 之前即使状态为 `ACTIVE` 且携带 `supersedes_ids`，也不得使旧版提前成为 `BLOCKED_SUPERSEDED`；旧版在新版生效前保持 `active` 可查。新版生效后，低密级接收人对旧版的检索/核对不得再命中（旧版到期判 `BLOCKED_EXPIRED_WINDOW`，或被时间门控后的替代关系判 `BLOCKED_SUPERSEDED`）；高密级新版本身经 ACL 前置裁剪不可进入召回池。
- **密级脱敏**：接收人未获授权的条文（含高密级后继新版的 `directive_id`/`clause_title`/`clause_body`）构成受保护串；安全交付视图 `to_dict()` 的摘要、拒答依据与交付步骤不得包含这些串，`RedactionReport.leak_scan_clean` 为逐字段扫描结果。后继编号仅在接收人对后继记录通过 ACL 时于 `successor_directive_id` 披露，或出现在内部 `to_audit_dict()` 审计视图。

## 2. 核心数学与数值公式

### 2.1 RRF 秩次融合
对于稀疏通道名次 $r_s(d)$ 与稠密余弦通道名次 $r_d(d)$：
$$\mathrm{RRF}(d) = \frac{w_s}{k + r_s(d)} + \frac{w_d}{k + r_d(d)}, \quad k=60$$
对于任意正数缩放因子 $\alpha, \beta > 0$，通道分值乘以 $\alpha, \beta$ 后秩次集合不变，故 $\mathrm{RRF}(d)$ 保持排序不变。

### 2.2 平移稳定 LogSumExp 与 Helmholtz 自由能
给定候选分值序列 $x_1, \dots, x_n$ 与温度 $T > 0$，令 $m = \max_i (x_i / T)$：
$$\mathrm{LSE}_T(x) = T \cdot \left(m + \ln \sum_{i=1}^n \exp\left(\frac{x_i}{T} - m\right)\right)$$
$$\mathrm{FreeEnergy}_T(x) = -\mathrm{LSE}_T(x)$$
与 50 位十进制高精度参考基线相比，在极端输入 `±500` 下绝对误差严格小于 `1e-6`。当自由能高于阈值或词项重合度低于下限时，系统拒绝输出核对步骤并返回 `REFUSE_UNGROUNDED`。

### 2.3 离线评测指标与异常分桶码
- `Recall@k`、`NDCG@k`、`MRR` 在无相关条文时标记为 `EMPTY_RELEVANT_SET`；有相关条文但无召回预测时标记为 `EMPTY_PREDICTIONS`；全测试集无任何正例时标记为 `ALL_NEGATIVE_BUCKET`，所有分母敏感计算均有零保护，不产生除零异常。

## 3. 错误码与原因码清单

| 阶段 | 代码 | 语义说明 |
|---|---|---|
| 权限裁剪 | `DENY_ZONE_MISMATCH` / `DENY_UNIT_MISMATCH` | 越权访问未授权厂房区域或机组流道 |
| 权限裁剪 | `DENY_CLEARANCE_INSUFFICIENT` / `DENY_PERMIT_MISSING` | 运行人员密级不足或缺少有效工作票 |
| 修订仲裁 | `BLOCKED_REVISION_CYCLE` | 修订链构成环路并被 Tarjan SCC 拆环隔离 |
| 修订仲裁 | `BLOCKED_EXPIRED_WINDOW` / `BLOCKED_NOT_YET_EFFECTIVE` | 落于 `[start, end)` 半开有效窗之外 |
| 修订仲裁 | `BLOCKED_REVOKED` / `BLOCKED_SUPERSEDED` / `BLOCKED_OVERLAP_CONFLICT` | 作废、被替代或与高版号窗口重叠 |
| 溯源核验 | `OOD_FREE_ENERGY_EXCEEDED` / `OOD_INSUFFICIENT_LEXICAL_OVERLAP` | 分布外提问触发自由能或重叠度拒答 |
| 溯源核验 | `OBSOLETE_OR_DENIED_DIRECTIVE_CITED` / `NUMERIC_PARAMETER_MISMATCH` | 尝试引用失效规程或操作数值参数不符 |
| 版本控制 | `VERSION_CONFLICT` (HTTP 409) | 并发提交携带过期 `expected_version` |
| 演练裁定 | `DRILL_CITATION_NOT_FOUND_IN_VAULT` | 核对事项引用的规程编号在送出时刻版本库中不存在 |
| 演练裁定 | `DRILL_CITATION_NOT_AUTHORIZED_FOR_RECIPIENT` | 所引条文超出接收人区域/机组/密级/工作票/风险标签授权（上游为 `DENY_*`） |
| 演练裁定 | `DRILL_CITATION_NOT_EFFECTIVE_AT_SEND` | 送出时刻所引版本已失效/被替代/撤销/越窗（上游为 `BLOCKED_*`）；安全拒答依据不含后继新版编号或正文 |
| 演练裁定 | `DRILL_ITEM_BASIS_NOT_GROUNDED` | 核对事项数值参数不符或逐句覆盖不足（上游 `NUMERIC_PARAMETER_MISMATCH` / `INSUFFICIENT_SENTENCE_GROUNDING`） |
| 演练裁定 | `DRILL_ITEM_EMPTY_INSTRUCTION` | 核对事项缺少可核验操作内容 |
| 演练裁定 | `PARTIALLY_DELIVERED` / `FULLY_DELIVERED` / `NOT_DELIVERABLE` | 核对单逐事项裁定后的整单交付状态；部分交付时可交付事项照常进入交付包与台账 cited 列表 |
