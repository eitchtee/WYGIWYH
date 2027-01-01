import re
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Account, AccountGroup
from apps.common.middleware.thread_local import delete_current_user, write_current_user
from apps.currencies.models import Currency, ExchangeRate
from apps.mini_tools.utils.exchange_rate_map import get_currency_exchange_map
from apps.mini_tools.utils.simulator import get_simulator_baseline
from apps.transactions.models import Transaction


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    WHITENOISE_AUTOREFRESH=True,
)
@patch(
    "apps.mini_tools.utils.simulator.timezone.localdate",
    return_value=date(2026, 3, 15),
)
class SimulatorTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(
            email="testuser@test.com", password="testpass123"
        )
        self.client.login(username="testuser@test.com", password="testpass123")
        write_current_user(self.user)

        self.currency = Currency.objects.create(
            code="USD", name="US Dollar", decimal_places=2, prefix="$ "
        )
        group = AccountGroup.objects.create(name="Group")
        self.account = Account.objects.create(
            name="Checking", group=group, currency=self.currency
        )

    def tearDown(self):
        delete_current_user()

    def _transaction(self, type, amount, reference_date, is_paid=True, account=None):
        return Transaction.objects.create(
            account=account or self.account,
            type=type,
            is_paid=is_paid,
            date=reference_date,
            reference_date=reference_date,
            amount=Decimal(amount),
            description="Test",
            owner=self.user,
        )

    def _currency(self, baseline):
        return next(c for c in baseline["currencies"] if c["id"] == self.currency.id)

    def test_baseline_monthly_projection(self, _):
        self._transaction(Transaction.Type.INCOME, "1000", date(2026, 1, 1))
        self._transaction(Transaction.Type.EXPENSE, "200", date(2026, 2, 1), False)
        self._transaction(Transaction.Type.INCOME, "500", date(2026, 3, 1), False)
        self._transaction(Transaction.Type.EXPENSE, "50", date(2026, 3, 1))
        self._transaction(Transaction.Type.EXPENSE, "100", date(2031, 5, 1), False)

        baseline = get_simulator_baseline(self.user)
        currency = self._currency(baseline)

        self.assertEqual(baseline["current_month"], "2026-03")
        self.assertEqual(
            currency["monthly"],
            {"2026-01": 1000.0, "2026-02": -200.0, "2026-03": 450.0, "2031-05": -100.0},
        )
        self.assertIsNone(currency["exchange"])

    def test_baseline_ignores_archived_and_untracked_accounts(self, _):
        group = AccountGroup.objects.create(name="Other")
        archived = Account.objects.create(
            name="Old", group=group, currency=self.currency, is_archived=True
        )
        untracked = Account.objects.create(
            name="Hidden", group=group, currency=self.currency
        )
        untracked.untracked_by.add(self.user)

        self._transaction(Transaction.Type.INCOME, "100", date(2026, 3, 1))
        self._transaction(
            Transaction.Type.INCOME, "1000", date(2026, 3, 1), account=archived
        )
        self._transaction(
            Transaction.Type.INCOME, "1000", date(2026, 3, 1), account=untracked
        )

        currency = self._currency(get_simulator_baseline(self.user))

        self.assertEqual(currency["monthly"], {"2026-03": 100.0})

    def test_baseline_exchange_rate(self, _):
        euro = Currency.objects.create(
            code="EUR", name="Euro", decimal_places=2, suffix=" EUR"
        )
        self.currency.exchange_currency = euro
        self.currency.save()
        ExchangeRate.objects.create(
            from_currency=self.currency,
            to_currency=euro,
            rate=Decimal("0.5"),
            date=timezone.now(),
        )

        currency = self._currency(get_simulator_baseline(self.user))

        self.assertEqual(
            currency["exchange"],
            {"rate": 0.5, "prefix": "", "suffix": " EUR", "decimal_places": 2},
        )

    def test_simulator_view_renders(self, _):
        response = self.client.get(reverse("simulator"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="simulator-baseline"')
        self.assertContains(response, "sim-start")


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    WHITENOISE_AUTOREFRESH=True,
)
class CurrencyConverterRatesTests(TestCase):
    """The rates listed under the currency converter."""

    def setUp(self):
        self.now = timezone.now()
        self.eur = Currency.objects.create(
            code="EUR", name="Euro", decimal_places=2, suffix=" EUR"
        )
        self.usd = Currency.objects.create(
            code="USD", name="US Dollar", decimal_places=2, prefix="$ "
        )

    def _rate(self, from_currency, to_currency, rate, days_ago=0):
        ExchangeRate.objects.create(
            from_currency=from_currency,
            to_currency=to_currency,
            rate=Decimal(rate),
            date=self.now - timedelta(days=days_ago),
        )

    def _rates(self, days_ago=0):
        rate_map = get_currency_exchange_map(self.now - timedelta(days=days_ago))
        return {
            currency: {to: round(rate["rate"], 4) for to, rate in data["rates"].items()}
            for currency, data in rate_map.items()
        }

    def _add_third_currency(self):
        brl = Currency.objects.create(
            code="BRL", name="Brazilian Real", decimal_places=2, prefix="R$ "
        )
        self._rate(self.usd, brl, "4", days_ago=365)
        self._rate(self.usd, self.eur, "0.80", days_ago=10)
        self._rate(self.eur, brl, "6.25", days_ago=5)
        self._rate(brl, self.usd, "0.20", days_ago=1)

    def test_newer_rate_entered_the_other_way_round(self):
        self._rate(self.usd, self.eur, "0.80", days_ago=365)
        self._rate(self.eur, self.usd, "1.17")

        self.assertEqual(
            self._rates(),
            {
                "Euro": {"US Dollar": Decimal("1.17")},
                "US Dollar": {"Euro": Decimal("0.8547")},
            },
        )

    def test_newer_rate_from_the_currency_listed_last(self):
        self._rate(self.eur, self.usd, "1.25", days_ago=365)
        self._rate(self.usd, self.eur, "0.80", days_ago=30)
        self._rate(self.usd, self.eur, "0.50")

        self.assertEqual(
            self._rates(),
            {
                "Euro": {"US Dollar": Decimal("2")},
                "US Dollar": {"Euro": Decimal("0.50")},
            },
        )

    def test_closest_rate_is_used_even_if_it_is_not_the_newest(self):
        self._rate(self.usd, self.eur, "0.80", days_ago=100)
        self._rate(self.eur, self.usd, "1.17", days_ago=10)

        self.assertEqual(self._rates(90)["Euro"]["US Dollar"], Decimal("1.25"))
        self.assertEqual(self._rates(20)["Euro"]["US Dollar"], Decimal("1.17"))

    def test_each_direction_keeps_its_own_rate_on_a_tie(self):
        self._rate(self.usd, self.eur, "0.80")
        self._rate(self.eur, self.usd, "1.17")

        self.assertEqual(
            self._rates(),
            {
                "Euro": {"US Dollar": Decimal("1.17")},
                "US Dollar": {"Euro": Decimal("0.80")},
            },
        )

    def test_rates_in_one_direction_only(self):
        self._rate(self.eur, self.usd, "1.25")
        self._rate(self.eur, self.usd, "2", days_ago=30)

        self.assertEqual(
            self._rates(),
            {
                "Euro": {"US Dollar": Decimal("1.25")},
                "US Dollar": {"Euro": Decimal("0.80")},
            },
        )

    def test_pairs_do_not_affect_each_other(self):
        self._add_third_currency()

        self.assertEqual(
            self._rates(),
            {
                "Brazilian Real": {
                    "US Dollar": Decimal("0.20"),
                    "Euro": Decimal("0.16"),
                },
                "US Dollar": {
                    "Brazilian Real": Decimal("5"),
                    "Euro": Decimal("0.80"),
                },
                "Euro": {
                    "Brazilian Real": Decimal("6.25"),
                    "US Dollar": Decimal("1.25"),
                },
            },
        )

    def test_order_does_not_depend_on_the_dates(self):
        self._add_third_currency()

        with self.assertNumQueries(1):
            rate_map = get_currency_exchange_map()

        self.assertEqual(
            [(currency, list(data["rates"])) for currency, data in rate_map.items()],
            [
                ("Brazilian Real", ["US Dollar", "Euro"]),
                ("US Dollar", ["Brazilian Real", "Euro"]),
                ("Euro", ["Brazilian Real", "US Dollar"]),
            ],
        )

    def test_page_lists_the_rate_the_converter_uses(self):
        self._rate(self.usd, self.eur, "0.80", days_ago=365)
        self._rate(self.eur, self.usd, "1.17")
        self.client.force_login(
            get_user_model().objects.create_user(
                email="testuser@test.com", password="testpass123"
            )
        )

        page = self.client.get(reverse("currency_converter"))
        converted = self.client.get(
            reverse("currency_converter_convert"),
            {
                "from_value": "1000",
                "from_currency": self.eur.id,
                "to_currency": self.usd.id,
            },
        )

        listed = re.findall(
            r'card-data-label">([^<]+)<.*?data-amount="([^"]+)"',
            page.content.decode(),
            re.DOTALL,
        )
        self.assertEqual(
            [(currency, round(Decimal(rate), 4)) for currency, rate in listed],
            [("US Dollar", Decimal("1.17")), ("Euro", Decimal("0.8547"))],
        )
        self.assertEqual(converted.context["converted_amount"], Decimal("1170"))

    def test_converted_value_uses_the_decimal_places_of_the_currency(self):
        jpy = Currency.objects.create(code="JPY", name="Yen", decimal_places=0)
        self._rate(self.usd, jpy, "149.123456789")
        self._rate(self.usd, self.eur, "0.923456789")
        self.client.force_login(
            get_user_model().objects.create_user(
                email="testuser@test.com", password="testpass123"
            )
        )

        for currency, expected in ((jpy, "1,491"), (self.eur, "9.23")):
            with self.subTest(currency=currency.code):
                response = self.client.get(
                    reverse("currency_converter_convert"),
                    {
                        "from_value": "10",
                        "from_currency": self.usd.id,
                        "to_currency": currency.id,
                    },
                )
                self.assertContains(response, f'value="{expected}"')

    def test_value_that_is_not_a_usable_number_converts_to_nothing(self):
        self._rate(self.eur, self.usd, "1.17")
        self.client.force_login(
            get_user_model().objects.create_user(
                email="testuser@test.com", password="testpass123"
            )
        )

        for value in ("-", "abc", "NaN", "sNaN", "Infinity", "1e999999999"):
            with self.subTest(value=value):
                response = self.client.get(
                    reverse("currency_converter_convert"),
                    {
                        "from_value": value,
                        "from_currency": self.eur.id,
                        "to_currency": self.usd.id,
                    },
                )
                self.assertContains(response, 'value="-"')
