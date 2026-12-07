from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from monopoly.constants.statement import TransactionKind
from monopoly.statements import Transaction

from webapp.processing import process_pdf


def _tx(description, amount, **kwargs):
    return Transaction(transaction_date="2026-11-30", description=description, amount=amount, **kwargs)


def _process(transactions):
    statement = SimpleNamespace(config=SimpleNamespace(safety_check=False))
    pipeline = MagicMock()
    pipeline.extract.return_value = statement
    pipeline.transform.return_value = transactions
    parser = SimpleNamespace(bank=type("Uob", (), {}))
    document = SimpleNamespace(name="statement.pdf", raw_text="")
    with patch("webapp.processing._build_pipeline", return_value=(pipeline, parser)):
        return process_pdf(document)


def test_previous_balance_rows_are_not_imported_as_transactions():
    result = _process([
        _tx("PREVIOUS BALANCE", 996.35, kind=TransactionKind.PREVIOUS_BALANCE),
        _tx("KOUFU PTE LTD Singapore", 21.20),
    ])

    assert [tx.description for tx in result.file.transactions] == ["KOUFU PTE LTD Singapore"]
