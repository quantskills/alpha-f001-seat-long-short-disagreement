from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
from typing import Any

import pandas as pd

from backtest import load_real_quotes, run_backtest
from factor import (
    FACTOR_ID,
    FACTOR_NAME,
    OUTPUT_COLUMNS,
    calculate_factor,
    load_real_inputs,
    read_parquet_inputs,
)


DELIVERY_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PRODUCTION = DELIVERY_ROOT / "生产产物" / "数据库.parquet"
REQUIRED_PRODUCTION_COLUMNS = {
    "trade_date",
    "asset_type",
    "symbol",
    "factor_id",
    "factor_name",
    "factor_value",
    "score",
    "signal",
    "data_version",
    "update_time",
}


def check_no_future_function(position: pd.DataFrame, detail: pd.DataFrame) -> dict[str, Any]:
    dates = sorted(position["date"].astype(str).str.replace("-", "", regex=False).unique())
    if len(dates) < 80:
        raise AssertionError("未来函数检测至少需要80个交易日")
    cutoff = dates[-2]
    full = calculate_factor(position, detail, update_time="validation-fixed-time")
    truncated_position = position[
        position["date"].astype(str).str.replace("-", "", regex=False).le(cutoff)
    ]
    truncated = calculate_factor(truncated_position, detail, update_time="validation-fixed-time")
    cutoff_date = pd.to_datetime(cutoff, format="%Y%m%d").strftime("%Y-%m-%d")
    left = full[full["trade_date"].eq(cutoff_date)].sort_values("symbol").reset_index(drop=True)
    right = truncated[truncated["trade_date"].eq(cutoff_date)].sort_values("symbol").reset_index(drop=True)
    if left.empty or right.empty:
        raise AssertionError("截断日期没有可比较的有效因子")
    if not left["symbol"].equals(right["symbol"]):
        raise AssertionError("加入未来数据后，历史截面的标的集合发生变化")
    if not left["factor_value"].round(12).equals(right["factor_value"].round(12)):
        raise AssertionError("加入未来数据后，历史因子值发生变化，疑似未来函数")
    return {"status": "PASS", "cutoff_date": cutoff_date, "compared_rows": int(len(left))}


def check_required_fields(result: pd.DataFrame) -> dict[str, Any]:
    missing = set(OUTPUT_COLUMNS) - set(result.columns)
    if missing:
        raise AssertionError(f"因子结果缺少字段: {sorted(missing)}")
    if result.empty:
        raise AssertionError("因子结果为空")
    if result.duplicated(["trade_date", "factor_id", "symbol"]).any():
        raise AssertionError("因子结果主键重复")
    if result[OUTPUT_COLUMNS].isna().any().any():
        raise AssertionError("因子结果必需字段存在空值")
    if not result["score"].between(0, 100).all():
        raise AssertionError("score超出[0,100]")
    if not set(result["signal"]).issubset({-1, 0, 1}):
        raise AssertionError("signal必须为-1、0或1")
    if not result["confidence"].between(0, 1).all():
        raise AssertionError("confidence超出[0,1]")
    if not result["asset_type"].eq("future").all():
        raise AssertionError("asset_type必须为future")
    if not result["factor_id"].eq(FACTOR_ID).all() or not result["factor_name"].eq(FACTOR_NAME).all():
        raise AssertionError("factor_id或factor_name不一致")
    if not result["symbol"].str.contains("_DOMINANT.", regex=False).all():
        raise AssertionError("symbol必须使用后复权主连标识")
    return {
        "status": "PASS",
        "rows": int(len(result)),
        "date_min": str(result["trade_date"].min()),
        "date_max": str(result["trade_date"].max()),
        "symbol_count": int(result["symbol"].nunique()),
    }


def check_overfit_and_out_of_sample(summary: dict[str, Any]) -> dict[str, Any]:
    sample_rows = {row["sample_name"]: row for row in summary["sample_metrics_h1"]}
    if "in_sample" not in sample_rows or "out_of_sample" not in sample_rows:
        raise AssertionError("缺少样本内或样本外结果")
    train = sample_rows["in_sample"]
    test = sample_rows["out_of_sample"]
    if train["样本数"] <= 0 or test["样本数"] <= 0:
        raise AssertionError("样本内或样本外切片为空")
    years = sorted(name for name in sample_rows if name.startswith("year_"))
    if len(years) < 2:
        raise AssertionError("跨年度样本外检查至少需要两个年份")
    return {
        "status": "PASS",
        "split_date": summary["split_date"],
        "in_sample": {
            "Rank IC": train["Rank IC"],
            "Top-Bottom": train["Top-Bottom"],
            "样本数": train["样本数"],
        },
        "out_of_sample": {
            "Rank IC": test["Rank IC"],
            "Top-Bottom": test["Top-Bottom"],
            "样本数": test["样本数"],
        },
        "rank_ic_degradation": float(test["Rank IC"] - train["Rank IC"]),
        "year_slices": years,
        "说明": "该检查如实披露训练/测试衰减，不引入主办方未规定的有效性阈值。",
    }


