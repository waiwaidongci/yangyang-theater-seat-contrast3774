"""Seat-zone clarity tables for contractors and the disclosure-control rule.

The approved fit describes clarity at the original reverberation baseline
(``diagnostics.reference_clarity_by_zone`` at ``baseline_decay_seconds``).
For every canonical seat zone ``z`` the delivered zone difference is

    gap_z = F_z - equal_weight_mean(F_0, ..., F_{n-1})

so the gap vector is centered (its coordinates sum to zero).  An application
asks for one mean per requested group ``G``:

    value_G = (1 / |G|) * sum_{z in G} gap_z

Every table already issued for the same fit -- across every contractor
household -- contributes the same kind of linear equation.  A zone whose
measurement count is below the confidential point line is "sparse"; its gap
must stay non-identifiable once all prior tables and this application's
released groups are pooled.

Identifiability is decided exactly over the rationals: scaling a mean row by
``|G|`` turns it into the 0/1 indicator row of the group without changing
its row space, and ``gap`` being centered adds the all-ones equation.  Zone
``z`` is uniquely determined iff the unit vector ``e_z`` lies in the row
space of the pooled indicator matrix.

When the requested partition exposes a sparse zone, application groups are
merged (coarsened).  Every coarsening of the requested group list is
enumerated; the safe coarsening with the largest number of groups wins (with a
canonical lexicographic tie-break).  If even the single all-merged group is
unsafe, the application is withheld and no table number is issued.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Iterable, Mapping, Sequence

SEAT_ZONES: tuple[str, ...] = ("front", "center", "rear", "balcony")

#: Fallback confidential point line when an application does not state one
#: and the run parameters carry no sparsity threshold.
DEFAULT_SECRECY_MIN_POINTS = 12

QUANTITY_ID = "zone_fit_at_reverberation_baseline_minus_equal_weight_zone_mean_db"


def _round6(value: float, digits: int = 6) -> float:
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded  # never deliver "-0.0"


# ---------------------------------------------------------------------------
# Quantity
# ---------------------------------------------------------------------------

def centered_gaps(
    fit_values: Mapping[str, float],
    zones: Sequence[str] = SEAT_ZONES,
    round_digits: int = 6,
) -> dict[str, float]:
    """Return ``F_z - mean(F)`` from the published baseline fit values."""
    values = {zone: float(fit_values[zone]) for zone in zones if zone in fit_values}
    if not values:
        raise ValueError("The approved fit contains no zone baseline values.")
    mean = sum(values.values()) / len(values)
    return {zone: _round6(value - mean, round_digits) for zone, value in values.items()}


def group_mean(gaps: Mapping[str, float], zones: Sequence[str], round_digits: int = 6) -> float:
    """Equal-weight mean of the centered gaps over one group's zones."""
    if not zones:
        raise ValueError("A group must contain at least one zone.")
    return _round6(sum(float(gaps[zone]) for zone in zones) / len(zones), round_digits)


# ---------------------------------------------------------------------------
# Exact linear-algebra disclosure check
# ---------------------------------------------------------------------------

Row = tuple[int, ...]


def indicator_row(zones: Sequence[str], group_zones: Iterable[str]) -> Row:
    """0/1 row of a group's mean equation (the mean row scaled by |G|)."""
    members = set(group_zones)
    return tuple(1 if zone in members else 0 for zone in zones)


def _rank_exact(rows: Sequence[Row]) -> int:
    """Rank of an integer matrix using exact Fraction Gaussian elimination."""
    if not rows:
        return 0
    width = max(len(row) for row in rows)
    matrix = [[Fraction(int(value)) for value in row] + [Fraction(0)] * (width - len(row)) for row in rows]
    rank = 0
    columns = width
    for col in range(columns):
        pivot = next((r for r in range(rank, len(matrix)) if matrix[r][col] != 0), None)
        if pivot is None:
            continue
        matrix[rank], matrix[pivot] = matrix[pivot], matrix[rank]
        pivot_value = matrix[rank][col]
        matrix[rank] = [value / pivot_value for value in matrix[rank]]
        for r in range(len(matrix)):
            if r == rank:
                continue
            factor = matrix[r][col]
            if factor:
                matrix[r] = [a - factor * b for a, b in zip(matrix[r], matrix[rank])]
        rank += 1
        if rank == len(matrix):
            break
    return rank


