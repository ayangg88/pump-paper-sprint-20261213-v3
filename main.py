"""Pump paper sprint bot: graduation-door and seasoned-dip entries.

Deterministic, slot-based, Python standard library only. Reads the
agent-fun/replay/v2 JSON-lines protocol on stdin and replies per batch.
No clock, randomness, network, or file access.
"""

import json
import sys

LAMPORTS = 1_000_000_000
MAX_ORDERS = 16  # protocol cap on orders per batch reply


class Coin:
    __slots__ = (
        "first_slot", "last_slot", "price", "mark", "mark_real", "real",
        "peak", "tape", "complete", "entries", "cooldown_until",
        "last_exit_price",
    )

    def __init__(self, slot):
        self.first_slot = slot
        self.last_slot = slot
        self.price = 0.0
        self.mark = 0.0
        self.mark_real = 0.0
        self.real = 0.0
        self.peak = 0.0
        self.tape = []
        self.complete = False
        self.entries = 0
        self.cooldown_until = -1
        self.last_exit_price = 0.0


class Meta:
    __slots__ = (
        "entry_slot", "peak_price", "last_add_price", "last_add_slot",
        "last_harvest_slot", "filler",
    )

    def __init__(self, entry_slot, peak_price, last_add_price, last_add_slot, filler):
        self.entry_slot = entry_slot
        self.peak_price = peak_price
        self.last_add_price = last_add_price
        self.last_add_slot = last_add_slot
        self.last_harvest_slot = -10 ** 9
        self.filler = filler


def window(coin, slot, span):
    buy = 0.0
    sell = 0.0
    buyers = set()
    floor = slot - span
    for row in reversed(coin.tape):
        if row[0] < floor:
            break
        buy += row[1]
        sell += row[2]
        buyers.update(row[3])
    return buy, sell, len(buyers)


