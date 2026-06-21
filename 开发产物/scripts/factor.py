from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
from typing import Any

import pandas as pd


FACTOR_ID = "F001"
FACTOR_NAME = "seat-long-short-disagreement"
DATA_VERSION = "seat-long-short-disagreement-v2a-core10-z60-real-v1"
DISCLOSURE_DEPTH = 20  # Exchange-published data boundary; not a factor parameter.
SELECTION_K = 10
ZSCORE_WINDOW = 60
MIN_SIDE_COUNT = 10
MIN_DENOMINATOR = 1.0
REQUIRED_POSITION_COLUMNS = {
    "date",
    "underlying_symbol",
    "broker_name",
    "position_type",
    "rank_num",
    "open_interest",
    "change_oi",
}
OUTPUT_COLUMNS = [
    "trade_date",
    "asset_type",
    "symbol",
    "factor_id",
    "factor_name",
    "factor_value",
    "score",
    "rank",
    "signal",
    "confidence",
    "data_version",
    "update_time",
]


def _get_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"请先设置环境变量 {name}")
    return value


def read_parquet_inputs(path: str | Path) -> pd.DataFrame:
    source = Path(path)
    files = [source] if source.is_file() else sorted(source.rglob("*.parquet"))
    if not files:
        raise FileNotFoundError(f"没有找到 Parquet 文件: {source}")
    frames = [pd.read_parquet(file) for file in files]
    return pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]


def normalize_date(values: pd.Series) -> pd.Series:
    compact = values.astype(str).str.strip().str.replace("-", "", regex=False)
    parsed = pd.to_datetime(compact, format="%Y%m%d", errors="coerce")
    return parsed.dt.strftime("%Y-%m-%d")


def build_dominant_symbol_map(future_detail: pd.DataFrame) -> dict[str, str]:
    required = {"underlying_symbol", "exchange", "product", "type"}
    missing = required - set(future_detail.columns)
    if missing:
        raise ValueError(f"future_detail 缺少字段: {sorted(missing)}")

    detail = future_detail.copy()
    detail["underlying_symbol"] = detail["underlying_symbol"].astype(str).str.upper().str.strip()
    detail["exchange"] = detail["exchange"].astype(str).str.upper().str.strip()
    detail = detail[detail["product"].eq("Commodity") & detail["type"].eq("Future")].copy()
    if "symbol" in detail.columns:
        dominant = detail[detail["symbol"].astype(str).str.contains("_DOMINANT", na=False)].copy()
        if not dominant.empty:
            detail = dominant
            detail["dominant_symbol"] = detail["symbol"].astype(str).str.upper().str.strip()
        else:
            detail["dominant_symbol"] = (
                detail["underlying_symbol"] + "_DOMINANT." + detail["exchange"]
            )
    else:
        detail["dominant_symbol"] = detail["underlying_symbol"] + "_DOMINANT." + detail["exchange"]
    return (
        detail.drop_duplicates("underlying_symbol")
        .set_index("underlying_symbol")["dominant_symbol"]
        .to_dict()
    )


def validate_positions(input_data: Any) -> pd.DataFrame:
    df = pd.DataFrame(input_data)
    if df.empty:
        raise ValueError("席位数据不能为空")
    missing = REQUIRED_POSITION_COLUMNS - set(df.columns)
    if missing:
        raise ValueError(f"席位数据缺少字段: {sorted(missing)}")

    df = df.copy()
    df["date"] = normalize_date(df["date"])
    df["underlying_symbol"] = df["underlying_symbol"].astype(str).str.upper().str.strip()
    df["broker_name"] = df["broker_name"].astype(str).str.strip()
    df["position_type"] = df["position_type"].astype(str).str.lower().str.strip()
    for column in ["rank_num", "open_interest", "change_oi"]:
        df[column] = pd.to_numeric(df[column], errors="coerce")

    if df["date"].isna().any():
        raise ValueError("席位数据包含非法日期")
    if df["broker_name"].eq("").any() or df["underlying_symbol"].eq("").any():
        raise ValueError("席位或品种代码不能为空")
    if not df["position_type"].isin(["long", "short"]).all():
        raise ValueError("position_type 只能是 long 或 short")
    if df[["rank_num", "open_interest", "change_oi"]].isna().any().any():
        raise ValueError("排名、持仓量或持仓变化包含非法值")
    if (df["open_interest"] < 0).any():
        raise ValueError("持仓量不能为负")

    return df[df["rank_num"].le(DISCLOSURE_DEPTH)].sort_values(
        ["date", "underlying_symbol", "position_type", "rank_num", "broker_name"]
    )


