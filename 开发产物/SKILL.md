---
name: alpha-f001-seat-long-short-disagreement
description: 当需要基于商品期货交易所会员持仓排名，计算 seat-long-short-disagreement 截面因子，或验证核心席位净持仓变化率对未来收益的预测能力时使用。支持 PandaData 真实席位数据获取、无未来函数验证、样本外检验与回测评估。
tags: [quant, alpha, commodity-futures, position-ranking, broker-position, cross-sectional]
---

# seat-long-short-disagreement Alpha

## 适用场景

- 计算商品期货席位多空分歧因子。
- 验证席位净持仓变化是否具有截面预测能力。
- 生成可供交易 agent 使用的候选期货信号。

## 因子逻辑

- 因子编号：`F001`
- 因子名称：`seat-long-short-disagreement`
- 适用市场：商品期货日频品种截面。
- 核心假设：方向性净敞口最大的核心席位，其净持仓变化率越偏多，品种后续相对收益可能越强。
- 排序方向：因子值越高越偏多，越低越偏空。

交易所每日公布的持仓排名范围是外部数据可见边界，不是因子参数。因子在可观测席位并集中，按当日净敞口绝对值选择10个核心席位，以减少披露边界附近席位频繁进出造成的噪声。

```text
net_pos(s,t) = long_pos(s,t) - short_pos(s,t)
net_change(s,t) = long_change(s,t) - short_change(s,t)
S(t) = 当日按 abs(net_pos(s,t)) 排序的前10个核心席位
factor_raw(t) = sum(net_change(s,t), s∈S) / sum(abs(net_pos(s,t-1)), s∈S)
factor_value(t) = factor_raw相对截至t-1的60日历史Z-score，并截尾至[-3,3]
```

## 输入数据

因子只使用 PandaData SDK 或其原始缓存，不依赖手工表格。

| 数据 | 接口 | 用途 |
|---|---|---|
| 品种席位持仓 | `get_future_variety_posi` | 因子计算 |
| 期货基础信息 | `get_future_detail` | 商品品种及主连symbol映射 |
| 后复权主连行情 | `get_future_daily_post` | 回测未来收益 |

详细字段、频率、清洗和接口限制见 `references/data_guide.md`。

## 输出结果

| 字段 | 说明 |
|---|---|
| `trade_date` | 因子形成日期 |
| `asset_type` | 固定为 `future` |
| `symbol` | 后复权主连标识，如 `RB_DOMINANT.SHF` |
| `factor_id` | 固定为 `F001` |
| `factor_name` | 固定为 `seat-long-short-disagreement` |
| `factor_value` | 最终因子值 |
| `score` | 当日截面评分，0-100 |
| `rank` | 当日截面排名，1为最高 |
| `signal` | `1`偏多、`0`中性、`-1`偏空 |
| `confidence` | 截面信号强度，0-1 |
| `data_version` | 数据与算法版本 |
| `update_time` | 计算时间 |

## 使用方式

先设置环境变量：

```powershell
$env:PANDA_DATA_USERNAME="你的账号"
$env:PANDA_DATA_PASSWORD="你的密码"
```

在 `开发产物` 目录依次执行：

```powershell
python scripts/factor.py
python scripts/validate.py
python scripts/backtest.py
```

三个脚本均可独立使用 PandaData 运行。为复现已下载的原始数据，也支持通过命令行传入席位、基础信息和行情 Parquet 路径。

## 回测口径

- 因子在`t`日收盘后形成。
- 使用`t+1`日后复权主连收盘价入场，`t+h+1`日收盘价退出。
- 默认 horizon：1、2、3、5、10日。
- 输出 IC、ICIR、Rank IC、Rank ICIR、IR、CR、ARR、MDD、分层收益、换手率、样本外表现和信号样例。
- 结果未计手续费、滑点和保证金，仅用于因子诊断。

## 验收要求

- 不允许未来函数或同日收盘偷价。
- 必须检查训练集与测试集衰减。
- 必须提供跨年份样本外结果。
- 必须输出官方要求的完整回测指标和信号样例。
- 必须使用 PandaData 或项目明确指定的数据源。
- 验证失败不得进入生产。

## 依赖

- Python 3.10+
- pandas
- pyarrow或fastparquet
- requests
- panda-data

