"""
Route ranking and recommendation tests (docs/07 7.7-7.8, docs/09 9.1).

Acceptance criteria 2, 7 and 8 are covered here: lexicographic priority means a
lower-priority metric can never overturn a higher one, No Travel routes always
rank below eligible routes, a trip where every route contains No Travel returns
no recommendation at all, and every route carries a readable reason.
"""

from __future__ import annotations

from decimal import Decimal
from itertools import permutations

from django.test import SimpleTestCase

from risk_engine.services import (
    METRIC_LABELS,
    UNRANKED_AVERAGE,
    RouteCandidate,
    quantize_score,
    rank_routes,
    sort_key,
)

from .helpers import build_metrics


def route(
    route_id: str,
    *,
    route_index: int | None = None,
    duration: int = 36000,
    **metric_kwargs,
) -> RouteCandidate:
    if route_index is not None:
        index = route_index
    else:
        digits = "".join(character for character in route_id if character.isdigit())
        index = int(digits) if digits else 0
    return RouteCandidate(
        route_id=route_id,
        route_index=index,
        duration_seconds=duration,
        metrics=build_metrics(**metric_kwargs),
    )


def ranked_ids(ranking) -> list[str]:
    return [item.route_id for item in ranking.ranked_routes]


class LexicographicPriorityTests(SimpleTestCase):
    """docs/07 7.7: earlier metrics dominate later ones."""

    def test_severe_miles_dominate_travel_time_and_average_risk(self):
        safe_but_slow = route("A", severe=0, high=0, average=Decimal("2.5"), duration=72000)
        fast_but_severe = route("B", severe=Decimal("40"), high=0, average=Decimal("0.1"), duration=3600)
        ranking = rank_routes([fast_but_severe, safe_but_slow])
        self.assertEqual(ranked_ids(ranking), ["A", "B"])
        self.assertEqual(ranking.recommended_route_id, "A")

    def test_high_miles_decide_when_severe_miles_tie(self):
        a = route("A", severe=0, high=Decimal("5"), average=Decimal("3"), duration=90000)
        b = route("B", severe=0, high=Decimal("20"), average=Decimal("0"), duration=3600)
        self.assertEqual(ranked_ids(rank_routes([b, a])), ["A", "B"])

    def test_average_risk_decides_when_severe_and_high_tie(self):
        a = route("A", severe=0, high=0, average=Decimal("2"), duration=5000)
        b = route("B", severe=0, high=0, average=Decimal("0.5"), duration=30000)
        self.assertEqual(ranked_ids(rank_routes([a, b])), ["B", "A"])

    def test_travel_time_decides_when_all_risk_metrics_tie(self):
        a = route("A", severe=0, high=0, average=Decimal("1"), duration=3600)
        b = route("B", severe=0, high=0, average=Decimal("1"), duration=7200)
        self.assertEqual(ranked_ids(rank_routes([b, a])), ["A", "B"])

    def test_documented_example_zero_severe_outranks_positive_severe(self):
        # docs/09 9.1: "A route with 0 severe miles always outranks one with a
        # positive number of severe miles, regardless of travel time."
        slow_and_safe = route("A", severe=0, duration=200000)
        fast_and_severe = route("B", severe=Decimal("0.001"), duration=60)
        self.assertEqual(ranked_ids(rank_routes([fast_and_severe, slow_and_safe])), ["A", "B"])

    def test_comparisons_use_decimal_not_binary_float(self):
        a = route("A", severe=Decimal("0.0004"), average=Decimal("1"))
        b = route("B", severe=Decimal("0.0005"), average=Decimal("1"))
        # 0.0005 - 0.0004 is exactly 0.0001; a float path could collapse these.
        self.assertEqual(
            sorted([a, b], key=sort_key), [a, b], "Decimal mile comparison lost a sub-cent difference"
        )
        self.assertEqual(ranked_ids(rank_routes([b, a])), ["A", "B"])

    def test_full_priority_chain(self):
        routes = [
            route("worst", severe=Decimal("10"), high=Decimal("10"), average=Decimal("3"), duration=99999, route_index=4),
            route("time-best", severe=0, high=0, average=Decimal("1"), duration=1000, route_index=3),
            route("risk-best", severe=0, high=0, average=Decimal("0.2"), duration=99999, route_index=2),
            route("mid", severe=0, high=Decimal("1"), average=Decimal("0"), duration=10, route_index=1),
        ]
        self.assertEqual(
            ranked_ids(rank_routes(routes)),
            ["risk-best", "time-best", "mid", "worst"],
        )


