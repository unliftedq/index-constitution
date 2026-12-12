# Index Constitution

[English](README.md)

## 项目目的

本仓库的初衷是为训练量化模型提供方便、可靠的指数成分股数据。可靠的指数历史仓位（即各时点的成分纳入与剔除记录）通常很难获取——商业数据厂商往往收费昂贵，官方来源分散在各类 PDF 和公告中，免费 API 也极少提供按时点回溯的成分股名单。缺少这类数据，量化回测就容易受到幸存者偏差和前视偏差的影响。

本仓库将这些信息整理为统一格式的 CSV 文件，方便研究和建模流程直接使用。

## 数据说明

| 指数 | 说明 | 来源 | 最新成分股 |
| --- | --- | --- | --- |
| 沪深 300 | 沪深两市规模最大、流动性最好的 300 只 A 股 | 中证指数有限公司官方公告（csindex.com.cn） | [东方财富：沪深 300 成分股](https://data.eastmoney.com/other/index/hs300.html) |
| 中证 500 | 沪深两市中盘 A 股代表性 500 只样本股 | 中证指数有限公司官方公告（csindex.com.cn） | [东方财富：中证 500 成分股](https://data.eastmoney.com/other/index/zz500.html) |
| 标普 500 | 美股市场 500 家大型上市公司 | [维基百科：List of S&P 500 companies](https://en.wikipedia.org/wiki/List_of_S%26P_500_companies) | [维基百科：S&P 500 component stocks](https://en.wikipedia.org/wiki/List_of_S%26P_500_companies) |
| 纳斯达克 100 | 纳斯达克交易所 100 家最大的非金融上市公司 | [维基百科：NASDAQ-100](https://en.wikipedia.org/wiki/Nasdaq-100) | [Nasdaq：NASDAQ-100 Index quotes](https://www.nasdaq.com/market-activity/quotes/nasdaq-ndx-index) |
| 道琼斯工业平均指数 | 道琼斯工业平均指数中的 30 家美国蓝筹公司 | [维基百科：Dow Jones Industrial Average](https://en.wikipedia.org/wiki/Dow_Jones_Industrial_Average) 与 [维基百科：Historical components of the Dow Jones Industrial Average](https://en.wikipedia.org/wiki/Historical_components_of_the_Dow_Jones_Industrial_Average) | [维基百科：Dow Jones Industrial Average components](https://en.wikipedia.org/wiki/Dow_Jones_Industrial_Average#Components) |

## 数据结构（v2.0 范式化 Schema）

所有 CSV 均采用无 BOM UTF-8、LF 换行、`YYYY-MM-DD` 日期格式以及统一的 `snake_case` 列名：

- `security/{us,cn}.csv` — 证券主表单一事实来源（`entity_id`、`symbol`、`name`、`share_class`、`security_type`、`exchange`、`currency`）。同一公司的多类别股份共享 `entity_id`（如 `GOOG` 与 `GOOGL` 均为 `us:alphabet`），历史上复用同一代码的不同公司则拥有独立的 `entity_id`。
- `metadata/indices.csv` — 指数级元数据（`inception_date`、`history_start_date`、`reliable_from`、`expected_count_min`、`expected_count_max`、`notes`）。
- `history/{index}.csv` — 范式化的成分区间表（`entity_id`、`symbol`、`opt_in`、`opt_out`），按 `(symbol, opt_in, entity_id)` 排序。
- `latest/{index}.csv` — 当前成分快照（`entity_id`、`symbol`、`name`、`opt_in`），由 `python scripts/sync_data.py` 从 `history/` + `security/` 自动派生，按 `symbol` 排序。
- `event/{us,cn}.csv` — 公司代码变更、名称变更、合并与不可查询除名（`index_deletion`）审计表，按 `event_date` 排序。

## Python 包

本仓库同时提供一个小型 Python 库，将 CSV 数据嵌入包中并以 pandas DataFrame 形式提供（读取 `history()` 时自动关联证券主表）。

安装：

```bash
pip install index-constitution
```

使用：

```python
import index_constitution as ic

ic.list_indices()                    # ['csi300', 'csi500', 'sp500', 'nasdaq100', 'dow30']
ic.index_info("sp500")               # 覆盖起止日期、reliable_from、去重发行人数与元数据
ic.securities("us")                  # 规范证券主表（含 entity_id、share_class、exchange 等）

ic.latest("sp500")                   # 当前标普 500 成分股（entity_id, symbol, name, opt_in）
ic.latest("sp500", enrich=True)      # 附带 share_class、security_type、exchange、currency
ic.history("csi300")                 # 完整的沪深 300 历史，含 opt_in / opt_out
ic.constituents_at("sp500", "2020-06-30")                        # 任意时点成分股
ic.constituents_at("sp500", "2026-10-06", deduplicate_entities=True) # 按 entity_id 去重（500 家公司）
ic.is_member("sp500", "AAPL", "2020-01-02")                      # True
ic.changes("sp500", "2026-01-01", "2026-12-31")                  # 指定时间窗口内的纳入/剔除明细
ic.membership_history("sp500", "WLP", resolve=True)              # 追踪改名链条的完整进出历史
ic.events("sp500")                   # 股票代码 / 名称变更审计记录
ic.resolve_symbol("WLP", index="sp500")     # 'ELV'（按时间顺序追踪多跳改名链）
ic.symbol_status("sp500", "ABMD")           # 历史 symbol 今天是否还能直接使用
ic.format_symbol("SH600519", "yahoo")       # '600519.SS'（同时支持 tushare、jqdata）
```

### 股票代码与公司名称变更

`history/*.csv` 与 `latest/*.csv` 在整个成分期跨度内统一使用各公司当前的规范代码与名称（仅当收购后复用同指数中同时存在的旧代码时，如 `SBC -> T`、`ACT -> AGN`，才在代码切换日切分以避免同日重复代码）。例如，标普 500 的历史记录中 Meta Platforms 始终以 `META` 出现，即使其曾以 `FB` 交易。`event/us.csv` 与 `event/cn.csv` 是这些变更的审计记录。

这种规范化对纯代码变更、名称变更最有效。当事件行填写了 `new_symbol` 时，表示本数据集将该新代码视为可继续查询历史的后继 ticker。例如 `FB -> META` 表示在本数据集中可以用 `META` 取得该公司的完整历史。

`index_deletion` 表示该历史成分股被从指数除名且其旧 ticker 已不再可查询（在本数据集中没有直接后继代码）。此时 `new_symbol` 与 `new_name` 留空，`event_date` 统一记录该代码在所属区域各指数中的**最后一次指数剔除日**（`max(opt_out)`），常规调出但仍在正常交易的股票不写入 `event/*.csv`（`symbol_status()` 会返回 `reason="historical_only"`）。例如，`ABMD` 作为历史标普 500 成分依然有效，但因被 Johnson & Johnson 收购后不再单独交易，在事件表中标记为 `index_deletion`（`reason="deleted"`）。

变更事件不局限于单一指数——某家公司的代码或名称变更会同时影响包含该公司的所有指数。`ic.events("sp500")` 会筛选出与标普 500 历史相关联的全部事件（包括如 `WLP -> ANTM -> ELV` 这样的多跳改名链）。

`is_member()` 与 `constituents_at()` 采用严格匹配——不会自动解析旧代码。可使用 `ic.events("sp500")`、`ic.resolve_symbol()` 或 `ic.symbol_status()`（按时间顺序追踪多跳改名链并通过 `resolved_is_current` 区分后继代码是否仍在当前成分中）判断旧代码是否映射到仍可用的后继 ticker，还是已记录为 `index_deletion`（`reason="deleted"`）。

## 使用场景

- 查询主要股指的当前成分股名单
- 还原任意时点的指数成分，用于量化回测
- 在训练量化模型时规避幸存者偏差
- 为后续扩展更多指数成分数据提供统一结构
