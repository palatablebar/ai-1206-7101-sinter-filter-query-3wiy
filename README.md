> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# sinter_filter_query

烧结金属滤芯微米精度俗称查询改写与耐蚀材质词典换版引擎（Python 3.11 纯标准库实现）。

## 适用场景

面向化工、制药与精细分离工艺工程师检索烧结金属滤芯（粉末烧结钛棒、多层烧结不锈钢网、哈氏合金 C276 折波滤芯、蒙乃尔烧结网等）时常见的目数/微米混写、全半角与不可见控制符噪声、别名同义成环、高氯离子高温强酸工况误代普通 `304/316L`、分布外无意义检索词误召回以及词典换版后缓存陈旧复用问题。

## 核心子系统

- `mesh_query_lexer`：BOM/零宽控制符清洗、NFKC 与组合字符规范化，维护分词到原文 `[char_start, char_end)` 及 UTF-8 `[byte_start, byte_end)` 精确偏移映射。
- `pore_micron_norm`：公制微米与 ASTM/国标目数互转、绝对过滤精度、气泡点压力、孔隙率与压降等级解析，以及牌号与工艺工况提取。
- `alloy_alias_dag`：基于 Tarjan SCC 强连通分量折叠环边为代表元的无环改写图、严格环检测与长度归一化束搜索，按 `config_hash` 绑定缓存。
- `chloride_gate`：基于统一 UTC 半开区间 `[start, end)` 与同域重叠冲突检出的高氯离子/强酸高温禁代门禁，强制拦截 `304/316L` 错代并要求 `Ti-GR2`/`Hastelloy-C276`/`Monel-400`。
- `filter_logit_cal`：局部极值平移 LogSumExp 与温度缩放 Softmax（`±500` 量级与 `decimal.Decimal` 高精度参考误差 `<1e-6`），并基于 Helmholtz 自由能阈值对 OOD 噪声查询显式拒识。
- `media_dict_vault`：基于 SQLite WAL `BEGIN IMMEDIATE` 事务乐观锁（校验 `expected_version == active_version`）执行词典发布/灰度/回滚，并广播失效下游缓存。
- `sinter_audit_log`：维护 SHA-256 哈希链审计台账，支持全链篡改检测、`config_hash` 绑定缓存与 `fsync + os.replace` 原子 JSON 导出。
- `filter_eval_probe`：离线计算 MRR、NDCG@k、Recall@k，显式区分 `EMPTY_RELEVANT_SET`、`EMPTY_PREDICTIONS`、`ALL_NEGATIVE_BUCKET` 三类空态与全负分桶。
- `sourcing_selection`：询单级目数/微米对不上处置。按共享换算表把每条精度声明解释为绝对孔径，冲突时把 SKU 分为「可先供备货参考（两种解释均匹配）/ 挂起等确认（仅单侧匹配）/ 非候选」，绝对孔径上限用 `Decimal` 精确比较硬拦截；确认补填后追加不可变修订重算，修订 0 的原始处置与哈希链审计始终可查。

## 快速开始

### 1. 运行全量测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. 运行 CLI

```bash
# 完整标准演示与脏数据退化演示
PYTHONPATH=src python3 -m sinter_filter_query.cli demo
PYTHONPATH=src python3 -m sinter_filter_query.cli degraded

# 单条查询改写与腐蚀门禁判定
PYTHONPATH=src python3 -m sinter_filter_query.cli rewrite --query "300目钛棒 2000ppm Cl- 120℃"

# 词典版本状态、发布与回滚
PYTHONPATH=src python3 -m sinter_filter_query.cli edition state

# 离线评测探针
PYTHONPATH=src python3 -m sinter_filter_query.cli eval --input sample_data/eval_queries_mixed.json

# 询单选型：开单（自动提取目数/微米声明）、补填确认、查修订历史
PYTHONPATH=src python3 -m sinter_filter_query.cli sourcing open --case-id INQ-001 --inquiry "300目 5um 烧结网"
PYTHONPATH=src python3 -m sinter_filter_query.cli sourcing open --case-id INQ-002 --inquiry "300目 烧结网" --cap-um 25
PYTHONPATH=src python3 -m sinter_filter_query.cli sourcing confirm --case-id INQ-001 --kind micron --value 5
PYTHONPATH=src python3 -m sinter_filter_query.cli sourcing get --case-id INQ-001 --all-revisions
```

### 3. 启动 HTTP API 服务

```bash
PYTHONPATH=src python3 -m sinter_filter_query.server --host 0.0.0.0 --port 8000
```

或通过容器编排启动（映射宿主机端口 `19601 -> 8000`）：

```bash
docker compose up --build
```

## HTTP API 路由

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/healthz` | 服务健康检查、活跃词典版本与存储模式 |
| `GET` | `/routes` | 全部可用 HTTP 路由清单 |
| `POST` | `/api/sinter/rewrite` | 查询清洗、改写树、腐蚀门禁与校准重排 |
| `POST` | `/api/sinter/normalize` | 目数/微米换算与工艺工况提取 |
| `POST` | `/api/chloride/check` | 耐蚀合金禁代策略与半开时间窗校验 |
| `GET` | `/api/editions/state` | 当前活跃词典版本、`config_hash` 与下游缓存状态 |
| `POST` | `/api/editions/publish` | 乐观锁事务发布新词典版本并广播缓存失效 |
| `POST` | `/api/editions/rollback` | 乐观锁事务回滚至指定历史版本 |
| `POST` | `/api/eval/probe` | 执行离线 MRR/NDCG@k/Recall@k 分桶评测 |
| `GET` | `/api/audit/chain` | 读取审计台账并执行全链哈希校验 |
| `POST` | `/api/sourcing/cases` | 开询单：冲突感知的 SKU 备货/挂起/否决处置与理由 |
| `POST` | `/api/sourcing/cases/confirm` | 补填客户确认精度并追加不可变选型修订 |
| `GET` | `/api/sourcing/cases?case_id=...&revision=...` | 查询指定修订（默认最新）或 `all_revisions=true` 全历史 |