class NoTravelHandlingTests(SimpleTestCase):
    """Acceptance criterion 7."""

    def test_no_travel_route_ranks_below_eligible_routes(self):
        eligible = route("B", severe=Decimal("30"), high=Decimal("30"), average=Decimal("3"), duration=90000)
        restricted = route("A", severe=0, high=0, average=Decimal("0"), duration=1000, no_travel=Decimal("5"))
        ranking = rank_routes([restricted, eligible])
        self.assertEqual(ranked_ids(ranking), ["B", "A"])
        self.assertEqual(ranking.recommended_route_id, "B")

    def test_no_travel_route_is_never_marked_recommended(self):
        restricted = route("A", no_travel=Decimal("10"))
        eligible = route("B", severe=Decimal("50"), high=Decimal("50"), average=Decimal("3"), duration=100000)
        ranking = rank_routes([restricted, eligible])
        recommended = [item for item in ranking.ranked_routes if item.is_recommended]
        self.assertEqual([item.route_id for item in recommended], ["B"])
        self.assertFalse(next(i for i in ranking.ranked_routes if i.route_id == "A").is_eligible)

    def test_every_route_contains_no_travel_yields_no_recommendation(self):
        routes = [
            route("A", no_travel=Decimal("10"), severe=0, average=Decimal("0")),
            route("B", no_travel=Decimal("20"), severe=Decimal("5"), average=Decimal("2")),
            route("C", no_travel=Decimal("30"), severe=0, average=Decimal("1")),
        ]
        ranking = rank_routes(routes)
        self.assertIsNone(ranking.recommended_route_id)
        self.assertIsNone(ranking.recommended)
        self.assertNotEqual(ranking.no_safe_route_reason, "")
        self.assertEqual([item.is_recommended for item in ranking.ranked_routes], [False, False, False])
        self.assertFalse(any(item.is_eligible for item in ranking.ranked_routes))

    def test_no_travel_routes_are_still_ranked_for_comparison(self):
        routes = [
            route("A", no_travel=Decimal("10")),
            route("B", no_travel=Decimal("20")),
        ]
        ranking = rank_routes(routes)
        self.assertEqual(ranked_ids(ranking), ["A", "B"])
        self.assertEqual([item.ranking_position for item in ranking.ranked_routes], [1, 2])

    def test_single_route_without_no_travel_is_recommended(self):
        ranking = rank_routes([route("A", severe=0, high=0, average=Decimal("1"))])
        self.assertEqual(ranking.recommended_route_id, "A")
        self.assertEqual(ranking.no_safe_route_reason, "")

    def test_empty_candidate_list_is_handled_honestly(self):
        ranking = rank_routes([])
        self.assertEqual(ranking.ranked_routes, ())
        self.assertIsNone(ranking.recommended_route_id)
        self.assertIn("No route alternatives", ranking.no_safe_route_reason)


class UnknownDataRankingTests(SimpleTestCase):

    def test_unrankable_average_sorts_as_the_worst_case(self):
        evaluated = route("A", severe=0, high=0, average=Decimal("2.9"), duration=50000)
        unevaluated = route("B", severe=0, high=0, average=None, unknown=Decimal("100"), duration=1000)
        ranking = rank_routes([unevaluated, evaluated])
        self.assertEqual(ranked_ids(ranking), ["A", "B"])
        self.assertEqual(ranking.recommended_route_id, "A")

    def test_missing_data_route_flagged_incomplete(self):
        unevaluated = route("B", severe=0, high=0, average=None, unknown=Decimal("100"))
        ranking = rank_routes([unevaluated, route("A", severe=0, average=Decimal("1"))])
        item = next(i for i in ranking.ranked_routes if i.route_id == "B")
        self.assertIn("Weather data incomplete", item.reason)
        self.assertIn("Average risk could not be calculated", item.reason)

    def test_unranked_average_sentinel_is_a_decimal(self):
        self.assertIsInstance(UNRANKED_AVERAGE, Decimal)
        self.assertTrue(UNRANKED_AVERAGE.is_infinite())
        self.assertGreater(UNRANKED_AVERAGE, Decimal("3"))


