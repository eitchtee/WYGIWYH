from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import Account
from apps.currencies.models import Currency
from apps.transactions.models import Transaction

HTMX = {"HTTP_HX_REQUEST": "true"}


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    WHITENOISE_AUTOREFRESH=True,
)
class YearlyOverviewUntrackedAccountTests(TestCase):
    """A user who untracks an account does not want it in the yearly totals."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="yearly@example.com", password="password"
        )
        self.client.force_login(self.user)

        self.usd = Currency.objects.create(
            code="USD", name="US Dollar", decimal_places=2, prefix="$ "
        )
        self.eur = Currency.objects.create(
            code="EUR", name="Euro", decimal_places=2, prefix="€ "
        )

        self.tracked = Account.objects.create(
            name="Tracked", currency=self.usd, owner=self.user
        )
        self.untracked = Account.objects.create(
            name="Untracked", currency=self.usd, owner=self.user
        )
        self.untracked.untracked_by.add(self.user)

        Transaction.objects.create(
            account=self.tracked,
            type=Transaction.Type.EXPENSE,
            is_paid=True,
            date=date(2025, 12, 10),
            reference_date=date(2025, 12, 1),
            amount=Decimal("100.00"),
            description="Counted",
            owner=self.user,
        )
        Transaction.objects.create(
            account=self.untracked,
            type=Transaction.Type.EXPENSE,
            is_paid=True,
            date=date(2025, 12, 11),
            reference_date=date(2025, 12, 1),
            amount=Decimal("999.00"),
            description="Not counted",
            owner=self.user,
        )

    def test_account_totals_leave_out_an_account_the_user_untracked(self):
        response = self.client.get(
            reverse("yearly_overview_account_data", kwargs={"year": 2025}),
            **HTMX,
        )

        totals = response.context["totals"]
        self.assertIn(self.tracked.id, totals)
        self.assertNotIn(self.untracked.id, totals)

    def test_currency_totals_leave_out_an_account_the_user_untracked(self):
        # The currency tab already behaves this way; it is the reference the
        # account tab is held to.
        self.untracked.currency = self.eur
        self.untracked.save(update_fields=["currency"])

        response = self.client.get(
            reverse("yearly_overview_currency_data", kwargs={"year": 2025}),
            **HTMX,
        )

        totals = response.context["totals"]
        self.assertIn(self.usd.id, totals)
        self.assertNotIn(self.eur.id, totals)
