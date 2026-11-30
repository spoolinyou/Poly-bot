"""SquawkBot (D63): enter on price and time left, exit with a stop-loss. Pure rules, no I/O.

The Engine (paper) and the simulator (research/squawk_sim.py) both drive `SquawkMarket`, one per
(strategy, market), with the same observations; it returns the orders to send and is told what filled.
Prices are always in the side's own terms:

    buy price   UP = best ask            DOWN = 1 − best bid
    sell price  UP = best bid            DOWN = 1 − best ask

and are read from the AGED book only (levels that rested ≥ 1.5 s and weren't flagged as spoof-like, D30).

Entries
* threshold (`squawk_cross`): a side's buy price in [entry_min_price, entry_max_price] with
  min_seconds_left ≤ seconds left ≤ entry_max_seconds_left, held continuously for confirm_ms.
* dip (`squawk_dip`): ARM when a side's buy price touches touch_price with seconds left ≤
  touch_max_seconds_left; then BUY that side at ≤ dip_price inside the buy window. DISARM below
  dip_disarm_price, at the close (min_seconds_left) or after arm_timeout_s. `take` = IOC limit at
  dip_price; `rest` = post-only GTD buy at dip_price (D46 machinery: cancelled on risk, halt, fast move).
A halt or risk filter blocks every entry; the trigger is still reported (`Record`) so it can be graded (D29).

Exits (both modes)
* STOP when the sell price is strictly below the trigger for stop_confirm_ms (anti stop-hunt).
  trigger = entry − stop_offset ("offset") or stop_price ("absolute"); floor = entry − max_loss_per_share.
  Sell price ≥ floor → IOC sell limited to max(floor, price − 2 ticks), ≤ 20% of visible depth; the rest
  rests at the floor. Already below the floor → rest at the floor until close − stop_rest_until_s.
  Never below the floor; an unfilled floor sell rides to resolution.
* TAKE PROFIT (off by default) when the sell price ≥ take_profit_price.
* Risk filters never block an exit. A halt sends nothing and cancels a resting floor sell; the position
  then rides to resolution (D66). A resting exit sell is checked every step by `exit_order_problem` (D65).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal
from typing import Literal

from ticklock import hard_rules
from ticklock.config_schema import SquawkParams, SquawkProfile, SquawkStop
from ticklock.venue.models import Book, Level

TICK = Decimal("0.01")
CENT = Decimal("0.01")
ZERO = Decimal(0)
ONE = Decimal(1)
SIDES = ("UP", "DOWN")
Mode = Literal["cross", "dip"]
MODE_OF = {"squawk_cross": "cross", "squawk_dip": "dip"}

# Exit types, as the trades table and the report name them.
RESOLVED_WIN, RESOLVED_LOSS = "RESOLVED_WIN", "RESOLVED_LOSS"
STOP_FILLED, STOP_FLOOR_FILLED, STOP_FLOOR_UNFILLED = "STOP_FILLED", "STOP_FLOOR_FILLED", "STOP_FLOOR_UNFILLED"
TAKE_PROFIT = "TAKE_PROFIT"


# ================================================================== prices and fees
@dataclass(frozen=True)
class Quote:
    """Side prices from the aged book, plus the aged levels each side would trade against."""
    up_buy: Decimal | None
    down_buy: Decimal | None
    up_sell: Decimal | None
    down_sell: Decimal | None
    asks: tuple[Level, ...] = ()      # aged YES asks, best first
    bids: tuple[Level, ...] = ()      # aged YES bids, best first

    def buy(self, side: str) -> Decimal | None:
        return self.up_buy if side == "UP" else self.down_buy

    def sell(self, side: str) -> Decimal | None:
        return self.up_sell if side == "UP" else self.down_sell

    def buy_levels(self, side: str) -> list[Level]:
        """Levels a buy of `side` takes, in side terms, best first."""
        if side == "UP":
            return list(self.asks)
        return [Level(ONE - lv.price, lv.qty) for lv in self.bids]

    def sell_levels(self, side: str) -> list[Level]:
        """Levels a sell of `side` hits, in side terms, best (highest) first."""
        if side == "UP":
            return list(self.bids)
        return [Level(ONE - lv.price, lv.qty) for lv in self.asks]


def quote_of(aged: Book | None) -> Quote:
    """Side prices of an aged (spoof-filtered) book. A side with no rested level has no price."""
    if aged is None:
        return Quote(None, None, None, None)
    ask, bid = aged.best_ask, aged.best_bid
    return Quote(up_buy=ask, down_buy=(ONE - bid) if bid is not None else None,
                 up_sell=bid, down_sell=(ONE - ask) if ask is not None else None,
                 asks=tuple(aged.asks), bids=tuple(aged.bids))


def exact_fee(qty: Decimal, price: Decimal, theta: Decimal) -> Decimal:
    """Θ·C·p·(1−p): symmetric, so a NO price gives the fee of its YES complement."""
    return theta * qty * price * (ONE - price) if qty > 0 else ZERO


def taker_fee(fills: list[tuple[Decimal, Decimal]], theta: Decimal) -> Decimal:
    """Each fill banker's-rounded to the cent; the order total never exceeds the rounding of the cumulative
    exact fee (docs.polymarket.us/fees). `fills` are (price, qty)."""
    per = sum((exact_fee(q, p, theta).quantize(CENT, rounding=ROUND_HALF_EVEN) for p, q in fills), ZERO)
    cap = sum((exact_fee(q, p, theta) for p, q in fills), ZERO).quantize(CENT, rounding=ROUND_HALF_EVEN)
    return min(per, cap)


def walk(levels: list[Level], qty: Decimal, ok: object) -> list[tuple[Decimal, Decimal]]:
    """Take up to `qty` from `levels` (best first) while `ok(price)` holds. Returns (price, qty) fills."""
    out: list[tuple[Decimal, Decimal]] = []
    left = qty
    for lv in levels:
        if left <= 0 or not ok(lv.price):    # type: ignore[operator]
            break
        take = min(lv.qty, left)
        out.append((lv.price, take))
        left -= take
    return out


def depth_cap(levels: list[Level], ok: object) -> Decimal:
    """Hard rule: at most 20% of the visible (aged) depth at acceptable prices."""
    visible = sum((lv.qty for lv in levels if ok(lv.price)), ZERO)    # type: ignore[operator]
    return (visible * hard_rules.MAX_DEPTH_FRACTION).quantize(CENT, rounding=ROUND_DOWN)


@dataclass(frozen=True)
class Fill:
    """An IOC's simulated fills against the aged book (paper and simulator alike)."""
    fills: tuple[tuple[Decimal, Decimal], ...]     # (price side terms, qty)
    qty: Decimal
    avg: Decimal | None
    fee: Decimal

    def fee_at(self, theta: Decimal) -> Decimal:
        return taker_fee(list(self.fills), theta)


