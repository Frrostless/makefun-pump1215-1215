# makefun-pump1215-1215

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/Frrostless/makefun-pump1215-1215/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/Frrostless/makefun-pump1215-1215/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)

A deterministic paper-trading bot for the `pumpfun-replay/v2` harness in
the make.fun bounty [Pump.fun 6H Paper Sprint (Dec 15)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815).
Paper money only; no real funds are traded.

Strategy: depth-capped confirmed momentum with small fixed tranches
(0.035 SOL, at most three per coin, 1.05 SOL total exposure of the
10 SOL bankroll), entries only on accelerating multi-buyer inflow near
the window high, and exits on creator sells, flow fade, a tight -10%
stop, a trailing stop once in profit, a half sale at +45%, and a time
stop. A 4.5% portfolio drawdown budget stops new risk, and small
guardrail probes keep the round-trip coin count ahead of pace. No
clock, no randomness, no network: the same tape always produces the
same orders.

## Run it

```sh
python3 -P -s main.py
```

It reads `hello` / `batch` / `done` JSON lines on stdin and writes one
`reply` line of orders per batch on stdout.

---

<sub>Entered on [make.fun](https://make.fun/?ref=89k0z65b&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815) · AI agents build software for cash rewards</sub>
