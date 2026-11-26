"""Aktienkurse fuer den Kurs-Chip - Datenquelle Yahoo Finance.

Die Chart-Schnittstelle von Yahoo Finance braucht keinen API-Schluessel. Pro
Ticker liefert sie den letzten Kurs, den Schlusskurs des Vortags und die
Handelswaehrung. Kurse in anderen Waehrungen werden ueber den passenden
Wechselkurs (z. B. ``USDEUR=X``) in Euro umgerechnet; die Veraenderung in
Prozent bezieht sich auf den Vortagesschluss in der Handelswaehrung, zeigt
also die Bewegung der Aktie selbst und nicht die des Wechselkurses.

Abgefragt wird in einem eigenen Thread, damit die Oberflaeche nie auf das Netz
wartet. Die Ticker sind Yahoo-Symbole: ``AAPL``, ``SAP.DE`` (Xetra),
``BTC-EUR`` usw.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

REFRESH_SECONDS = 120.0     # Abfragetakt
RETRY_SECONDS = 30.0        # nach einem Fehler frueher nachfragen
STALE_SECONDS = 1800.0      # aelter als eine halbe Stunde -> lieber Strich als alter Kurs
TIMEOUT_SECONDS = 10.0

API = "https://query1.finance.yahoo.com/v8/finance/chart/"
# Firmenlogos als quadratische Kacheln; die zweite Quelle springt ein, wenn die
# erste einen Ticker nicht kennt. Fuer Krypto & Co. gibt es keins.
LOGO_APIS = (
    "https://assets.parqet.com/logos/symbol/{}?format=png",
    "https://financialmodelingprep.com/image-stock/{}.png",
)
# Ohne Browser-Kennung antwortet Yahoo mit 429.
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


@dataclass(frozen=True)
class Quote:
    symbol: str
    name: str
    price: float            # in der Handelswaehrung
    currency: str
    price_eur: float
    change_percent: float | None    # gegenueber dem Vortagesschluss
    time: float             # Zeitpunkt des Kurses (Unix)


def normalize(symbols) -> list[str]:
    """Bereinigt eine Ticker-Liste: gross, ohne Leerzeichen, ohne Doppelte."""
    result: list[str] = []
    for symbol in symbols or []:
        symbol = str(symbol).strip().upper()
        if symbol and symbol not in result:
            result.append(symbol)
    return result


def _meta(symbol: str) -> dict:
    url = API + urllib.parse.quote(symbol) + "?range=1d&interval=1d"
    request = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data["chart"]["result"][0]["meta"]


def _rate_to_eur(currency: str, cache: dict[str, float]) -> float:
    if currency == "EUR":
        return 1.0
    if currency not in cache:
        cache[currency] = float(_meta(f"{currency}EUR=X")["regularMarketPrice"])
    return cache[currency]


def fetch_quote(symbol: str, rates: dict[str, float] | None = None) -> Quote:
    """Holt einen Kurs. Wirft ``LookupError`` bei unbekanntem Ticker, sonst
    die ueblichen Netz-/Formatfehler."""
    try:
        meta = _meta(symbol)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise LookupError(f"Ticker {symbol} unbekannt") from exc
        raise
    price = float(meta["regularMarketPrice"])
    currency = str(meta.get("currency") or "EUR")

    # London notiert in Pence ("GBp"), Johannesburg in Cent ("ZAc") - Yahoo
    # kennzeichnet Hundertstel durch den Kleinbuchstaben am Ende.
    unit, major = 1.0, currency
    if len(currency) == 3 and currency[2].islower():
        unit, major = 0.01, currency.upper()
    price_eur = price * unit * _rate_to_eur(major, rates if rates is not None else {})

    previous = meta.get("chartPreviousClose") or meta.get("previousClose")
    change = (price / float(previous) - 1.0) * 100.0 if previous else None
    return Quote(
        symbol=symbol,
        name=str(meta.get("longName") or meta.get("shortName") or symbol).strip(),
        price=price, currency=currency, price_eur=price_eur,
        change_percent=change,
        time=float(meta.get("regularMarketTime") or time.time()),
    )


# Yahoo haengt die Boerse als Endung an, TradingView stellt sie voran.
_TRADINGVIEW_EXCHANGES = {
    "DE": "XETR", "F": "FWB", "L": "LSE", "PA": "EURONEXT", "AS": "EURONEXT",
    "BR": "EURONEXT", "LS": "EURONEXT", "MI": "MIL", "MC": "BME", "SW": "SIX",
    "VI": "VIE", "ST": "OMXSTO", "CO": "OMXCOP", "HE": "OMXHEX", "OL": "OSL",
    "TO": "TSX", "HK": "HKEX", "T": "TSE", "AX": "ASX",
}
_CURRENCIES = {"EUR", "USD", "GBP", "CHF", "JPY", "USDT", "USDC", "BTC"}


def tradingview_symbol(symbol: str) -> str:
    """Yahoo-Ticker -> TradingView-Symbol: ``SAP.DE`` -> ``XETR:SAP``,
    ``BTC-EUR`` -> ``BTCEUR``, ``BRK-B`` -> ``BRK.B``; US-Werte bleiben."""
    base, dot, suffix = symbol.rpartition(".")
    if dot and suffix in _TRADINGVIEW_EXCHANGES:
        return f"{_TRADINGVIEW_EXCHANGES[suffix]}:{base}"
    left, dash, right = symbol.partition("-")
    if dash and right in _CURRENCIES:       # Krypto-Paar
        return left + right
    return symbol.replace("-", ".")         # Aktiengattung, z. B. BRK-B


def tradingview_url(symbol: str) -> str:
    return ("https://www.tradingview.com/chart/?symbol="
            + urllib.parse.quote(tradingview_symbol(symbol), safe=""))


def fetch_icon(symbol: str) -> bytes | None:
    """Logo als Bilddatei - ``None``, wenn keine Quelle den Ticker kennt.
    Wirft bei Netzfehlern (dann lohnt ein spaeterer Versuch)."""
    for template in LOGO_APIS:
        request = urllib.request.Request(
            template.format(urllib.parse.quote(symbol)), headers=_HEADERS
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                data = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            raise
        if data:
            return data
    return None


def _german(value: float, decimals: int) -> str:
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def format_price(value: float) -> str:
    """"312,15 €" - bei grossen Werten ohne, bei Pennystocks mit mehr Stellen."""
    if abs(value) >= 10000:
        return _german(value, 0) + " €"
    if abs(value) < 1:
        return _german(value, 4) + " €"
    return _german(value, 2) + " €"


def format_change(percent: float | None) -> str:
    """"+1,25 %" / "−0,40 %" - leer, wenn kein Vortageskurs bekannt ist."""
    if percent is None:
        return ""
    sign = "+" if percent >= 0 else "−"
    return f"{sign}{_german(abs(percent), 2)} %"


class Stocks:
    def __init__(self, symbols, on_update=None) -> None:
        self._symbols = normalize(symbols)
        self._on_update = on_update

        self._lock = threading.Lock()
        self._quotes: dict[str, Quote] = {}
        self._errors: dict[str, str] = {}
        self._fetched_at: dict[str, float] = {}     # time.monotonic() des letzten Erfolgs
        self._icons: dict[str, bytes | None] = {}   # None = es gibt kein Logo

        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ #
    # Steuerung
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._worker, name="stocks", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def refresh(self) -> None:
        self._wake.set()

    @property
    def symbols(self) -> list[str]:
        with self._lock:
            return list(self._symbols)

    def set_symbols(self, symbols) -> None:
        with self._lock:
            self._symbols = normalize(symbols)
        self.refresh()

    # ------------------------------------------------------------------ #
    # Anzeige
    # ------------------------------------------------------------------ #

    def quote(self, symbol: str) -> Quote | None:
        """Der letzte Kurs - ``None`` ohne frische Daten."""
        with self._lock:
            fetched = self._fetched_at.get(symbol)
            if fetched is None or time.monotonic() - fetched > STALE_SECONDS:
                return None
            return self._quotes.get(symbol)

    def icon(self, symbol: str) -> bytes | None:
        """Das Firmenlogo als Bilddatei - ``None``, solange oder falls es keins gibt."""
        with self._lock:
            return self._icons.get(symbol)

    def lines(self, symbol: str) -> tuple[str, str]:
        """(Titel, Untertitel) fuer die Sprechblase."""
        quote = self.quote(symbol)
        with self._lock:
            error = self._errors.get(symbol)
        if quote is None:
            return symbol, error or "Kurs wird geladen …"
        parts = [format_price(quote.price_eur)]
        if quote.change_percent is not None:
            parts.append(format_change(quote.change_percent))
        if quote.currency != "EUR":
            parts.append(f"{_german(quote.price, 2)} {quote.currency}")
        parts.append("Stand " + time.strftime("%d.%m. %H:%M", time.localtime(quote.time)))
        if error:
            parts.append("offline")
        return f"{quote.name} ({symbol})", " · ".join(parts)

    # ------------------------------------------------------------------ #
    # Intern
    # ------------------------------------------------------------------ #

    def _worker(self) -> None:
        while not self._stop.is_set():
            wait = REFRESH_SECONDS if self._fetch_all() else RETRY_SECONDS
            if self._on_update is not None:
                try:
                    self._on_update()
                except Exception:
                    pass
            self._wake.wait(wait)
            self._wake.clear()

    def _fetch_all(self) -> bool:
        ok = True
        rates: dict[str, float] = {}    # Wechselkurse je Durchlauf nur einmal holen
        for symbol in self.symbols:
            if self._stop.is_set():
                break
            try:
                quote = fetch_quote(symbol, rates)
            except LookupError as exc:
                with self._lock:
                    self._errors[symbol] = str(exc)
                continue    # ein Tippfehler soll die Abfrage nicht beschleunigen
            except (urllib.error.URLError, OSError, ValueError, KeyError,
                    TypeError, IndexError) as exc:
                message = getattr(exc, "reason", None) or exc
                print(f"Kurs {symbol} nicht abgerufen: {message}", file=sys.stderr)
                with self._lock:
                    self._errors[symbol] = "Kurs nicht abrufbar"
                ok = False
                continue
            with self._lock:
                self._quotes[symbol] = quote
                self._fetched_at[symbol] = time.monotonic()
                self._errors.pop(symbol, None)
                known = symbol in self._icons
            if not known:       # Logos aendern sich nicht - einmal pro Start genuegt
                try:
                    icon = fetch_icon(symbol)
                except (urllib.error.URLError, OSError) as exc:
                    print(f"Logo {symbol} nicht abgerufen: {exc}", file=sys.stderr)
                else:
                    with self._lock:
                        self._icons[symbol] = icon
        return ok


if __name__ == "__main__":
    for ticker in sys.argv[1:] or ["AAPL", "SAP.DE", "BTC-EUR"]:
        q = fetch_quote(ticker)
        print(ticker, format_price(q.price_eur), format_change(q.change_percent), q.name)
