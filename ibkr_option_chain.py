#!/usr/bin/env python3
"""
IBKR Option Chain Puller using ib_insync

Pulls option chain data for stocks and ETFs with focus on LEAP selection using delta bands.
Supports paper and live trading environments via TWS or IB Gateway.

Usage:
    python ibkr_option_chain.py --ticker AAPL --env paper
    python ibkr_option_chain.py --ticker MSFT --env live --expiry 20270117
    python ibkr_option_chain.py --ticker QQQ --delta-min 0.60 --delta-max 0.70 --export qqq_leaps.csv
"""

import argparse
import csv
import sys
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd
from ib_insync import IB, Option, Stock, util
from tabulate import tabulate


# Port configuration
PORTS = {
    "paper": 7497,
    "live": 7496,
}

HOST = "127.0.0.1"


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Pull option chain data from IBKR using ib_insync (stocks and ETFs)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python ibkr_option_chain.py --ticker AAPL --env paper
  python ibkr_option_chain.py --ticker MSFT --env live --expiry 20270117
  python ibkr_option_chain.py --ticker QQQ --delta-min 0.60 --delta-max 0.70 --export qqq_leaps.csv
        """,
    )

    parser.add_argument(
        "--ticker",
        type=str,
        required=True,
        help="Stock or ETF ticker symbol (e.g., AAPL, MSFT, NVDA, QQQ, SPY)",
    )
    parser.add_argument(
        "--env",
        type=str,
        choices=["paper", "live"],
        default="paper",
        help="Trading environment: paper (port 7497) or live (port 7496). Default: paper",
    )
    parser.add_argument(
        "--client-id",
        type=int,
        default=1,
        help="Client ID for IBKR connection. Default: 1",
    )
    parser.add_argument(
        "--expiry",
        type=str,
        default=None,
        help="Specific expiry date (YYYYMMDD). If not provided, nearest LEAP (>=365 days) is selected.",
    )
    parser.add_argument(
        "--right",
        type=str,
        choices=["C", "P"],
        default="C",
        help="Option right: C (call) or P (put). Default: C",
    )
    parser.add_argument(
        "--strike-band-pct",
        type=float,
        default=15.0,
        help="Strike filter band as percent of underlying spot (default: 15)",
    )
    parser.add_argument(
        "--delta-min",
        type=float,
        default=0.60,
        help="Minimum delta filter (default: 0.60)",
    )
    parser.add_argument(
        "--delta-max",
        type=float,
        default=0.70,
        help="Maximum delta filter (default: 0.70)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of strikes to query (for speed). Default: no limit",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Timeout in seconds for market data requests. Default: 10",
    )
    parser.add_argument(
        "--export",
        type=str,
        default=None,
        help="Export results to CSV file at this path",
    )

    return parser.parse_args()


def connect_to_ibkr(env: str, client_id: int) -> Optional[IB]:
    """
    Connect to TWS or IB Gateway.

    Args:
        env: 'paper' or 'live'
        client_id: Client ID for connection

    Returns:
        Connected IB instance or None on failure
    """
    port = PORTS[env]
    ib = IB()

    try:
        ib.connect(HOST, port, clientId=client_id, readonly=True)
        print(f"Connected to IBKR ({env}) on {HOST}:{port}")
        return ib
    except ConnectionRefusedError:
        print(f"ERROR: Cannot connect to TWS/Gateway at {HOST}:{port}")
        print(f"Ensure TWS or IB Gateway is running with API enabled on port {port}")
        return None
    except Exception as e:
        print(f"ERROR: Connection failed: {e}")
        return None


def resolve_underlying(ib: IB, ticker: str) -> tuple[Optional[Stock], Optional[float]]:
    """
    Resolve the underlying stock contract and get spot price.

    Args:
        ib: Connected IB instance
        ticker: Stock ticker symbol

    Returns:
        Tuple of (qualified Stock contract, spot price) or (None, None) on failure
    """
    underlying = Stock(ticker, "SMART", "USD")

    try:
        qualified = ib.qualifyContracts(underlying)
        if not qualified:
            print(f"ERROR: Could not qualify underlying contract for {ticker}")
            return None, None

        underlying = qualified[0]
        print(f"Resolved underlying: {ticker} (conId: {underlying.conId})")

        # Request market data for spot price
        ib.reqMktData(underlying, "", False, False)
        ib.sleep(2)  # Wait for data

        ticker_data = ib.ticker(underlying)

        # Try different price sources
        spot = None
        if ticker_data.marketPrice() and ticker_data.marketPrice() > 0:
            spot = ticker_data.marketPrice()
        elif ticker_data.last and ticker_data.last > 0:
            spot = ticker_data.last
        elif ticker_data.close and ticker_data.close > 0:
            spot = ticker_data.close
            print("WARNING: Using previous close price (live market data may require subscription)")

        if spot is None or spot <= 0:
            print("ERROR: Could not get underlying spot price")
            print("This may indicate missing market data subscription")
            return underlying, None

        print(f"Underlying spot price: ${spot:.2f}")
        ib.cancelMktData(underlying)
        return underlying, spot

    except Exception as e:
        print(f"ERROR: Failed to resolve underlying: {e}")
        return None, None


def get_option_chain_params(ib: IB, ticker: str, underlying: Stock) -> Optional[dict]:
    """
    Get option chain parameters (expirations, strikes, exchanges).

    Args:
        ib: Connected IB instance
        ticker: Stock ticker symbol
        underlying: Qualified underlying stock contract

    Returns:
        Chain parameters dict or None on failure
    """
    try:
        chains = ib.reqSecDefOptParams(
            underlyingSymbol=ticker,
            futFopExchange="",
            underlyingSecType="STK",
            underlyingConId=underlying.conId,
        )

        if not chains:
            print(f"ERROR: No option chain returned for {ticker}")
            return None

        # Prefer SMART exchange
        smart_chain = next((c for c in chains if c.exchange == "SMART"), None)

        if smart_chain:
            chain = smart_chain
        else:
            # Fallback to chain with most strikes
            chain = max(chains, key=lambda c: len(c.strikes))
            print(f"WARNING: SMART exchange not found, using {chain.exchange}")

        print(f"Option chain exchange: {chain.exchange}")
        print(f"Available expirations: {len(chain.expirations)}")
        print(f"Available strikes: {len(chain.strikes)}")

        return {
            "exchange": chain.exchange,
            "expirations": sorted(chain.expirations),
            "strikes": sorted(chain.strikes),
            "tradingClass": chain.tradingClass,
        }

    except Exception as e:
        print(f"ERROR: Failed to get option chain params: {e}")
        return None


def select_expiry(chain_params: dict, expiry_arg: Optional[str]) -> Optional[str]:
    """
    Select expiration date.

    Args:
        chain_params: Option chain parameters
        expiry_arg: User-specified expiry (YYYYMMDD) or None for auto LEAP selection

    Returns:
        Selected expiry string (YYYYMMDD) or None
    """
    expirations = chain_params["expirations"]
    today = datetime.now().date()

    if expiry_arg:
        # Validate user-specified expiry
        if expiry_arg in expirations:
            try:
                exp_date = datetime.strptime(expiry_arg, "%Y%m%d").date()
                days_out = (exp_date - today).days
                print(f"Using specified expiry: {expiry_arg} ({days_out} days out)")
                return expiry_arg
            except ValueError:
                print(f"ERROR: Invalid expiry format: {expiry_arg}")
                return None
        else:
            print(f"ERROR: Expiry {expiry_arg} not available")
            print(f"Available expirations: {', '.join(expirations[:10])}...")
            return None

    # Auto-select nearest LEAP (>= 365 days)
    leap_threshold = today + timedelta(days=365)

    for exp in expirations:
        try:
            exp_date = datetime.strptime(exp, "%Y%m%d").date()
            if exp_date >= leap_threshold:
                days_out = (exp_date - today).days
                print(f"Selected LEAP expiry: {exp} ({days_out} days out)")
                return exp
        except ValueError:
            continue

    print("ERROR: No expiration found >= 365 days out")
    print("Available expirations:")
    for exp in expirations[:15]:
        try:
            exp_date = datetime.strptime(exp, "%Y%m%d").date()
            days_out = (exp_date - today).days
            print(f"  {exp} ({days_out} days)")
        except ValueError:
            print(f"  {exp}")
    return None


def build_option_contracts(
    ticker: str,
    expiry: str,
    right: str,
    strikes: list[float],
    spot: float,
    strike_band_pct: float,
    limit: Optional[int],
    trading_class: str,
) -> list[Option]:
    """
    Build option contracts for the filtered strike range.

    Args:
        ticker: Stock ticker symbol
        expiry: Expiration date (YYYYMMDD)
        right: Option right (C or P)
        strikes: Available strikes
        spot: Underlying spot price
        strike_band_pct: Strike filter band as percent
        limit: Maximum strikes to include
        trading_class: Trading class for the option

    Returns:
        List of Option contracts
    """
    # Filter strikes within band
    band = spot * (strike_band_pct / 100)
    min_strike = spot - band
    max_strike = spot + band

    filtered_strikes = [s for s in strikes if min_strike <= s <= max_strike]
    filtered_strikes = sorted(filtered_strikes)

    print(f"Strikes within {strike_band_pct}% band ({min_strike:.2f} - {max_strike:.2f}): {len(filtered_strikes)}")

    # Apply limit if specified
    if limit and len(filtered_strikes) > limit:
        # Center around ATM
        atm_idx = min(range(len(filtered_strikes)), key=lambda i: abs(filtered_strikes[i] - spot))
        half = limit // 2
        start = max(0, atm_idx - half)
        end = min(len(filtered_strikes), start + limit)
        if end - start < limit:
            start = max(0, end - limit)
        filtered_strikes = filtered_strikes[start:end]
        print(f"Limited to {len(filtered_strikes)} strikes around ATM")

    options = []
    for strike in filtered_strikes:
        opt = Option(ticker, expiry, strike, right, "SMART", tradingClass=trading_class)
        options.append(opt)

    return options


def qualify_contracts(ib: IB, options: list[Option]) -> tuple[list[Option], int]:
    """
    Qualify option contracts with IBKR.

    Args:
        ib: Connected IB instance
        options: List of option contracts to qualify

    Returns:
        Tuple of (qualified contracts, failed count)
    """
    if not options:
        return [], 0

    print(f"Qualifying {len(options)} option contracts...")

    qualified = []
    failed = 0

    # Qualify in batches to avoid overwhelming
    batch_size = 50
    for i in range(0, len(options), batch_size):
        batch = options[i : i + batch_size]
        try:
            result = ib.qualifyContracts(*batch)
            for opt in result:
                if opt.conId:
                    qualified.append(opt)
                else:
                    failed += 1
        except Exception as e:
            print(f"WARNING: Batch qualification error: {e}")
            failed += len(batch)

    print(f"Qualified: {len(qualified)}, Failed: {failed}")
    return qualified, failed


def pull_market_data(
    ib: IB, options: list[Option], timeout: float
) -> list[dict]:
    """
    Pull market data and greeks for option contracts.

    Args:
        ib: Connected IB instance
        options: Qualified option contracts
        timeout: Timeout in seconds

    Returns:
        List of market data dicts
    """
    if not options:
        return []

    print(f"Requesting market data for {len(options)} contracts...")

    # Request market data for all contracts
    tickers = {}
    for opt in options:
        try:
            ticker = ib.reqMktData(opt, "106", False, False)  # 106 = implied vol
            tickers[opt.conId] = (opt, ticker)
        except Exception as e:
            print(f"WARNING: Failed to request data for {opt.strike}: {e}")

    # Wait for data
    ib.sleep(timeout)

    results = []
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for con_id, (opt, ticker) in tickers.items():
        row = {
            "ticker": opt.symbol,
            "expiry": opt.lastTradeDateOrContractMonth,
            "right": opt.right,
            "strike": opt.strike,
            "bid": None,
            "ask": None,
            "last": None,
            "mid": None,
            "spread": None,
            "spread_pct": None,
            "delta": None,
            "iv": None,
            "greeks_missing": True,
            "underlying_price": None,
            "timestamp_local": timestamp,
        }

        # Extract prices
        if ticker.bid and ticker.bid > 0:
            row["bid"] = ticker.bid
        if ticker.ask and ticker.ask > 0:
            row["ask"] = ticker.ask
        if ticker.last and ticker.last > 0:
            row["last"] = ticker.last

        # Compute mid and spread
        if row["bid"] and row["ask"]:
            row["mid"] = (row["bid"] + row["ask"]) / 2
            row["spread"] = row["ask"] - row["bid"]
            if row["mid"] > 0:
                row["spread_pct"] = row["spread"] / row["mid"]

        # Extract greeks
        if ticker.modelGreeks:
            row["greeks_missing"] = False
            if ticker.modelGreeks.delta is not None:
                row["delta"] = abs(ticker.modelGreeks.delta)  # Absolute delta for comparison
            if ticker.modelGreeks.impliedVol is not None:
                row["iv"] = ticker.modelGreeks.impliedVol

        results.append(row)

        # Cancel market data
        try:
            ib.cancelMktData(opt)
        except Exception:
            pass

    print(f"Received data for {len(results)} contracts")
    return results


def filter_and_rank(
    data: list[dict],
    spot: float,
    delta_min: float,
    delta_max: float,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Filter and rank option data by delta band.

    Args:
        data: Market data results
        spot: Underlying spot price
        delta_min: Minimum delta filter
        delta_max: Maximum delta filter

    Returns:
        Tuple of (all data DataFrame, filtered/ranked DataFrame)
    """
    if not data:
        return pd.DataFrame(), pd.DataFrame()

    df = pd.DataFrame(data)

    # Add underlying price
    df["underlying_price"] = spot

    # Filter by delta band
    filtered = df[
        (df["delta"].notna())
        & (df["delta"] >= delta_min)
        & (df["delta"] <= delta_max)
    ].copy()

    # Sort by closeness to target delta mid, then by spread
    target_delta = (delta_min + delta_max) / 2
    filtered["delta_diff"] = (filtered["delta"] - target_delta).abs()
    filtered = filtered.sort_values(["delta_diff", "spread_pct"], ascending=[True, True])
    filtered = filtered.drop(columns=["delta_diff"])

    return df, filtered