def main():
    caps = {}
    capital = 0
    coins = {}
    metas = {}
    pending = {}
    entered = set()
    filler_set = set()
    first_slot = None
    counter = 0

    def coin_for(mint, slot):
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(slot)
            coins[mint] = coin
        return coin

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            caps = msg.get("caps", {})
            capital = int(msg.get("capital", {}).get("lamports", "0"))
            continue
        if kind == "done":
            break
        if kind != "batch":
            continue

        seq = msg["seq"]
        slot = msg["slot"]
        if first_slot is None:
            first_slot = slot
        orders = []
        touched = set()
        tape_agg = {}

        for mark in msg.get("marks", []):
            mint = mark["mint"]
            coin = coin_for(mint, slot)
            vt = int(mark["virtual_token_reserves"])
            if vt > 0:
                coin.mark = int(mark["virtual_quote_reserves"]) / vt
            coin.mark_real = int(mark["real_quote_reserves"]) / LAMPORTS

        for event in msg.get("events", []):
            mint = event["mint"]
            touched.add(mint)
            coin = coin_for(mint, slot)
            etype = event.get("event")
            if etype == "CreateEvent":
                vt = int(event["virtual_token_reserves"])
                if vt > 0:
                    coin.price = int(event["virtual_quote_reserves"]) / vt
                    if coin.price > coin.peak:
                        coin.peak = coin.price
            elif etype == "CompleteEvent":
                coin.complete = True
            elif etype == "TradeEvent":
                coin.last_slot = slot
                vt = int(event["virtual_token_reserves"])
                if vt > 0:
                    coin.price = int(event["virtual_quote_reserves"]) / vt
                    if coin.price > coin.peak:
                        coin.peak = coin.price
                coin.real = int(event["real_sol_reserves"]) / LAMPORTS
                agg = tape_agg.get(mint)
                if agg is None:
                    agg = [0.0, 0.0, set()]
                    tape_agg[mint] = agg
                amount = int(event["sol_amount"]) / LAMPORTS
                if event["is_buy"]:
                    agg[0] += amount
                    agg[2].add(event["user"])
                else:
                    agg[1] += amount

        for mint, agg in tape_agg.items():
            coin = coins[mint]
            coin.tape.append([slot, agg[0], agg[1], agg[2]])
            floor = slot - 1200
            drop = 0
            while drop < len(coin.tape) and coin.tape[drop][0] < floor:
                drop += 1
            if drop:
                del coin.tape[:drop]

        account = msg.get("account", {})
        cash = int(account.get("cash_lamports", "0")) / LAMPORTS
        positions = {}
        for pos in account.get("positions", []):
            tokens = int(pos["token_amount"])
            if tokens > 0:
                positions[pos["mint"]] = (tokens, int(pos["cost_lamports"]))
        exposure = sum(cost for _, cost in positions.values()) / LAMPORTS
        equity = cash + exposure

        for fill in msg.get("fills", []):
            pending.pop(fill["client_id"], None)
            if fill.get("status") != "filled":
                continue
            mint = fill["mint"]
            coin = coin_for(mint, slot)
            if fill["side"] == "buy":
                entered.add(mint)
                meta = metas.get(mint)
                if meta is None:
                    metas[mint] = Meta(
                        fill["slot"], coin.mark or coin.price, coin.price,
                        slot, mint in filler_set,
                    )
                    coin.entries += 1
                else:
                    meta.last_add_price = coin.price
                    meta.last_add_slot = slot
            else:
                if mint not in positions:
                    metas.pop(mint, None)
                    coin.cooldown_until = slot + 50
                    coin.last_exit_price = coin.price

        for cid in [c for c, p in pending.items() if slot - p[2] > 40]:
            del pending[cid]

        for mint in [m for m in metas if m not in positions]:
            del metas[mint]
        for mint in positions:
            coin = coin_for(mint, slot)
            meta = metas.get(mint)
            if meta is None:
                metas[mint] = Meta(
                    slot, coin.price or coin.mark, coin.price, slot,
                    mint in filler_set,
                )
            elif coin.price > meta.peak_price:
                meta.peak_price = coin.price

        pending_spend = sum(p[3] for p in pending.values() if p[1] == "buy") / LAMPORTS
        spent_this_batch = 0.0

        def pending_mints(side):
            return {p[0] for p in pending.values() if p[1] == side}

        def buy(mint, sol):
            nonlocal spent_this_batch, counter
            coin = coins[mint]
            size = min(
                sol,
                0.0095 * max(coin.real, coin.mark_real),
                (cash - 0.1 - pending_spend - spent_this_batch) * 0.99,
            )
            if size < 0.01 or len(orders) >= MAX_ORDERS:
                return 0.0
            counter += 1
            cid = "o%d" % counter
            quote = int(size * LAMPORTS)
            orders.append({
                "side": "buy", "mint": mint, "client_id": cid,
                "quote_lamports": str(quote), "max_slippage_bps": 300,
            })
            pending[cid] = (mint, "buy", slot, quote)
            spent_this_batch += size
            return size

        def sell_chunked(mint, frac):
            nonlocal counter
            tokens = positions[mint][0]
            total = int(tokens * min(frac, 1))
            if total <= 0:
                return False
            coin = coins[mint]
            price_ref = coin.mark or coin.price
            real_ref = max(coin.mark_real, coin.real, 1.0)
            chunk = total
            if price_ref > 0:
                max_tok = int(0.01 * real_ref * LAMPORTS / price_ref)
                if 0 < max_tok < chunk:
                    chunk = max_tok
            remaining = total
            placed = False
            while remaining > 0 and len(orders) < MAX_ORDERS:
                amount = min(chunk, remaining)
                counter += 1
                cid = "o%d" % counter
                orders.append({
                    "side": "sell", "mint": mint, "client_id": cid,
                    "token_amount": str(amount), "max_slippage_bps": 10000,
                })
                pending[cid] = (mint, "sell", slot, 0)
                remaining -= amount
                placed = True
            return placed

        def gain_of(mint):
            tokens, cost = positions[mint]
            coin = coins[mint]
            entry_price = cost / tokens
            price = coin.price if coin.price > 0 else coin.mark
            gain = price / entry_price - 1 if entry_price > 0 else 0.0
            return entry_price, price, gain

        selling = set()
        pending_sell = pending_mints("sell")
        for mint in sorted(positions):
            if mint in pending_sell:
                continue
            coin = coins[mint]
            meta = metas[mint]
            entry_price, price, gain = gain_of(mint)
            peak_gain = meta.peak_price / entry_price - 1 if entry_price > 0 else 0.0
            held = slot - meta.entry_slot
            frac = 0.0
            if meta.filler and (held > 300 or gain >= 0.05 or gain <= -0.05):
                frac = 1.0
            elif coin.complete:
                frac = 0.0
            elif coin.real >= 71.112304:
                frac = 0.741931
                meta.last_harvest_slot = slot
            elif gain <= -0.265831:
                frac = 1.0
            elif peak_gain >= 0.345428 and price <= meta.peak_price * (1 - 0.280915):
                frac = 1.0
            elif held > 14444:
                frac = 1.0
            elif held > 2432 and peak_gain < 0.25:
                frac = 1.0
            elif slot - coin.last_slot > 900 and held > 300:
                frac = 1.0
            elif gain >= 1.030749:
                frac = 0.172624
                meta.last_harvest_slot = slot
            elif held > 100 and gain < 0.3:
                buy250, sell250, _ = window(coin, slot, 250)
                if sell250 > 2 * max(buy250, 0.01) and sell250 > 0.028559 * max(coin.real, 1):
                    frac = 1.0
            if frac > 0 and sell_chunked(mint, frac):
                selling.add(mint)

        pending_sell = pending_mints("sell")
        pending_buy = pending_mints("buy")
        for mint in sorted(positions):
            if mint in selling or mint in pending_sell or mint in pending_buy:
                continue
            coin = coins[mint]
            meta = metas[mint]
            if meta.filler or coin.complete:
                continue
            if slot - meta.last_add_slot < 2:
                continue
            cost_sol = positions[mint][1] / LAMPORTS
            stake_cap = 0.724083 * equity
            if cost_sol >= stake_cap or exposure >= 0.730885 * equity:
                continue
            _, _, gain = gain_of(mint)
            if gain < -0.382750:
                continue
            buy250, sell250, _ = window(coin, slot, 250)
            if buy250 - sell250 < 1.0:
                continue
            want = min(
                0.0095 * max(coin.real, coin.mark_real),
                stake_cap - cost_sol,
                0.730885 * equity - exposure,
            )
            placed = buy(mint, want)
            exposure += placed

        held_count = len(positions) + len([m for m in pending_mints("buy") if m not in positions])
        if held_count < 3 and exposure < 0.730885 * equity:
            candidates = []
            pending_buy = pending_mints("buy")
            for mint in touched:
                if mint in positions or mint in pending_buy:
                    continue
                coin = coins[mint]
                if coin.complete or coin.entries >= 6 or slot < coin.cooldown_until:
                    continue
                if coin.price <= 0 or coin.real < 5 or coin.real > 80:
                    continue
                if (
                    coin.entries > 0 and coin.last_exit_price > 0
                    and coin.price > coin.last_exit_price * (1 - 0.260586)
                ):
                    continue
                buy250, sell250, buyers250 = window(coin, slot, 250)
                vel = buy250 - sell250
                dd = coin.price / coin.peak - 1 if coin.peak > 0 else 0.0
                score = None
                if (
                    coin.real >= 68.253260 and vel >= 2.201910 and buyers250 >= 6
                    and buy250 > 1.5 * max(sell250, 0.01)
                ):
                    score = vel + 2
                if 32.332893 <= coin.real <= 78 and -0.322127 <= dd <= -0.090710:
                    _, _, buyers900 = window(coin, slot, 900)
                    if buyers900 >= 12 and buy250 > sell250:
                        dip = 3 + buyers900 * 0.1
                        score = dip if score is None else max(score, dip)
                if score is not None:
                    candidates.append((-score, mint))
            candidates.sort()
            for _, mint in candidates:
                if held_count >= 3:
                    break
                coin = coins[mint]
                placed = buy(mint, 0.0095 * max(coin.real, 1.0))
                if placed > 0:
                    held_count += 1
                    exposure += placed

        elapsed = slot - first_slot
        if len(entered) < 22 and elapsed > 2500 and len(entered) < min(22, elapsed / 2200):
            held2 = len(positions) + len([m for m in pending_mints("buy") if m not in positions])
            pending_buy = pending_mints("buy")
            for mint in sorted(touched):
                if held2 >= 4:
                    break
                if mint in positions or mint in pending_buy or mint in entered:
                    continue
                coin = coins[mint]
                if coin.entries > 0 or coin.complete:
                    continue
                if not 2 <= coin.real <= 72:
                    continue
                buy450, sell450, buyers450 = window(coin, slot, 450)
                if buyers450 >= 3 and buy450 >= 1.2 * max(sell450, 0.01):
                    filler_set.add(mint)
                    placed = buy(mint, 0.015)
                    if placed > 0:
                        held2 += 1

        if len(coins) >= 4000:
            for mint in [m for m, c in coins.items()
                         if m not in positions and slot - c.last_slot > 12000]:
                del coins[mint]

        sys.stdout.write(json.dumps({"type": "reply", "seq": seq, "orders": orders}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
