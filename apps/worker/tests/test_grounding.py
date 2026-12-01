"""field_grounding: catches invented values that schema checks cannot."""

from worker.tools.grounding import FieldGroundingTool, is_grounded

DOC = "INVOICE #4471\nFrom: Northwind Traders\nTotal due: $1,250.00\nDue date: 15 Dec 2026"


def test_numbers_dates_and_strings_with_formatting():
    assert is_grounded(1250, DOC) and is_grounded("1,250.00", DOC)
    assert is_grounded("2026-12-15", DOC)  # day + month name + year
    assert is_grounded("Northwind Traders", DOC)
    assert not is_grounded(1300, DOC)
    assert not is_grounded("2026-12-16", DOC)
    assert not is_grounded("Contoso", DOC)
    assert not is_grounded(None, DOC) and not is_grounded("", DOC)


def test_tool_flags_hallucinated_fields():
    doc = "Hooli invoice. Amount: see attached. Due: upon receipt."
    out = FieldGroundingTool().execute({"document": doc, "fields": {
        "vendor": "Hooli", "total": 500.0, "due_date": "2026-12-31"}})
    assert out["grounded"] is False and out["ungrounded"] == ["due_date", "total"]