def print_results(
    df_all: pd.DataFrame,
    df_filtered: pd.DataFrame,
    failed_qualification: int,
    delta_min: float,
    delta_max: float,
):
    """Print results table and summary."""
    print("\n" + "=" * 80)
    print("RESULTS")
    print("=" * 80)

    if df_filtered.empty:
        print(f"\nNo options found matching delta band {delta_min:.2f} - {delta_max:.2f}")
        if not df_all.empty:
            print("\nAll scanned options (sample):")
            display_cols = ["strike", "bid", "ask", "mid", "delta", "iv", "greeks_missing"]
            print(tabulate(df_all[display_cols].head(10), headers="keys", tablefmt="simple", floatfmt=".4f"))
        return

    # Display top 5 candidates
    print(f"\nTop 5 candidates (delta {delta_min:.2f} - {delta_max:.2f}):")
    display_cols = [
        "ticker", "expiry", "right", "strike", "bid", "ask", "mid",
        "spread", "spread_pct", "delta", "iv"
    ]
    top5 = df_filtered.head(5)
    print(tabulate(top5[display_cols], headers="keys", tablefmt="simple", floatfmt=".4f"))

    # Warn about wide spreads
    wide_spread_mask = top5["spread_pct"].notna() & (top5["spread_pct"] > 0.02)
    if wide_spread_mask.any():
        print("\n⚠️  WARNING: Some top candidates have spread > 2%:")
        for _, row in top5[wide_spread_mask].iterrows():
            print(f"   Strike {row['strike']}: spread {row['spread_pct']:.2%}")

    # Summary
    print("\n" + "-" * 40)
    print("SUMMARY")
    print("-" * 40)
    print(f"Contracts scanned:         {len(df_all)}")
    print(f"Qualified count:           {len(df_all)}")
    print(f"Failed qualification:      {failed_qualification}")
    print(f"Rows with missing greeks:  {df_all['greeks_missing'].sum()}")
    print(f"Rows passing filters:      {len(df_filtered)}")

    if not df_filtered.empty:
        print("\nBest 5 strikes:")
        for _, row in top5.iterrows():
            delta_str = f"{row['delta']:.4f}" if pd.notna(row['delta']) else "N/A"
            mid_str = f"${row['mid']:.2f}" if pd.notna(row['mid']) else "N/A"
            spread_str = f"{row['spread_pct']:.2%}" if pd.notna(row['spread_pct']) else "N/A"
            print(f"  Strike {row['strike']:>8.2f} | Delta {delta_str} | Mid {mid_str} | Spread {spread_str}")