def _fill(levels: list[Level], qty: Decimal, ok: object, theta: Decimal) -> Fill:
    fills = walk(levels, qty, ok)
    got = sum((q for _, q in fills), ZERO)
    if got <= 0:
        return Fill((), ZERO, None, ZERO)
    avg = (sum((p * q for p, q in fills), ZERO) / got).quantize(Decimal("0.0001"))
    return Fill(tuple(fills), got, avg, taker_fee(fills, theta))


def fill_buy(q: Quote, side: str, qty: Decimal, limit: Decimal, theta: Decimal) -> Fill:
    """IOC limit buy of `side` at ≤ limit, walking the aged levels (partial fills)."""
    return _fill(q.buy_levels(side), qty, lambda p: p <= limit, theta)


def fill_sell(q: Quote, side: str, qty: Decimal, limit: Decimal, theta: Decimal) -> Fill:
    """IOC limit sell of a held `side` at ≥ limit, walking the aged levels (partial fills)."""
    return _fill(q.sell_levels(side), qty, lambda p: p >= limit, theta)


def entry_limit(price: Decimal, cap: Decimal) -> Decimal:
    """IOC buy limit: the price seen + 2 ticks, never above the cap (entry_max_price or dip_price) or 99¢."""
    lim = min(price + hard_rules.MAX_SLIPPAGE_TICKS * TICK, cap, hard_rules.MAX_PRICE)
    return lim.quantize(TICK, rounding=ROUND_DOWN)


