from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable, Mapping, Sequence

import requests


# ---------------------------------------------------------------------------
# Tunable scoring constants
# ---------------------------------------------------------------------------
# Keep these near the top so you can tweak behavior without digging through
# the evaluator. These are starter heuristics, not "correct" market truths.
BASE_SCORE = 50.0
ACCEPT_THRESHOLD = 65.0
DECLINE_THRESHOLD = 40.0

VALUE_SCORE_WEIGHT = 0.60          # +10% effective value ~= +6 score
DEMAND_POINT_WEIGHT = 4.0         # one demand tier ~= 4 score
UPGRADE_BONUS = 8.0               # upgrades can justify a modest value loss
DOWNGRADE_EXPECTED_OP_PENALTY = 4.0
ITEM_SIZE_WEIGHT = 8.0
PROJECTED_RECEIVE_PENALTY = 25.0
PROJECTED_GIVE_BONUS = 10.0
RARE_RECEIVE_UNCERTAINTY_PENALTY = 4.0

# These are placeholders for the database you plan to build later.
# Keys are asset IDs and values are your own estimate of what the item is
# actually trading for. Integer keys keep the type consistent everywhere.
ESTIMATED_VALUES: dict[int, int] = {
    583721561: 14999,
    10159622004: 13200,
    16477149823: 9500,
    19027209: 6600,
    46357082: 41000,
}

DEMAND_NAMES = {
    -1: "none",
    0: "terrible",
    1: "low",
    2: "normal",
    3: "high",
    4: "amazing",
}

ROLIMONS_ITEM_ENDPOINTS = (
    "https://api.rolimons.com/items/v2/itemdetails",
    "https://api.rolimons.com/items/v1/itemdetails",
    "https://www.rolimons.com/itemapi/itemdetails",  # legacy fallback
)


class MarketDataError(RuntimeError):
    """Raised when market data cannot be fetched or understood."""


class ItemNotFoundError(KeyError):
    """Raised when an asset ID is not present in the current catalog."""


@dataclass(frozen=True)
class ItemSnapshot:
    asset_id: int
    name: str
    acronym: str
    rap: int
    roli_value: int | None
    default_value: int
    demand_name: str
    demand_score: int
    projected: bool
    rare: bool

    @property
    def base_value(self) -> int:
        """Value used when no custom estimate exists.

        Assigned Rolimons Value is preferred. RAP is used for RAP-only items.
        default_value is a final defensive fallback for malformed/missing data.
        """
        if self.roli_value is not None and self.roli_value > 0:
            return self.roli_value
        if self.rap > 0:
            return self.rap
        return max(self.default_value, 0)


@dataclass(frozen=True)
class EvaluatedItem:
    asset_id: int
    name: str
    rap: int
    roli_value: int | None
    base_value: int
    effective_value: int
    effective_value_source: str
    demand_name: str
    demand_score: int
    projected: bool
    rare: bool


@dataclass(frozen=True)
class TradeSideSummary:
    items: list[EvaluatedItem]
    base_value: int
    effective_value: int
    weighted_demand: float
    biggest_item_value: int
    projected_count: int
    rare_count: int


@dataclass(frozen=True)
class TradeEvaluation:
    score: float
    recommendation: str
    trade_type: str
    giving: TradeSideSummary
    receiving: TradeSideSummary
    base_value_difference: int
    effective_value_difference: int
    demand_difference: float
    score_components: dict[str, float]
    reasons: list[str]

    def to_dict(self) -> dict:
        return asdict(self)

    def format_text(self) -> str:
        def side_lines(title: str, side: TradeSideSummary) -> list[str]:
            lines = [title]
            for item in side.items:
                assigned = (
                    f"{item.roli_value:,}" if item.roli_value is not None else "Not assigned"
                )
                lines.extend(
                    [
                        f"- {item.name} ({item.asset_id})",
                        f"  RAP: {item.rap:,} | Roli Value: {assigned}",
                        f"  Effective: {item.effective_value:,} ({item.effective_value_source})",
                        f"  Demand: {item.demand_name} | Projected: {item.projected} | Rare: {item.rare}",
                    ]
                )
            lines.append(
                f"Totals -> base: {side.base_value:,} | effective: {side.effective_value:,}"
            )
            return lines

        lines: list[str] = []
        lines.extend(side_lines("GIVING", self.giving))
        lines.append("")
        lines.extend(side_lines("RECEIVING", self.receiving))
        lines.extend(
            [
                "",
                f"Trade type: {self.trade_type}",
                f"Base difference: {self.base_value_difference:+,}",
                f"Effective difference: {self.effective_value_difference:+,}",
                f"Demand difference: {self.demand_difference:+.2f}",
                f"Score: {self.score:.2f}/100",
                f"Recommendation: {self.recommendation.upper()}",
                "Reasons:",
            ]
        )
        lines.extend(f"- {reason}" for reason in self.reasons)
        return "\n".join(lines)


