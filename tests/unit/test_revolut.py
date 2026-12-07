from types import SimpleNamespace
from unittest.mock import patch

from webapp.processing import process_pdf
from webapp.revolut import is_revolut_statement, parse_revolut_statement


def _header(out_end, in_end, balance_end):
    line = "Date".ljust(22) + "Description"
    for label, end in (("Money out", out_end), ("Money in", in_end), ("Balance", balance_end)):
        line = line.ljust(end - len(label)) + label
    return line


def _row(date, title, amount, amount_end, balance, balance_end):
    line = (date.ljust(22) + title).ljust(amount_end - len(amount)) + amount
    return line.ljust(balance_end - len(balance)) + balance


def _detail(text):
    return " " * 22 + text


def _statement(total_out="S$1,083.39", total_in="S$200.00"):
    page_1 = [
        "SGD Statement",
        "Revolut Technologies Singapore Pte. Ltd.",
        "Balance summary",
        f" Total      S$1,000.00      {total_out}      {total_in}      S$116.61",
        "Account transactions from November 1, 2026 to November 30, 2026",
        _header(60, 80, 100),
        _row("Nov 1, 2026", "Grab", "S$58.40", 59, "S$941.60", 100),
        _detail("To: Grab* A-abc123, Singapore"),
        _detail("Card: 123456******0000"),
        _row("Nov 9, 2026", "Deposit", "S$200.00", 80, "S$1,141.60", 100),
        _detail("Reference: Transfer from *0001"),
        _detail("From: JANE DOE, 000000000001"),
        _row("Nov 10, 2026", "Laptop Store", "S$1,017.88", 60, "S$123.72", 100),
        _detail("To: Laptop Store, Singapore"),
        "© 2026 Revolut Technologies Singapore Pte. Ltd.          Page 1 of 2",
    ]
    # the second page is laid out narrower than the first
    page_2 = [
        _header(45, 60, 75),
        _row("Nov 22, 2026", "Railway", "S$7.11", 44, "S$116.61", 75),
        (_detail("Fee: S$0.07")).ljust(39) + "S$7.04",
        (_detail("Revolut Rate S$1.00 = $0.77")).ljust(40) + "$5.45",
        _detail("To: Railway, Railway.com, CA"),
        _detail("Card: 123456******0000"),
    ]
    return [page_1, page_2]


def test_parses_each_transaction_with_direction_from_its_column():
    statement = parse_revolut_statement(_statement())

    assert [(tx.date, tx.amount, tx.description) for tx in statement.transactions] == [
        ("2026-11-01", -58.40, "Grab To: Grab* A-abc123, Singapore"),
        ("2026-11-09", 200.00, "Deposit Reference: Transfer from *0001 From: JANE DOE, 000000000001"),
        ("2026-11-10", -1017.88, "Laptop Store To: Laptop Store, Singapore"),
        ("2026-11-22", -7.11, "Railway To: Railway, Railway.com, CA"),
    ]
    assert statement.totals_match is True


def test_reports_when_parsed_totals_differ_from_the_statement_summary():
    assert parse_revolut_statement(_statement(total_out="S$999.99")).totals_match is False


def test_totals_are_unknown_without_a_summary_row():
    pages = [[line for line in page if "Total" not in line] for page in _statement()]

    assert parse_revolut_statement(pages).totals_match is None


def test_only_revolut_statements_are_recognised():
    assert is_revolut_statement("\n".join(_statement()[0])) is True
    assert is_revolut_statement("DBS Bank Ltd\nDate   Description   Withdrawal   Deposit   Balance") is False
    assert is_revolut_statement("An article that mentions Revolut") is False


def _process(pages):
    document = SimpleNamespace(name="statement.pdf", raw_text="\n".join(line for page in pages for line in page))
    with patch("webapp.processing._page_lines", return_value=pages):
        return process_pdf(document)


def test_process_pdf_reads_a_revolut_statement():
    result = _process(_statement())

    assert result.file.metadata.bank_name == "Revolut"
    assert [tx.amount for tx in result.file.transactions] == [-58.40, 200.00, -1017.88, -7.11]
    assert result.warnings == []


def test_process_pdf_warns_when_revolut_totals_do_not_reconcile():
    result = _process(_statement(total_in="S$5.00"))

    assert [warning.level for warning in result.warnings] == ["error"]
