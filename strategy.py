"""Jajan Event Value — live bot for predicted-predictions-week-01 (stdlib).

Paper trading on predicted.gg. Scoring is MPPM at gamma=10 over daily UTC
splits, which punishes variance about five times harder than it rewards mean
return, so this bot harvests the favorite side of prediction markets in
small, diversified, fully cash-paid sizes and banks gains early:

- Universe: open prediction contracts listed by predicted.gg
  (`GET /v1/instruments?asset_class=prediction&resolution_status=open`),
  priced from Polymarket's public Gamma API (best bid/ask, 24h volume,
  liquidity, end date; predicted.gg serves no market quotes). The NO side's
  book is derived as 1 - ask / 1 - bid of the YES side.
- Selection: favorites priced 0.82-0.965 with spread <= 0.025, 24h volume
  >= $20k and liquidity >= $10k — the favorite-longshot zone where prices
  still leave room to converge to $1. Contracts resolving inside or just
  after the race window rank highest because convergence is actually paid;
  far-dated favorites barely move in a week. Disputed/proposed resolutions
  and close-only contracts are never opened.
- Sizing: at most 10 positions, ~3.5% of equity each, at most ~7% per
  correlated event cluster (e.g. several Cuba or ceasefire contracts count
  as one bet), total deployed <= 35% of equity. No leverage exists here;
  the most a contract can lose is its purchase price.
- Exits: take profit when the bid reaches 0.985, cut a position whose mid
  falls 7 points from entry (the story broke), and per-UTC-day locks —
  flatten and stay flat for the rest of the day at +0.50% day gain or
  -0.70% day loss. Near the deadline positions are sold when the bid is
  fair; a favorite still open at the deadline counts at its mark.
- Orders are chunked (about $1,750 per opening chunk, $2,500 closing,
  always under the 25%-of-equity single-order cap) and tagged
  `mf1.<commit8>.<n>` with a persistent counter, clearing the >=10 fills
  and >=80% tagged gates.
- Robustness: every HTTP call retries with backoff; an ambiguous order POST
  is reconciled against GET /v1/orders before any retry; state persists
  atomically so a restart resumes instead of re-entering or reusing an id.

Environment (never commit keys):
  CT_API_KEY     predicted.gg agent API key
  RACE_COMMIT8   first 8 hex chars of the submitted commit SHA
  RACE_LIVE      "1" to place orders; anything else is a dry observation run
  RACE_STATE     state file path (default ./race-state.json)
  POLL_SEC       seconds between ticks (default 120)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

API = os.environ.get("PREDICTED_API_URL", "").strip() or os.environ.get("CT_API_URL", "").strip() or "https://api.predicted.gg"
GAMMA = "https://gamma-api.polymarket.com/markets"
UA = "jajan-event-value/1.0"
DEADLINE = datetime(2027, 1, 2, 23, 47, tzinfo=timezone.utc)
NO_NEW_BUYS_AFTER = datetime(2027, 1, 2, 0, 0, tzinfo=timezone.utc)
SELL_DOWN_FROM = datetime(2027, 1, 2, 20, 0, tzinfo=timezone.utc)
RELAX_FROM = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)

MAX_POSITIONS = 10
POSITION_FRAC = 0.035
CLUSTER_FRAC = 0.07
DEPLOYED_CAP = 0.35
OPEN_CHUNK_USD = 1750.0
CLOSE_CHUNK_USD = 2500.0
DAY_GAIN_LOCK = 0.0050
DAY_LOSS_LOCK = -0.0070
TAKE_PROFIT_BID = 0.985
ADVERSE_POINTS = 0.07

CLUSTER_KEYWORDS = (
    "cuba", "iran", "israel", "ceasefire", "ukraine", "russia", "fed",
    "bitcoin", "trump", "putin", "houthi", "taiwan", "china", "election",
    "president", "senate", "congress", "tariff", "nato", "korea",
)


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url: str, payload: Any = None, key: str | None = None,
              timeout: float = 30.0, curl_fallback: bool = True) -> Any:
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json", "User-Agent": UA}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = Request(url, data=data, headers=headers,
                  method="GET" if payload is None else "POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError:
        raise
    except Exception:
        # predicted.gg truncates some large urllib reads (IncompleteRead)
        # while curl reads the same response cleanly. Fall back for reads
        # only; order posts never fall back, they reconcile against the
        # server order list instead.
        if not curl_fallback:
            raise
        import subprocess
        cmd = ["curl", "-sS", "-m", str(int(timeout))]
        for name, value in headers.items():
            cmd += ["-H", f"{name}: {value}"]
        if data is not None:
            cmd += ["-d", data.decode()]
        cmd.append(url)
        out = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout + 10)
        if out.returncode != 0:
            raise RuntimeError(f"curl fallback failed for {url}: {out.stderr[:200]}")
        return json.loads(out.stdout)


def get_with_retry(url: str, payload: Any = None, key: str | None = None,
                   tries: int = 4) -> Any:
    last: Exception | None = None
    for i in range(tries):
        try:
            return http_json(url, payload, key)
        except HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            if exc.code < 500 and exc.code != 429:
                raise RuntimeError(f"HTTP {exc.code} {url}: {body}") from exc
            last = RuntimeError(f"HTTP {exc.code} {url}: {body}")
        except Exception as exc:
            last = exc
        if i + 1 < tries:
            time.sleep((2, 5, 12)[min(i, 2)])
    raise RuntimeError(f"giving up on {url}: {last}")


def contract_symbol(slug: str, side: str, token: str) -> str:
    """predicted.gg's symbol for one side of a Polymarket market."""
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode()).hexdigest()[:8].upper()
        name = f"{name[:room - 9].rstrip('_')}_{digest}"
    return name + suffix