def check_production(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"生产数据库不存在: {source}")
    data = pd.read_parquet(source)
    missing = REQUIRED_PRODUCTION_COLUMNS - set(data.columns)
    if missing:
        raise AssertionError(f"生产数据库缺少官方字段: {sorted(missing)}")
    if data.empty or data[list(REQUIRED_PRODUCTION_COLUMNS)].isna().any().any():
        raise AssertionError("生产数据库为空或必需字段有空值")
    if data.duplicated(["trade_date", "factor_id", "symbol"]).any():
        raise AssertionError("生产数据库主键重复")
    if not data["symbol"].astype(str).str.contains("_DOMINANT.", regex=False).all():
        raise AssertionError("生产数据库symbol不是后复权主连标识")
    return {
        "status": "PASS",
        "rows": int(len(data)),
        "columns": list(data.columns),
        "date_min": str(data["trade_date"].min()),
        "date_max": str(data["trade_date"].max()),
        "symbol_count": int(data["symbol"].nunique()),
    }


def validation_subset(
    position: pd.DataFrame,
    quotes: pd.DataFrame,
    max_symbols: int = 20,
    max_dates: int = 320,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    counts = position.groupby("underlying_symbol")["date"].nunique().sort_values(ascending=False)
    symbols = counts.head(max_symbols).index.astype(str).tolist()
    subset = position[position["underlying_symbol"].astype(str).isin(symbols)].copy()
    dates = sorted(subset["date"].astype(str).str.replace("-", "", regex=False).unique())[-max_dates:]
    subset = subset[subset["date"].astype(str).str.replace("-", "", regex=False).isin(dates)]
    dominant_prefixes = tuple(f"{symbol}_DOMINANT." for symbol in symbols)
    quote_subset = quotes[quotes.get("dominant_symbol", quotes.get("symbol", "")).astype(str).str.startswith(dominant_prefixes)].copy()
    quote_subset = quote_subset[
        quote_subset["date"].astype(str).str.replace("-", "", regex=False).isin(dates)
    ]
    return subset, quote_subset


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate F001 against official Alpha requirements.")
    parser.add_argument("--start-date", default=os.getenv("PANDA_DATA_START_DATE", "20200101"))
    parser.add_argument("--end-date", default=os.getenv("PANDA_DATA_END_DATE", datetime.now().strftime("%Y%m%d")))
    parser.add_argument("--symbols", default=os.getenv("PANDA_DATA_SYMBOLS", ""))
    parser.add_argument("--position-path", default="")
    parser.add_argument("--future-detail-path", default="")
    parser.add_argument("--quotes-path", default="")
    parser.add_argument("--production", default=str(DEFAULT_PRODUCTION))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    symbols = [item.strip().upper() for item in args.symbols.split(",") if item.strip()]
    local = bool(args.position_path or args.future_detail_path or args.quotes_path)
    if local:
        if not all([args.position_path, args.future_detail_path, args.quotes_path]):
            raise ValueError("本地验证必须同时提供席位、future_detail和行情路径")
        position = read_parquet_inputs(args.position_path)
        detail = read_parquet_inputs(args.future_detail_path)
        quotes = read_parquet_inputs(args.quotes_path)
    else:
        position, detail = load_real_inputs(symbols or None, args.start_date, args.end_date)
        quotes = load_real_quotes(detail, symbols or None, args.start_date, args.end_date)

    position_subset, quotes_subset = validation_subset(position, quotes)
    factor = calculate_factor(position_subset, detail, update_time="validation-fixed-time")
    backtest_summary = run_backtest(position_subset, detail, quotes_subset, horizons=(1,))
    result = {
        "status": "PASS",
        "future_function": check_no_future_function(position_subset, detail),
        "required_fields": check_required_fields(factor),
        "overfit_and_out_of_sample": check_overfit_and_out_of_sample(backtest_summary),
        "production": check_production(args.production),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print("验证通过：无未来函数，字段完整，过拟合衰减已披露，样本外切片可用，生产数据库可读")


if __name__ == "__main__":
    main()
