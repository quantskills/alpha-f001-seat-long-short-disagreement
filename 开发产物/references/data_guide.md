# seat-long-short-disagreement 数据源与字段说明

## 数据来源

全部正式输入来自 PandaData SDK：

| 接口 | 频率 | 用途 |
|---|---|---|
| `get_future_variety_posi` | 日频，收盘后 | 品种级多空席位排名、持仓和变化 |
| `get_future_detail` | 基础信息 | 商品期货识别、交易所和后复权主连映射 |
| `get_future_daily_post` | 日频 | 后复权主连行情及未来收益评估 |

不得使用来源不明或手工修改的数据文件。

## 环境变量

```powershell
$env:PANDA_DATA_USERNAME="你的账号"
$env:PANDA_DATA_PASSWORD="你的密码"
```


## 席位字段

| 字段 | 说明 |
|---|---|
| `date` | 交易日期 |
| `underlying_symbol` | 期货品种代码 |
| `broker_name` | 会员席位名称 |
| `position_type` | `long`或`short` |
| `rank_num` | 交易所披露排名 |
| `open_interest` | 当日席位持仓量 |
| `change_oi` | 当日席位持仓变化 |

交易所公布范围是外部可见边界。因子主动设置的是核心席位数`selection_k=10`，不是交易所披露深度。

## 因子清洗规则

- 日期统一为`YYYY-MM-DD`。
- 品种代码转为大写，席位名称去除首尾空格。
- `position_type`只允许`long`和`short`。
- 排名、持仓、持仓变化必须为数值，持仓量不得为负。
- 每侧有效席位少于10个时不输出该日因子。
- 前一日核心席位绝对净敞口之和不高于1时不输出。
- 60个历史有效观测不足时不输出Z-score。
- 最终生产结果只保留有效因子记录。

## 主连与收益口径

生产`symbol`使用后复权主连标识，例如：

```text
A_DOMINANT.DCE
RB_DOMINANT.SHF
```

因子在`t`日收盘后可得，因此回测不允许用`t`日收盘价成交：

```text
entry = close(t+1)
exit = close(t+h+1)
forward_return = exit / entry - 1
```

## 接口限制与缓存

- 全品种多年席位数据量较大，应优先复用SDK原始缓存，避免重复请求。
- 正式运行前应确认账号权限和当日流量额度；若接口限流或返回空数据，脚本必须失败退出，不得用手工数据替代。
- 本地复现参数只接受由PandaData保存的Parquet，不改变字段口径。
- 具体流量额度由PandaData账号权限决定，运行前以平台当日额度为准。

## 数据可得性风险

- 不同交易所披露条件不同，部分品种或日期可能没有席位榜。
- 榜单边界附近席位可能随排名变化进出可观测集合。
- 同一会员席位可能汇总多个客户，因子不能解释为单一机构观点。
- 后复权主连只用于标准化行情和收益评估，不代表可直接交易的具体交割合约。