def size_entry(params: SquawkParams, price: Decimal, theta: Decimal, equity: Decimal, levels: list[Level],
               limit: Decimal, min_qty: Decimal = CENT, resting: bool = False) -> tuple[Decimal, str] | None:
    """Contracts to buy and what bound them: the size setting, the 3%-of-balance risk cap, 20% of the aged
    depth at ≤ limit (an IOC). A resting buy sits below the market, where there is no depth yet: it is capped
    at 20% of the whole rested side instead (D67). None when below the venue minimum."""
    unit = price + exact_fee(ONE, price, theta)
    if unit <= 0 or equity <= 0:
        return None
    if params.size_mode == "contracts":
        qty, why = params.size_value, "size setting"
    else:
        usd = params.size_value if params.size_mode == "fixed_usd" else equity * params.size_value / 100
        qty, why = usd / unit, "size setting"
    risk_cap = hard_rules.MAX_RISK_PER_TRADE * equity / unit
    if risk_cap < qty:
        qty, why = risk_cap, "3% risk cap"
    depth = depth_cap(levels, (lambda p: True) if resting else (lambda p: p <= limit))
    if depth < qty:
        qty, why = depth, "20% of rested depth"
    qty = qty.quantize(CENT, rounding=ROUND_DOWN)
    if qty < max(min_qty, CENT):
        return None
    return qty, why


# ================================================================== observations and actions
@dataclass(frozen=True)
class Obs:
    at_ms: int
    seconds_left: float
    quote: Quote
    halted: str | None = None          # halt reason (stale feed, clock, API errors, kill switch…)
    risk: str | None = None            # risk filter reason (spread, thin/spoof-like book, chop, vol, macro)
    model_call: str | None = None      # CrackerBot's call state (CALLED, LOCKED, …) for require_model_agree
    model_side: str | None = None
    fast_move: bool = False            # index moved > 2σ in 5 s (hard rule)


def observe(at_ms: int, seconds_left: float, aged: Book | None, halts: list[str], risks: list[str],
            call: str | None, call_side: str | None, fast: bool) -> Obs:
    """The one way an observation is built — by the Engine on its tick and by the simulator on replay."""
    return Obs(at_ms, seconds_left, quote_of(aged), "; ".join(halts) or None, "; ".join(risks) or None,
               call, call_side, fast)


@dataclass(frozen=True)
class Enter:
    side: str
    order: Literal["take", "rest"]
    limit: Decimal                     # side terms
    price: Decimal                     # buy price seen at the decision
    reason: str


@dataclass(frozen=True)
class CancelEntry:
    reason: str


@dataclass(frozen=True)
class SellIOC:
    qty: Decimal
    limit: Decimal                     # never below the floor
    kind: str                          # STOP | TAKE_PROFIT
    price: Decimal                     # sell price seen
    reason: str


@dataclass(frozen=True)
class RestSell:
    qty: Decimal
    limit: Decimal                     # the floor
    reason: str


@dataclass(frozen=True)
class CancelSell:
    reason: str


@dataclass(frozen=True)
class Record:
    """Something to keep and grade at settlement: a trigger a risk filter or halt blocked, or a dip arming
    that never filled (adverse selection, D39/D46)."""
    kind: str                          # blocked | armed_unfilled
    side: str
    price: Decimal | None
    seconds_left: float
    reason: str


Action = Enter | CancelEntry | SellIOC | RestSell | CancelSell | Record


def model_agrees(call: str | None, call_side: str | None, side: str) -> bool:
    return call in ("CALLED", "LOCKED") and call_side == side


def exit_order_problem(*, order_qty: Decimal, order_limit: Decimal, order_side: str, held_qty: Decimal,
                       held_side: str, floor: Decimal) -> str | None:
    """Why a resting exit sell may not stay on the book (D65), or None. It is exempt from the fast-move
    cancel only while it can't exceed the held quantity, sell below the floor, or open or flip a position."""
    if held_qty <= 0 or order_side != held_side:
        return "would open or flip a position"
    if order_qty > held_qty:
        return "more than the position holds"
    if order_limit < floor:
        return "below the floor"
    return None


