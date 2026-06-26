"""Optional pre-trade verification via invinoveritas /review (default OFF).

Before an order is placed, this asks an *independent* reviewer for a
capital-scale-aware second opinion on the proposed trade (artifact_type
``"trade"``). It is designed to never get in the way:

* **default OFF** — inactive unless ``INVINOVERITAS_API_KEY`` is set;
* **fail-open** — any error (network, timeout, 402, 5xx, bad JSON) lets the
  trade proceed. Verification can never block your bot by failing;
* **log-only** — it records the verdict via the caller's event log and does
  NOT skip trades unless ``INVINOVERITAS_REVIEW_BLOCK`` is also enabled.

Enable
------
1. Register (free) and fund a key::

       curl -s -X POST https://api.babyblueviper.com/register \\
            -H 'Content-Type: application/json' -d '{"label":"nocturne"}'
       # -> returns api_key; fund it via Lightning / USDC (x402) / card

2. Put ``INVINOVERITAS_API_KEY=<api_key>`` in ``.env``.
3. (optional) ``INVINOVERITAS_REVIEW_BLOCK=1`` to actually skip trades the
   reviewer rejects (default: observe only).

The reviewer is the same independent ``/review`` the invinoveritas team
dogfoods on its own live Hyperliquid account; verdicts are signed and
recomputable (``/prove`` + ``/ledger``).
"""

import os
import aiohttp

_BASE_URL = os.getenv("INVINOVERITAS_BASE_URL", "https://api.babyblueviper.com").rstrip("/")
_TIMEOUT_S = 8


def _enabled() -> bool:
    return bool(os.getenv("INVINOVERITAS_API_KEY", "").strip())


def _block_on_reject() -> bool:
    return os.getenv("INVINOVERITAS_REVIEW_BLOCK", "").strip().lower() in {"1", "true", "yes", "on"}


async def review_trade(asset, action, amount, price, *, context=None, session=None):
    """Return a normalized verdict dict, or ``None`` if disabled / on any failure.

    On success::

        {"verdict": "approve" | "approve_with_concerns" | "reject",
         "confidence": float, "summary": str, "issues": list, "block": bool}

    ``block`` is True only when the verdict is ``"reject"`` AND
    ``INVINOVERITAS_REVIEW_BLOCK`` is enabled. ``None`` (the disabled / error
    case) means "proceed as normal" — the caller treats it as a no-op.
    """
    if not _enabled():
        return None

    api_key = os.getenv("INVINOVERITAS_API_KEY", "").strip()
    artifact = (
        f"{str(action).upper()} {asset}: size {amount} at ~{price} mark. "
        f"Proposed entry from an LLM trading agent on Hyperliquid."
    )
    payload = {
        "artifact": artifact,
        "artifact_type": "trade",
        "context": (context or "")[:4000],
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    own_session = session is None
    try:
        if own_session:
            session = aiohttp.ClientSession()
        timeout = aiohttp.ClientTimeout(total=_TIMEOUT_S)
        async with session.post(
            f"{_BASE_URL}/review", json=payload, headers=headers, timeout=timeout
        ) as resp:
            if resp.status != 200:
                # 402 = key needs funding, 5xx = upstream issue, etc. Fail open.
                return None
            data = await resp.json()
    except Exception:
        # Never let verification break trading.
        return None
    finally:
        if own_session and session is not None:
            await session.close()

    verdict = str(data.get("verdict", "")).lower()
    return {
        "verdict": data.get("verdict", "unknown"),
        "confidence": data.get("confidence"),
        "summary": data.get("summary", ""),
        "issues": data.get("issues", []),
        "block": verdict == "reject" and _block_on_reject(),
    }
