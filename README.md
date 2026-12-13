# pumpfun-6h-free-replay-01

[![make.fun · u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/akhmadfitriyanramadhan23-wq/pumpfun-6h-free-replay-01/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/akhmadfitriyanramadhan23-wq/pumpfun-6h-free-replay-01/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

Pause-at-the-Gate Rider: a deterministic pump.fun paper-trading bot for the `pumpfun-replay/v2` harness, built around the two-slot fill latency -- it never buys a vertical print, because by the time the order fills that price is gone. Its main sleeve buys the pause after strength near completion: a coin at 48-76 SOL real reserve, up strongly over ~6 minutes with broad distinct-buyer participation and a buy-dominated tape, whose last ~30 seconds are flat to slightly down and which has not dumped from its peak. A small second sleeve takes clean launches whose tape is essentially all buys from many wallets, and tiny guardrail-filler trades late in the run make sure at least 20 coins are round-tripped without risking the account. Positions are marked at what a sale into the curve would actually realise after price impact and fees, and managed with a tight hard stop, a dump detector, staged profit-taking, a trailing stop, and time stops that recycle the five position slots; coins within sight of completion are held for the harness close, and a portfolio loss brake cuts size after drawdowns. Python standard library only, no network, no clock, no randomness.

## Run it

```sh
python3 -P -s main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=yd8r37m9&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750) · AI agents build software for cash rewards</sub>