def export_csv(df: pd.DataFrame, path: str):
    """Export results to CSV file."""
    try:
        df.to_csv(path, index=False, quoting=csv.QUOTE_NONNUMERIC)
        print(f"\nExported {len(df)} rows to: {path}")
    except Exception as e:
        print(f"ERROR: Failed to export CSV: {e}")


def main():
    """Main entry point."""
    args = parse_args()

    print("=" * 80)
    print("IBKR Option Chain Puller")
    print("=" * 80)
    print(f"Ticker:      {args.ticker}")
    print(f"Environment: {args.env}")
    print(f"Right:       {'Call' if args.right == 'C' else 'Put'}")
    print(f"Delta band:  {args.delta_min:.2f} - {args.delta_max:.2f}")
    print(f"Strike band: +/- {args.strike_band_pct:.1f}%")
    print()

    # Connect to IBKR
    ib = connect_to_ibkr(args.env, args.client_id)
    if not ib:
        sys.exit(1)

    try:
        # Resolve underlying and get spot price
        underlying, spot = resolve_underlying(ib, args.ticker)
        if not underlying or not spot:
            sys.exit(1)

        # Get option chain parameters
        chain_params = get_option_chain_params(ib, args.ticker, underlying)
        if not chain_params:
            sys.exit(1)

        # Select expiry
        expiry = select_expiry(chain_params, args.expiry)
        if not expiry:
            sys.exit(1)

        # Build option contracts
        options = build_option_contracts(
            ticker=args.ticker,
            expiry=expiry,
            right=args.right,
            strikes=chain_params["strikes"],
            spot=spot,
            strike_band_pct=args.strike_band_pct,
            limit=args.limit,
            trading_class=chain_params["tradingClass"],
        )

        if not options:
            print("ERROR: No option contracts to query")
            sys.exit(1)

        # Qualify contracts
        qualified, failed_qual = qualify_contracts(ib, options)
        if not qualified:
            print("ERROR: No contracts qualified successfully")
            sys.exit(1)

        # Pull market data
        data = pull_market_data(ib, qualified, args.timeout)
        if not data:
            print("ERROR: No market data received")
            print("This may indicate missing market data subscription for options")
            sys.exit(1)

        # Filter and rank
        df_all, df_filtered = filter_and_rank(
            data, spot, args.delta_min, args.delta_max
        )

        # Print results
        print_results(df_all, df_filtered, failed_qual, args.delta_min, args.delta_max)

        # Export if requested
        if args.export:
            export_csv(df_all, args.export)

    finally:
        ib.disconnect()
        print("\nDisconnected from IBKR")


if __name__ == "__main__":
    # Suppress ib_insync's internal logging noise
    util.logToConsole(level=40)  # ERROR level only
    main()
