"""#8543: batch profile resolution preserves the scalar ambiguity contract."""
import pytest

from cifereca.core.adept_profiles import profile_row


@pytest.mark.parametrize("refs,expected", [
    (("id-a", "id-b"), ("a", "b")),
    (("id-b", "missing"), ("b", None)),
    (("ambiguous", "id-a"), (None, "a")),
    ((), None),
    (("id-a",) * 9, None),
    (("id-a", object()), None),
])
def test_bounded_profile_batch_uses_one_snapshot(refs, expected):
    calls = []
    profiles = [
        {"profile_id": "id-a", "name": "a"},
        {"profile_id": "id-b", "name": "b"},
        {"profile_id": "id-c", "name": "ambiguous"},
        {"profile_id": "id-d", "name": "ambiguous"},
    ]

    def read():
        calls.append(True)
        return profiles

    result = profile_row(refs, list_profiles=read)
    if expected is None:
        assert result is None and not calls
    else:
        assert tuple(p["name"] if p else None for p in result) == expected
        assert calls == [True]
    assert profile_row("id-a", profiles, list_profiles=read) == profiles[0]
    assert profile_row("ambiguous", profiles, list_profiles=read) is None
