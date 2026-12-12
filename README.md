# Pump Paper Sprint 20261213 v3

![make.fun](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)
![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/ayangg88/pump-paper-sprint-20261213-v3/reward.svg)

A deterministic paper-trading bot for the pump.fun replay sprint, written in
pure Python (standard library only, slot-based, no clock, randomness, network,
or file access).

Strategy: two entry lanes — a graduation-door lane that buys coins near
completion with strong recent buy flow, and a seasoned dip lane that buys
established coins pulled back from their peak with broad buyer participation.
Positions are sized against book equity (cash plus cost basis, never marks),
adds are gated on sustained net buy flow, and harvests and exits are sold in
chunks capped by curve depth so a single order never overwhelms the pool.
Risk exits cover stop-loss, peak-drawdown trailing, stale tape, and maximum
holding time; a small filler lane keeps the book active early on.

Paper only — this bot places simulated orders in the replay harness and never
trades real funds. Run it as `python3 main.py` speaking JSON lines on
stdin/stdout.

Referral: ye9vf8mj