# ================================================================== entry state machines
@dataclass
class CrossEntry:
    """Threshold mode: the condition must hold continuously for confirm_ms."""
    since: dict[str, int | None] = field(default_factory=lambda: {"UP": None, "DOWN": None})

    @staticmethod
    def condition(p: SquawkProfile, price: Decimal | None, seconds_left: float) -> bool:
        return (price is not None and p.entry_min_price <= price <= p.entry_max_price
                and p.min_seconds_left <= seconds_left <= p.entry_max_seconds_left)

    def step(self, p: SquawkProfile, o: Obs) -> tuple[str, Decimal] | None:
        """(side, price) once a side's condition has held for confirm_ms, else None."""
        best: tuple[str, Decimal] | None = None
        for side in SIDES:
            price = o.quote.buy(side)
            if not self.condition(p, price, o.seconds_left):
                self.since[side] = None
                continue
            assert price is not None
            if self.since[side] is None:
                self.since[side] = o.at_ms
            if o.at_ms - (self.since[side] or o.at_ms) >= p.confirm_ms and (best is None or price > best[1]):
                best = (side, price)
        return best

    def reset(self) -> None:
        self.since = {"UP": None, "DOWN": None}


@dataclass
class DipEntry:
    """Dip mode: IDLE → ARMED → (BOUGHT | DISARMED). One arming per market and strategy."""
    phase: str = "IDLE"                # IDLE | ARMED | RESTING | BOUGHT | DISARMED
    side: str | None = None
    armed_ms: int = 0
    armed_price: Decimal | None = None
    rest_ms: int = 0                   # when the resting dip buy was placed
    disarm_reason: str = ""

    def disarm_reason_for(self, p: SquawkProfile, o: Obs) -> str | None:
        assert self.side is not None
        price = o.quote.buy(self.side)
        if price is not None and price < p.dip_disarm_price:
            return f"traded below the disarm price ({price:.2f} < {p.dip_disarm_price:.2f})"
        if o.seconds_left < p.min_seconds_left:
            return "market closing"
        if p.arm_timeout_s > 0 and o.at_ms - self.armed_ms >= p.arm_timeout_s * 1000:
            return "arm timeout"
        if self.phase == "RESTING" and o.at_ms - self.rest_ms >= hard_rules.RESTING_MAX_WAIT_S * 1000:
            return "resting buy waited the 15-minute limit"
        return None

    def in_buy_window(self, p: SquawkProfile, seconds_left: float) -> bool:
        return p.min_seconds_left <= seconds_left <= p.buy_max_seconds_left

    def arm(self, p: SquawkProfile, o: Obs) -> bool:
        if self.phase != "IDLE":
            return False
        if not (p.min_seconds_left <= o.seconds_left <= p.touch_max_seconds_left):
            return False
        touched = [(s, o.quote.buy(s)) for s in SIDES
                   if (o.quote.buy(s) or ZERO) >= p.touch_price]
        if not touched:
            return False
        self.side, price = max(touched, key=lambda x: x[1] or ZERO)
        self.phase, self.armed_ms, self.armed_price = "ARMED", o.at_ms, price
        return True


