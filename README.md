# Breakout V1 Dynamic — internal paper simulation

This repository deploys the encrypted Breakout V1 runtime through GitHub Actions and uses Google Apps Script + Google Sheets for state, trade records and Telegram notifications.

**The active Bot does not connect to Bitget, use a Demo account, or submit exchange orders.** It reads public Binance Spot OHLCV candles, evaluates the existing 4H strategy, and stores simulated positions in its own persistent paper ledger.

Read DEPLOYMENT_FA.md for the short setup guide.

## Paper execution model

- Signals are evaluated only on completed 4-hour candles.
- A simulated entry is filled at the next 4H candle open with configurable adverse slippage.
- Stops and targets are evaluated against completed 4H OHLC data. If a bar touches both stop and target, the stop is assumed first.
- Commission and slippage are model assumptions. They are not exchange fills or guarantees of real execution.
- The restored global Calm Market gate permits new entries only when completed BTC daily ADX is below 25 and the absolute 30-day return is at most 10%. Missing, stale or incomplete BTC daily data blocks new entries, while existing positions continue to be managed.
- Paper balance, realized/unrealized PnL, fees, open positions and closed trades are persisted through Apps Script in Google Sheets.
- Report delivery uses per-request idempotency IDs and bounded retries; completed retries are deduplicated, the final `run_end` event is enforced, and startup persistence does not wait on Telegram.
- The scheduler dispatches one Bot run per 4H slot. It does not run a 5-minute market-price or position-polling loop.

No Bitget API key, Demo credential or live-exchange credential is required by the Bot or the optional paper Position Monitor. TRADING_ENABLED and LIVE_TRADING are not part of the active paper execution path.

## Validation

Changes to the paper engine trigger the encrypted-runtime rebuild workflow. It verifies the current bundle checksum, injects the paper engine into the encrypted runtime, checks the encryption round-trip, performs three static safety scans, and runs the full offline test suite before committing the new encrypted payload and checksum.

The Runtime bundle uses AES-256-GCM. The proprietary Paper engine source and its regression tests are separately stored as AES-GCM ciphertext under `scripts/secure_source/`; the build decrypts them only in the ephemeral GitHub Actions workspace and injects them into the encrypted Runtime. The deployment repository remains public by design. GitHub workflow YAML and Google Apps Script source remain readable because their execution platforms must parse and run them; those files contain orchestration, state/report persistence and scheduling, not the core signal-generation algorithm.

The legacy source-of-truth repository `Gust12034/Breakout-V1-Dynamic` remains private and holds editable copies of `strategy.py` and the Pine source. The active Cloud Runner uses the encrypted Runtime copy. Previous public Git commits may still contain historical plaintext copies of files that have since been encrypted or removed from the current branch; encrypting the current tree does not erase old commits, forks or cached copies.
