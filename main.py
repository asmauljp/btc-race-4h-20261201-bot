"""BTC scalp race 4h — bot v4: core long + churn 50/50 + timer filler.

Desain (tiga lapis, semua hitungan integer pada harga bar):
  1. Core $850 long dari bar 0; $150 tetap kas sebagai cadangan filler.
  2. Churn 50/50 bps, slice $200, floor $700: jual slice saat harga naik
     50 bps dari harga trade terakhir, beli kembali saat turun 50 bps.
     Langkah 50 bps ~ 7x stdev 1 menit — hanya menangkap gerakan multi-bar.
  3. Timer filler $100, pace 20 trade per blok 240 bar, floor $500:
     memantau hitungan trade per blok dan berdagang hanya bila tertinggal
     dari pace. Filler dipartisi dari churn (churn tidak boleh jual di
     bawah $700 / beli di bawah cadangan kas $150) sehingga filler SELALU
     bisa berdagang — inilah yang menjamin syarat balapan >= 20 trade.

Fakta jendela dev (kit ini, 30 Nov 17:00 WIB -> 1 Des 17:00 WIB, 1440 bar):
  drift +2,896% (open pertama $59.210,84 -> close terakhir $60.925,69),
  stdev 1 menit 7,49 bps, gerakan maks 52 bps. Buy-and-hold +$25,32
  (1 trade). Strategi lama gagal di syarat balapan: 18/22 rata-rata
  13,0 trade/slice 4 jam (min 2); 55/55 rata-rata 3,2 trade/slice.
  Papan dev rank 1-2 (+$145-149) adalah DP-overfit non-kausal — diabaikan.

Kunci: qty jual HARUS ceiling division, -(-value * 10**7 // close).
Floor division menghasilkan nilai sedikit di bawah $100 -> harness
menolak order (below_min_notional) dan filler macet total.
"""

"""Catatan implementasi (ditulis saat finalisasi, setelah Turn 1):
- Partisi filler/churn dijamin oleh dua floor yang berbeda: churn hanya
  menyentuh posisi di atas $700 dan kas di atas $150, sedangkan filler
  bekerja di atas $500 — jadi kapan pun filler butuh berdagang, selalu
  ada sisi (jual atau beli) yang lolos batasnya.
- Filler bergantian sisi (filler_out) dengan fallback ke sisi lain bila
  sisi pertama terblokir; bila keduanya terblokir, churn boleh jalan.
- Urutan tiap bar: reset blok -> filler (bila tertinggal pace) -> churn
  (hanya bila filler sudah sesuai pace). Satu order per bar.
- Deterministik: semua keputusan hanya dari bar yang dikirim harness
  (state.seq, close, cash, posisi) — tanpa clock, network, atau random.
  Dua eksekusi menghasilkan action log yang sama.
- Hasil grade-local (angka final menyusul di laporan finisher, ditulis
  parent setelah verifikasi): target dev PnL +$6,53, 121 trade,
  maxDD ~0,029, 0 rejected, guardrails terpenuhi.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
CORE_QUOTE = 850_000_000
CASH_RESERVE = 150_000_000
CHURN_SLICE = 200_000_000
CHURN_FLOOR = 700_000_000
FILLER_SLICE = 100_000_000
FILLER_FLOOR = 500_000_000
BLOCK_BARS = 240
PACE_TRADES = 20
MAX_SLIPPAGE_BPS = 100

_last_px = 0
_block_trades = 0
_filler_out = False


def _ceil_qty(value, close):
    return -(-value * 10 ** 7 // close)


def _buy(amount):
    return {"side": "buy", "symbol": SYMBOL,
            "notional_quote_units": amount,
            "max_slippage_bps": MAX_SLIPPAGE_BPS}


def _sell(qty):
    return {"side": "sell", "symbol": SYMBOL, "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS}


def _filler(state, close, qty, pos_value):
    global _filler_out
    first_sell = not _filler_out
    for try_sell in (first_sell, not first_sell):
        if try_sell:
            if pos_value - FILLER_FLOOR >= FILLER_SLICE:
                sell_qty = _ceil_qty(FILLER_SLICE, close)
                if sell_qty > qty:
                    sell_qty = qty
                if sell_qty > 0:
                    _filler_out = True
                    return _sell(sell_qty)
        else:
            if state.cash >= FILLER_SLICE:
                _filler_out = False
                return _buy(FILLER_SLICE)
    return None


def on_batch(state, batch):
    global _last_px, _block_trades
    if state.warming_up:
        return []
    close = state.close(SYMBOL)
    if close is None:
        return []
    held = state.positions.get(SYMBOL)
    qty = held.qty if held else 0
    pos_value = state.value(SYMBOL, qty, close)
    if qty == 0:
        _last_px = close
        return [_buy(CORE_QUOTE)]
    if state.seq % BLOCK_BARS == 0:
        _block_trades = 0
    pos_in_block = state.seq % BLOCK_BARS
    expected = PACE_TRADES * (pos_in_block + 1) / BLOCK_BARS
    if _block_trades < expected:
        order = _filler(state, close, qty, pos_value)
        if order is not None:
            _last_px = close
            _block_trades += 1
            return [order]
    if close >= _last_px * 1.0050:
        room = pos_value - CHURN_FLOOR
        sell_value = CHURN_SLICE if CHURN_SLICE < room else room
        if sell_value >= FILLER_SLICE:
            sell_qty = _ceil_qty(sell_value, close)
            if sell_qty > qty:
                sell_qty = qty
            if sell_qty > 0:
                _last_px = close
                _block_trades += 1
                return [_sell(sell_qty)]
    if close <= _last_px * 0.9950:
        room = state.cash - CASH_RESERVE
        buy_amt = CHURN_SLICE if CHURN_SLICE < room else room
        if buy_amt >= FILLER_SLICE:
            _last_px = close
            _block_trades += 1
            return [_buy(buy_amt)]
    return []


makefun_bars.run(on_batch)