# ================================================================== exit state machine
@dataclass
class ExitMachine:
    """One open position's exit: HOLDING → (STOPPING → RESTING_FLOOR) → CLOSED, or RIDING to resolution."""
    side: str
    entry: Decimal                     # average entry price, side terms, fees excluded
    held: Decimal
    cfg: SquawkStop
    phase: str = "HOLDING"             # HOLDING | STOPPING | RESTING_FLOOR | RIDING | CLOSED
    below_since: int | None = None
    rest_qty: Decimal = ZERO
    stop_kind: str = ""                # STOP_FILLED | STOP_FLOOR_FILLED once a stop sold something
    stop_fired: bool = False           # the stop triggered (whether or not anything sold)
    sold: list[tuple[Decimal, Decimal, Decimal, str]] = field(default_factory=list)  # (price, qty, fee, kind)

    @property
    def trigger(self) -> Decimal:
        t = self.entry - self.cfg.stop_offset if self.cfg.stop_basis == "offset" else self.cfg.stop_price
        return t.quantize(TICK, rounding=ROUND_DOWN)

    @property
    def floor(self) -> Decimal:
        f = (self.entry - self.cfg.max_loss_per_share).quantize(TICK, rounding=ROUND_DOWN)
        return max(f, hard_rules.MIN_PRICE)

    def step(self, o: Obs, rest_until_s: int | None = None, can_sell: bool = True) -> list[Action]:
        """Exit decisions for one observation. Risk filters are ignored on purpose (they never block exits).
        `can_sell` False (order-rate limit reached) holds a due sell until the next observation."""
        until = max(rest_until_s if rest_until_s is not None else self.cfg.stop_rest_until_s,
                    hard_rules.EXIT_REST_MIN_SECONDS_LEFT)
        if self.phase in ("RIDING", "CLOSED", "STOPPING") or self.held <= 0:
            return []
        price = o.quote.sell(self.side)
        if self.phase == "RESTING_FLOOR":
            if o.halted:
                self.phase, self.rest_qty = "RIDING", ZERO
                return [CancelSell(f"halted ({o.halted}): the position rides to resolution")]
            if o.seconds_left <= until:
                self.phase, self.rest_qty = "RIDING", ZERO
                return [CancelSell("window closing: the floor sell never filled, the position rides to resolution")]
            bad = exit_order_problem(order_qty=self.rest_qty, order_limit=self.floor, order_side=self.side,
                                     held_qty=self.held, held_side=self.side, floor=self.floor)
            if bad:
                self.phase, self.rest_qty = "RIDING", ZERO
                return [CancelSell(f"exit order not allowed: {bad}")]
            return []
        # HOLDING
        if o.halted:
            self.below_since = None    # nothing is sent while halted, and a halted (possibly stale) book
            return []                  # doesn't count toward the stop's confirmation
        if (self.cfg.take_profit_enabled and price is not None and price >= self.cfg.take_profit_price
                and o.seconds_left > 0):
            ioc = self._ioc(o, price, "TAKE_PROFIT",
                            f"take profit: sell price {price:.2f} ≥ {self.cfg.take_profit_price:.2f}")
            if ioc is not None and can_sell:
                self.phase = "STOPPING"
                return [ioc]
            return []
        if not self.cfg.stop_enabled:
            return []
        if price is None or price >= self.trigger:
            self.below_since = None
            return []
        if self.below_since is None:
            self.below_since = o.at_ms
        if o.at_ms - self.below_since < max(self.cfg.stop_confirm_ms, hard_rules.STOP_CONFIRM_MIN_MS) or not can_sell:
            return []
        why = (f"stop: sell price {price:.2f} below the trigger {self.trigger:.2f} for "
               f"{(o.at_ms - self.below_since) / 1000:.1f} s")
        self.stop_fired = True
        if price >= self.floor:
            ioc = self._ioc(o, price, "STOP", why)
            if ioc is not None:
                self.phase = "STOPPING"
                return [ioc]
            why += "; no rested depth at acceptable prices"
        if o.seconds_left <= until:
            self.phase = "RIDING"
            return []                  # gapped below the floor with no time to rest: ride to resolution
        self.phase, self.rest_qty = "RESTING_FLOOR", self.held
        where = "gapped below" if price < self.floor else "selling down to"
        return [RestSell(self.held, self.floor, f"{why}; {where} the floor {self.floor:.2f}: resting a sell there")]

    def _ioc(self, o: Obs, price: Decimal, kind: str, why: str) -> SellIOC | None:
        """IOC sell at ≥ max(floor, price − 2 ticks), at most 20% of the aged depth at those prices."""
        limit = max(self.floor, price - hard_rules.EXIT_IOC_MAX_TICKS * TICK)
        qty = min(self.held, depth_cap(o.quote.sell_levels(self.side), lambda p: p >= limit))
        if qty < CENT:
            return None
        return SellIOC(qty, limit, kind, price, why)

    def ioc_done(self, filled: Decimal, avg: Decimal | None, fee: Decimal, kind: str, o: Obs,
                 rest_until_s: int | None = None) -> list[Action]:
        """What follows an IOC exit: the remainder rests at the floor (stops) or is held again (take-profit)."""
        until = max(rest_until_s if rest_until_s is not None else self.cfg.stop_rest_until_s,
                    hard_rules.EXIT_REST_MIN_SECONDS_LEFT)
        filled = min(filled, self.held)
        if filled > 0 and avg is not None:
            self.sold.append((avg, filled, fee, kind))
            self.held -= filled
            if kind == "STOP":
                self.stop_kind = STOP_FILLED
        if self.held <= 0:
            self.phase = "CLOSED"
            return []
        if kind == "TAKE_PROFIT":
            self.phase = "HOLDING"     # whatever didn't sell is held (and still watched by the stop)
            return []
        if o.seconds_left <= until or o.halted:
            self.phase = "RIDING"
            return []
        self.phase, self.rest_qty = "RESTING_FLOOR", self.held
        return [RestSell(self.held, self.floor, "rest of the stop at the floor")]

    def rest_fills(self, o: Obs) -> bool:
        """A paper resting floor sell fills when the sell price trades ≥ 1¢ through it (queue haircut)."""
        price = o.quote.sell(self.side)
        return (self.phase == "RESTING_FLOOR" and price is not None
                and price >= self.floor + hard_rules.RESTING_MIN_THROUGH_TICKS * TICK)

    def rest_done(self, qty: Decimal) -> None:
        qty = min(qty, self.held, self.rest_qty)
        if qty > 0:
            self.sold.append((self.floor, qty, ZERO, "FLOOR"))      # maker: no fee (docs, 2026-11-25)
            self.held -= qty
            self.rest_qty -= qty
            if not self.stop_kind:
                self.stop_kind = STOP_FLOOR_FILLED
        if self.held <= 0:
            self.phase = "CLOSED"
        elif self.rest_qty <= 0:
            self.phase = "RIDING"

    def exit_type(self, outcome: str | None) -> str:
        """The trade's exit type once it is over (resolution or fully sold)."""
        kinds = {k for *_, k in self.sold}
        if "TAKE_PROFIT" in kinds and not ({"STOP", "FLOOR"} & kinds):
            return TAKE_PROFIT
        if self.stop_kind == STOP_FILLED:
            return STOP_FILLED
        if self.stop_kind == STOP_FLOOR_FILLED:
            return STOP_FLOOR_FILLED
        if self.stop_fired and not self.sold:
            return STOP_FLOOR_UNFILLED
        return RESOLVED_WIN if outcome == self.side else RESOLVED_LOSS


