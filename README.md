> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 工业筛网目数孔径查询纠错与耐腐词典换版引擎 (`sieve_mesh_query`)

面向粉体分选工艺查询改写与耐腐词典版本治理的纯 Python 3.11 标准库后端服务。提供混合目数/微米/材质输入解析、开孔率定量换算、同义图消环改写树、腐蚀策略优先级裁决、概率校准与 OOD 拒识、以及基于 SQLite WAL 乐观锁的词典发布回滚与凭证明细归档。

## 环境与依赖

- 运行环境：Python 3.11+（零第三方依赖，仅使用 Python 标准库）
- 环境变量前缀：`SMQ_`
  - `SMQ_HOST`（默认 `0.0.0.0`）
  - `SMQ_PORT`（容器内默认 `8000`，Compose 宿主机映射 `19204:8000`）
  - `SMQ_DB_PATH`（默认 `/app/data/sieve_mesh_vocab.sqlite3`）
  - `SMQ_STANDARDS_PATH`（默认 `/app/configs/sieve_standards.json`）
  - `SMQ_POLICIES_PATH`（默认 `/app/configs/corrosion_policies.json`）
  - `SMQ_EXPORT_DIR`（默认 `/app/data/exports`）

## 目录结构

- `src/sieve_mesh_query/core/mesh_wal_store.py`：SQLite WAL 事务管理器、乐观锁异常、原子 JSON 导出与配置哈希失效广播中心
- `src/sieve_mesh_query/mesh_token_parse/`：UTF-8 字符/字节区间保真的筛网查询分词器
- `src/sieve_mesh_query/aperture_conv/`：Tyler / ASTM E11 / ISO 3310-1 孔径与 `Decimal` 开孔率换算及多层筛面吞吐分配
- `src/sieve_mesh_query/wire_alias_dag/`：非递归 Tarjan SCC 消环、有界束搜索改写树与开孔率/耐腐降级错代阻断
- `src/sieve_mesh_query/corrode_policy_gate/`：耐腐策略优先级仲裁与严格 UTC 半开时间窗 `[start, end)` 校验
- `src/sieve_mesh_query/sieve_prob_cal/`：平移 LogSumExp 概率校准、`Decimal` 归一守恒及 Helmholtz 自由能 OOD 拒识
- `src/sieve_mesh_query/mesh_vocab_vault/`：SQLite WAL `BEGIN IMMEDIATE` 乐观锁词典发布与回滚台账
- `src/sieve_mesh_query/sieve_receipt_box/`：绑定 `config_hash` 的改写树与错代阻断凭证归档及原子导出
- `src/sieve_mesh_query/procurement_review/`：采购可用性裁定、换版撤回影响范围逐凭证裁决、 sticky 停用与幂等复核

## CLI 使用

```bash
PYTHONPATH=src python3 -m sieve_mesh_query.cli demo
PYTHONPATH=src python3 -m sieve_mesh_query.cli degraded
PYTHONPATH=src python3 -m sieve_mesh_query.cli normalize --query "200目 SUS316L 平纹编织" --substitute dutch_twill
PYTHONPATH=src python3 -m sieve_mesh_query.cli publish --edition-tag vocab-r2 --expected-version 1 --payload-file sample_data/corrosion_vocab_seed.json
PYTHONPATH=src python3 -m sieve_mesh_query.cli rollback --target-version 1 --expected-version 2
PYTHONPATH=src python3 -m sieve_mesh_query.cli receipts --active-only
PYTHONPATH=src python3 -m sieve_mesh_query.cli receipts --procurement-state SUSPENDED_WITHDRAWN_BASIS
PYTHONPATH=src python3 -m sieve_mesh_query.cli adjudicate
PYTHONPATH=src python3 -m sieve_mesh_query.cli review --receipt-id RCPT-XXXX --review-key REVIEW-001 --decision UPHOLD
```

## 采购可用性裁定与换版撤回治理

凭证查询在每条凭证上返回 `procurement` 标注（同时在凭证顶层给出 `procurement_eligible` / `procurement_state`），状态机为：

