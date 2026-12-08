# sinter_filter_query 技术规格与数学契约

## 1. 词法偏移与工程物理换算契约

### 1.1 字符与 UTF-8 字节偏移映射
- 输入原文 $S_{\text{raw}}$ 长度为 $N$ 个 Unicode 码位，预计算 UTF-8 字节前缀数组 $B[0..N]$，满足 $B[i] = \text{len}(\text{encode}_{\text{utf8}}(S_{\text{raw}}[:i]))$。
- 剔除首字符 BOM（`\ufeff`）及通用类别为 `Cf` 的零宽控制符，保留其原始索引集合用于审计标记。
- 按基础字符与后续组合附加符号（`unicodedata.combining(c) != 0`）聚合字素簇 $[s, e)$ 后局部执行 NFKC 与 `\u00b5 -> \u03bc` 归并，使任意清洗后分词 $t$ 满足：
  $$S_{\text{raw}}[c_{\text{start}}:c_{\text{end}}] = \text{decode}_{\text{utf8}}(\text{encode}_{\text{utf8}}(S_{\text{raw}})[b_{\text{start}}:b_{\text{end}}]) = t.\text{raw\_slice}$$

### 1.2 目数-微米换算与压降估算
- 标准目数查表覆盖 $50\text{–}3000$ 目，非标目数在相邻两档间执行对数线性插值：
  $$\ln d(m) = \ln d_0 + \frac{\ln m - \ln m_0}{\ln m_1 - \ln m_0}(\ln d_1 - \ln d_0)$$
- 异丙醇气泡点压力依据 Cantor 方程估算：$\Delta P_b = \frac{86.8}{\max(d_{\text{abs}}, 0.2)}\,\text{kPa}$。
- 压降等级按标准 10 寸滤芯在 $1\,\text{m}^3/\text{h}$ 水通量下的经验阻力分为 `DP-LOW`（$<15\,\text{kPa}$）、`DP-MED`（$[15, 45)\,\text{kPa}$）、`DP-HIGH`（$[45, 110)\,\text{kPa}$）与 `DP-ULTRA`（$\ge 110\,\text{kPa}$）。

## 2. 有向别名图凝聚与长度归一化束搜索

- 设词典有向边集为 $E$。运行 Tarjan 算法识别全部强连通分量（SCC）：
  - 严格模式（`strict_cycle_check=True`）：任意非平凡 SCC 或自环直接抛出 `AliasCycleError` 并返回循环路径。
  - 凝聚模式：每个 SCC 依据 `(-safety_rank, len(term), term)` 选取唯一确定性代表元，消去内部环边后做 Kahn 拓扑排序。
- 束搜索长度归一化得分：
  $$S_{\text{norm}}(p) = \frac{\sum_{e \in p} \log P(e)}{\left(\frac{5 + |p|}{6}\right)^{\alpha}}, \quad \alpha = 0.65$$

## 3. 耐蚀工况半开时间窗与概率校准公式

### 3.1 腐蚀策略半开时间窗
- 所有规则的 `effective_start_utc` 与 `effective_end_utc` 统一转至 `UTC`（校验 `end_dt > start_dt`），生效判定严格采用半开区间：
  $$t_{\text{start}} \le t_{\text{eval}} < t_{\text{end}}$$
- 同域规则按 `(start, end)` 检测交叉区间 $\max(s_1, s_2) < \min(e_1, e_2)$，邻接端点 $e_1 = s_2$ 不计入冲突。

### 3.2 平移 LogSumExp、自由能与误差容限
- 给定缩放对数几率 $z_i = \ell_i / T$（$T > 0$），设局部极大值 $m = \max_i z_i$：
  $$\text{LSE}(z) = m + \ln\left(\sum_i \exp(z_i - m)\right), \quad p_i = \exp(z_i - \text{LSE}(z))$$
- 相对 `decimal.Decimal`（`prec = 60`）高精度参考实现，在 $\ell_i \in [-500, +500]$ 范围内要求最大绝对误差 $\text{atol} < 10^{-6}$。
- Helmholtz 自由能与 OOD 拒识门限：
  $$E(\ell; T) = -T \cdot \text{LSE}(\ell / T)$$
  当 $E(\ell; T) > \tau_{\text{energy}}$（默认 `-2.25`）或最大概率 $p_{\max} < 0.42$ 时置 `is_ood_rejected = true` 并给出退化原因码（`OOD_HIGH_FREE_ENERGY`、`LOW_CALIBRATED_CONFIDENCE`、`EMPTY_CANDIDATE_POOL`）。