def held_pnl(side: str, qty: Decimal, cost: Decimal, outcome: str | None) -> Decimal:
    """Counterfactual: the whole position held to resolution (tie settles Up, so outcome is UP or DOWN)."""
    if outcome is None:
        return ZERO
    return (qty if outcome == side else ZERO) - cost


def realized_pnl(m: ExitMachine, qty: Decimal, cost: Decimal, outcome: str | None) -> Decimal:
    """Net P&L: proceeds of every sell (after its fee) plus settlement of what was still held, minus cost."""
    proceeds = sum((p * q - f for p, q, f, _ in m.sold), ZERO)
    settle = (m.held if outcome == m.side else ZERO) if outcome is not None else ZERO
    if outcome is None:                           # void: what's held is refunded at cost (pro rata)
        settle = cost * m.held / qty if qty > 0 else ZERO
    return proceeds + settle - cost


# ================================================================== one strategy on one market
@dataclass
class Position:
    side: str
    qty: Decimal
    avg: Decimal                       # side terms, ex fee
    fee: Decimal
    cost: Decimal                      # avg × qty + fee
    opened_ms: int
    seconds_left: float
    price_seen: Decimal                # buy price at the decision (slippage = avg − price_seen)
    exit: ExitMachine


@dataclass
class SquawkMarket:
    """Everything one SquawkBot strategy does on one market, driven by observations. The caller sends the
    returned orders (Engine) or simulates them (squawk_sim) and reports fills back."""
    strategy: str                      # squawk_cross | squawk_dip
    profile: SquawkProfile
    cross: CrossEntry = field(default_factory=CrossEntry)
    dip: DipEntry = field(default_factory=DipEntry)
    entries: int = 0
    stopped: bool = False
    pending: Enter | None = None       # an entry order in flight (IOC) or resting (dip rest)
    position: Position | None = None
    closed: list[Position] = field(default_factory=list)
    blocked_recorded: bool = False
    records: list[Record] = field(default_factory=list)

    @property
    def mode(self) -> str:
        return MODE_OF[self.strategy]

    @property
    def stop_cfg(self) -> SquawkStop:
        return self.profile.cross_stop if self.mode == "cross" else self.profile.dip_stop

    def may_enter_more(self) -> bool:
        if self.position is not None or self.pending is not None:
            return False
        if self.entries >= self.profile.max_entries_per_market:
            return False
        return not (self.stopped and not self.profile.reenter_after_stop)

    def _record(self, kind: str, side: str, price: Decimal | None, o: Obs, reason: str) -> Record:
        r = Record(kind, side, price, o.seconds_left, reason)
        self.records.append(r)
        return r

    def _gate(self, side: str, price: Decimal, o: Obs) -> str | None:
        """Why an entry that triggered can't be sent now (halt or risk filter), else None."""
        if o.halted:
            return f"halted: {o.halted}"
        if o.risk:
            return f"risk filter: {o.risk}"
        return None

    def step(self, o: Obs, can_open: bool = True, can_sell: bool = True) -> list[Action]:
        """One observation. `can_open` is False when a cross-market cap (open positions, exposure, breakers,
        rate limit) forbids a new entry; the trigger then waits like a blocked one but isn't recorded.
        `can_sell` is False while the order-rate limit is reached (a due exit goes out on the next tick)."""
        out: list[Action] = []
        if self.position is not None:
            out += self.position.exit.step(o, can_sell=can_sell)
        if self.mode == "cross":
            out += self._cross(o, can_open)
        else:
            out += self._dip(o, can_open)
        return out

    def _cross(self, o: Obs, can_open: bool) -> list[Action]:
        if not self.may_enter_more():
            self.cross.reset()         # a trigger must hold for confirm_ms after the slot frees up
            return []
        hit = self.cross.step(self.profile, o)
        if hit is None:
            return []
        side, price = hit
        if self.profile.require_model_agree and not model_agrees(o.model_call, o.model_side, side):
            return []
        block = self._gate(side, price, o)
        if block:
            if not self.blocked_recorded:
                self.blocked_recorded = True
                return [self._record("blocked", side, price, o, block)]
            return []
        if not can_open:
            return []
        self.pending = Enter(side, "take", entry_limit(price, self.profile.entry_max_price), price,
                             f"{side} at {price:.2f} (≥ {self.profile.entry_min_price:.2f}) with "
                             f"{o.seconds_left:.0f} s left, held {self.profile.confirm_ms} ms")
        return [self.pending]

    def _dip(self, o: Obs, can_open: bool) -> list[Action]:
        d, p = self.dip, self.profile
        out: list[Action] = []
        if d.phase == "IDLE" and self.may_enter_more():
            d.arm(p, o)
        if d.phase not in ("ARMED", "RESTING"):
            return out
        assert d.side is not None
        why = d.disarm_reason_for(p, o)
        if why is not None:
            if d.phase == "RESTING":
                out.append(CancelEntry(f"disarmed: {why}"))
                self.pending = None
            d.phase, d.disarm_reason = "DISARMED", why
            out.append(self._record("armed_unfilled", d.side, d.armed_price, o, why))
            return out
        price = o.quote.buy(d.side)
        if d.phase == "RESTING":
            # D46 rules for a resting entry: gone on a halt, a risk filter or a fast move
            cancel = (f"halted: {o.halted}" if o.halted else f"risk filter: {o.risk}" if o.risk
                      else "fast move" if o.fast_move else None)
            if cancel is not None:
                self.pending = None
                d.phase, d.disarm_reason = "DISARMED", cancel
                out += [CancelEntry(cancel), self._record("armed_unfilled", d.side, d.armed_price, o, cancel)]
            return out
        if not d.in_buy_window(p, o.seconds_left) or price is None:
            return out
        if p.entry_order == "take" and price > p.dip_price:
            return out
        if p.require_model_agree and not model_agrees(o.model_call, o.model_side, d.side):
            return out
        block = self._gate(d.side, price, o)
        if block:
            if not self.blocked_recorded:
                self.blocked_recorded = True
                out.append(self._record("blocked", d.side, price, o, block))
            return out
        if not can_open or not self.may_enter_more():
            return out
        if p.entry_order == "take":
            self.pending = Enter(d.side, "take", entry_limit(price, p.dip_price), price,
                                 f"dip: {d.side} touched {d.armed_price:.2f}, now {price:.2f} ≤ {p.dip_price:.2f}")
        else:
            d.phase, d.rest_ms = "RESTING", o.at_ms
            self.pending = Enter(d.side, "rest", p.dip_price, price,
                                 f"dip: {d.side} touched {d.armed_price:.2f}; resting a buy at {p.dip_price:.2f}")
        out.append(self.pending)
        return out

    # ---------------------------------------------------------------- what the caller reports back
    def recheck(self, o: Obs) -> bool:
        """After the entry jitter: does the trigger still hold on the book as it is now?"""
        e = self.pending
        if e is None or o.halted or o.risk:
            return False
        price = o.quote.buy(e.side)
        if price is None:
            return False
        if self.mode == "cross":
            return CrossEntry.condition(self.profile, price, o.seconds_left)
        return price <= self.profile.dip_price and self.dip.in_buy_window(self.profile, o.seconds_left)

    def resting_buy_fills(self, o: Obs) -> bool:
        """A paper resting dip buy fills when the buy price trades ≥ 1¢ through the limit (queue haircut)."""
        e = self.pending
        price = o.quote.buy(e.side) if e is not None else None
        return (e is not None and e.order == "rest" and price is not None
                and price <= e.limit - hard_rules.RESTING_MIN_THROUGH_TICKS * TICK)

    def entry_done(self, filled: Decimal, avg: Decimal | None, fee: Decimal, o: Obs) -> Position | None:
        e, self.pending = self.pending, None
        if e is None:
            return None
        if filled <= 0 or avg is None:
            if self.mode == "cross":
                self.cross.reset()     # the condition has to hold for confirm_ms again before a retry
            elif self.dip.phase == "RESTING":
                self.dip.phase = "DISARMED"
            return None
        self.entries += 1
        if self.mode == "dip":
            self.dip.phase = "BOUGHT"
        cost = avg * filled + fee
        self.position = Position(e.side, filled, avg, fee, cost, o.at_ms, o.seconds_left, e.price,
                                 ExitMachine(e.side, avg, filled, self.stop_cfg))
        return self.position

    def exit_ioc_done(self, filled: Decimal, avg: Decimal | None, fee: Decimal, kind: str, o: Obs) -> list[Action]:
        pos = self.position
        if pos is None:
            return []
        out = pos.exit.ioc_done(filled, avg, fee, kind, o)
        if kind == "STOP":
            self.stopped = True
        self._maybe_close()
        return out

    def floor_filled(self, qty: Decimal) -> None:
        pos = self.position
        if pos is None:
            return
        pos.exit.rest_done(qty)
        self.stopped = True
        self._maybe_close()

    def _maybe_close(self) -> None:
        pos = self.position
        if pos is not None and pos.exit.phase == "CLOSED":
            self.closed.append(pos)
            self.position = None

    def settle(self, outcome: str | None, o: Obs) -> list[Action]:
        """The market resolved: whatever is open rides into settlement; a dip still armed is recorded."""
        out: list[Action] = []
        if self.pending is not None and self.pending.order == "rest":
            out.append(CancelEntry("window settled"))
        self.pending = None
        if self.mode == "dip" and self.dip.phase in ("ARMED", "RESTING"):
            assert self.dip.side is not None
            self.dip.phase = "DISARMED"
            out.append(self._record("armed_unfilled", self.dip.side, self.dip.armed_price, o, "never dipped"))
        if self.position is not None:
            if self.position.exit.phase == "RESTING_FLOOR":
                out.append(CancelSell("window settled"))
                self.position.exit.phase = "RIDING"
            self.closed.append(self.position)
            self.position = None
        return out


def decision(at: int, a: Action, m: SquawkMarket) -> tuple[int, str, str, str]:
    """One decision as (ms, kind, side, price) — the same shape the Engine's desk logs (parity tests)."""
    side = m.position.side if m.position is not None else ""
    if isinstance(a, Enter):
        return (at, f"enter-{a.order}", a.side, str(a.limit))
    if isinstance(a, SellIOC):
        return (at, f"sell-{a.kind.lower()}", side, str(a.limit))
    if isinstance(a, RestSell):
        return (at, "rest-floor", side, str(a.limit))
    if isinstance(a, Record):
        return (at, f"record-{a.kind}", a.side, str(a.price))
    return (at, "cancel-entry" if isinstance(a, CancelEntry) else "cancel-floor", "", a.reason)
