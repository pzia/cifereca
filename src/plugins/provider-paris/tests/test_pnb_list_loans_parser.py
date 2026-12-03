"""Pure structural parity cases for the active Paris ListLoans parser."""
import pytest

from cifereca_paris_scraping_loans import LoanEnvelopeError, inspect_loan_rows


@pytest.mark.parametrize("count", (0, 1, 3))
def test_exhaustive_rows_preserved(count):
    rows = [{"Id": str(i), "RecordId": str(i)} for i in range(count)]
    data = {"success": True, "d": {"Loans": rows, "TotalCount": count}}
    assert inspect_loan_rows(data) is rows


@pytest.mark.parametrize("envelope", (None, {}, {"Loans": None}, {"Loans": [None]}))
def test_invalid_shape_is_not_empty(envelope):
    with pytest.raises(LoanEnvelopeError, match="paris_loans_inventory_shape_invalid"):
        inspect_loan_rows({"success": True, "d": envelope})


@pytest.mark.parametrize("level", ("root", "envelope"))
@pytest.mark.parametrize("paging", (
    {"HasMore": True}, {"HasMorePages": True}, {"NextPage": 2},
    {"ContinuationToken": "synthetic"}, {"TotalCount": 1},
    {"TotalCount": False}, {"TotalCount": -1},
))
def test_incomplete_is_not_empty(level, paging):
    data = {"success": True, "d": {"Loans": []}}
    (data if level == "root" else data["d"]).update(paging)
    with pytest.raises(LoanEnvelopeError, match="paris_loans_pagination_incomplete"):
        inspect_loan_rows(data)


def test_explicit_terminal_page():
    assert inspect_loan_rows({"d": {"Loans": [], "HasMore": False,
                                  "NextPage": None, "TotalCount": 0}}) == []
