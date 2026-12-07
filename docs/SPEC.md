# 工业筛网目数孔径查询纠错与耐腐词典换版 规格契约 (`SPEC`)

## 1. 模块依赖拓扑（严格有向无环图）

```
  mesh_token_parse      aperture_conv      mesh_vocab_vault      sieve_prob_cal
         |                    \              /       |                  |
         |                     v            v        v                  |
         |                  wire_alias_dag    corrode_policy_gate       |
         |                        \                /                    |
         +-------------------------+--------------+---------------------+
                                   |
                                   v
                            sieve_receipt_box
```

- 顶层编排入口（`cli.py`、`server.py`）串联各子系统公开门面，兄弟子包之间只经 `__init__.py`、`contracts.py` 与 `service.py` 交互。
- `core/mesh_wal_store.py` 提供 `MeshWalStore`、`ConfigInvalidationHub`、`atomic_write_json` 与 `canonical_config_hash`。

## 2. 核心数据结构与字段契约

### 2.1 `mesh_token_parse`
- `SieveToken`:
  - `kind`: `MESH_COUNT | APERTURE_UM | ALLOY_GRADE | WEAVE_PATTERN | MEDIUM_TERM | NOISE_OR_OOD`
  - `char_start`, `char_end`: 原文 Python 字符串半开区间 `[char_start, char_end)`
  - `byte_start`, `byte_end`: 原文 UTF-8 字节半开区间 `[byte_start, byte_end)`
  - 偏移不变量：`raw_query[char_start:char_end] == raw_slice` 且 `raw_query.encode("utf-8")[byte_start:byte_end].decode("utf-8") == raw_slice`
- `domain_token_ratio`: 领域槽位字符占全部非空白槽位字符的比例，区间 `[0.0, 1.0]`。

### 2.2 `aperture_conv`
- 开孔率公式（精确 `Decimal` 计算，保留 4 位小数 `ROUND_HALF_EVEN`）：
  $$\text{open\_area\_pct} = \left(\frac{w}{w + d}\right)^2 \times 100 \times f_{\text{weave}}$$
  其中 $w$ 为孔径（$\mu\text{m}$），$d$ 为丝径（$\mu\text{m}$），$f_{\text{weave}} \in (0, 1]$ 为编织修正因子。
- 非标准目数采用对数孔径线性插值，匹配 Tyler $\sqrt{2}$ 等比级数特性。
- 多层筛面吞吐分配采用最大余额法，确保 $\sum_i \text{allocation}_i = \text{total\_units}$。

### 2.3 `wire_alias_dag`
- 安全过滤：
  - 若 $|\text{dst\_open\_pct} - \text{src\_open\_pct}| > \text{open\_area\_tolerance\_pct}$（默认 `3.5%`），阻断该替换边并输出 `OPEN_AREA_MISMATCH`。
  - 若 `edge_type == "alloy"` 且目标牌号耐腐等级 `rank` 低于源牌号，阻断降级替换并输出 `ALLOY_CORROSION_DOWNGRADE`。
- 环检测与消环：基于显式调用栈的非递归 Tarjan SCC 识别所有大小 $>1$ 的强连通分量及自环，按 `(weight, src, dst)` 确定性裁剪最弱边直至全图无环。
- 束搜索约束：长度归一化得分 $\text{score}_{\text{norm}} = \frac{\sum \log w_e}{\text{steps}^{\alpha}}$（$\alpha = 0.65$），禁止重复访问路径节点、禁止 $A \to B \to A$ 折返及跨 `edge_type` 跳跃。

### 2.4 `corrode_policy_gate`
- 类别优先级固定序：`acid_ban (400) > chloride_limit (300) > temp_window (200) > default (100)`，有效权重 `category_rank * 1000 + rule.priority`，再以 `rule_id` 字典序兜底。
- 时间窗契约：所有时间字符串（含 `Z`、`+08:00` 等偏移）先归一为 UTC `datetime`，按半开区间 `[window_start_utc, window_end_utc)` 判定生效；同一 `(category, medium)` 内有效窗口交叉时输出 `WINDOW_OVERLAP_CONFLICT`。

### 2.5 `sieve_prob_cal`
- 平移对数求和指数与温度缩放 Softmax：
  $$m = \max_i (z_i / T), \quad \text{LSE} = m + \log \sum_i \exp(z_i / T - m)$$
  $$p_i = \frac{\exp(z_i / T - m)}{\sum_j \exp(z_j / T - m)}$$
- 量化概率守恒：以最小刻度 $10^{-6}$ 执行最大余额修正，确保 $\sum_i \text{decimal\_probs}_i = 1.000000$。
- Helmholtz 自由能 OOD 判定：
  $$E(x) = -T \cdot \text{LogSumExp}(z / T)$$
  当 $E(x) > \tau_{\text{ood}}$（默认 `-2.45`）或 `domain_token_ratio < 0.25` 时触发 `is_ood = true` 拒识。

### 2.6 `mesh_vocab_vault` 与 `sieve_receipt_box`
- SQLite WAL 模式（`PRAGMA journal_mode=WAL`）配合 `BEGIN IMMEDIATE` 事务，发版与回滚需携带当前 `expected_version`，冲突时返回 `STALE_VERSION_CONFLICT`（HTTP 409）。
- 规范字典配置载荷计算 SHA-256 `config_hash` 后通过 `ConfigInvalidationHub` 广播失效下游缓存。
- 凭证归档记录 `vocab_version`、`config_hash`、`status`（`NORMALIZED | BLOCKED`）与阻断代码清单，支持经临时文件 + `os.replace` 原子导出 JSON。

## 3. 错误码与退化诊断码清单
| 错误/诊断码 | 来源模块 | 触发条件 |
|---|---|---|
| `EMPTY_SIEVE_QUERY` / `INVISIBLE_ONLY_QUERY` | `mesh_token_parse` | 空串或仅含零宽不可见字符 |
| `MESH_MICRON_CONFLICT` | `aperture_conv` | 同一查询中目数与微米孔径偏差超过 12% |
| `OPEN_AREA_MISMATCH` | `wire_alias_dag` | 替换前后开孔率绝对差超出容限 |
| `ALLOY_CORROSION_DOWNGRADE` | `wire_alias_dag` | 替换目标合金耐腐等级低于源材质 |
| `CYCLIC_EDGE_PRUNED` | `wire_alias_dag` | Tarjan SCC 检出自环或强连通环并裁剪最弱边 |
| `WINDOW_OVERLAP_CONFLICT` | `corrode_policy_gate` | 同介质同类别规则时间窗发生交叉重叠 |
| `OOD_REJECTED` | `sieve_prob_cal` | 自由能过高或筛网领域词覆盖不足 |
| `STALE_VERSION_CONFLICT` | `mesh_vocab_vault` | `expected_version` 与当前激活版本号不一致 |
| `READONLY_EXPORT_PARENT` / `MEMORY_ONLY` | `core` / `sieve_receipt_box` | 存储路径不可写时自动切换内存模式并返回诊断 |
