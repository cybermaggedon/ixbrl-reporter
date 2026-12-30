"""Exercise both readers against the same GnuCash transaction flags."""

from datetime import date

import piecash
import pytest

from ixbrl_reporter.accounts import get_class
from ixbrl_reporter.config import Config
from ixbrl_reporter.data_source import DataSource


def postings(close):
    end = date(2025, 3, 31)
    yield end, "Bank", "Sales", 100, "Closing Entries", False
    yield end, "Expenses", "Bank", 30, "Office", False
    if close:
        yield end, "Sales", "Retained Earnings", 100, "Year end", True
        yield end, "Retained Earnings", "Expenses", 30, "", True
        # An ordinary opening reserve must survive alongside the closing splits.
        yield date(2024, 3, 31), "Bank", "Retained Earnings", 25, "Closing Entries", False
    yield date(2025, 4, 1), "Bank", "Sales", 12, "Sales", False


def populate(account, post, close):
    account("Bank", "BANK")
    account("Income", "INCOME")
    account("Sales", "INCOME", "Income")
    account("Expenses", "EXPENSE")
    account("Equity", "EQUITY")
    if close:
        account("Retained Earnings", "EQUITY", "Equity")
    for row in postings(close):
        post(*row)


def make_sqlite(path, close):
    with piecash.create_book(str(path), currency="GBP") as book:
        gbp = book.default_currency
        accounts = {None: book.root_account}

        def account(name, kind, parent=None):
            accounts[name] = piecash.Account(name, kind, gbp, parent=accounts[parent])

        def post(day, debit, credit, amount, description, closing):
            tx = piecash.Transaction(gbp, post_date=day, description=description, splits=[
                piecash.Split(accounts[debit], amount), piecash.Split(accounts[credit], -amount),
            ])
            if closing or day == date(2025, 4, 1):
                tx["book_closing"] = int(closing)

        populate(account, post, close)
        book.save()


def make_xml(path, close):
    g = pytest.importorskip("gnucash")
    with g.Session("xml://" + str(path), g.SessionOpenMode.SESSION_NEW_STORE) as session:
        book = session.book
        gbp = book.get_table().lookup("CURRENCY", "GBP")
        accounts = {None: book.get_root_account()}

        def account(name, kind, parent=None):
            acct = accounts[name] = g.Account(book)
            acct.SetName(name)
            acct.SetType(getattr(g, "ACCT_TYPE_" + kind))
            acct.SetCommodity(gbp)
            accounts[parent].append_child(acct)

        def post(day, debit, credit, amount, description, closing):
            tx = g.Transaction(book)
            tx.BeginEdit()
            tx.SetDate(day.day, day.month, day.year)
            tx.SetCurrency(gbp)
            tx.SetDescription(description)
            tx.SetIsClosingTxn(closing)
            for name, value in [(debit, amount), (credit, -amount)]:
                split = g.Split(book)
                split.SetParent(tx)
                split.SetAccount(accounts[name])
                split.SetValue(g.GncNumeric(value, 1))
                split.SetAmount(g.GncNumeric(value, 1))
            tx.CommitEdit()

        populate(account, post, close)


@pytest.mark.parametrize("kind", ["piecash", "gnucash"])
@pytest.mark.parametrize("close", [False, True])
def test_prior_profit_and_current_reserves(tmp_path, kind, close):
    path = tmp_path / "book.gnucash"
    if kind == "gnucash":
        make_xml(path, close)
    else:
        make_sqlite(path, close)
    reader = get_class(kind)(str(path), "GBP", rw=kind == "gnucash")
    cfg = Config.makevalue({
        "metadata": {
            "business": {"entity-scheme": "urn:example", "company-number": "1"},
            "accounting": {"periods": [
                {"name": str(y), "start": f"{y}-04-01", "end": f"{y + 1}-03-31"}
                for y in (2024, 2025)
            ]},
        },
        "report": {"computations": [
            {"id": "profit", "kind": "line", "period": "in-year", "accounts": ["Income", "Expenses"]},
            {"id": "reserves", "kind": "line", "period": "at-end", "accounts": ["Income", "Expenses"],
             "optional-accounts": ["Equity:Retained Earnings"]},
            {"id": "cash", "kind": "line", "period": "at-end", "accounts": ["Bank"]},
        ]},
    })
    source = DataSource(cfg, reader)
    prior, current = [source.perform_computations(p) for p in source.get_periods()]
    assert prior["profit"].value == 70
    assert current["profit"].value == 12
    opening = 25 if close else 0
    for result, expected in [(prior, opening + 70), (current, opening + 82)]:
        assert result["reserves"].value == result["cash"].value == expected