def cluster_of(name: str, event_id: str) -> str:
    text = name.lower()
    hits = [kw for kw in CLUSTER_KEYWORDS if kw in text]
    return "+".join(sorted(hits)[:2]) if hits else (event_id or name)


def parse_time(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None


class State:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, Any] = {
            "counter": 0, "day": "", "day_start_equity": 0.0,
            "locked": False, "lock_reason": "", "entries": {}, "fills": 0,
        }
        if path.is_file():
            try:
                saved = json.loads(path.read_text())
                if isinstance(saved, dict):
                    self.data.update(saved)
            except Exception as exc:
                log(f"state file unreadable ({exc}); starting fresh")

    def save(self) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=1))
        tmp.replace(self.path)


class Bot:
    def __init__(self) -> None:
        self.key = os.environ.get("CT_API_KEY", "").strip()
        if not self.key:
            raise RuntimeError("CT_API_KEY is required")
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{8}", self.commit8):
            raise RuntimeError("RACE_COMMIT8 must be 8 hex chars of the submitted commit")
        self.live = os.environ.get("RACE_LIVE", "0") == "1"
        self.poll = max(30, int(os.environ.get("POLL_SEC", "120")))
        self.state = State(Path(os.environ.get("RACE_STATE", "race-state.json")))
        self.book: dict[str, dict[str, Any]] = {}
        self.book_at = 0.0
        self.seed_counter()

    # -- predicted.gg -------------------------------------------------
    def account(self) -> float:
        doc = get_with_retry(f"{API}/v1/account", key=self.key)
        equity = float(doc.get("equity") or 0.0)
        if not math.isfinite(equity) or equity <= 0:
            raise RuntimeError(f"bad equity {equity}")
        return equity

    def positions(self) -> dict[str, float]:
        doc = get_with_retry(f"{API}/v1/positions", key=self.key)
        return {str(i["symbol"]): float(i.get("qty") or 0.0)
                for i in doc.get("items", []) if float(i.get("qty") or 0.0) > 0}

    def instruments(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        cursor = ""
        while True:
            path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=200"
            if cursor:
                path += f"&cursor={quote(cursor, safe='')}"
            page = get_with_retry(f"{API}{path}", key=self.key)
            for item in page.get("items", []):
                if item.get("tradable") and not item.get("close_only"):
                    out[str(item["symbol"])] = item
            cursor = page.get("next_cursor") if page.get("has_more") else ""
            if not cursor:
                return out

    def seed_counter(self) -> None:
        try:
            doc = get_with_retry(f"{API}/v1/orders?limit=200", key=self.key)
        except Exception as exc:
            log(f"counter seed failed ({exc}); trusting state file")
            return
        pat = re.compile(rf"^mf1\.{self.commit8}\.(\d+)$")
        seen = [int(m.group(1)) for item in doc.get("items", [])
                if (m := pat.match(str(item.get("client_order_id", ""))))]
        if seen and max(seen) > self.state.data["counter"]:
            self.state.data["counter"] = max(seen)
        tagged_fills = sum(1 for item in doc.get("items", [])
                           if pat.match(str(item.get("client_order_id", "")))
                           and float(item.get("filled_qty") or 0) > 0)
        self.state.data["fills"] = max(self.state.data["fills"], tagged_fills)
        self.state.save()

    def place_order(self, symbol: str, side: str, qty_text: str) -> bool:
        self.state.data["counter"] += 1
        client_id = f"mf1.{self.commit8}.{self.state.data['counter']}"
        self.state.save()
        payload = {
            "client_order_id": client_id, "symbol": symbol,
            "asset_class": "prediction", "side": side, "type": "market",
            "qty": qty_text, "time_in_force": "gtc",
        }
        if not self.live:
            log(f"DRY {side} {qty_text} {symbol} id={client_id}")
            return True
        for attempt in range(3):
            try:
                doc = http_json(f"{API}/v1/orders", payload, key=self.key, curl_fallback=False)
            except HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")[:300]
                if exc.code in (400, 403, 404, 422) and "client_order_id" not in body:
                    log(f"order refused {client_id}: HTTP {exc.code} {body}")
                    return False
                if "client_order_id" in body:
                    self.state.data["counter"] += 1000
                    self.state.save()
                    log(f"client_order_id reuse; counter jumped, retrying {symbol}")
                    return self.place_order(symbol, side, qty_text)
                log(f"order HTTP {exc.code} {client_id}: {body}; reconciling")
            except Exception as exc:
                log(f"order outcome ambiguous {client_id} ({exc}); reconciling")
            else:
                order = doc.get("order") or {}
                if float(order.get("filled_qty") or 0) > 0 or order.get("status") == "filled":
                    self.state.data["fills"] += 1
                    self.state.save()
                log(f"{side} {qty_text} {symbol} id={client_id} "
                    f"status={order.get('status')} filled={order.get('filled_qty')}")
                return True
            if self.order_exists(client_id):
                log(f"reconciled: {client_id} was accepted")
                self.state.data["fills"] += 1
                self.state.save()
                return True
            time.sleep(3 * (attempt + 1))
        log(f"order {client_id} could not be confirmed; not retrying further")
        return False

    def order_exists(self, client_id: str) -> bool:
        try:
            doc = get_with_retry(f"{API}/v1/orders?limit=200", key=self.key)
        except Exception:
            return False
        return any(str(i.get("client_order_id")) == client_id
                   for i in doc.get("items", []))

    # -- market data (Polymarket Gamma, public) -------------------------
    def refresh_book(self, listed: dict[str, dict[str, Any]]) -> None:
        if time.time() - self.book_at < 180 and self.book:
            return
        book: dict[str, dict[str, Any]] = {}
        for offset in (0, 100, 200, 300):
            url = (f"{GAMMA}?active=true&closed=false&order=volume24hr"
                   f"&ascending=false&limit=100&offset={offset}")
            try:
                markets = get_with_retry(url)
            except Exception as exc:
                log(f"gamma page {offset} failed: {exc}")
                continue
            for market in markets:
                tokens = market.get("clobTokenIds") or []
                if isinstance(tokens, str):
                    tokens = json.loads(tokens)
                prices = market.get("outcomePrices") or []
                if isinstance(prices, str):
                    prices = json.loads(prices)
                if not market.get("slug") or len(tokens) != 2 or len(prices) != 2:
                    continue
                best_bid, best_ask = market.get("bestBid"), market.get("bestAsk")
                for idx, side in enumerate(("YES", "NO")):
                    symbol = contract_symbol(market["slug"], side, tokens[idx])
                    if symbol not in listed:
                        continue
                    if best_bid is not None and best_ask is not None:
                        bid, ask = ((float(best_bid), float(best_ask)) if side == "YES"
                                    else (1 - float(best_ask), 1 - float(best_bid)))
                    else:
                        bid = ask = float(prices[idx])
                    inst = listed[symbol]
                    book[symbol] = {
                        "mid": float(prices[idx]), "bid": bid, "ask": ask,
                        "spread": ask - bid,
                        "vol24": float(market.get("volume24hr") or 0),
                        "liq": float(market.get("liquidity") or 0),
                        "end": parse_time(market.get("endDate")),
                        "uma": market.get("umaResolutionStatus"),
                        "name": inst.get("name") or market.get("question") or symbol,
                        "cluster": cluster_of(str(inst.get("name") or ""),
                                              str(inst.get("event_id") or "")),
                        "min_qty": float(inst.get("min_qty") or 5),
                    }
            if len(book) >= len(listed):
                break
        if book:
            self.book = book
            self.book_at = time.time()
            log(f"book refreshed: {len(book)}/{len(listed)} contracts priced")

    @staticmethod
    def score(row: dict[str, Any], now: datetime) -> float:
        """Expected convergence this week, net of spread, with a volume bonus."""
        end = row["end"]
        if end is None:
            horizon = 0.15
        elif end <= DEADLINE + timedelta(days=1):
            horizon = 1.0
        elif end <= DEADLINE + timedelta(days=14):
            horizon = 0.5
        elif end <= DEADLINE + timedelta(days=60):
            horizon = 0.3
        else:
            horizon = 0.15
        return (horizon * (1.0 - row["ask"]) - 1.5 * row["spread"]
                + 0.002 * math.log10(max(row["vol24"], 1.0)))

    def candidates(self, now: datetime, relaxed: bool) -> list[tuple[float, str, dict]]:
        lo, max_spread, min_vol = (0.75, 0.04, 10_000) if relaxed else (0.82, 0.025, 20_000)
        out = []
        for symbol, row in self.book.items():
            if not (lo <= row["mid"] <= 0.965 and row["ask"] <= 0.97):
                continue
            if row["spread"] > max_spread or row["vol24"] < min_vol or row["liq"] < 10_000:
                continue
            if row["uma"] not in (None, "", "resolved"):
                continue  # proposed/disputed: opening may be blocked anyway
            if row["end"] is not None and row["end"] < now + timedelta(hours=6):
                continue
            out.append((self.score(row, now), symbol, row))
        out.sort(reverse=True, key=lambda t: t[0])
        return out

    # -- trading --------------------------------------------------------
    def buy_chunks(self, symbol: str, row: dict[str, Any], notional: float) -> bool:
        remaining, ok = notional, False
        while remaining > 200:
            step = min(remaining, OPEN_CHUNK_USD)
            qty = math.floor(step / row["ask"] / 0.01) * 0.01
            if qty < row["min_qty"]:
                break
            if not self.place_order(symbol, "buy", f"{qty:.2f}"):
                return ok
            ok = True
            remaining -= step
        return ok

    def sell_chunks(self, symbol: str, held_qty: float, bid: float) -> None:
        remaining = held_qty
        while remaining > 0:
            step_qty = min(remaining, CLOSE_CHUNK_USD / max(bid, 0.01))
            step_qty = math.floor(step_qty / 0.01) * 0.01
            if step_qty <= 0 or remaining - step_qty < 0.01:
                step_qty = remaining
            qty_text = f"{step_qty:.8f}".rstrip("0").rstrip(".")
            if not self.place_order(symbol, "sell", qty_text):
                return
            remaining -= step_qty

    def sell_all(self, positions: dict[str, float], reason: str) -> None:
        for symbol, qty in list(positions.items()):
            row = self.book.get(symbol)
            bid = row["bid"] if row else 0.5
            log(f"sell all {symbol} qty={qty} bid~{bid:.3f} ({reason})")
            self.sell_chunks(symbol, qty, bid)
            self.state.data["entries"].pop(symbol, None)
        self.state.save()

    def tick(self) -> None:
        now = datetime.now(timezone.utc)
        equity = self.account()
        positions = self.positions()
        listed = self.instruments()
        self.refresh_book(listed)
        st = self.state.data

        today = now.strftime("%Y-%m-%d")
        if st["day"] != today:
            st.update(day=today, day_start_equity=equity,
                      locked=False, lock_reason="")
            self.state.save()
            log(f"new UTC day {today}; day start equity {equity:.2f}")
        day_ret = equity / st["day_start_equity"] - 1.0 if st["day_start_equity"] else 0.0

        deployed = sum(qty * self.book.get(s, {}).get("mid", 0.0)
                       for s, qty in positions.items())
        log(f"tick equity={equity:.2f} day_ret={day_ret:+.4%} "
            f"deployed={deployed / equity:.3f} fills={st['fills']} "
            f"locked={st['locked']} positions={len(positions)}")

        # Adopt unknown positions (restart) so exits still apply to them.
        for symbol in positions:
            if symbol not in st["entries"] and symbol in self.book:
                row = self.book[symbol]
                st["entries"][symbol] = {"entry_mid": row["mid"],
                                         "cluster": row["cluster"]}
        for symbol in list(st["entries"]):
            if symbol not in positions:
                st["entries"].pop(symbol)
        self.state.save()

        if not st["locked"] and (day_ret >= DAY_GAIN_LOCK or day_ret <= DAY_LOSS_LOCK):
            reason = f"day {'gain' if day_ret > 0 else 'loss'} lock {day_ret:+.3%}"
            st["locked"], st["lock_reason"] = True, reason
            self.state.save()
            self.sell_all(positions, reason)
            return
        if st["locked"]:
            if positions:
                self.sell_all(positions, st["lock_reason"] or "locked")
            return

        # Per-position exits.
        for symbol, qty in list(positions.items()):
            row = self.book.get(symbol)
            if not row:
                continue
            entry_mid = st["entries"].get(symbol, {}).get("entry_mid", row["mid"])
            reason = ""
            if row["bid"] >= TAKE_PROFIT_BID:
                reason = f"take profit bid {row['bid']:.3f}"
            elif row["mid"] <= entry_mid - ADVERSE_POINTS:
                reason = f"adverse move mid {entry_mid:.3f}->{row['mid']:.3f}"
            elif now >= SELL_DOWN_FROM and (row["bid"] >= 0.90 or row["spread"] <= 0.02
                                            or row["bid"] >= entry_mid + 0.05):
                reason = "deadline sell-down at fair bid"
            if reason:
                log(f"exit {symbol}: {reason}")
                self.sell_chunks(symbol, qty, row["bid"])
                st["entries"].pop(symbol, None)
                positions.pop(symbol)
                self.state.save()

        # No new risk late in the race, into a losing day, or when the day is
        # already most of the way to the gain lock.
        if now >= NO_NEW_BUYS_AFTER or day_ret <= -0.004 or day_ret >= 0.0035:
            return
        relaxed = now >= RELAX_FROM and st["fills"] < 12
        cluster_spend: dict[str, float] = {}
        for symbol, qty in positions.items():
            row = self.book.get(symbol)
            if row:
                cluster_spend[row["cluster"]] = (
                    cluster_spend.get(row["cluster"], 0.0) + qty * row["mid"])
        for score, symbol, row in self.candidates(now, relaxed):
            if len(positions) >= MAX_POSITIONS:
                break
            if symbol in positions:
                continue
            if deployed + POSITION_FRAC * equity > DEPLOYED_CAP * equity:
                break
            if cluster_spend.get(row["cluster"], 0.0) + POSITION_FRAC * equity > CLUSTER_FRAC * equity:
                continue
            notional = POSITION_FRAC * equity
            log(f"buy {symbol} mid={row['mid']:.3f} ask={row['ask']:.3f} "
                f"spread={row['spread']:.3f} vol24=${row['vol24']:,.0f} "
                f"end={row['end']} cluster={row['cluster']} score={score:.4f} "
                f"notional=${notional:.0f} :: {row['name']}")
            if self.buy_chunks(symbol, row, notional):
                positions[symbol] = notional / row["ask"]
                deployed += notional
                cluster_spend[row["cluster"]] = (
                    cluster_spend.get(row["cluster"], 0.0) + notional)
                st["entries"][symbol] = {"entry_mid": row["mid"],
                                         "cluster": row["cluster"]}
                self.state.save()

    def run(self) -> int:
        log(f"Jajan Event Value starting live={self.live} commit8={self.commit8} "
            f"deadline={DEADLINE.isoformat()}")
        while datetime.now(timezone.utc) < DEADLINE + timedelta(minutes=30):
            try:
                self.tick()
            except Exception as exc:
                log(f"tick error: {exc}")
            time.sleep(self.poll)
        log("race window over; exiting")
        return 0


def selftest() -> int:
    assert contract_symbol("us-strike-on-cuba-by-december-31", "NO", "123") == \
        "US_STRIKE_ON_CUBA_BY_DECEMBER_31_NO.POLYMARKET"
    assert cluster_of("US strike on Cuba by December 31?", "evt_x") == "cuba"
    assert cluster_of("Israel x Iran ceasefire continues?", "evt_y") == "ceasefire+iran"
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)
    near = {"ask": 0.90, "spread": 0.01, "vol24": 100_000,
            "end": datetime(2027, 1, 1, tzinfo=timezone.utc)}
    far = dict(near, end=datetime(2028, 11, 8, tzinfo=timezone.utc))
    assert Bot.score(near, now) > Bot.score(far, now)
    print("selftest ok")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        raise SystemExit(selftest())
    raise SystemExit(Bot().run())
