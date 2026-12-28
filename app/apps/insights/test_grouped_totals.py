from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import Account
from apps.currencies.models import Currency, ExchangeRate
from apps.transactions.models import (
    Transaction,
    TransactionCategory,
    TransactionEntity,
    TransactionTag,
)

NOTE = (
    "Transaction amounts associated with multiple tags or entities will be "
    "counted once for each one of them"
)


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    WHITENOISE_AUTOREFRESH=True,
)
class GroupedTotalsTests(TestCase):
    """
    Totals of the month by month and year by year insights.

    Base data, March 2025: a 300 expense in groups A and B, and a 50 expense in
    group A. A is 350, B is 300, and 350 was spent.
    """

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="totals@example.com", password="password"
        )
        self.client.force_login(self.user)

        self.usd = Currency.objects.create(code="USD", name="Dollar", decimal_places=2)
        self.eur = Currency.objects.create(code="EUR", name="Euro", decimal_places=2)
        self.accounts = {
            currency.code: Account.objects.create(
                name=currency.name, currency=currency, owner=self.user
            )
            for currency in (self.eur, self.usd)
        }
        self.tags = self._groups(TransactionTag)
        self.entities = self._groups(TransactionEntity)
        self.home, self.fun = (
            TransactionCategory.objects.create(name=name, owner=self.user)
            for name in ("Home", "Fun")
        )

        self._add("300", "AB", category=self.home)
        self._add("50", "A", category=self.fun)

    def _groups(self, model):
        return {
            name: model.objects.create(name=name, owner=self.user) for name in "ABC"
        }

    def _add(
        self, amount, groups="", when=date(2025, 3, 10), type="EX", code="EUR", **kwargs
    ):
        kwargs.setdefault("account", self.accounts[code])
        transaction = Transaction.objects.create(
            owner=self.user,
            type=type,
            amount=Decimal(amount),
            date=when,
            reference_date=when.replace(day=1),
            **kwargs,
        )
        transaction.tags.set(self.tags[name] for name in groups)
        transaction.entities.set(self.entities[name] for name in groups)
        return transaction

    def _get(self, view, group_by):
        params = {"group_by": group_by}
        if view == "month":
            params["year"] = 2025
        response = self.client.get(
            reverse(f"insights_{view}_by_{view}"), params, HTTP_HX_REQUEST="true"
        )
        self.assertEqual(response.status_code, 200)
        return response

    def _amounts(self, cell, exchanged=False):
        return {
            data["currency"]["code"]: (
                data["exchanged"]["final_total"] if exchanged else data["final_total"]
            )
            for data in cell["currencies"].values()
        }

    def _assert_page(self, view, group_by, rows, columns, total):
        data = self._get(view, group_by).context["data"]
        self.assertEqual(
            {
                item["name"]: self._amounts(item["total"])
                for item in data["items"].values()
            },
            rows,
        )
        self.assertEqual(
            {
                period: self._amounts(cell)
                for period, cell in data[f"{view}_totals"].items()
            },
            columns,
        )
        self.assertEqual(self._amounts(data["grand_total"]), total)

    def test_transaction_in_two_groups_counts_once(self):
        for view, period in (("month", 3), ("year", 2025)):
            for group_by in ("tags", "entities"):
                with self.subTest(view=view, group_by=group_by):
                    self._assert_page(
                        view,
                        group_by,
                        rows={"A": {"EUR": -350}, "B": {"EUR": -300}},
                        columns={period: {"EUR": -350}},
                        total={"EUR": -350},
                    )

    def test_rendered_total_row(self):
        for view in ("month", "year"):
            for group_by in ("tags", "entities"):
                with self.subTest(view=view, group_by=group_by):
                    html = self._get(view, group_by).content.decode()
                    footer = html[html.index("<tfoot>") : html.index("</tfoot>")]
                    # Grand total and the only column with transactions
                    self.assertEqual(footer.count("350.00"), 2)
                    self.assertNotIn("650.00", footer)

    def test_ungrouped_equal_amounts_and_income(self):
        self._add("50", "A")  # Same amount as another one in the same group
        self._add("20")
        self._add("1000", "ABC", type="IN")

        # 1000 - 300 - 50 - 50 - 20
        for view, period in (("month", 3), ("year", 2025)):
            for group_by in ("tags", "entities"):
                with self.subTest(view=view, group_by=group_by):
                    self._assert_page(
                        view,
                        group_by,
                        rows={
                            "A": {"EUR": 600},
                            "B": {"EUR": 700},
                            "C": {"EUR": 1000},
                            None: {"EUR": -20},
                        },
                        columns={period: {"EUR": 580}},
                        total={"EUR": 580},
                    )

    def test_periods_and_currencies_stay_apart(self):
        self._add("40", "AB", when=date(2025, 4, 5))
        self._add("7", "BC", code="USD")
        self._add("1", "AB", when=date(2024, 3, 5))

        self._assert_page(
            "month",
            "tags",
            rows={
                "A": {"EUR": -390},
                "B": {"EUR": -340, "USD": -7},
                "C": {"USD": -7},
            },
            columns={3: {"EUR": -350, "USD": -7}, 4: {"EUR": -40}},
            total={"EUR": -390, "USD": -7},
        )
        self._assert_page(
            "year",
            "tags",
            rows={
                "A": {"EUR": -391},
                "B": {"EUR": -341, "USD": -7},
                "C": {"USD": -7},
            },
            columns={2025: {"EUR": -390, "USD": -7}, 2024: {"EUR": -1}},
            total={"EUR": -391, "USD": -7},
        )

    def test_exchanged_totals(self):
        self.eur.exchange_currency = self.usd
        self.eur.save()
        ExchangeRate.objects.create(
            from_currency=self.eur,
            to_currency=self.usd,
            rate=Decimal("2"),
            date=datetime(2025, 1, 1, tzinfo=dt_timezone.utc),
        )

        for view, period in (("month", 3), ("year", 2025)):
            with self.subTest(view=view):
                data = self._get(view, "tags").context["data"]
                for cell in (data[f"{view}_totals"][period], data["grand_total"]):
                    self.assertEqual(self._amounts(cell, exchanged=True), {"EUR": -700})

    def test_unpaid_and_archived_stay_out(self):
        archived = Account.objects.create(
            name="Old", currency=self.eur, owner=self.user, is_archived=True
        )
        self._add("1000", "AB", is_paid=False)
        self._add("2000", "AB", account=archived)

        for view, period in (("month", 3), ("year", 2025)):
            with self.subTest(view=view):
                self._assert_page(
                    view,
                    "tags",
                    rows={"A": {"EUR": -350}, "B": {"EUR": -300}},
                    columns={period: {"EUR": -350}},
                    total={"EUR": -350},
                )

    def test_categories_still_add_up(self):
        self._add("20", "AB")

        for view, period in (("month", 3), ("year", 2025)):
            with self.subTest(view=view):
                self._assert_page(
                    view,
                    "categories",
                    rows={
                        "Home": {"EUR": -300},
                        "Fun": {"EUR": -50},
                        None: {"EUR": -20},
                    },
                    columns={period: {"EUR": -370}},
                    total={"EUR": -370},
                )

    def test_note_only_where_rows_can_overlap(self):
        for view in ("month", "year"):
            self.assertContains(self._get(view, "tags"), NOTE, count=1)
            self.assertContains(self._get(view, "entities"), NOTE, count=1)
            self.assertNotContains(self._get(view, "categories"), NOTE)
