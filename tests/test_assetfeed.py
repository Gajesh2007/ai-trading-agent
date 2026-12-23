"""Tests for the optional AssetFeed crowd tool. All HTTP calls are mocked."""

import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

import requests

# config_loader refuses to import without these; the values are never sent anywhere.
os.environ.setdefault("TAAPI_API_KEY", "test-taapi")
os.environ.setdefault("OPENROUTER_API_KEY", "test-openrouter")

from src.agent.decision_maker import TradingAgent  # noqa: E402
from src.config_loader import CONFIG  # noqa: E402
from src.indicators.assetfeed_client import AssetFeedClient  # noqa: E402

LAST = date.today() - timedelta(days=2)
DATES = [(LAST - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
MENTIONS = [120, 135, 90, 60, 55, 140, 150]
INDEX = [41, 44, None, 52, 58, 61, None]


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status
        self.text = json.dumps(payload)

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error", response=self)


def chart(values, name="Bitcoin"):
    series = [{"date": d, "value": v} for d, v in zip(DATES, values)]
    asset = {"class": "crypto", "identifier": name.lower(), "name": name}
    return FakeResponse({"success": True, "data": {"asset": asset, "series": series}, "meta": None})


def search(*coins):
    return FakeResponse({"success": True, "data": list(coins), "meta": {"has_more": False}})


BITCOIN = {"id": 1, "symbol": "BTC", "name": "Bitcoin"}
COPYCAT = {"id": 9, "symbol": "BTC", "name": "Other"}
WRAPPED = {"id": 2, "symbol": "WBTC", "name": "Wrapped Bitcoin"}


class FakeAPI:
    """Stands in for requests.get and remembers every call."""

    def __init__(self, coins=(WRAPPED, BITCOIN, COPYCAT), failures=None):
        self.coins = coins
        self.failures = failures or {}
        self.calls = []

    def __call__(self, url, params=None, headers=None, timeout=None):
        endpoint = url.rsplit("/", 1)[-1]
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        key = params.get("kind", endpoint)
        if key in self.failures:
            return self.failures[key]
        if endpoint == "search_cryptos":
            return search(*self.coins)
        return chart(MENTIONS if params["kind"] == "mentions" else INDEX)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class ClientTests(unittest.TestCase):
    def fetch(self, api, asset="BTC", client=None):
        client = client or AssetFeedClient("test-key")
        with patch("requests.get", api):
            return client.get_crowd(asset)

    def test_returns_seven_days_of_mentions_and_index_for_the_ranked_coin(self):
        api = FakeAPI()

        result = self.fetch(api)

        self.assertEqual(result["asset"], "BTC")
        self.assertEqual(result["name"], "Bitcoin")
        self.assertEqual([p["value"] for p in result["mentions_per_day"]], MENTIONS)
        self.assertEqual(result["mentions_per_day"][-1]["date"], LAST.isoformat())
        charts = [p for url, p, _ in api.calls if url.endswith("get_chart_data")]
        self.assertEqual(
            charts,
            [
                {"class": "crypto", "identifier": "BTC", "kind": "mentions", "days": 7},
                {"class": "crypto", "identifier": "BTC", "kind": "index", "days": 7},
            ],
        )
        for url, _, headers in api.calls:
            self.assertTrue(url.startswith("https://api.assetfeed.com/api/v2/"))
            self.assertEqual(headers["Authorization"], "Bearer test-key")

    def test_null_sentiment_day_stays_null(self):
        result = self.fetch(FakeAPI())

        self.assertEqual([p["value"] for p in result["sentiment_index"]], INDEX)

    def test_pair_and_lowercase_names_are_accepted(self):
        self.assertEqual(self.fetch(FakeAPI(), "btc/USDT")["asset"], "BTC")

    def test_unknown_symbol_is_an_error_and_fetches_no_chart(self):
        api = FakeAPI(coins=(WRAPPED,))

        result = self.fetch(api)

        self.assertIn("no coin", result["error"])
        self.assertEqual(len(api.calls), 1)

        # A chart of another coin than the one the search found is not used.
        other = FakeAPI(failures={"mentions": chart(MENTIONS, name="Another coin")})
        self.assertIn("no coin", self.fetch(other)["error"])

    def test_missing_index_keeps_the_mentions(self):
        api = FakeAPI(failures={"index": FakeResponse({"success": False}, 422)})

        result = self.fetch(api)

        self.assertEqual(len(result["mentions_per_day"]), 7)
        self.assertEqual(result["sentiment_index"], [])

    def test_http_error_is_reported_without_the_key(self):
        body = {"success": False, "error": {"code": "rate_limited"}}
        api = FakeAPI(failures={"mentions": FakeResponse(body, 429)})

        result = self.fetch(api)

        self.assertIn("too many requests", result["error"])
        self.assertNotIn("test-key", result["error"])

    def test_refusals_are_explained(self):
        # status and body code as the API sends them
        cases = [
            (401, "invalid_api_key", "rejected the API key"),
            (403, "tier_restricted", "does not include that many days, use 7 or fewer"),
            (429, "credits_exhausted", "no requests left for now"),
            (429, "insufficient_credits", "no requests left for now"),
            (429, "member_limit_reached", "no requests left for now"),
            (429, "rate_limited", "too many requests for now"),
        ]
        for status, code, expected in cases:
            body = FakeResponse({"success": False, "error": {"code": code}}, status)
            with self.subTest(code=code), self.assertLogs(level="WARNING") as logs:
                result = self.fetch(FakeAPI(failures={"search_cryptos": body}))
            self.assertIn(expected, result["error"])
            self.assertIn(expected, logs.output[0])
            self.assertNotIn("test-key", result["error"])

    def test_days_can_be_raised(self):
        api = FakeAPI()

        self.fetch(api, client=AssetFeedClient("test-key", days="30"))

        self.assertEqual([p["days"] for url, p, _ in api.calls if url.endswith("get_chart_data")], [30, 30])

    def test_days_the_api_does_not_have_are_explained_without_a_request(self):
        api = FakeAPI()

        result = self.fetch(api, client=AssetFeedClient("test-key", days="45"))

        self.assertIn("ASSETFEED_DAYS must be one of", result["error"])
        self.assertEqual(api.calls, [])

    def test_unexpected_reply_is_an_error(self):
        api = FakeAPI(failures={"mentions": FakeResponse({"success": True, "data": None})})

        self.assertIn("error", self.fetch(api))

    def test_repeated_questions_reuse_the_answer_until_it_expires(self):
        api, clock = FakeAPI(), Clock()
        client = AssetFeedClient("test-key", clock=clock)

        self.fetch(api, client=client)
        self.fetch(api, client=client)
        self.assertEqual(len(api.calls), 3)

        clock.now += 12 * 3600 + 1
        self.fetch(api, client=client)
        self.assertEqual(len(api.calls), 5)  # both charts again, the coin is kept

    def test_failure_is_retried_only_after_a_pause(self):
        api = FakeAPI(failures={"mentions": FakeResponse({}, 500)})
        clock = Clock()
        client = AssetFeedClient("test-key", clock=clock)

        self.fetch(api, client=client)
        self.fetch(api, client=client)
        self.assertEqual(len(api.calls), 2)

        clock.now += 15 * 60 + 1
        api.failures = {}
        self.assertNotIn("error", self.fetch(api, client=client))


def llm_reply(message):
    return FakeResponse({"choices": [{"message": message}]})


TOOL_CALL = {
    "role": "assistant",
    "content": None,
    "tool_calls": [
        {
            "id": "call-1",
            "type": "function",
            "function": {"name": "fetch_assetfeed_crowd", "arguments": '{"asset": "BTC"}'},
        }
    ],
}
FINAL = {"role": "assistant", "content": json.dumps({"reasoning": "ok", "trade_decisions": []})}


class AgentTests(unittest.TestCase):
    def setUp(self):
        # The agent writes llm_requests.log into the working directory.
        self.previous = os.getcwd()
        self.tmp = tempfile.TemporaryDirectory()
        os.chdir(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.chdir, self.previous)

    def run_agent(self, key, replies):
        sent = []

        def post(url, headers=None, json=None, timeout=None):
            sent.append(__import__("copy").deepcopy(json))
            return replies.pop(0)

        with patch.dict(CONFIG, {"assetfeed_api_key": key, "assetfeed_days": None}), \
                patch("requests.post", post), patch("requests.get", FakeAPI()):
            result = TradingAgent().decide_trade(["BTC"], "{}")
        return result, sent

    def test_tool_is_not_offered_without_a_key(self):
        _, sent = self.run_agent(None, [llm_reply(FINAL)])

        names = [t["function"]["name"] for t in sent[0]["tools"]]
        self.assertEqual(names, ["fetch_taapi_indicator"])

    def test_model_can_call_the_tool_and_gets_the_data(self):
        result, sent = self.run_agent("test-key", [llm_reply(TOOL_CALL), llm_reply(FINAL)])

        names = [t["function"]["name"] for t in sent[0]["tools"]]
        self.assertEqual(names, ["fetch_taapi_indicator", "fetch_assetfeed_crowd"])
        answer = sent[1]["messages"][-1]
        self.assertEqual((answer["role"], answer["tool_call_id"]), ("tool", "call-1"))
        self.assertEqual(len(json.loads(answer["content"])["mentions_per_day"]), 7)
        self.assertEqual(result["reasoning"], "ok")


if __name__ == "__main__":
    unittest.main()
