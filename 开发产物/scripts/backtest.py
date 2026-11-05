from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
from typing import Any

import pandas as pd

from factor import (
    FACTOR_ID,
    FACTOR_NAME,
    _get_env,
    build_dominant_symbol_map,
    calculate_factor,
    load_real_inputs,
    normalize_date,
    read_parquet_inputs,
)


HORIZONS = (1, 2, 3, 5, 10)


def normalize_quotes(quotes: pd.DataFrame) -> pd.DataFrame:
    required = {"date", "close"}
    missing = required - set(quotes.columns)
    if missing:
        raise ValueError(f"行情数据缺少字段: {sorted(missing)}")
    df = quotes.copy()
    if "dominant_id" in df.columns:
        df["symbol"] = df["dominant_id"]
    elif "dominant_symbol" in df.columns:
        df["symbol"] = df["dominant_symbol"]
    elif "symbol" not in df.columns:
        raise ValueError("行情数据必须包含 dominant_symbol 或 symbol")
    df["trade_date"] = normalize_date(df["date"])
    df["symbol"] = df["symbol"].astype(str).str.upper().str.strip()
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df = df[df["symbol"].str.contains("_DOMINANT", na=False)].copy()
    if df[["trade_date", "symbol", "close"]].isna().any().any() or (df["close"] <= 0).any():
        raise ValueError("主连行情日期、symbol 或 close 非法")
    result = df[["trade_date", "symbol", "close"]].drop_duplicates(
        ["trade_date", "symbol"], keep="last"
    )
    return result.sort_values(["symbol", "trade_date"]).reset_index(drop=True)


def load_real_quotes(
    future_detail: pd.DataFrame,
    symbols: list[str] | None,
    start_date: str,
    end_date: str,
) -> pd.DataFrame:
    import panda_data

    panda_data.init_token(username=_get_env("PANDA_DATA_USERNAME"), password=_get_env("PANDA_DATA_PASSWORD"))
    symbol_map = build_dominant_symbol_map(future_detail)
    underlyings = symbols or sorted(symbol_map)
    raw = pd.DataFrame(
        panda_data.get_future_daily_post(underlying_symbol=underlyings, start_date=start_date, end_date=end_date)
    )
    if raw.empty:
        raise ValueError("PandaData 未返回后复权主连行情")
    return normalize_quotes(raw)


def build_forward_panel(
    factor: pd.DataFrame,
    quotes: pd.DataFrame,
    horizons: tuple[int, ...] = HORIZONS,
) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    ordered = quotes.sort_values(["symbol", "trade_date"]).copy()
    groups = ordered.groupby("symbol", sort=False)
    for horizon in horizons:
        frame = ordered[["trade_date", "symbol", "close"]].copy()
        frame["entry_date"] = groups["trade_date"].shift(-1)
        frame["exit_date"] = groups["trade_date"].shift(-(horizon + 1))
        entry_close = groups["close"].shift(-1)
        exit_close = groups["close"].shift(-(horizon + 1))
        frame["forward_return"] = exit_close / entry_close - 1
        frame["horizon"] = horizon
        frames.append(frame.dropna(subset=["entry_date", "exit_date", "forward_return"]))
    returns = pd.concat(frames, ignore_index=True)
    panel = factor.merge(returns, on=["trade_date", "symbol"], how="inner")
    if panel.empty:
        raise ValueError("因子与未来收益合并后为空")
    factor_date = pd.to_datetime(panel["trade_date"])
    entry_date = pd.to_datetime(panel["entry_date"])
    exit_date = pd.to_datetime(panel["exit_date"])
    if not ((factor_date < entry_date) & (entry_date < exit_date)).all():
        raise AssertionError("收益标签没有严格位于因子形成日之后")
    return panel


def pearson_ic(group: pd.DataFrame) -> float:
    return float(group["factor_value"].corr(group["forward_return"]))


def rank_ic(group: pd.DataFrame) -> float:
    return float(group["factor_value"].rank().corr(group["forward_return"].rank()))


def information_ratio(returns: pd.Series, annualization: int) -> float:
    std = returns.std(ddof=0)
    return float(returns.mean() / std * (annualization**0.5)) if len(returns) and std else 0.0


def annualized_return(returns: pd.Series, annualization: int) -> float:
    if returns.empty:
        return 0.0
    wealth = float((1 + returns).prod())
    return float(wealth ** (annualization / len(returns)) - 1) if wealth > 0 else -1.0


def max_drawdown(returns: pd.Series) -> float:
    if returns.empty:
        return 0.0
    curve = (1 + returns).cumprod()
    return float((curve / curve.cummax() - 1).min())


def turnover(panel: pd.DataFrame) -> float:
    selected = panel[panel["signal"].ne(0)].groupby("trade_date")["symbol"].apply(set)
    values: list[float] = []
    previous: set[str] | None = None
    for current in selected:
        if previous is not None:
            union = current | previous
            values.append(1 - len(current & previous) / len(union) if union else 0.0)
        previous = current
    return float(sum(values) / len(values)) if values else 0.0


