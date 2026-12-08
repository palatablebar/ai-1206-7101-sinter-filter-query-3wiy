# 烧结金属滤芯微米精度俗称查询改写与耐蚀材质词典换版 设计文档

## 1. 项目定位与核心目标
- 应用领域：AI/ML - 搜索与推荐（工业过滤介质检索查询理解与词典版本治理）
- 工程定位：纯 Python 3.11 标准库实现的烧结金属滤芯检索改写、耐蚀选型安全门禁、数值稳定概率校准与 SQLite WAL 词典版本控制引擎。
- 目标场景：化工与精细化工工艺工程师输入带俗称目数、全半角噪声或极端氯离子/强酸工况的检索词时，系统完成精确偏移映射、精度换算、安全拦截、OOD 拒识与词典换版后的下游缓存联动失效。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `mesh_query_lexer` | 全半角/BOM/零宽控制符清洗与原文字符/字节偏移映射 | `POST /api/sinter/normalize` / `CLI rewrite` | `src/sinter_filter_query/mesh_query_lexer/service.py` | `tests/test_mesh_query_lexer.py` |
| `pore_micron_norm` | 目数/微米互转、气泡点压力、孔隙率与压降等级解析 | `POST /api/sinter/normalize` | `src/sinter_filter_query/pore_micron_norm/service.py` | `tests/test_pore_micron_norm.py` |
| `alloy_alias_dag` | Tarjan SCC 消环凝聚有向图与长度归一化束搜索 | `POST /api/sinter/rewrite` | `src/sinter_filter_query/alloy_alias_dag/service.py` | `tests/test_alloy_alias_dag.py` |
| `chloride_gate` | 高氯离子/强酸禁代门禁与 UTC 半开区间重叠检出 | `POST /api/chloride/check` | `src/sinter_filter_query/chloride_gate/service.py` | `tests/test_chloride_gate.py` |
| `filter_logit_cal` | 平移 LogSumExp、温度缩放 Softmax 与自由能 OOD 拒识 | `POST /api/sinter/rewrite` | `src/sinter_filter_query/filter_logit_cal/service.py` | `tests/test_filter_logit_cal.py` |
| `media_dict_vault` | SQLite WAL 乐观锁词典发布/灰度/回滚与缓存失效广播 | `POST /api/editions/publish` / `CLI edition` | `src/sinter_filter_query/media_dict_vault/service.py` | `tests/test_media_dict_vault.py` |
| `sinter_audit_log` | SHA-256 哈希链审计台账、篡改核验与原子 JSON 导出 | `GET /api/audit/chain` | `src/sinter_filter_query/sinter_audit_log/service.py` | `tests/test_sinter_audit_log.py` |
| `filter_eval_probe` | 离线 MRR/NDCG@k/Recall@k 分桶计算与空正样本保护 | `POST /api/eval/probe` / `CLI eval` | `src/sinter_filter_query/filter_eval_probe/service.py` | `tests/test_filter_eval_probe.py` |
| `sourcing_selection` | 目数/微米冲突询单的备货-挂起-否决处置、绝对孔径硬上限与不可变修订 | `POST /api/sourcing/cases` / `CLI sourcing` | `src/sinter_filter_query/sourcing_selection/service.py` | `tests/test_sourcing_selection.py`、`tests/test_sourcing_coordinator_http.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 含 BOM、零宽字符、组合重音及四字节 Emoji 的文本清洗 | 先整体 NFKC 导致字符与 UTF-8 字节偏移错位 | 按字素簇局部执行 NFKC 并沿用原始 `[char_start, char_end)` 与 UTF-8 前缀字节索引 | `src/sinter_filter_query/mesh_query_lexer/service.py` | `tests/test_mesh_query_lexer.py::TestMeshQueryLexer::test_combining_marks_and_four_byte_emoji_utf8_offsets` |
| 别名词典双向同义或自引用成环 | 束搜索或拓扑排序死循环或结果随边序漂移 | Tarjan SCC 识别环边，支持严格报错或按确定性代表元规则凝聚为无环 DAG | `src/sinter_filter_query/alloy_alias_dag/service.py` | `tests/test_alloy_alias_dag.py::TestAlloyAliasDag::test_tarjan_scc_collapses_cycle_into_acyclic_dag` |
| 多规则时区混用与生效时间窗边界 | 边界时刻漏判或同域两版策略重叠产生歧义 | 统一转 UTC 按严格半开 `[start, end)` 判定并显式检出同域窗口重叠冲突 | `src/sinter_filter_query/chloride_gate/service.py` | `tests/test_chloride_gate.py::TestChlorideGate::test_same_domain_overlapping_windows_detected_and_strict_rejected` |
| 极端 `±500` 量级 Logits 与分布外噪声查询 | 直接指数运算溢出产生 `NaN/Inf` 或高置信误放行 | 减去局部最大值计算 LogSumExp 与 Softmax，并以 Helmholtz 自由能阈值拒识 OOD | `src/sinter_filter_query/filter_logit_cal/service.py` | `tests/test_filter_logit_cal.py::TestFilterLogitCal::test_extreme_positive_and_negative_logits_match_decimal_reference` |
| 并发发版陈旧提交与换版后下游缓存陈旧 | 旧版本覆盖新词典，或下游图/策略仍命中旧缓存 | `BEGIN IMMEDIATE` 内校验 `expected_version == active_version`，更新 `config_hash` 并广播失效三模块缓存 | `src/sinter_filter_query/media_dict_vault/service.py` | `tests/test_media_dict_vault.py::TestMediaDictVault::test_publish_broadcasts_invalidation_to_three_downstream_modules` |
| 离线评测中空真值或全负预测桶 | `ideal_dcg=0` 引发除零崩溃或稀释均值 | 显式区分 `EMPTY_RELEVANT_SET`、`EMPTY_PREDICTIONS` 与 `ALL_NEGATIVE_BUCKET` 三类状态码 | `src/sinter_filter_query/filter_eval_probe/service.py` | `tests/test_filter_eval_probe.py::TestFilterEvalProbe::test_empty_relevant_set_returns_explicit_status_without_zero_division` |
| 目数与微米换算对不上的询单 | 把猜出来的精度当真会买错滤芯；等确认又可能错过备货窗口 | 两种解释均落入匹配带的 SKU 才允许 `STOCK_REFERENCE`，单侧匹配一律 `HOLD_PENDING_CONFIRMATION`；声明与 SKU 先排序后求值，换序重算去向一致 | `src/sinter_filter_query/sourcing_selection/service.py` | `tests/test_sourcing_selection.py::TestSourcingSelection::test_same_specs_in_any_order_produce_identical_disposition` |
| 明确写出绝对孔径上限 | 浮点舍入/epsilon 容差让临界超限型号被错误放行 | 全部孔径比较走 `decimal.Decimal` 精确比较，`sku_um > cap` 严格硬拦截（含边界含等号），任何容差不得放行 | `src/sinter_filter_query/sourcing_selection/service.py` | `tests/test_sourcing_selection.py::TestSourcingSelection::test_decimal_boundary_no_float_rounding_escape` |
| 客户补填确认精度后改判 | 覆盖原处置后无法回溯当时给采购的建议 | 每次开单/确认生成不可变修订快照（revision 单调递增）持久化，并写 `SOURCING_CASE_OPENED/CONFIRMED` 哈希链事件，原单修订 0 永久可查 | `src/sinter_filter_query/sourcing_selection/service.py` | `tests/test_sourcing_selection.py::TestSourcingSelection::test_confirm_appends_revision_but_keeps_original_disposition_queryable` |

## 4. 核心一致性与工程不变式
- **版本单调与传播一致性**：词典发布与回滚均生成严格递增版本号，每次变更同步生成规范化 JSON SHA-256 `config_hash`，并触发 `alloy_alias_dag`、`chloride_gate`、`sinter_audit_log` 缓存清空与指纹更新。
- **幂等与确定性重放**：同一查询在相同 `config_hash` 与评估时刻下产出逐字段一致的改写树、腐蚀门禁与校准概率；词典边列表任意打乱顺序后 Tarjan SCC 代表元与拓扑序列保持不变。
- **存储降级与台账不可篡改**：当 SQLite WAL 路径不可写时自动切换至 `degraded_memory` 运行态并显式标记状态；审计台账通过逐条链接前驱摘要与 `fsync + os.replace` 保证落盘完整性。
- **询单处置保守优先且可重放**：目数/微米冲突未确认前，系统只承诺两种解释共同支持的备货型号，绝不把猜测精度当作采购依据；同一组声明与 SKU 集合经任意换序后逐 SKU 处置、理由码与匹配解释完全一致；确认后追加修订而非覆盖，修订 0 的原始处置与审计事件可按 `case_id + revision` 原样取回。
- **绝对孔径上限零容差**：询单一旦声明 `absolute_pore_cap_um`，所有 SKU 孔径以 `Decimal(str(value))` 精确比较，严格大于上限即 `REJECTED_ABSOLUTE_PORE_CAP`，边界等值允许，不引入任何浮点 epsilon。

## 5. 当前范围与运行边界
- 纯 Python 3.11 标准库离线自足运行，不依赖第三方运行时包、外网词表或 GPU 加速环境。
- 已知非目标范围：不包含在线流式特征实时反馈训练与多节点分布式 Raft 选主。
