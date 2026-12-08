# 抽水蓄能电站闸门规程对话检索与厂房权限失效系统 设计文档

## 1. 项目定位与核心目标

- 应用领域：AI/ML - 搜索与推荐（水利电力运行规程对话检索与合规核对）
- 工程定位：以 Python 3.11 标准库实现从多轮追问清洗、前置权限裁剪、修订链消环、双路 RRF 融合、Helmholtz 自由能拒答到 SQLite WAL 乐观锁发版与哈希链台账的完整检索核对引擎。
- 目标场景：抽水蓄能电站运行值长、副值及检修专工在进水口事故闸门、地下厂房与尾水检修闸门倒闸操作前，针对启闭机油压、充水平压与锁定梁规程进行多轮追问，获取零越权泄露、零作废引用的操作核对单。

## 2. 系统模块划分与调用入口

| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `hoist_dialog_lexer` | 多轮追问清洗、UTF-8 字节偏移对齐与指代补全 | `POST /api/v1/dialog/lex` / `CLI ask` | `src/hydro_gate_rag/hoist_dialog_lexer/service.py` | `tests/test_hoist_dialog_lexer.py` |
| `plant_acl_pruner` | 检索前厂房/机组/密级/工作票前置裁剪与缓存 | `POST /api/v1/acl/prune` | `src/hydro_gate_rag/plant_acl_pruner/service.py` | `tests/test_plant_acl_pruner.py` |
| `gate_rev_resolver` | 修订链 Tarjan 消环、UTC 半开窗与重叠仲裁 | `POST /api/v1/revisions/resolve` | `src/hydro_gate_rag/gate_rev_resolver/service.py` | `tests/test_gate_rev_resolver.py` |
| `sluice_clause_fuser` | BM25 稀疏与子词哈希稠密 RRF 尺度无关融合 | `POST /api/v1/clauses/retrieve` | `src/hydro_gate_rag/sluice_clause_fuser/service.py` | `tests/test_sluice_clause_fuser.py` |
| `hydro_ground_check` | 平移稳定自由能 OOD 拒答与逐句引用参数核验 | `POST /api/v1/grounding/verify` | `src/hydro_gate_rag/hydro_ground_check/service.py` | `tests/test_hydro_ground_check.py` |
| `pumped_edition_vault` | WAL `BEGIN IMMEDIATE` 乐观锁发版/作废与缓存失效 | `POST /api/v1/vault/transition` / `CLI edition` | `src/hydro_gate_rag/pumped_edition_vault/service.py` | `tests/test_pumped_edition_vault.py` |
| `hoist_cite_ledger` | SHA-256 哈希链台账校验与原子 JSON 导出 | `GET /api/v1/ledger/entries` / `POST /api/v1/ledger/export` | `src/hydro_gate_rag/hoist_cite_ledger/service.py` | `tests/test_hoist_cite_ledger.py` |
| `hydro_rag_eval` | 离线 Recall@k/NDCG@k/MRR 与空分桶安全评测 | `POST /api/v1/eval/run` / `CLI eval` | `src/hydro_gate_rag/hydro_rag_eval/service.py` | `tests/test_hydro_rag_eval.py` |
| `drill_checklist_arbiter` | 演练核对单送出时刻逐事项裁定、并发换版失效拦截、分项交付与跨密级后继版本脱敏 | `POST /api/v1/drill/adjudicate`（别名 `/api/v1/drill/checklist`、`/api/v1/checklist/adjudicate`）/ `CLI drill` | `src/hydro_gate_rag/drill_checklist_arbiter/service.py`（兼容入口 `drill_checklist.py`） | `tests/test_drill_checklist_arbiter.py` |

## 3. 关键边界条件与防错设计

| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 修订链存在环路或自引用 | 拓扑遍历死循环或栈溢出 | 采用 Tarjan SCC 识别全部强连通环路，输出 `cycle_paths` 并确定性拆环隔离 | `src/hydro_gate_rag/gate_rev_resolver/service.py` | `tests/test_gate_rev_resolver.py::TestGateRevResolver::test_tarjan_cycle_detection_and_quarantine` |
| 生效区间跨时区混用且踩右边界 | `Z` 与 `+08:00` 偏差或闭区间误放行已过期规程 | 统一折算为 UTC 整型秒，采用 `[start, end)` 半开判定并检测同族窗口重叠 | `src/hydro_gate_rag/gate_rev_resolver/service.py` | `tests/test_gate_rev_resolver.py::TestGateRevResolver::test_half_open_utc_window_and_overlap_conflict` |
| 并发发版覆盖或数据库父路径不可写 | 陈旧提交静默覆盖最新规程，或阻塞文件导致启动崩溃 | `BEGIN IMMEDIATE` 校对 `expected_version` 拒绝陈旧写入；阻塞路径自动切换临时兜底库 | `src/hydro_gate_rag/vault_wal_db.py` | `tests/test_pumped_edition_vault.py::TestPumpedEditionVault::test_stale_version_rejected_and_blocker_fallback` |
| 离线评测遇到空相关集或全负例分桶 | 分母为零抛出异常或指标虚高 | 显式划分 `EMPTY_RELEVANT_SET`、`EMPTY_PREDICTIONS`、`ALL_NEGATIVE_BUCKET` 状态码并隔离统计 | `src/hydro_gate_rag/hydro_rag_eval/service.py` | `tests/test_hydro_rag_eval.py::TestHydroRagEval::test_empty_relevant_empty_pred_and_all_negative_buckets` |
| 极端打分溢出或跨领域无关提问 | 指数运算上溢以及对电站外提问给出高置信幻觉 | 平移 LogSumExp 抑制 `±500` 溢出，结合 Helmholtz 自由能阈值与词项重叠触发 `REFUSE_UNGROUNDED` | `src/hydro_gate_rag/hydro_ground_check/service.py` | `tests/test_hydro_ground_check.py::TestHydroGroundCheck::test_helmholtz_ood_abstention_and_refusal` |
| 含 BOM、零宽字符、全角数字与 Emoji 的多轮输入 | 字符及 UTF-8 字节偏移错位导致实体高亮失效 | 逐字符记录原串字符与字节累加偏移表，NFKC 展开同步继承原始范围 | `src/hydro_gate_rag/hoist_dialog_lexer/service.py` | `tests/test_hoist_dialog_lexer.py::TestHoistDialogLexer::test_nfkc_bom_emoji_exact_char_and_byte_offsets` |
| 稀疏 BM25 与稠密余弦分值量纲相差数个数量级 | 线性加权导致单一通道垄断排序结果 | 采用基于纯秩次的 RRF 公式融合两路结果，保证任意正倍数缩放不改变融合序 | `src/hydro_gate_rag/sluice_clause_fuser/service.py` | `tests/test_sluice_clause_fuser.py::TestSluiceClauseFuser::test_rrf_scale_invariance_across_extreme_channel_scaling` |
| 发版或撤销规程后下游缓存未同步失效 | 旧规程或旧权限摘要继续被命中 | 版本库变更 `config_hash` 后立即清理 `plant_acl_pruner`、`gate_rev_resolver` 与 `hoist_cite_ledger` 缓存 | `src/hydro_gate_rag/pumped_edition_vault/service.py` | `tests/test_pumped_edition_vault.py::TestPumpedEditionVault::test_transition_updates_config_hash_and_invalidates_caches` |
| 跨密级换版：高密级新版未生效即已挂 `supersedes`，或并发发版赶在核对单送出前生效 | 旧版被提前判废导致生效前不可查；送出时仍采信刚失效条文；整单退回耽误交接；低密级拒答泄露新版编号/正文 | 修订仲裁的替代关系按新版自身半开窗做**时间门控**；核对单以 `send_at_utc` 为时钟对当前快照逐事项重跑 ACL+仲裁+溯源，失效事项拒裁并入台账 `blocked`，有效事项独立交付（`PARTIALLY_DELIVERED`）；安全 DTO 与拒答模板不含未授权后继 id/标题/正文，散文字段做受保护串扫描 | `src/hydro_gate_rag/gate_rev_resolver/service.py`、`src/hydro_gate_rag/drill_checklist_arbiter/service.py` | `tests/test_drill_checklist_arbiter.py::TestTimeGatedCrossClassSupersession` / `TestDrillChecklistArbiter` / `TestDrillHttpRoute` |

## 4. 核心一致性与工程不变式

- **前置裁剪零泄露**：未授权厂房、机组或缺失工作票的条文在 `plant_acl_pruner` 阶段即被移出，`sluice_clause_fuser` 的 IDF 统计与排序队列绝不接触越权文档。
- **版本号单调与缓存同步**：`vault_state.epoch_seq` 随每次提交严格递增 1，任意状态迁移生成的 `config_hash` 与三个下游缓存键保持强一致。
- **哈希链与原子导出**：台账记录满足 `prev_hash[k] == entry_hash[k-1]`，JSON 导出通过同目录临时文件 `fsync + os.replace` 完成，不残留半写入文件。
- **演练裁定的时钟与分项不变式**：核对单裁定只认 `send_at_utc` 时刻的当前 vault 快照与缓存失效后的解析结果；任一被拒事项的引用不得出现在该次台账 `cited_directives` 中；同一单的可交付事项不被兄弟事项连坐；低密级接收人的 `to_dict()` 交付视图及其 `refusal_basis` 对任何 ACL 拒绝记录的 `directive_id/clause_title/clause_body` 零包含（`RedactionReport.leak_scan_clean` 必须为真），后继版本链仅进入 `to_audit_dict()` 或向通过 ACL 的 L4 接收人披露。

## 5. 当前范围与运行边界

- 纯 Python 3.11 标准库离线运行，无需外网访问或外部模型权重。
- 稠密向量检索采用确定性子词哈希与水电领域概念空间投影实现，重点保障规程语义对齐、可复现性与并发版本一致性。