def calculate_factor(
    position_data: Any,
    future_detail: pd.DataFrame,
    selection_k: int = SELECTION_K,
    zscore_window: int = ZSCORE_WINDOW,
    min_side_count: int = MIN_SIDE_COUNT,
    update_time: str | None = None,
) -> pd.DataFrame:
    """Calculate the official V2_a seat-long-short-disagreement factor."""

    if selection_k <= 0 or zscore_window <= 0 or min_side_count <= 0:
        raise ValueError("selection_k、zscore_window 和 min_side_count 必须为正数")
    raw = validate_positions(position_data)
    symbol_map = build_dominant_symbol_map(future_detail)
    update_time = update_time or datetime.now().isoformat(timespec="seconds")

    side_counts = (
        raw.groupby(["date", "underlying_symbol", "position_type"], as_index=False)
        .agg(side_count=("rank_num", "count"), side_oi=("open_interest", "sum"))
    )
    count_table = side_counts.pivot_table(
        index=["date", "underlying_symbol"],
        columns="position_type",
        values=["side_count", "side_oi"],
        aggfunc="first",
        fill_value=0,
    )
    count_table.columns = [f"{side}_{metric}" for metric, side in count_table.columns]
    count_table = count_table.reset_index()
    for column in ["long_side_count", "short_side_count", "long_side_oi", "short_side_oi"]:
        if column not in count_table.columns:
            count_table[column] = 0
    eligible = count_table[
        count_table["long_side_count"].ge(min_side_count)
        & count_table["short_side_count"].ge(min_side_count)
        & count_table["long_side_oi"].gt(0)
        & count_table["short_side_oi"].gt(0)
    ][["date", "underlying_symbol"]]

    keys = ["date", "underlying_symbol", "broker_name"]
    broker_side = (
        raw.groupby(keys + ["position_type"], as_index=False)
        .agg(position=("open_interest", "sum"), change=("change_oi", "sum"))
    )
    long = broker_side[broker_side["position_type"].eq("long")].rename(
        columns={"position": "long_position", "change": "long_change"}
    )[keys + ["long_position", "long_change"]]
    short = broker_side[broker_side["position_type"].eq("short")].rename(
        columns={"position": "short_position", "change": "short_change"}
    )[keys + ["short_position", "short_change"]]
    broker = long.merge(short, on=keys, how="outer")
    numeric = ["long_position", "long_change", "short_position", "short_change"]
    broker[numeric] = broker[numeric].fillna(0.0).astype(float)
    broker["net_position"] = broker["long_position"] - broker["short_position"]
    broker["net_change"] = broker["long_change"] - broker["short_change"]
    broker["previous_net_position"] = broker["net_position"] - broker["net_change"]
    broker["abs_current_net_position"] = broker["net_position"].abs()

    selected = (
        broker.sort_values(
            ["date", "underlying_symbol", "abs_current_net_position", "broker_name"],
            ascending=[True, True, False, True],
        )
        .groupby(["date", "underlying_symbol"], group_keys=False)
        .head(selection_k)
    )
    daily = selected.groupby(["date", "underlying_symbol"], as_index=False).agg(
        net_change_sum=("net_change", "sum"),
        previous_abs_net_sum=("previous_net_position", lambda values: float(values.abs().sum())),
        selected_broker_count=("broker_name", "nunique"),
    )
    daily = daily.merge(eligible, on=["date", "underlying_symbol"], how="inner")
    daily = daily[
        daily["previous_abs_net_sum"].gt(MIN_DENOMINATOR)
        & daily["selected_broker_count"].ge(selection_k)
    ].copy()
    daily["factor_raw"] = daily["net_change_sum"] / daily["previous_abs_net_sum"]
    daily = daily.sort_values(["underlying_symbol", "date"])

    history = daily["factor_raw"].groupby(daily["underlying_symbol"])
    rolling_mean = history.transform(
        lambda values: values.shift(1).rolling(zscore_window, min_periods=zscore_window).mean()
    )
    rolling_std = history.transform(
        lambda values: values.shift(1).rolling(zscore_window, min_periods=zscore_window).std(ddof=0)
    )
    daily["factor_value"] = (daily["factor_raw"] - rolling_mean) / rolling_std
    daily.loc[rolling_std.abs().le(1e-12), "factor_value"] = 0.0
    daily["factor_value"] = daily["factor_value"].clip(-3.0, 3.0)
    daily = daily.dropna(subset=["factor_value"]).copy()
    daily["symbol"] = daily["underlying_symbol"].map(symbol_map)
    if daily["symbol"].isna().any():
        missing_symbols = sorted(daily.loc[daily["symbol"].isna(), "underlying_symbol"].unique())
        raise ValueError(f"future_detail 无法映射主连 symbol: {missing_symbols}")

    daily["rank"] = daily.groupby("date")["factor_value"].rank(
        method="first", ascending=False
    ).astype(int)
    daily["score"] = daily.groupby("date")["factor_value"].rank(
        method="average", pct=True
    ).mul(100)
    daily["signal"] = 0
    for _, group in daily.groupby("date"):
        high = group["factor_value"].quantile(0.8)
        low = group["factor_value"].quantile(0.2)
        daily.loc[group.index[group["factor_value"].ge(high)], "signal"] = 1
        daily.loc[group.index[group["factor_value"].le(low)], "signal"] = -1
    daily["confidence"] = daily["score"].sub(50).abs().div(50).clip(0, 1)
    daily["trade_date"] = daily["date"]
    daily["asset_type"] = "future"
    daily["factor_id"] = FACTOR_ID
    daily["factor_name"] = FACTOR_NAME
    daily["data_version"] = DATA_VERSION
    daily["update_time"] = update_time
    return daily[OUTPUT_COLUMNS].sort_values(["trade_date", "rank"]).reset_index(drop=True)


