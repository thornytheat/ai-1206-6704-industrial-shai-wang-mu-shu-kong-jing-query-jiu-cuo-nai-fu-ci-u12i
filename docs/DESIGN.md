# 工业筛网目数孔径查询纠错与耐腐词典换版引擎 设计文档

## 1. 项目定位与核心目标
- 应用领域：AI/ML - 搜索与推荐（查询改写与词典版本生效）
- 工程定位：围绕粉体分选筛网的目数/微米混排检索与耐腐材质词典治理，以 SQLite WAL 乐观锁与配置哈希广播为核心机制，统一驱动查询解析、开孔率校核、无环同义改写树、腐蚀策略裁决、概率校准拒识与凭证归档。
- 目标场景：粉体分选工艺工程师与检索词典管理员在高频换版、多标准混排、极端腐蚀介质和异常文本输入下，获取规范化改写树与开孔率失配/材质降级错代阻断凭证。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `mesh_token_parse` | 保留 UTF-8 字符与字节偏移的筛网槽位分词 | `CLI normalize` / `POST /api/sieve/normalize` | `src/sieve_mesh_query/mesh_token_parse/offset_lexer.py` | `tests/test_mesh_token_parse.py` |
| `aperture_conv` | Tyler/ASTM/ISO 孔径插值、开孔率计算与筛面配额分配 | `POST /api/sieve/normalize` | `src/sieve_mesh_query/aperture_conv/tyler_iso_calc.py` | `tests/test_aperture_conv.py` |
| `wire_alias_dag` | 非递归 Tarjan SCC 消环、有界束搜索改写与开孔率错代阻断 | `POST /api/sieve/normalize` | `src/sieve_mesh_query/wire_alias_dag/scc_beam_rewriter.py` | `tests/test_wire_alias_dag.py` |
| `corrode_policy_gate` | 腐蚀策略优先级仲裁与 UTC 半开时间窗检验 | `POST /api/sieve/normalize` | `src/sieve_mesh_query/corrode_policy_gate/policy_arbiter.py` | `tests/test_corrode_policy_gate.py` |
| `sieve_prob_cal` | 平移 LogSumExp 概率校准、`Decimal` 守恒与自由能 OOD 拒识 | `POST /api/sieve/normalize` | `src/sieve_mesh_query/sieve_prob_cal/energy_calibrator.py` | `tests/test_sieve_prob_cal.py` |
| `mesh_vocab_vault` | SQLite WAL `BEGIN IMMEDIATE` 乐观锁词典发版与回滚 | `CLI publish/rollback` / `POST /api/sieve/vocab/*` | `src/sieve_mesh_query/mesh_vocab_vault/edition_ledger.py` | `tests/test_mesh_vocab_vault.py` |
| `sieve_receipt_box` | 绑定 `config_hash` 的改写与阻断凭证归档及原子 JSON 导出 | `CLI receipts` / `GET /api/sieve/receipts` | `src/sieve_mesh_query/sieve_receipt_box/receipt_archive.py` | `tests/test_sieve_receipt_box.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 规则优先级冲突 | 同工况命中多条规则时结果随配置顺序漂移 | 按 `acid_ban > chloride_limit > temp_window > default` 固定权重与规则号确定性排序 | `src/sieve_mesh_query/corrode_policy_gate/policy_arbiter.py` | `tests/test_corrode_policy_gate.py::TestCorrodePolicyGate::test_rule_order_shuffling_is_strictly_invariant` |
| 同义词图成环与深度链 | 递归遍历爆栈或循环输出无限改写分支 | 显式栈迭代 Tarjan SCC 检环并裁剪最弱边 | `src/sieve_mesh_query/wire_alias_dag/scc_beam_rewriter.py` | `tests/test_wire_alias_dag.py::TestWireAliasDag::test_deep_1500_node_chain_runs_iteratively_without_recursion_error` |
| 工艺活动时间窗交叉 | 跨时区边界或闭区间端点重复触发与隐式覆盖 | 统一转换 UTC 半开区间 `[start, end)` 并检出重叠冲突标记 | `src/sieve_mesh_query/corrode_policy_gate/policy_arbiter.py` | `tests/test_corrode_policy_gate.py::TestCorrodePolicyGate::test_strict_half_open_utc_boundary_start_inclusive_end_exclusive` |
| 极端 Logits 指数溢出 | 大幅正负 Logits 直接求 `exp` 出现 `inf/nan` | 最大值平移 LogSumExp/Softmax 配合 `Decimal` 最大余额归一 | `src/sieve_mesh_query/sieve_prob_cal/energy_calibrator.py` | `tests/test_sieve_prob_cal.py::TestSieveProbCal::test_shifted_logsumexp_stable_at_extreme_500_logits` |
| 非筛网查询高置信误放 | 未校准平坦 Logits 或域外文本被当成高置信放行 | 温度缩放校准 + Helmholtz 自由能与域覆盖率联合拒识 | `src/sieve_mesh_query/sieve_prob_cal/service.py` | `tests/test_sieve_prob_cal.py::TestSieveProbCal::test_helmholtz_free_energy_rejects_flat_ood_logits` |
| 混排编码导致偏移错位 | 全角、下标、零宽字符归一后原文切片与字节偏移错位 | 折叠阶段维护每个折叠字符到原始 `[char_start, char_end)` 及 UTF-8 字节区间映射 | `src/sieve_mesh_query/mesh_token_parse/offset_lexer.py` | `tests/test_mesh_token_parse.py::TestMeshTokenParse::test_emoji_and_multibyte_utf8_byte_offsets` |
| 束搜索短路径偏置与跳类 | 偏好空/短路径、局部往返循环或材质跨跳至编织方式 | 步数幂次长度归一化、节点去重、2-gram 防折返与 `edge_type` 转移掩码 | `src/sieve_mesh_query/wire_alias_dag/scc_beam_rewriter.py` | `tests/test_wire_alias_dag.py::TestWireAliasDag::test_beam_enforces_legal_edge_type_transition_and_length_norm` |
| 词典换版后旧缓存复用 | 发布或回滚后下游图、策略与凭证视图继续沿用陈旧结果 | `BEGIN IMMEDIATE` 更新 `config_hash` 并经总线同步失效三个下游缓存 | `src/sieve_mesh_query/core/mesh_wal_store.py` | `tests/test_end_to_end.py::TestEndToEnd::test_cross_module_config_hash_invalidation_on_publish_and_rollback` |

## 4. 核心一致性与工程不变式
- **版本单调与传播一致性**：`mesh_vocab_vault` 在 `BEGIN IMMEDIATE` 事务内校验 `expected_version == active_version`，拒绝过期提交并返回 `STALE_VERSION_CONFLICT`；每次发版或回滚重新计算规范 JSON SHA-256 `config_hash`，立即同步失效 `wire_alias_dag`、`corrode_policy_gate` 与 `sieve_receipt_box` 内部缓存。
- **开孔率守恒与概率归一**：孔径与开孔率采用 `Decimal` 四舍六入五成双；多层筛面吞吐按最大余额法分配保证总量严格守恒；候选概率经 `Decimal` 量化后严格满足总和 `1.000000`。
- **存储故障安全降级**：当数据库或导出父目录不可写（含常规文件占路径场景）时，自动回退至内存事务模式并返回显式 `MEMORY_ONLY` 诊断，原子导出使用同目录临时文件配合 `os.replace` 保证无半截 JSON 残留。

## 5. 当前范围与运行边界
- 纯 Python 3.11 标准库离线自足运行，不依赖外网模型权重、向量库或第三方 Web 框架。
- 已知非目标范围：不包含流化床/旋风分离器流体力学 CFD 仿真，不包含实时 PLC 振动传感器硬件驱动接入。