def summarize_sample(sample: pd.DataFrame, horizon: int, sample_name: str) -> dict[str, Any]:
    daily_ic = sample.groupby("trade_date").apply(pearson_ic).dropna()
    daily_rank_ic = sample.groupby("trade_date").apply(rank_ic).dropna()
    ranked = sample.copy()
    ranked["layer"] = ranked.groupby("trade_date")["factor_value"].transform(
        lambda values: pd.qcut(values.rank(method="first"), 5, labels=[1, 2, 3, 4, 5])
    )
    layer_returns = ranked.groupby("layer", observed=False)["forward_return"].mean().to_dict()
    daily_layers = ranked.groupby(["trade_date", "layer"], observed=False)["forward_return"].mean().unstack()
    spread = (daily_layers.get(5, 0) - daily_layers.get(1, 0)).dropna()
    annualization = max(1, 252 // horizon)
    mdd = max_drawdown(spread)
    arr = annualized_return(spread, annualization)
    calmar = arr / abs(mdd) if mdd else 0.0
    return {
        "sample_name": sample_name,
        "horizon": horizon,
        "IC": float(daily_ic.mean()) if not daily_ic.empty else 0.0,
        "ICIR": float(daily_ic.mean() / daily_ic.std(ddof=0)) if len(daily_ic) > 1 and daily_ic.std(ddof=0) else 0.0,
        "Rank IC": float(daily_rank_ic.mean()) if not daily_rank_ic.empty else 0.0,
        "Rank ICIR": float(daily_rank_ic.mean() / daily_rank_ic.std(ddof=0)) if len(daily_rank_ic) > 1 and daily_rank_ic.std(ddof=0) else 0.0,
        "IR(SHR*)": information_ratio(spread, annualization),
        "CR": calmar,
        "ARR(%)": arr * 100,
        "MDD(%)": mdd * 100,
        "Top-Bottom": float(spread.mean()) if not spread.empty else 0.0,
        "分层收益": {str(int(layer)): float(value) for layer, value in layer_returns.items()},
        "换手率": turnover(sample),
        "样本数": int(len(sample)),
        "日期数": int(sample["trade_date"].nunique()),
    }


def run_backtest(
    position: pd.DataFrame,
    detail: pd.DataFrame,
    quotes: pd.DataFrame,
    horizons: tuple[int, ...] = HORIZONS,
) -> dict[str, Any]:
    factor = calculate_factor(position, detail, update_time="backtest-fixed-time")
    panel = build_forward_panel(factor, normalize_quotes(quotes), horizons)
    dates = sorted(panel["trade_date"].unique())
    split_date = dates[max(0, int(len(dates) * 0.7) - 1)]

    full_metrics = [
        summarize_sample(panel[panel["horizon"].eq(horizon)], horizon, "full_sample")
        for horizon in horizons
    ]
    horizon_one = panel[panel["horizon"].eq(horizons[0])]
    samples = [
        summarize_sample(horizon_one[horizon_one["trade_date"].le(split_date)], horizons[0], "in_sample"),
        summarize_sample(horizon_one[horizon_one["trade_date"].gt(split_date)], horizons[0], "out_of_sample"),
    ]
    for year, group in horizon_one.groupby(horizon_one["trade_date"].str[:4]):
        samples.append(summarize_sample(group, horizons[0], f"year_{year}"))

    latest_date = factor["trade_date"].max()
    examples = factor[factor["trade_date"].eq(latest_date)].sort_values("rank").head(10)
    signal_examples = examples[
        ["trade_date", "symbol", "factor_value", "score", "rank", "signal", "confidence"]
    ].to_dict(orient="records")
    return {
        "factor_id": FACTOR_ID,
        "factor_name": FACTOR_NAME,
        "sample_period": [str(panel["trade_date"].min()), str(panel["trade_date"].max())],
        "split_date": str(split_date),
        "full_sample_metrics": full_metrics,
        "sample_metrics_h1": samples,
        "signal_examples": signal_examples,
        "评估口径": (
            "因子在t日收盘后形成；t+1日后复权主连收盘价入场，t+h+1日收盘价退出。"
            "未计手续费、滑点和保证金，结果仅用于因子诊断。"
        ),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backtest F001 with official required metrics.")
    parser.add_argument("--start-date", default=os.getenv("PANDA_DATA_START_DATE", "20200101"))
    parser.add_argument("--end-date", default=os.getenv("PANDA_DATA_END_DATE", datetime.now().strftime("%Y%m%d")))
    parser.add_argument("--symbols", default=os.getenv("PANDA_DATA_SYMBOLS", ""))
    parser.add_argument("--position-path", default="")
    parser.add_argument("--future-detail-path", default="")
    parser.add_argument("--quotes-path", default="")
    parser.add_argument("--output-json", default="", help="Optional metrics JSON output.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    symbols = [item.strip().upper() for item in args.symbols.split(",") if item.strip()]
    local = bool(args.position_path or args.future_detail_path or args.quotes_path)
    if local:
        if not all([args.position_path, args.future_detail_path, args.quotes_path]):
            raise ValueError("本地回测必须同时提供席位、future_detail和行情路径")
        position = read_parquet_inputs(args.position_path)
        detail = read_parquet_inputs(args.future_detail_path)
        quotes = read_parquet_inputs(args.quotes_path)
        if symbols:
            position = position[position["underlying_symbol"].astype(str).str.upper().isin(symbols)]
    else:
        position, detail = load_real_inputs(symbols or None, args.start_date, args.end_date)
        quotes = load_real_quotes(detail, symbols or None, args.start_date, args.end_date)

    summary = run_backtest(position, detail, quotes)
    if args.output_json:
        output = Path(args.output_json)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"output={output.resolve()}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