def coordinate_identifiable(rows: Sequence[Row], coordinate: int) -> bool:
    """True iff ``e_coordinate`` belongs to the row space of ``rows``.

    Appending the unit vector leaves the rank unchanged precisely when the
    coordinate is already a linear combination of the equation rows.
    """
    if not rows:
        return False
    base_rank = _rank_exact(rows)
    unit = tuple(1 if i == coordinate else 0 for i in range(len(rows[0])))
    return _rank_exact([*rows, unit]) == base_rank


def identifiable_zones(
    rows: Sequence[Row],
    zones: Sequence[str],
    sensitive: Iterable[str],
) -> list[str]:
    """Names of sensitive zones whose gap is uniquely determined."""
    sensitive_set = set(sensitive)
    return [
        zone
        for index, zone in enumerate(zones)
        if zone in sensitive_set and coordinate_identifiable(rows, index)
    ]


def pooled_rows(
    zones: Sequence[str],
    history_groups: Iterable[Sequence[str]],
    candidate_groups: Iterable[Sequence[str]],
    *,
    include_centering: bool = True,
) -> list[Row]:
    """Build the pooled integer equation matrix.

    ``history_groups`` are the zone lists of every group in every table
    already issued for the same fit; ``candidate_groups`` are the groups of
    the table whose release is being decided (already coarsened if needed).
    """
    rows: list[Row] = []
    if include_centering:
        rows.append(tuple(1 for _ in zones))  # sum(gap_z) = 0 by definition
    for group in history_groups:
        rows.append(indicator_row(zones, group))
    for group in candidate_groups:
        rows.append(indicator_row(zones, group))
    return rows


# ---------------------------------------------------------------------------
# Coarsening / merge search
# ---------------------------------------------------------------------------

def restricted_growth_partitions(count: int) -> list[tuple[int, ...]]:
    """All set partitions of ``count`` ordered items as RGS tuples.

    E.g. count=3 yields (0,0,0), (0,0,1), (0,1,0), (0,1,1), (0,1,2).
    Block labels are assigned by first appearance.
    """
    if count == 0:
        return [()]
    results: list[tuple[int, ...]] = []

    def walk(position: int, current: list[int], max_label: int) -> None:
        if position == count:
            results.append(tuple(current))
            return
        for label in range(max_label + 2):  # existing labels plus one new
            current.append(label)
            walk(position + 1, current, max(max_label, label))
            current.pop()

    walk(1, [0], 0)
    return results


@dataclass(frozen=True)
class RequestedGroup:
    code: str
    zones: tuple[str, ...]


@dataclass
class IssuedGroup:
    code: str
    source_codes: list[str]
    zones: list[str]
    mean_gap_db: float


@dataclass
class ReleaseDecision:
    safe: bool
    issued_groups: list[IssuedGroup] = field(default_factory=list)
    partition: tuple[int, ...] = ()
    requested_group_count: int = 0
    issued_group_count: int = 0
    merged: bool = False
    sensitive_zones: list[str] = field(default_factory=list)
    identifiable_zones: list[str] = field(default_factory=list)
    history_table_nos: list[int] = field(default_factory=list)
    equation_rank: int = 0
    withhold_reason: str | None = None
    candidates_evaluated: int = 0

    def to_public(self) -> dict:
        return {
            "safe": self.safe,
            "merged": self.merged,
            "requested_group_count": self.requested_group_count,
            "issued_group_count": self.issued_group_count,
            "partition": list(self.partition),
            "sensitive_zones": self.sensitive_zones,
            "identifiable_zones": self.identifiable_zones,
            "history_table_nos": self.history_table_nos,
            "equation_rank": self.equation_rank,
            "candidates_evaluated": self.candidates_evaluated,
            "withhold_reason": self.withhold_reason,
        }


def _merge_block(zones_order: Sequence[str], requested: Sequence[RequestedGroup], indices: Sequence[int]) -> list[str]:
    """Ordered union of the zones of the groups in one merge block."""
    merged: list[str] = []
    seen: set[str] = set()
    for index in indices:
        for zone in requested[index].zones:
            if zone not in seen:
                seen.add(zone)
                merged.append(zone)
    # Preserve the canonical zone order for stable coefficients/display.
    rank = {zone: i for i, zone in enumerate(zones_order)}
    return sorted(merged, key=lambda z: rank.get(z, len(rank)))


