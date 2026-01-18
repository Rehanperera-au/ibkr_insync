# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

IBKR Option Chain Puller - A Python CLI tool that pulls option chain data from Interactive Brokers using the `ib_insync` library. Focused on LEAP selection using delta bands for stocks and ETFs.

## Commands

### Install dependencies
```bash
pip install -r requirements.txt
```

### Run the script
```bash
# Basic usage (paper trading)
python ibkr_option_chain.py --ticker AAPL --env paper

# Live trading with specific expiry
python ibkr_option_chain.py --ticker MSFT --env live --expiry 20270117

# Custom delta band with CSV export
python ibkr_option_chain.py --ticker QQQ --delta-min 0.60 --delta-max 0.70 --export qqq_leaps.csv
```

## Architecture

Single-file CLI application (`ibkr_option_chain.py`) with the following flow:

1. **Connection** (`connect_to_ibkr`): Connects to TWS/IB Gateway on port 7497 (paper) or 7496 (live)
2. **Underlying resolution** (`resolve_underlying`): Qualifies stock contract, fetches spot price
3. **Chain parameters** (`get_option_chain_params`): Retrieves available expirations and strikes (prefers SMART exchange)
4. **Expiry selection** (`select_expiry`): Auto-selects nearest LEAP (>=365 days) or uses user-specified expiry
5. **Contract building** (`build_option_contracts`): Filters strikes within percentage band of spot price
6. **Qualification** (`qualify_contracts`): Validates contracts with IBKR in batches of 50
7. **Market data** (`pull_market_data`): Requests prices and greeks (generic tick 106 for implied vol)
8. **Filtering** (`filter_and_rank`): Filters by delta band, ranks by closeness to target delta midpoint

## Key Implementation Details

- Uses `readonly=True` connection mode
- Delta values are stored as absolute values for comparison
- Spread percentage warnings trigger at >2%
- ib_insync logging suppressed to ERROR level only
