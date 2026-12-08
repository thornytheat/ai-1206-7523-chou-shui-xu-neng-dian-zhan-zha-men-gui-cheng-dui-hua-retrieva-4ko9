> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 抽水蓄能电站闸门规程对话检索与厂房权限失效系统 (`hydro_gate_rag`)

面向抽水蓄能电站运行值长的多轮启闭机规程检索与倒闸核对系统，采用 Python 3.11 纯标准库构建，提供独立业务子包、CLI 子命令与 `ThreadingHTTPServer` JSON API。

## 核心能力

- **多轮追问清洗与偏移保真 (`hoist_dialog_lexer`)**：对运行值长输入执行 BOM、零宽字符、Emoji 剔除与 NFKC 全半角归一，维护每个分词到原始字符串字符区间与 UTF-8 字节区间的精确映射，并结合多轮对话历史补全机组、厂房区域与启闭机指代。
- **厂房前置权限裁剪 (`plant_acl_pruner`)**：在任何 BM25 词频统计、向量检索或摘要拼接前，按厂房区域、机组归属、安全密级与工作票许可完成裁剪，杜绝越权条文进入召回池或泄露摘要。
- **修订链消环与半开失效控制 (`gate_rev_resolver`)**：通过 Tarjan 强连通分量拆解 `supersedes` 修订环路并隔离异常节点，统一 `Z` 与 `+08:00` 等偏移为 UTC 整型秒，严格按半开区间 `[effective_from, effective_until)` 判定生效，自动阻塞 `SUPERSEDED` / `REVOKED` 与重叠冲突条文。
- **双路异构融合检索 (`sluice_clause_fuser`)**：对授权且生效的条文执行 BM25 稀疏检索与子词哈希稠密余弦检索，采用 RRF 倒数秩融合消除渠道尺度差异，并支持 IPS 位置偏置纠偏。
- **逐句溯源校验与自由能拒答 (`hydro_ground_check`)**：基于平移稳定 LogSumExp 与温度缩放 Softmax 计算 Helmholtz 自由能，触发分布外（OOD）问题拒答，同时逐句核验操作核对单参数一致性与有效引用，禁止引用作废或越权规程。
- **版本乐观锁与失效广播 (`pumped_edition_vault`)**：基于 SQLite WAL `BEGIN IMMEDIATE` 校验 `expected_version`，支持发布、替代与撤销流转，更新 `config_hash` 并同步失效下游缓存；当数据库路径被阻塞或不可写时自动切换临时兜底库。
- **哈希链台账与原子导出 (`hoist_cite_ledger`)**：维护 SHA-256 连续哈希链记录每次采信与拒答，支持同目录临时文件 `flush + os.fsync + os.replace` 原子导出 JSON。
- **离线评测与零除保护 (`hydro_rag_eval`)**：计算 `Recall@k`、`NDCG@k`、`MRR` 与引用忠实度，显式区分 `EMPTY_RELEVANT_SET`、`EMPTY_PREDICTIONS` 与 `ALL_NEGATIVE_BUCKET` 边界。

## 快速运行

```bash
# 运行全部单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行正常演练与脏数据退化校验
PYTHONPATH=src python3 -m hydro_gate_rag.cli demo
PYTHONPATH=src python3 -m hydro_gate_rag.cli degraded

# 启动 HTTP 服务（默认容器端口 8000，Compose 映射至 20023）
PYTHONPATH=src python3 -m hydro_gate_rag.server --host 0.0.0.0 --port 8000
```

## 目录结构

- `configs/`：电站厂房 ACL 策略与闸门规程种子配置
- `sample_data/`：多轮脏输入、修订环路与离线评测样本
- `src/hydro_gate_rag/`：核心库、8 个独立领域子包、SQLite WAL 存储、CLI 与 HTTP 服务
- `tests/`：各子包独立单元测试与端到端集成测试
- `docs/`：`DESIGN.md` 与 `SPEC.md` 工程文档
