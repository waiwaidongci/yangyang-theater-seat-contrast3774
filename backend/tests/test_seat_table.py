"""Exact disclosure-control and group-merge rules for contractor tables."""
import pytest

from src.domain.seat_table import (
    DEFAULT_SECRECY_MIN_POINTS,
    SEAT_ZONES,
    RequestedGroup,
    assert_application_valid,
    centered_gaps,
    coordinate_identifiable,
    decide_release,
    group_mean,
    pooled_rows,
    restricted_growth_partitions,
)

Z = SEAT_ZONES
GAPS = {"front": 4.885117, "center": 1.492143, "rear": -1.656394, "balcony": -4.720867}
SPARSE_COUNTS = {"front": 40, "center": 35, "rear": 6, "balcony": 3}
HEALTHY_COUNTS = {zone: 45 for zone in Z}


def req(*pairs):
    return [RequestedGroup(code=code, zones=tuple(zones)) for code, zones in pairs]


def test_partition_enumeration_is_bell_numbers():
    assert len(restricted_growth_partitions(0)) == 1
    assert len(restricted_growth_partitions(1)) == 1
    assert len(restricted_growth_partitions(2)) == 2
    assert len(restricted_growth_partitions(3)) == 5
    assert len(restricted_growth_partitions(4)) == 15
    assert restricted_growth_partitions(3)[0] == (0, 0, 0)
    assert restricted_growth_partitions(3)[-1] == (0, 1, 2)


def test_centered_gaps_sum_to_zero_and_match_formula():
    fit = {"front": 10.50474, "center": 7.111766, "rear": 3.963229, "balcony": 0.898756}
    gaps = centered_gaps(fit)
    mean_fit = sum(fit.values()) / 4
    for zone in Z:
        assert gaps[zone] == round(fit[zone] - mean_fit, 6)
    assert abs(sum(gaps.values())) < 1e-5


def test_group_mean_is_equal_weight():
    assert group_mean(GAPS, ["rear", "balcony"]) == round((GAPS["rear"] + GAPS["balcony"]) / 2, 6)
    with pytest.raises(ValueError):
        group_mean(GAPS, [])


def test_identifiability_rank_semantics():
    # Two disjoint group means + centering leave the sparse coordinates free.
    rows = pooled_rows(Z, [], [["front", "center"], ["rear", "balcony"]])
    assert coordinate_identifiable(rows, 2) is False   # rear
    assert coordinate_identifiable(rows, 3) is False   # balcony
    # Singleton equations identify every coordinate.
    rows = pooled_rows(Z, [], [["front"], ["center"], ["rear"], ["balcony"]])
    assert all(coordinate_identifiable(rows, i) for i in range(4))


def test_fresh_history_four_singletons_merges_only_sparse_pair():
    decision = decide_release(
        zones=Z, gaps=GAPS, counts=SPARSE_COUNTS, secrecy_min_points=10,
        requested=req(("F", ["front"]), ("C", ["center"]), ("R", ["rear"]), ("B", ["balcony"])),
        history=[],
    )
    assert decision.safe
    assert decision.merged
    assert decision.requested_group_count == 4
    assert decision.issued_group_count == 3  # maximum possible safe count
    assert decision.partition == (0, 1, 2, 2)
    assert decision.identifiable_zones == []
    assert decision.sensitive_zones == ["rear", "balcony"]
    codes = {g.code: g.zones for g in decision.issued_groups}
    assert codes["F"] == ["front"]
    assert codes["C"] == ["center"]
    assert codes["R__B"] == ["rear", "balcony"]
    merged = next(g for g in decision.issued_groups if g.code == "R__B")
    assert merged.mean_gap_db == round((GAPS["rear"] + GAPS["balcony"]) / 2, 6)