class TieBreakTests(SimpleTestCase):

    def test_weather_completeness_breaks_an_otherwise_full_metric_tie(self):
        complete = route("A", severe=0, high=0, average=Decimal("1"), duration=3600, unknown=0, complete=True)
        incomplete = route("B", severe=0, high=0, average=Decimal("1"), duration=3600, unknown=Decimal("10"), complete=False)
        self.assertEqual(ranked_ids(rank_routes([incomplete, complete])), ["A", "B"])

    def test_provider_route_order_breaks_a_full_tie_deterministically(self):
        lower = route("provider-first", route_index=1, severe=0, high=0, average=Decimal("1"), duration=3600)
        higher = route("provider-second", route_index=2, severe=0, high=0, average=Decimal("1"), duration=3600)
        self.assertEqual(
            ranked_ids(rank_routes([higher, lower])), ["provider-first", "provider-second"]
        )

    def test_ranking_is_stable_under_every_input_permutation(self):
        routes = [
            route("A", severe=Decimal("5"), high=0, average=Decimal("1"), duration=100, route_index=1),
            route("B", severe=0, high=Decimal("2"), average=Decimal("1"), duration=100, route_index=2),
            route("C", severe=0, high=0, average=Decimal("2"), duration=100, route_index=3),
            route("D", severe=0, high=0, average=Decimal("2"), duration=100, no_travel=Decimal("1"), route_index=4),
        ]
        expected = ranked_ids(rank_routes(routes))
        for order in permutations(routes):
            self.assertEqual(ranked_ids(rank_routes(list(order))), expected)

    def test_positions_are_contiguous_and_unique(self):
        routes = [
            route("A", severe=Decimal("9")),
            route("B", severe=0, high=Decimal("1")),
            route("C", severe=0, high=0, average=Decimal("1")),
            route("D", severe=0, high=0, average=Decimal("0"), no_travel=Decimal("1")),
        ]
        ranking = rank_routes(routes)
        self.assertEqual(
            [item.ranking_position for item in ranking.ranked_routes], [1, 2, 3, 4]
        )
        # The No Travel route is pushed to the bottom even though it has the
        # best severe/high/average/time profile.
        self.assertEqual(ranking.positions["D"], 4)
        self.assertEqual(ranked_ids(ranking), ["C", "B", "A", "D"])

    def test_recommended_route_is_the_best_eligible_key(self):
        routes = [
            route("A", severe=0, high=0, average=Decimal("1"), no_travel=Decimal("1")),
            route("B", severe=Decimal("3"), high=0, average=Decimal("1")),
            route("C", severe=0, high=Decimal("1"), average=Decimal("1")),
        ]
        ranking = rank_routes(routes)
        eligible = [item for item in routes if not item.metrics.contains_no_travel]
        best = min(eligible, key=sort_key)
        self.assertEqual(ranking.recommended_route_id, best.route_id)