## 4. 词典版本控制、审计链与离线评测契约

- SQLite WAL 事务使用 `BEGIN IMMEDIATE` 锁校验 `expected_version == active_version`；失败返回 `STALE_VERSION_CONFLICT`（HTTP 409）。每次成功发布或回滚均更新 `config_hash`（payload 规范 JSON 的 SHA-256 前 24 位）并失效 `alloy_alias_dag`、`chloride_gate`、`sinter_audit_log` 缓存。
- 审计记录摘要计算：`SHA256(seq|event_id|event_type|config_hash|canonical_payload|prev_hash|created_at_utc)`，全链初始前驱为 64 个 `'0'`。
- 离线评测对每条查询先按首见顺序对预测列表去重，若真值集合为空则返回 `EMPTY_RELEVANT_SET`（`ideal_dcg = 0.0`、`mrr/ndcg/recall = null`）且不计入均值分母；若真值非空但预测为空返回 `EMPTY_PREDICTIONS`；若预测非空但零命中返回 `ALL_NEGATIVE_BUCKET`。

## 5. 询单选型处置契约（sourcing_selection）

### 5.1 冲突检测与匹配带
- 每条精度声明经 §1.2 同一换算表解释为绝对孔径 $a_i$（微米声明直接取值，目数声明按介质形态取对数线性插值结果）。当解释数 $\ge 2$ 时定义冲突比 $r = \max_i a_i / \min_i a_i$，$r > \tau_c$（默认 `1.15`）置 `precision_conflict = true`，比较使用 `decimal.Decimal` 精确值。
- 解释 $i$ 的匹配带为闭区间 $B_i = [a_i(1-\beta),\, a_i(1+\beta)]$，默认 $\beta = 0.30$；SKU 孔径 $s$ 满足 $s \in B_i$ 记为命中解释 $i$，全部端点比较均为 `Decimal` 精确比较。

### 5.2 采购处置去向（确认前 revision = 0）
- 材质不在询单 `alloy_scope` 内：`NOT_CANDIDATE / ALLOY_OUT_OF_INQUIRY_SCOPE`，不参与后续判定。
- 声明绝对孔径上限 $c$ 时：若 $s > c$（严格大于，零容差），一律 `NOT_CANDIDATE / REJECTED_ABSOLUTE_PORE_CAP`；$s = c$ 允许通过。该判定先于匹配带判定，任何舍入误差不得使超限 SKU 变为可采购。
- 冲突询单：命中全部解释 $\Rightarrow$ `STOCK_REFERENCE`（系统可先供备货参考）；恰好命中一个解释 $\Rightarrow$ `HOLD_PENDING_CONFIRMATION`（等客户确认，禁止下单）；零命中 $\Rightarrow$ `NOT_CANDIDATE / OUTSIDE_MATCH_BAND`。当所有匹配带两两不相交时，`STOCK_REFERENCE` 必为空集——宁可错过备货窗口也不猜测精度。
- 非冲突询单（含单声明）：命中即 `STOCK_REFERENCE`，不产生挂起。

### 5.3 顺序无关性
- 声明在求值前按 `(kind, value, claim_id)` 字典序排序、SKU 按 `sku_id` 排序；解释编号按排序后顺序生成。同一组规格与 SKU 集合任意换序重算，逐 SKU 的 `disposition`、`reason_code`、`fits_interpretation_ids` 必须逐字段一致。

### 5.4 确认修订与可追溯性
- 客户补填确认值后追加 `revision = k+1` 不可变快照：确认值为目数时仍走 §1.2 换算，命中确认带 $\Rightarrow$ `PURCHASE_READY`，否则 `NOT_CANDIDATE`；硬上限规则在确认后继续生效。
- 历史修订（含 revision 0 的原始挂起/备货处置）持久化于 `sourcing_snapshots` 且永不覆盖，每次开单与确认分别写 `SOURCING_CASE_OPENED`、`SOURCING_CASE_CONFIRMED` 哈希链审计事件（§4），原单可按 `case_id + revision` 取回当时处置。SQLite 不可用时降级为内存存储并保持同一接口语义。
