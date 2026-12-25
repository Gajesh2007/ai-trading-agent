"""Optional daily crowd data (mention counts and sentiment) from AssetFeed."""

import logging
import time

import requests

BASE_URL = "https://api.assetfeed.com/api/v2/"
DAYS = 7
# The windows the API accepts. What a key may ask for depends on the key.
DAY_CHOICES = (3, 7, 14, 30, 90, 180, 365)
# The figures are daily, while the trading loop asks every few minutes.
CACHE_SECONDS = 12 * 3600
RETRY_SECONDS = 15 * 60

NOTES = (
    "Daily figures (UTC) on how often people write about the coin and in what tone. "
    "The newest day can be a day or two old. sentiment_index runs from 0 (very bearish) "
    "to 100 (very bullish); null means too few posts to tell, not zero. "
    "Background context only: not a trading signal, and it has no prices."
)


def _explain(response) -> str:
    """Say what happened, and what to do, for a refused request."""
    try:
        code = response.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        code = None
    status = response.status_code
    if status == 401:
        return "AssetFeed rejected the API key. Check ASSETFEED_API_KEY."
    if code == "tier_restricted":
        return "AssetFeed: this key does not include that many days, use 7 or fewer (ASSETFEED_DAYS)."
    if code in ("credits_exhausted", "insufficient_credits", "member_limit_reached"):
        return "AssetFeed: this key has no requests left for now."
    if status == 429:
        return "AssetFeed: too many requests for now. Try again later."
    return f"AssetFeed request failed: HTTP {status}"


class AssetFeedClient:
    """Fetches recent crowd data for a coin and caches it."""

    def __init__(self, api_key: str, days=None, clock=time.monotonic):
        self.api_key = api_key
        self.days = str(days or DAYS).strip()
        self._clock = clock
        self._coins: dict = {}
        self._answers: dict = {}

    def _get(self, endpoint: str, params: dict):
        resp = requests.get(
            BASE_URL + endpoint,
            params=params,
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json()["data"]

    def _find_coin(self, symbol: str) -> dict | None:
        """Turn a ticker into the coin AssetFeed ranks highest under it."""
        if symbol not in self._coins:
            found = self._get("search_cryptos", {"query": symbol})
            matches = [c for c in found if str(c.get("symbol", "")).upper() == symbol]
            if not matches:
                return None
            self._coins[symbol] = matches[0]  # the API lists the best ranked coin first
        return self._coins[symbol]

    def _series(self, coin: dict, kind: str) -> list | None:
        """Daily points, or ``None`` when the reply is about another coin."""
        symbol = str(coin["symbol"]).upper()
        params = {"class": "crypto", "identifier": symbol, "kind": kind, "days": int(self.days)}
        try:
            data = self._get("get_chart_data", params)
        except requests.HTTPError as exc:
            if exc.response.status_code == 422:  # nothing of this kind for this coin
                return []
            raise
        if data["asset"]["name"] != coin["name"]:
            return None
        return [{"date": p["date"], "value": p["value"]} for p in data["series"]]

    def _fetch(self, symbol: str) -> dict:
        missing = {"error": f"AssetFeed has no coin with the symbol {symbol}"}
        coin = self._find_coin(symbol)
        if coin is None:
            return missing
        mentions = self._series(coin, "mentions")
        index = self._series(coin, "index")
        if mentions is None or index is None:
            return missing
        return {
            "asset": symbol,
            "name": coin["name"],
            "mentions_per_day": mentions,
            "sentiment_index": index,
            "notes": NOTES,
        }

    def get_crowd(self, asset: str) -> dict:
        """Return recent crowd data for ``asset``, or ``{"error": ...}``.

        Accepts a ticker ("BTC") or a pair ("BTC/USDT"). Never raises for API
        problems, so a failed lookup cannot stop the trading loop.
        """
        symbol = str(asset).split("/")[0].strip().upper()
        if self.days not in [str(choice) for choice in DAY_CHOICES]:
            choices = ", ".join(str(choice) for choice in DAY_CHOICES)
            answer = {"error": f"AssetFeed: ASSETFEED_DAYS must be one of {choices}."}
            logging.warning("%s", answer["error"])
            return answer
        now = self._clock()
        cached = self._answers.get(symbol)
        if cached and now < cached[0]:
            return cached[1]
        try:
            answer = self._fetch(symbol)
        except requests.HTTPError as exc:
            answer = {"error": _explain(exc.response)}
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
            answer = {"error": f"AssetFeed request failed: {type(exc).__name__}"}
        if "error" in answer:
            logging.warning("%s (%s)", answer["error"], symbol)
            lifetime = RETRY_SECONDS
        else:
            lifetime = CACHE_SECONDS
        self._answers[symbol] = (now + lifetime, answer)
        return answer