def test_dense_history_forces_wider_merge_but_stays_safe():
    history = [
        (1, [["front", "center"], ["rear", "balcony"]]),
        (2, [["front", "rear"], ["center", "balcony"]]),
    ]
    decision = decide_release(
        zones=Z, gaps=GAPS, counts=SPARSE_COUNTS, secrecy_min_points=10,
        requested=req(("F", ["front"]), ("C", ["center"]), ("R", ["rear"]), ("B", ["balcony"])),
        history=history,
    )
    assert decision.safe
    assert decision.issued_group_count == 2
    assert decision.partition == (0, 0, 1, 1)
    assert decision.history_table_nos == [1, 2]
    assert decision.identifiable_zones == []


def test_no_sparse_zones_issues_requested_partition_unchanged():
    decision = decide_release(
        zones=Z, gaps=GAPS, counts=HEALTHY_COUNTS, secrecy_min_points=8,
        requested=req(("FC", ["front", "center"]), ("RB", ["rear", "balcony"])),
        history=[],
    )
    assert decision.safe and not decision.merged
    assert decision.issued_group_count == 2
    assert decision.partition == (0, 1)
    assert decision.sensitive_zones == []


def test_history_already_identifying_sparse_zone_withholds():
    history = [(1, [["front"], ["center"], ["rear"], ["balcony"]])]
    decision = decide_release(
        zones=Z, gaps=GAPS, counts=SPARSE_COUNTS, secrecy_min_points=10,
        requested=req(("ALL", list(Z))), history=history,
    )
    assert not decision.safe
    assert decision.withhold_reason == "history_alone_exposes_sparse_zone"
    assert set(decision.identifiable_zones) == {"rear", "balcony"}
    assert decision.issued_groups == []


def test_dense_history_plus_innocent_single_zone_still_withholds():
    history = [
        (1, [["front", "center"], ["rear", "balcony"]]),
        (2, [["front", "rear"], ["center", "balcony"]]),
    ]
    decision = decide_release(
        zones=Z, gaps=GAPS, counts=SPARSE_COUNTS, secrecy_min_points=10,
        requested=req(("F", ["front"])), history=history,
    )
    assert not decision.safe
    assert decision.withhold_reason == "all_merges_still_expose_sparse_zone"
    assert set(decision.identifiable_zones) == {"rear", "balcony"}


def test_merge_tie_break_is_deterministic_and_optimal():
    # Only rear is sparse (balcony is above the line). Merging rear with any
    # of the three healthy singleton groups yields 3 safe groups; the canonical
    # RGS tie-break chooses the lexicographically smallest partition.
    counts = {"front": 40, "center": 35, "rear": 6, "balcony": 20}
    decision = decide_release(
        zones=Z, gaps=GAPS, counts=counts, secrecy_min_points=10,
        requested=req(("F", ["front"]), ("C", ["center"]), ("R", ["rear"]), ("B", ["balcony"])),
        history=[],
    )
    assert decision.safe and decision.issued_group_count == 3
    # Lex-smallest 3-block safe coarsening merges the sensitive rear group
    # with the first healthy group that keeps rear inside a merged block.
    assert decision.partition == (0, 1, 0, 2)
    assert decision.identifiable_zones == []


def test_application_validation():
    valid = req(("A", ["front", "center"]), ("B", ["rear"]))
    assert_application_valid(Z, valid)  # no raise

    with pytest.raises(ValueError, match="Unknown seat zone"):
        assert_application_valid(Z, req(("X", ["attic"])))

    with pytest.raises(ValueError, match="more than one application group"):
        assert_application_valid(Z, req(("A", ["front", "rear"]), ("B", ["rear", "center"])))

    with pytest.raises(ValueError, match="unique"):
        assert_application_valid(Z, req(("A", ["front"]), ("A", ["center"])))

    with pytest.raises(ValueError, match="repeats a zone"):
        assert_application_valid(Z, req(("A", ["front", "front"])))


def test_default_line_is_positive():
    assert DEFAULT_SECRECY_MIN_POINTS >= 1
