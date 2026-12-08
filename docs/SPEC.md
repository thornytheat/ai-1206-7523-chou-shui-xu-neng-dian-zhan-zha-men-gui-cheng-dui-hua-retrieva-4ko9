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