class Rolimons:
    """Small Rolimons market-data client with an explicit refresh boundary."""

    def __init__(
        self,
        *,
        session: requests.Session | None = None,
        timeout: float = 10.0,
        auto_refresh: bool = True,
    ) -> None:
        self.session = session or requests.Session()
        self.timeout = timeout
        self.items: dict[str, Sequence] = {}
        self.last_endpoint: str | None = None

        if auto_refresh:
            self.refresh()

    def refresh(self) -> None:
        errors: list[str] = []

        for url in ROLIMONS_ITEM_ENDPOINTS:
            try:
                response = self.session.get(url, timeout=self.timeout)
                response.raise_for_status()
                payload = response.json()
                items = payload.get("items")
                if not isinstance(items, dict):
                    raise MarketDataError("response did not contain an 'items' object")

                self.items = items
                self.last_endpoint = url
                return
            except (requests.RequestException, ValueError, MarketDataError) as exc:
                errors.append(f"{url}: {exc}")

        raise MarketDataError(
            "Unable to fetch Rolimons item data. Attempts:\n" + "\n".join(errors)
        )

    @staticmethod
    def _optional_positive_int(value: object) -> int | None:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed >= 0 else None

    @staticmethod
    def _int_or_default(value: object, default: int = 0) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return parsed if parsed >= 0 else default

    def get_item(self, asset_id: int) -> ItemSnapshot:
        raw = self.items.get(str(int(asset_id)))
        if raw is None:
            raise ItemNotFoundError(f"Item {asset_id} is not in the Rolimons catalog")
        if len(raw) < 10:
            raise MarketDataError(
                f"Unexpected Rolimons item format for {asset_id}: expected >=10 fields"
            )

        # Current/legacy itemdetails arrays use:
        # 0 name, 1 acronym, 2 RAP, 3 assigned Value, 4 default value,
        # 5 demand, 6 trend, 7 projected, 8 hyped, 9 rare.
        rap = self._int_or_default(raw[2])
        roli_value = self._optional_positive_int(raw[3])
        default_value = self._int_or_default(raw[4], default=rap)
        demand_score = int(raw[5]) if raw[5] in DEMAND_NAMES else -1

        return ItemSnapshot(
            asset_id=int(asset_id),
            name=str(raw[0]),
            acronym=str(raw[1] or ""),
            rap=rap,
            roli_value=roli_value,
            default_value=default_value,
            demand_name=DEMAND_NAMES.get(demand_score, "none"),
            demand_score=demand_score,
            projected=(raw[7] == 1),
            rare=(raw[9] == 1),
        )

    # Small compatibility helpers for quick experiments.
    def getDemand(self, asset_id: int) -> tuple[str, int]:
        item = self.get_item(asset_id)
        return item.demand_name, item.demand_score

    def getValue(self, asset_id: int) -> int | None:
        return self.get_item(asset_id).roli_value

    def getRAP(self, asset_id: int) -> int:
        return self.get_item(asset_id).rap

    def isProjected(self, asset_id: int) -> bool:
        return self.get_item(asset_id).projected

    def isRare(self, asset_id: int) -> bool:
        return self.get_item(asset_id).rare

    def toName(self, asset_id: int) -> str:
        return self.get_item(asset_id).name

    def postTradeAd(
        self,
        cookies: str,
        items_giving: list[int],
        items_receiving: list[int],
        request_tags: str | list[str],
        player_id: int,
    ) -> dict:
        """Create a trade ad using an authorized Rolimons session.

        Keep this isolated from evaluation logic so the evaluator remains safe
        to run in paper-trading mode.
        """
        url = "https://api.rolimons.com/tradeads/v1/createad"
        tags = (
            [tag.strip() for tag in request_tags.split(",") if tag.strip()]
            if isinstance(request_tags, str)
            else request_tags
        )
        response = self.session.post(
            url,
            cookies={"_RoliVerification": cookies},
            json={
                "player_id": player_id,
                "offer_item_ids": items_giving,
                "request_item_ids": items_receiving,
                "request_tags": tags,
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        return response.json()


class TradeEvaluator:
    def __init__(
        self,
        market: Rolimons,
        *,
        estimated_values: Mapping[int, int] | None = None,
    ) -> None:
        self.market = market
        self.estimated_values = dict(estimated_values or ESTIMATED_VALUES)

    @staticmethod
    def _parse_ids(items: str | Iterable[int]) -> list[int]:
        if isinstance(items, str):
            parsed = [int(part.strip()) for part in items.split(",") if part.strip()]
        else:
            parsed = [int(item) for item in items]

        if not parsed:
            raise ValueError("A trade side must contain at least one item")
        if len(parsed) > 4:
            raise ValueError("A Roblox trade side can contain at most 4 items")
        return parsed

    def _evaluate_item(self, asset_id: int) -> EvaluatedItem:
        item = self.market.get_item(asset_id)
        if asset_id in self.estimated_values:
            effective_value = int(self.estimated_values[asset_id])
            source = "custom estimate"
        else:
            effective_value = item.base_value
            source = "Rolimons Value" if item.roli_value is not None else "RAP"

        return EvaluatedItem(
            asset_id=item.asset_id,
            name=item.name,
            rap=item.rap,
            roli_value=item.roli_value,
            base_value=item.base_value,
            effective_value=effective_value,
            effective_value_source=source,
            demand_name=item.demand_name,
            demand_score=item.demand_score,
            projected=item.projected,
            rare=item.rare,
        )

    @staticmethod
    def _summarize(items: list[EvaluatedItem]) -> TradeSideSummary:
        base_value = sum(item.base_value for item in items)
        effective_value = sum(item.effective_value for item in items)
        biggest_item_value = max(item.base_value for item in items)

        demand_items = [item for item in items if item.demand_score >= 0]
        demand_weight_total = sum(max(item.effective_value, 1) for item in demand_items)
        if demand_items and demand_weight_total:
            weighted_demand = sum(
                item.demand_score * max(item.effective_value, 1) for item in demand_items
            ) / demand_weight_total
        else:
            weighted_demand = -1.0

        return TradeSideSummary(
            items=items,
            base_value=base_value,
            effective_value=effective_value,
            weighted_demand=weighted_demand,
            biggest_item_value=biggest_item_value,
            projected_count=sum(item.projected for item in items),
            rare_count=sum(item.rare for item in items),
        )

    @staticmethod
    def _trade_type(giving: TradeSideSummary, receiving: TradeSideSummary) -> str:
        if receiving.biggest_item_value > giving.biggest_item_value:
            return "upgrade"
        if receiving.biggest_item_value < giving.biggest_item_value:
            return "downgrade"
        return "lateral"

    def evaluate(
        self,
        items_giving: str | Iterable[int],
        items_receiving: str | Iterable[int],
    ) -> TradeEvaluation:
        giving_ids = self._parse_ids(items_giving)
        receiving_ids = self._parse_ids(items_receiving)

        giving = self._summarize([self._evaluate_item(asset_id) for asset_id in giving_ids])
        receiving = self._summarize(
            [self._evaluate_item(asset_id) for asset_id in receiving_ids]
        )

        if giving.effective_value <= 0:
            raise ValueError("Giving-side effective value must be greater than zero")

        trade_type = self._trade_type(giving, receiving)
        effective_difference = receiving.effective_value - giving.effective_value
        base_difference = receiving.base_value - giving.base_value
        effective_difference_pct = effective_difference / giving.effective_value * 100

        demand_difference = 0.0
        if giving.weighted_demand >= 0 and receiving.weighted_demand >= 0:
            demand_difference = receiving.weighted_demand - giving.weighted_demand

        value_component = effective_difference_pct * VALUE_SCORE_WEIGHT
        demand_component = demand_difference * DEMAND_POINT_WEIGHT

        # Item-size signal: positive when the biggest item you receive is larger.
        size_ratio = (
            receiving.biggest_item_value / max(giving.biggest_item_value, 1)
        ) - 1
        item_size_component = max(-10.0, min(10.0, size_ratio * ITEM_SIZE_WEIGHT))

        direction_component = 0.0
        if trade_type == "upgrade":
            direction_component = UPGRADE_BONUS
        elif trade_type == "downgrade":
            direction_component = -DOWNGRADE_EXPECTED_OP_PENALTY

        projected_component = (
            giving.projected_count * PROJECTED_GIVE_BONUS
            - receiving.projected_count * PROJECTED_RECEIVE_PENALTY
        )
        rare_component = -receiving.rare_count * RARE_RECEIVE_UNCERTAINTY_PENALTY

        components = {
            "base": BASE_SCORE,
            "effective_value": value_component,
            "demand": demand_component,
            "item_size": item_size_component,
            "trade_direction": direction_component,
            "projected_risk": projected_component,
            "rare_uncertainty": rare_component,
        }

        score = max(0.0, min(100.0, sum(components.values())))
        if score >= ACCEPT_THRESHOLD:
            recommendation = "accept"
        elif score <= DECLINE_THRESHOLD:
            recommendation = "decline"
        else:
            recommendation = "review"

        # Risk gate: a projected item should never become an automatic accept just
        # because the nominal/effective value difference looks large.
        if receiving.projected_count and recommendation == "accept":
            recommendation = "review"

        reasons: list[str] = []
        if effective_difference > 0:
            reasons.append(f"Effective value gain of {effective_difference:,}")
        elif effective_difference < 0:
            reasons.append(f"Effective value loss of {abs(effective_difference):,}")
        else:
            reasons.append("No effective-value difference")

        if demand_difference >= 0.35:
            reasons.append("Receiving side has meaningfully better weighted demand")
        elif demand_difference <= -0.35:
            reasons.append("Receiving side has meaningfully worse weighted demand")

        if trade_type == "upgrade":
            reasons.append("You are upgrading into a larger item")
        elif trade_type == "downgrade":
            reasons.append("You are downgrading, so overpay is expected")
        else:
            reasons.append("Trade is roughly lateral by largest-item size")

        if receiving.projected_count:
            reasons.append(
                f"Receiving {receiving.projected_count} projected item(s) adds major risk"
            )
        if giving.projected_count:
            reasons.append(
                f"Giving away {giving.projected_count} projected item(s) reduces risk"
            )
        if receiving.rare_count:
            reasons.append(
                f"Receiving {receiving.rare_count} rare item(s); market confidence may be lower"
            )

        return TradeEvaluation(
            score=round(score, 2),
            recommendation=recommendation,
            trade_type=trade_type,
            giving=giving,
            receiving=receiving,
            base_value_difference=base_difference,
            effective_value_difference=effective_difference,
            demand_difference=round(demand_difference, 3),
            score_components={key: round(value, 3) for key, value in components.items()},
            reasons=reasons,
        )


# Backwards-compatible function name while you transition old code.
def Calculate(
    items_giving: str | Iterable[int],
    items_receiving: str | Iterable[int],
    *,
    market: Rolimons | None = None,
) -> TradeEvaluation:
    market = market or Rolimons()
    return TradeEvaluator(market).evaluate(items_giving, items_receiving)


def calculate(
    items_giving: str | Iterable[int],
    items_receiving: str | Iterable[int],
    *,
    market: Rolimons | None = None,
) -> TradeEvaluation:
    return Calculate(items_giving, items_receiving, market=market)


if __name__ == "__main__":
    market = Rolimons()
    evaluator = TradeEvaluator(market)

    giving = input("Items giving (comma-separated IDs): ").strip()
    receiving = input("Items receiving (comma-separated IDs): ").strip()
    result = evaluator.evaluate(giving, receiving)
    print("\n" + result.format_text())
