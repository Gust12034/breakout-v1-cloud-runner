# Breakout V1 Dynamic — internal paper simulation

This repository deploys the encrypted Breakout V1 runtime through GitHub Actions and uses Google Apps Script + Google Sheets for state, trade records and Telegram notifications.

**The active Bot does not connect to Bitget, use a Demo account, or submit exchange orders.** It reads public Binance Spot OHLCV candles, evaluates the existing 4H strategy, and stores simulated positions in its own persistent paper ledger.

Read DEPLOYMENT_FA.md for the short setup guide.

## Paper execution model

- Signals are evaluated only on completed 4-hour candles.
- A simulated entry is filled at the next 4H candle open with configurable adverse slippage.
- Stops and targets are evaluated against completed 4H OHLC data. If a bar touches both stop and target, the stop is assumed first.
- Commission and slippage are model assumptions. They are not exchange fills or guarantees of real execution.
- Paper balance, realized/unrealized PnL, fees, open positions and closed trades are persisted through Apps Script in Google Sheets.
- The scheduler dispatches one Bot run per 4H slot. It does not run a 5-minute market-price or position-polling loop.

No Bitget API key, Demo credential or live-exchange credential is required by the Bot or the optional paper Position Monitor. TRADING_ENABLED and LIVE_TRADING are not part of the active paper execution path.

## Validation

Changes to the paper engine trigger the encrypted-runtime rebuild workflow. It verifies the current bundle checksum, injects the paper engine into the encrypted runtime, checks the encryption round-trip, performs three static safety scans, and runs the full offline test suite before committing the new encrypted payload and checksum.

The public repository contains deployment code and the encrypted runtime bundle. Decrypted runtime files exist only in the temporary GitHub Actions workspace.
