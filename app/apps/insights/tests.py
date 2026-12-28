from decimal import Decimal

from dateutil.relativedelta import relativedelta
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Account
from apps.currencies.models import Currency
from apps.transactions.models import Transaction, TransactionCategory


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    WHITENOISE_AUTOREFRESH=True,
)
class EmergencyFundTests(TestCase):
    """
    Base data: 1,000 of rent in each of the last 12 full months and an income
    that leaves 18,000 in the account. On its own that is an average of 1,000
    and 18 months.
    """

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="fund@example.com", password="password"
        )
        self.client.force_login(self.user)
        self.this_month = timezone.now().date().replace(day=1)

        self.eur = Currency.objects.create(code="EUR", name="Euro", decimal_places=2)
        self.usd = Currency.objects.create(code="USD", name="Dollar", decimal_places=2)
        self.checking = self._account("Checking", self.eur)
        self.rent = TransactionCategory.objects.create(name="Rent", owner=self.user)

        for months_ago in range(1, 13):
            self._expense("1000", months_ago, category=self.rent)
        self._income("30000")

    def _account(self, name, currency, **kwargs):
        return Account.objects.create(
            name=name, currency=currency, owner=self.user, **kwargs
        )

    def _transaction(self, type, amount, months_ago, account=None, **kwargs):
        when = self.this_month - relativedelta(months=months_ago)
        return Transaction.objects.create(
            account=account or self.checking,
            owner=self.user,
            type=type,
            amount=Decimal(amount),
            date=when,
            reference_date=when,
            **kwargs,
        )

    def _expense(self, amount, months_ago, **kwargs):
        return self._transaction("EX", amount, months_ago, **kwargs)

    def _income(self, amount, **kwargs):
        return self._transaction("IN", amount, 1, **kwargs)

    def _fund(self):
        response = self.client.get(
            reverse("insights_emergency_fund"), HTTP_HX_REQUEST="true"
        )
        self.assertEqual(response.status_code, 200)
        return {
            data["currency"]["code"]: data for data in response.context["data"].values()
        }

    def _assert_fund(self, data, total, average, months):
        self.assertEqual(
            (data["total_current"], data["average"], data["months"]),
            (Decimal(total), Decimal(average), months),
        )

    def test_uncategorized_expenses_count_towards_the_average(self):
        for months_ago in range(1, 13):
            self._expense("500", months_ago)
        self._income("6000")

        # (1,000 + 500) a month; 18,000 / 1,500
        self._assert_fund(self._fund()["EUR"], "18000", "1500", 12)

    def test_month_with_only_uncategorized_expenses_is_averaged(self):
        savings = self._account("Dollars", self.usd)
        self._income("3000", account=savings)
        self._expense("300", 2, account=savings, category=self.rent)
        self._expense("100", 3, account=savings)

        # 2,600 left; (300 + 100) / 2 months; 2,600 / 200
        self._assert_fund(self._fund()["USD"], "2600", "200", 13)

    def test_muted_unpaid_asset_and_untracked_expenses_stay_out(self):
        muted = TransactionCategory.objects.create(
            name="Muted", owner=self.user, mute=True
        )
        house = self._account("House", self.eur, is_asset=True)
        untracked = self._account("Untracked", self.eur)
        untracked.untracked_by.add(self.user)

        self._expense("110", 1, category=muted)
        self._expense("120", 1, mute=True)
        self._expense("130", 1, category=self.rent, mute=True)
        self._expense("140", 1, is_paid=False)
        self._expense("150", 1, account=house)
        self._expense("160", 1, account=untracked)

        # Muted expenses still leave the account: 18,000 - 110 - 120 - 130
        self._assert_fund(self._fund()["EUR"], "17640", "1000", 17)

    def test_only_the_last_12_full_months_are_averaged(self):
        self._expense("1200", 0)
        self._expense("1300", 13)
        # First month of the window: 12,000 + 2,400 over 12 months
        self._expense("2400", 12)

        # 18,000 - 1,200 - 1,300 - 2,400 = 13,100; 13,100 / 1,200 = 10.9
        self._assert_fund(self._fund()["EUR"], "13100", "1200", 10)

    def test_uncategorized_transfer_is_not_an_expense(self):
        savings = self._account("Savings", self.eur)
        for months_ago in range(1, 13):
            self._expense("500", months_ago).add_transfer_side(savings, Decimal("500"))

        # The money only changed accounts
        self._assert_fund(self._fund()["EUR"], "18000", "1000", 18)

    def test_currency_with_only_archived_accounts_is_left_out(self):
        old = self._account("Old account", self.usd)
        self._expense("20", 3, account=old, category=self.rent)
        old.is_archived = True
        old.save()

        fund = self._fund()

        self.assertNotIn("USD", fund)
        self._assert_fund(fund["EUR"], "18000", "1000", 18)

    def test_spending_of_an_archived_account_stays_in_the_average(self):
        old = self._account("Old account", self.eur)
        for months_ago in range(1, 13):
            self._expense("200", months_ago, account=old, category=self.rent)
        old.is_archived = True
        old.save()

        # Its balance is left out, what was spent from it isn't: 18,000 / 1,200
        self._assert_fund(self._fund()["EUR"], "18000", "1200", 15)

    def test_currency_with_only_zero_expenses_has_no_average(self):
        savings = self._account("Dollars", self.usd)
        self._income("50", account=savings)
        self._expense("0", 1, account=savings, category=self.rent)

        self.assertNotIn("average", self._fund()["USD"])