def _block_code(requested: Sequence[RequestedGroup], indices: Sequence[int]) -> str:
    codes = [requested[i].code for i in indices]
    if len(codes) == 1:
        return codes[0]
    return "__".join(codes)


def decide_release(
    *,
    zones: Sequence[str],
    gaps: Mapping[str, float],
    counts: Mapping[str, int],
    secrecy_min_points: int,
    requested: Sequence[RequestedGroup],
    history: Sequence[tuple[int, Sequence[Sequence[str]]]],
) -> ReleaseDecision:
    """Choose the maximum-group safe coarsening, or a withhold decision.

    ``history`` maps each prior table number to its issued group zone lists
    (across all contractors, same fit).
    """
    sensitive = [zone for zone in zones if int(counts.get(zone, 0)) < secrecy_min_points]
    history_nos = [table_no for table_no, _ in history]
    history_group_lists = [group for _, groups in history for group in groups]
    m = len(requested)
    partitions = restricted_growth_partitions(m)

    def block_count(partition: tuple[int, ...]) -> int:
        return 1 + max(partition) if partition else 0

    # Most groups first; RGS lexicographic order is the deterministic tie-break.
    partitions.sort(key=lambda p: (-block_count(p), p))

    best: ReleaseDecision | None = None
    for partition in partitions:
        blocks: dict[int, list[int]] = {}
        for index, label in enumerate(partition):
            blocks.setdefault(label, []).append(index)
        block_labels = sorted(blocks)
        candidate_zone_groups = [_merge_block(zones, requested, blocks[label]) for label in block_labels]
        rows = pooled_rows(zones, history_group_lists, candidate_zone_groups)
        exposed = identifiable_zones(rows, zones, sensitive)
        if exposed:
            continue
        issued = [
            IssuedGroup(
                code=_block_code(requested, blocks[label]),
                source_codes=[requested[i].code for i in blocks[label]],
                zones=candidate_zone_groups[index],
                mean_gap_db=group_mean(gaps, candidate_zone_groups[index]),
            )
            for index, label in enumerate(block_labels)
        ]
        decision = ReleaseDecision(
            safe=True,
            issued_groups=issued,
            partition=partition,
            requested_group_count=m,
            issued_group_count=len(block_labels),
            merged=len(block_labels) < m,
            sensitive_zones=sensitive,
            identifiable_zones=[],
            history_table_nos=history_nos,
            equation_rank=_rank_exact(rows),
            candidates_evaluated=len(partitions),
        )
        best = decision
        break  # partitions sorted by descending group count -> first safe is optimal
    if best is not None:
        return best

    # Even the all-merged coarsening exposes a sparse coordinate.  Report the
    # coordinates that the pooled system (history + single merged group) fixes.
    only_block = [tuple(range(m))]
    merged_groups = [_merge_block(zones, requested, only_block[0])] if m else []
    rows = pooled_rows(zones, history_group_lists, merged_groups)
    exposed = identifiable_zones(rows, zones, sensitive)
    reason = (
        "history_alone_exposes_sparse_zone"
        if identifiable_zones(pooled_rows(zones, history_group_lists, []), zones, sensitive)
        else "all_merges_still_expose_sparse_zone"
    )
    return ReleaseDecision(
        safe=False,
        partition=tuple([0] * m),
        requested_group_count=m,
        issued_group_count=0,
        merged=True,
        sensitive_zones=sensitive,
        identifiable_zones=exposed,
        history_table_nos=history_nos,
        equation_rank=_rank_exact(rows),
        candidates_evaluated=len(partitions),
        withhold_reason=reason,
    )


def assert_application_valid(zones: Sequence[str], requested: Sequence[RequestedGroup]) -> None:
    """Validate zone vocabulary, unique codes and disjoint group membership."""
    known = set(zones)
    codes = [group.code for group in requested]
    if len(set(codes)) != len(codes):
        raise ValueError("Application group codes must be unique within a request.")
    seen: set[str] = set()
    for group in requested:
        if not group.zones:
            raise ValueError(f"Application group {group.code!r} must list at least one zone.")
        if len(set(group.zones)) != len(group.zones):
            raise ValueError(f"Application group {group.code!r} repeats a zone.")
        for zone in group.zones:
            if zone not in known:
                raise ValueError(f"Unknown seat zone {zone!r}; expected one of {list(zones)}.")
            if zone in seen:
                raise ValueError(f"Zone {zone!r} appears in more than one application group.")
            seen.add(zone)
