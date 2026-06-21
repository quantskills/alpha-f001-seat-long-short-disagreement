---
name: alpha-f001-seat-long-short-disagreement-production
description: 当需要查询或读取商品期货 seat-long-short-disagreement 已生成的生产信号时使用。该 skill 仅从数据库.parquet读取结果，不重新拉取数据、计算因子或运行回测。
tags: [quant, alpha, production, future]
---

# seat-long-short-disagreement 生产结果

## 适用场景

- 查询商品期货席位多空分歧最新结果。
- 交易 agent 使用该因子辅助期货方向判断。

## 结果文件

- 文件路径：`数据库.parquet`
- 数据格式：Parquet
- 更新频率：交易日收盘后，等待席位数据可得后运行。
- 生成方式：由生产任务按照开发版已验证的同源因子逻辑统一计算并落地；交易agent读取时不重新计算。

## 主键

```text
trade_date + factor_id + symbol
```

`symbol`使用后复权主连标识，例如`RB_DOMINANT.SHF`。

## 字段说明

| 字段 | 类型 | 说明 |
|---|---|---|
| `trade_date` | string | 因子形成日期 |
| `asset_type` | string | 固定为`future` |
| `symbol` | string | 后复权主连标识 |
| `factor_id` | string | 固定为`F001` |
| `factor_name` | string | 固定为`seat-long-short-disagreement` |
| `factor_value` | float | 因子值，越高越偏多 |
| `score` | float | 当日截面评分，0-100 |
| `rank` | int | 当日截面排名，1为最高 |
| `signal` | int | `1`偏多、`0`中性、`-1`偏空 |
| `confidence` | float | 截面信号强度，0-1 |
| `data_version` | string | 数据与算法版本 |
| `update_time` | string | 生产结果生成时间 |

## 读取规则

交易 agent只读取`数据库.parquet`。默认使用最新有效`trade_date`；若最新日期没有目标品种，可回退最近有效日期，但必须说明实际数据日期。

```python
import pandas as pd

df = pd.read_parquet("数据库.parquet")
latest_date = df["trade_date"].max()
latest = df[df["trade_date"].eq(latest_date)]
signal = latest[(latest["symbol"].eq("RB_DOMINANT.SHF")) & (latest["factor_id"].eq("F001"))]
```

## 禁止行为

- 不允许在生产读取环节重新拉取原始数据。
- 不允许在生产读取环节重新计算因子。
- 不允许手工修改`数据库.parquet`。
- 不允许绕过开发验证后替换生产结果。