class PrecisionBeforePersistenceTests(SimpleTestCase):
    """Ranking must use unrounded averages, not the 4 dp stored value."""

    def build(self):
        tighter = route(
            "finer-average",
            route_index=1,
            severe=0,
            high=0,
            duration=3600,
            average=Decimal("0.75319"),
        )
        coarser = route(
            "coarser-average",
            route_index=2,
            severe=0,
            high=0,
            duration=3600,
            average=Decimal("0.75321"),
        )
        return tighter, coarser

    def test_a_five_decimal_difference_still_orders_the_routes(self):
        tighter, coarser = self.build()
        self.assertEqual(
            ranked_ids(rank_routes([coarser, tighter])),
            ["finer-average", "coarser-average"],
        )
        self.assertEqual(rank_routes([coarser, tighter]).recommended_route_id, "finer-average")

    def test_the_same_pair_would_tie_once_rounded(self):
        # This is why ranking happens first: persistence rounding to the stored
        # Decimal(6, 4) would erase the difference the ranking depends on.
        tighter, coarser = self.build()
        self.assertEqual(
            quantize_score(tighter.metrics.average_risk_score),
            quantize_score(coarser.metrics.average_risk_score),
        )
        self.assertEqual(quantize_score(tighter.metrics.average_risk_score), Decimal("0.7532"))
        self.assertNotEqual(
            tighter.metrics.average_risk_score, coarser.metrics.average_risk_score
        )

    def test_sort_key_carries_the_unrounded_average(self):
        tighter, coarser = self.build()
        # Position 3 in the key is the average risk score.
        self.assertEqual(sort_key(tighter)[3], Decimal("0.75319"))
        self.assertEqual(sort_key(coarser)[3], Decimal("0.75321"))


class RankingReasonTests(SimpleTestCase):
    """Acceptance criterion 8: understandable, metric-backed explanations."""

    def build(self):
        return rank_routes(
            [
                route("route-1", severe=0, high=Decimal("5"), average=Decimal("0.5"), duration=20000, no_travel=0),
                route("route-2", severe=Decimal("12"), high=0, average=Decimal("2.5"), duration=8000, no_travel=0),
                route("route-3", severe=0, high=Decimal("5"), average=Decimal("0.5"), duration=30000, no_travel=Decimal("4")),
            ]
        )

    def test_every_route_has_a_non_empty_reason(self):
        for item in self.build().ranked_routes:
            self.assertTrue(item.reason.strip(), f"{item.route_id} has no reason")

    def test_reason_states_position_and_total(self):
        for item in self.build().ranked_routes:
            self.assertIn(f"Ranked {item.ranking_position} of 3.", item.reason)

    def test_recommended_reason_says_why(self):
        recommended = self.build().recommended
        self.assertEqual(recommended.route_id, "route-1")
        self.assertIn("Recommended as the safest available route", recommended.reason)
        self.assertIn("Severe miles", recommended.reason)
        self.assertIn("average risk", recommended.reason)
        self.assertIn("travel time", recommended.reason)

    def test_reason_names_the_deciding_metric_against_the_route_above(self):
        ranking = self.build()
        second = next(i for i in ranking.ranked_routes if i.ranking_position == 2)
        self.assertEqual(second.route_id, "route-2")
        self.assertIn("Ranked below route-1", second.reason)
        self.assertIn("Severe miles", second.reason)

        third = next(i for i in ranking.ranked_routes if i.ranking_position == 3)
        self.assertEqual(third.route_id, "route-3")
        self.assertIn("Ranked below route-2", third.reason)
        self.assertIn("No Travel condition", third.reason)

    def test_no_travel_route_explains_ineligibility(self):
        item = next(i for i in self.build().ranked_routes if i.route_id == "route-3")
        self.assertIn("Not eligible for recommendation", item.reason)

    def test_component_metrics_are_never_collapsed_into_one_score(self):
        # docs/07 7.8: expose the components, not just an opaque score.
        for item in self.build().ranked_routes:
            for fragment in ("Severe miles", "High miles", "average risk", "travel time", "No Travel miles", "unknown miles"):
                self.assertIn(fragment, item.reason)

    def test_metric_labels_cover_the_documented_priority_order(self):
        self.assertEqual(
            METRIC_LABELS[:4],
            ("No Travel condition", "Severe miles", "High miles", "average risk"),
        )

    def test_reason_is_human_readable_without_internal_identifiers(self):
        for item in self.build().ranked_routes:
            self.assertNotIn("RiskLevel.", item.reason)
            self.assertNotIn("Decimal(", item.reason)