| `procurement_state` | `usable_for_procurement` | 含义 |
|---|---|---|
| `PURCHASE_READY` | `true` | 原纠错结果正常，且耐腐依据在裁定版词典下仍成立，可采购 |
| `BLOCKED_NOT_PURCHASABLE` | `false` | 凭证归档时即因 OOD / 策略阻断 / 指定错代被阻断，本就不可采购 |
| `SUSPENDED_WITHDRAWN_BASIS` | `false` | 系统逐凭证重放认定：该凭证曾依赖的耐腐用法已被新版撤回，精确停用范围 |
| `REVIEW_REQUIRED` | `false` | 证据不全或时间窗重叠冲突，需人工核清 |
| `REVIEW_CLEARED` | `true` | 复核（`CLEAR`）确认可采购 |
| `REVIEW_UPHELD` | `false` | 复核（`UPHOLD`）维持停用 |

关键不变式：

- **同一版词典快照**：一次 `normalize` 只读取一次激活 `VocabEdition`，别名召回（含别名→规范牌号解析）、耐腐仲裁与凭证绑定的 `vocab_version/config_hash` 全部来自该不可变快照；并发换版不会让同一凭证内的两路判定跨版。响应字段 `edition_snapshot_consistent` 为一致性自检。
- **逐凭证裁定而非整批停用**：发版（`publish`）提交后自动执行影响扫描，也可 `POST /api/sieve/receipts/adjudicate`（或 CLI `adjudicate`）重跑。扫描用凭证冻结的暴露上下文与 `policy_decision`，分别在凭证**出生版**和**撤回版**上重放耐腐仲裁并做规则语义 diff；只有“出生版放行、撤回版阻断”的凭证才进入 `SUSPENDED_WITHDRAWN_BASIS`，无关订单保持 `PURCHASE_READY`。
- **回滚不自动恢复**：撤回导致的停用是持久化在 `receipt_procurement_state` 上的 sticky 状态；`rollback` 只移动激活指针，不清理裁定状态，`GET /api/sieve/receipts` 仍按持久标注返回不可采购，只有显式复核 `CLEAR` 才能放行。
- **复核重试幂等**：复核接受 `review_key`/`idempotency_key`（缺省时由凭证+决策+复核人+备注内容派生确定性键）；同键重试返回同一 `review_id` 且 `replayed=true`，复核流程只写 `procurement_reviews` 台账，绝不新增 `sieve_receipts`。归一化归档也支持 `idempotency_key`，同键重试返回原凭证（`deduped=true`）。

## HTTP API 入口

启动服务：

```bash
PYTHONPATH=src python3 -m sieve_mesh_query.server
```

可用路由：

- `GET /healthz`：健康检查、WAL 状态与当前激活词典版本号及 `config_hash`
- `GET /routes`：路由清单
- `POST /api/sieve/normalize`：执行全链路查询解析、开孔率校核、图改写、耐腐仲裁、校准与凭证归档（响应含 `procurement` 采购标注与 `edition_snapshot_consistent`）
- `POST /api/sieve/vocab/publish`：带 `expected_version` 乐观锁的词典发版并失效下游缓存；响应附带 `impact_adjudication` 停用范围裁定报告
- `POST /api/sieve/vocab/rollback`：带 `expected_version` 乐观锁的词典回滚并同步刷新配置哈希（不恢复撤回停用凭证）；响应附带 `procurement_summary`
- `GET /api/sieve/receipts`：按激活配置哈希、状态或 `procurement_state` / `procurement_usable` 过滤查询凭证，每条含采购标注，支持 `?export=true` 原子导出（导出 JSON 内联 `procurement` 与 `procurement_summary`）
- `POST /api/sieve/receipts/adjudicate`（别名 `/api/sieve/receipts/impact`、`/api/sieve/procurement/adjudicate`）：执行撤回影响范围裁定，body 可选 `{"target_version": n, "receipt_ids": [...]}`
- `POST /api/sieve/receipts/review`（别名 `/api/sieve/procurement/review`、`POST /api/sieve/receipts/<receipt_id>/review`）：幂等复核，body 为 `{"receipt_id": ..., "review_key": ..., "decision": "CLEAR|UPHOLD|RECHECK", "reviewer": ..., "note": ..., "target_version": ...}`
- `GET /api/sieve/procurement/reviews?receipt_id=...`：复核台账查询
- `GET /api/sieve/procurement/summary`：全量采购状态计数与停用凭证 ID

## 容器部署与本地验证

```bash
docker compose up -d --build
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```
