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

## CLI 使用

```bash
PYTHONPATH=src python3 -m sieve_mesh_query.cli demo
PYTHONPATH=src python3 -m sieve_mesh_query.cli degraded
PYTHONPATH=src python3 -m sieve_mesh_query.cli normalize --query "200目 SUS316L 平纹编织" --substitute dutch_twill
PYTHONPATH=src python3 -m sieve_mesh_query.cli publish --edition-tag vocab-r2 --expected-version 1 --payload-file sample_data/corrosion_vocab_seed.json
PYTHONPATH=src python3 -m sieve_mesh_query.cli rollback --target-version 1 --expected-version 2
PYTHONPATH=src python3 -m sieve_mesh_query.cli receipts --active-only
```

## HTTP API 入口

启动服务：

```bash
PYTHONPATH=src python3 -m sieve_mesh_query.server
```

可用路由：

- `GET /healthz`：健康检查、WAL 状态与当前激活词典版本号及 `config_hash`
- `GET /routes`：路由清单
- `POST /api/sieve/normalize`：执行全链路查询解析、开孔率校核、图改写、耐腐仲裁、校准与凭证归档
- `POST /api/sieve/vocab/publish`：带 `expected_version` 乐观锁的词典发版并失效下游缓存
- `POST /api/sieve/vocab/rollback`：带 `expected_version` 乐观锁的词典回滚并同步刷新配置哈希
- `GET /api/sieve/receipts`：按激活配置哈希或状态过滤查询凭证，支持 `?export=true` 原子导出

## 容器部署与本地验证

```bash
docker compose up -d --build
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```
