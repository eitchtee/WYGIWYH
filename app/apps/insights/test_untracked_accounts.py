from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import Account
from apps.currencies.models import Currency
from apps.transactions.models import (
    Transaction,
    TransactionCategory,
    TransactionEntity,
    TransactionTag,
)

VIEWS = (("month", 3), ("year", 2025))


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    WHITENOISE_AUTOREFRESH=True,
)
class UntrackedAccountsTests(TestCase):
    """
    Untracked accounts in the month by month and year by year insights.

    Base data, March 2025: a 100 expense in a tracked account and a 900 expense
    in an untracked one, in the same category, tags and entities.
    """

    def setUp(self):
        self.user = self._user("owner@example.com")
        self.client.force_login(self.user)

        self.usd = Currency.objects.create(code="USD", name="Dollar", decimal_places=2)
        self.eur = Currency.objects.create(code="EUR", name="Euro", decimal_places=2)
        self.food = TransactionCategory.objects.create(name="Food", owner=self.user)
        self.tags, self.entities = (
            [model.objects.create(name=name, owner=self.user) for name in "AB"]
            for model in (TransactionTag, TransactionEntity)
        )
        self.tracked = self._account("Tracked", self.usd)
        self.untracked = self._account("Untracked", self.usd)
        self.untracked.untracked_by.add(self.user)

        self._add("100", self.tracked)
        self._add("900", self.untracked)

    def _user(self, email):
        return get_user_model().objects.create_user(email=email, password="password")

    def _account(self, name, currency):
        return Account.objects.create(name=name, currency=currency, owner=self.user)

    def _add(self, amount, account, when=date(2025, 3, 10), type="EX"):
        transaction = Transaction.objects.create(
            owner=self.user,
            account=account,
            type=type,
            amount=Decimal(amount),
            date=when,
            reference_date=when.replace(day=1),
            category=self.food,
        )
        transaction.tags.set(self.tags)
        transaction.entities.set(self.entities)

    def _get(self, view, group_by="categories", year=2025):
        params = {"group_by": group_by}
        if view == "month":
            params["year"] = year
        response = self.client.get(
            reverse(f"insights_{view}_by_{view}"), params, HTTP_HX_REQUEST="true"
        )
        self.assertEqual(response.status_code, 200)
        return response

    def _amounts(self, cell):
        return {
            data["currency"]["code"]: data["final_total"]
            for data in cell["currencies"].values()
        }

    def _assert_everywhere(self, expected):
        """Every row, the only month or year, and the grand total are the same."""
        for view, period in VIEWS:
            for group_by, names in (
                ("categories", ["Food"]),
                ("tags", ["A", "B"]),
                ("entities", ["A", "B"]),
            ):
                with self.subTest(view=view, group_by=group_by):
                    data = self._get(view, group_by).context["data"]
                    self.assertEqual(
                        {
                            item["name"]: self._amounts(item["total"])
                            for item in data["items"].values()
                        },
                        {name: expected for name in names},
                    )
                    self.assertEqual(
                        {
                            key: self._amounts(cell)
                            for key, cell in data[f"{view}_totals"].items()
                        },
                        {period: expected},
                    )
                    self.assertEqual(self._amounts(data["grand_total"]), expected)

    def test_untracked_account_stays_out(self):
        self._assert_everywhere({"USD": -100})

    def test_tracking_the_account_again_brings_it_back(self):
        self.untracked.untracked_by.remove(self.user)

        self._assert_everywhere({"USD": -1000})

    def test_currency_only_in_untracked_account_stays_out(self):
        other = self._account("Untracked euros", self.eur)
        other.untracked_by.add(self.user)
        self._add("70", other)

        self._assert_everywhere({"USD": -100})

    def test_transfer_to_untracked_account_counts_on_the_tracked_side(self):
        self._add("40", self.tracked)
        self._add("40", self.untracked, type="IN")

        self._assert_everywhere({"USD": -140})

    def test_untracking_only_affects_the_user_who_did_it(self):
        partner = self._user("partner@example.com")
        for account in (self.tracked, self.untracked):
            account.shared_with.add(partner)
        self.tracked.untracked_by.add(partner)

        self._assert_everywhere({"USD": -100})
        self.client.force_login(partner)
        self._assert_everywhere({"USD": -900})

    def test_years_with_only_untracked_transactions_are_not_listed(self):
        self._add("5", self.untracked, when=date(2024, 6, 1))

        month_data = self._get("month").context["data"]
        self.assertEqual(month_data["available_years"], [2025])
        self.assertEqual(self._get("year").context["data"]["years"], [2025])

    def test_year_menu_stays_when_the_selected_year_is_empty(self):
        self._add("5", self.untracked, when=date(2024, 6, 1))

        response = self._get("month", year=2024)
        self.assertContains(response, "No transactions for this year")
        self.assertContains(response, "set the value of #year-selector to '2025'")

    def test_every_account_untracked(self):
        self.tracked.untracked_by.add(self.user)

        for view, _ in VIEWS:
            with self.subTest(view=view):
                response = self._get(view)
                self.assertEqual(response.context["data"]["items"], {})
                self.assertContains(response, "No transactions")
