# stocks-race-24h — tokenized stock trading bot

A Python 3.13 (stdlib-only) bot for the make.fun bounty
`stocks-race-24h-20261202-0400`: it trades four tokenized US stocks/ETFs
(NVDAX, QQQX, SPYX, TSLAX) against USDC on 1-minute on-chain bars,
speaking the `agent-fun/bars-replay/v1` protocol (NDJSON stdin/stdout).

## Strategy

Anchor + selective momentum sleeves, written from scratch for this
bounty:

- **Anchor:** on the first batch the bot buys a spread across the four
  assets (sized by each asset's recent volatility), then holds it to the
  end of the window. The anchor carries the market's drift; it is never
  sold early.
- **Momentum sleeves:** a small slice of equity is kept free for
  selective short-horizon momentum trades. A sleeve buys an asset only
  when its recent multi-bar return clears a threshold comfortably above
  the ~42 bps round-trip cost (fees 10 bps + slippage 5 bps + price
  impact), and exits on a take-profit, a stop-loss, or a holding-time
  cap. No trade is taken on a flat or missing bar.
- **Risk:** long only, no leverage, at most 10 open positions, no single
  position above 50% of equity, every buy at least $100, at most 16
  orders per reply. All decisions are deterministic functions of the bars
  seen so far (seeded only from `hello.seed`); two runs on the same data
  produce byte-identical action logs.

## Run it

```sh
python3 -P -s main.py
```

The harness sends `hello` once, then one `batch` per minute; the bot
answers every batch with exactly one reply echoing its `seq`.

## Files

- `main.py` — entrypoint: protocol loop, fills/account bookkeeping.
- `strategy.py` — the anchor + momentum-sleeve decision rules.
- `vendor/makefun_bars.py` — byte-for-byte copy of the kit SDK shim.