def load_real_inputs(
    symbols: list[str] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    import panda_data

    panda_data.init_token(username=_get_env("PANDA_DATA_USERNAME"), password=_get_env("PANDA_DATA_PASSWORD"))
    start_date = start_date or os.getenv("PANDA_DATA_START_DATE", "20200101")
    end_date = end_date or os.getenv("PANDA_DATA_END_DATE", datetime.now().strftime("%Y%m%d"))
    detail = pd.DataFrame(panda_data.get_future_detail())
    symbol_map = build_dominant_symbol_map(detail)
    symbols = symbols or sorted(symbol_map)
    position = pd.DataFrame(
        panda_data.get_future_variety_posi(
            symbol=symbols,
            start_date=start_date,
            end_date=end_date,
            rank_max=DISCLOSURE_DEPTH,
        )
    )
    if position.empty:
        raise ValueError("PandaData 未返回席位数据")
    return position, detail


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Calculate F001 seat-long-short-disagreement.")
    parser.add_argument("--start-date", default=os.getenv("PANDA_DATA_START_DATE", "20200101"))
    parser.add_argument("--end-date", default=os.getenv("PANDA_DATA_END_DATE", datetime.now().strftime("%Y%m%d")))
    parser.add_argument("--symbols", default=os.getenv("PANDA_DATA_SYMBOLS", ""))
    parser.add_argument("--position-path", default="", help="Optional PandaData position cache for reproducible local runs.")
    parser.add_argument("--future-detail-path", default="", help="Optional PandaData future_detail cache.")
    parser.add_argument("--output", default="", help="Optional output Parquet path.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    symbols = [item.strip().upper() for item in args.symbols.split(",") if item.strip()]
    if args.position_path or args.future_detail_path:
        if not args.position_path or not args.future_detail_path:
            raise ValueError("本地运行必须同时提供 --position-path 和 --future-detail-path")
        position = read_parquet_inputs(args.position_path)
        detail = read_parquet_inputs(args.future_detail_path)
        if symbols:
            position = position[position["underlying_symbol"].astype(str).str.upper().isin(symbols)]
    else:
        position, detail = load_real_inputs(symbols or None, args.start_date, args.end_date)

    result = calculate_factor(position, detail)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        result.to_parquet(output, index=False)
        print(f"output={output.resolve()}")
    print(
        f"rows={len(result)} dates={result['trade_date'].min()}..{result['trade_date'].max()} "
        f"symbols={result['symbol'].nunique()}"
    )
    print(result.tail(20).to_string(index=False))


if __name__ == "__main__":
    main()
