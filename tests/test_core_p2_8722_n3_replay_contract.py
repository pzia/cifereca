"""#8722: exact replay evidence is not an aggregate hit threshold."""
import pytest

from e2e.notice_c_n3_replay_diagnostic import (
    require_warm_surface, require_warm_totals,
)


@pytest.mark.parametrize("retained", [0, 4, 8])
def test_eight_valid_surfaces_with_distinct_lifecycles(retained):
    used = set()
    for i in range(8):
        if i < retained:
            require_warm_surface((1, 1, 1, 1), True, ("cold", 0, 1, 0, 0), 1, used)
        else:
            require_warm_surface((1, 0, 0, 0), False, ("warm", 1, 0, 0, i + 1), 1, used)
    calls = [(1, 0, 0)] * (8 - retained)
    require_warm_totals((len(calls), *([0] * 9), len(calls), 0), calls)
    assert len(used) == 8 - retained


@pytest.mark.parametrize("same,same_child,receipt,current", [
    ((1, 1, 1, 1), True, ("unknown", 0, 0, 0, 0), 1),
    ((1, 1, 1, 1), True, ("cold", 0, 1, 0, 0), 0),
    ((1, 1, 0, 1), True, ("cold", 1, 0, 0, 0), 1),
    ((1, 0, 0, 0), False, ("warm", 0, 1, 0, 1), 1),
    ((1, 0, 0, 0), False, ("warm", 1, 0, 1, 1), 1),
    ((1, 0, 0, 0), False, ("warm", 1, 0, 0, 0), 1),
    ((1, 0, 0, 0), True, ("warm", 1, 0, 0, 1), 1),
])
def test_surface_proof_rejects_stale_unknown_or_failed(same, same_child, receipt, current):
    with pytest.raises(AssertionError):
        require_warm_surface(same, same_child, receipt, current, set())


def test_one_child_cannot_prove_two_surfaces():
    used = set()
    args = ((0, 0, 0, 0), False, ("warm", 1, 0, 0, 1), 1, used)
    require_warm_surface(*args)
    with pytest.raises(AssertionError):
        require_warm_surface(*args)


@pytest.mark.parametrize("index", range(12))
def test_totals_reject_any_unaccounted_delta(index):
    fields = [4, *([0] * 9), 4, 0]
    fields[index] += 1
    with pytest.raises(AssertionError):
        require_warm_totals(fields, [(1, 0, 0)] * 4)


def test_totals_reject_compensating_call_deltas():
    with pytest.raises(AssertionError):
        require_warm_totals((2, *([0] * 9), 2, 0), [(0, 0, 0), (2, 0, 0)])
