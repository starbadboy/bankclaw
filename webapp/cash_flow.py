"""The one rule for what counts as income and spending. Mirrors cashFlowOf in dashboard/app/data.js."""


def cash_flow(amount: float, category: object) -> tuple[float, float]:
    """(income, spend) for one transaction.

    Transfers between own accounts are neither. Only Income-category rows are income. Any other money in
    (a refund, a loan drawdown) is negative spending in its own category.
    """
    name = str(category or "").strip().lower()
    if name == "transfer":
        return 0.0, 0.0
    if name == "income":
        return amount, 0.0
    return 0.0, -amount
