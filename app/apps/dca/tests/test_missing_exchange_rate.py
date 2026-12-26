import json
import re
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.api.serializers import DCAEntrySerializer, DCAStrategySerializer
from apps.currencies.models import Currency, ExchangeRate
from apps.dca.models import DCAEntry, DCAStrategy

ENTRY_FIGURES = ("current_value", "profit_loss", "profit_loss_percentage")
TOTAL_FIGURES = (
    "current_total_value",
    "total_profit_loss",
    "total_profit_loss_percentage",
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
class MissingExchangeRateTests(TestCase):
    """
    A strategy's value and P/L when its currencies have no exchange rate.

    Base data: 5,000 dollars paid for 0.1 BTC.
    """

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="owner@example.com", password="password"
        )
        self.usd = Currency.objects.create(
            code="USD", name="US Dollar", decimal_places=2, prefix="$ "
        )
        self.btc = Currency.objects.create(
            code="BTC", name="Bitcoin", decimal_places=8, suffix=" BTC"
        )
        self.strategy = self._strategy(self.btc)
        self.entry = self._entry("5000", "0.1")

    def _strategy(self, target_currency):
        return DCAStrategy.all_objects.create(
            name="Plan",
            owner=self.user,
            target_currency=target_currency,
            payment_currency=self.usd,
        )

    def _entry(self, paid, received, strategy=None, day=1):
        return DCAEntry.objects.create(
            strategy=strategy or self.strategy,
            date=date(2025, 1, day),
            amount_paid=Decimal(paid),
            amount_received=Decimal(received),
        )

    def _rate(self, rate):
        ExchangeRate.objects.create(
            from_currency=self.btc,
            to_currency=self.usd,
            rate=Decimal(rate),
            date=timezone.now(),
        )

    def _assert_figures(self, obj, names, expected):
        for name, value in zip(names, expected, strict=True):
            with self.subTest(name):
                actual = getattr(obj, name)()
                if value is None:
                    self.assertIsNone(actual)
                else:
                    self.assertEqual(actual, Decimal(value))

    def _page(self):
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("dca_strategy_detail", args=[self.strategy.id]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def _performance_chart(self, html):
        """The P/L % values as written in the script."""
        return re.search(r"data: \[\s*([^\]]*?)\s*\],\s*stepped", html).group(1)

    def _api(self, path):
        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.get(f"/api/dca/{path}/")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_no_rate_has_no_value_or_result(self):
        self._assert_figures(self.entry, ENTRY_FIGURES, (None, None, None))
        self._assert_figures(self.strategy, TOTAL_FIGURES, (None, None, None))
        self.assertEqual(self.strategy.total_invested(), Decimal("5000"))
        self.assertEqual(self.strategy.average_entry_price(), Decimal("50000"))

    def test_no_rate_with_nothing_paid_has_no_percentage(self):
        self.entry.delete()
        gift = self._entry("0", "0.1")

        self._assert_figures(gift, ENTRY_FIGURES, (None, None, None))
        self._assert_figures(self.strategy, TOTAL_FIGURES, (None, None, None))

    def test_no_partial_total(self):
        """An entry that received nothing is worth 0, but the total is still unknown."""
        nothing_received = self._entry("100", "0", day=2)

        self._assert_figures(nothing_received, ENTRY_FIGURES, ("0", "-100", "-100"))
        self._assert_figures(self.strategy, TOTAL_FIGURES, (None, None, None))

    def test_page_without_rate(self):
        html = self._page()

        self.assertIn("No exchange rate available", html)
        self.assertNotIn("-100.00%", html)
        self.assertNotIn('data-amount="-', html)
        # Received and paid, invested, received and average price: no value, no P/L
        self.assertEqual(html.count("data-amount="), 5)
        self.assertNotIn('data-amount=""', html)
        self.assertNotRegex(html, r">\s*%\s*<")
        self.assertNotIn("badge-error", html)
        self.assertNotRegex(html, r"text-base-content text-(error|success)")
        # Entry value and P/L, total value, total P/L and total % P/L
        self.assertEqual(len(re.findall(r">\s*-\s*<", html)), 5)

    def test_charts_without_rate(self):
        self._entry("100", "0", day=2)

        html = self._page()

        self.assertEqual(self._performance_chart(html), "null, -100")
        data = re.search(r'id="priceComparisonData"[^>]*>(.*?)</script>', html)
        self.assertIsNotNone(data)
        prices = json.loads(data.group(1))
        self.assertEqual(prices["entry_prices"], [5000, 100])
        self.assertEqual(prices["current_prices"], [None, 0])
        self.assertEqual(prices["amounts_bought"], [0.1, 0])

    def test_api_without_rate(self):
        entry = self._api(f"entries/{self.entry.id}")
        strategy = self._api(f"strategies/{self.strategy.id}")
        prices = self._api(f"strategies/{self.strategy.id}/price_comparison")

        for data in (entry, strategy["entries"][0]):
            self.assertEqual([data[name] for name in ENTRY_FIGURES], [None] * 3)
        self.assertEqual([strategy[name] for name in TOTAL_FIGURES], [None] * 3)
        self.assertEqual(Decimal(strategy["total_invested"]), Decimal("5000"))
        self.assertEqual(prices["current_prices"], [None])

    def test_api_schema_says_figures_can_be_null(self):
        for serializer, names in (
            (DCAEntrySerializer(), ENTRY_FIGURES),
            (DCAStrategySerializer(), TOTAL_FIGURES),
        ):
            for name in names:
                with self.subTest(name):
                    self.assertTrue(serializer.fields[name].allow_null)

    def test_rate_keeps_figures(self):
        for rate, figures in (
            ("60000", ("6000", "1000", "20")),
            ("0.0001", ("0.00001", "-4999.99999", "-99.9999998")),
            ("0", ("0", "-5000", "-100")),
        ):
            with self.subTest(rate=rate):
                ExchangeRate.objects.all().delete()
                self._rate(rate)

                self._assert_figures(self.entry, ENTRY_FIGURES, figures)
                self._assert_figures(self.strategy, TOTAL_FIGURES, figures)

    def test_page_with_rate(self):
        self._rate("60000")

        html = self._page()

        self.assertNotIn("No exchange rate available", html)
        self.assertEqual(html.count('data-amount="6000"'), 2)
        self.assertEqual(html.count('data-amount="1000"'), 1)
        self.assertEqual(html.count("20.00%"), 2)
        self.assertEqual(self._performance_chart(html), "20")
        self.assertEqual(html.count("text-base-content text-success"), 2)

    def test_nothing_received_is_still_a_loss(self):
        self.entry.delete()
        entry = self._entry("100", "0")

        self._assert_figures(entry, ENTRY_FIGURES, ("0", "-100", "-100"))
        self._assert_figures(self.strategy, TOTAL_FIGURES, ("0", "-100", "-100"))

    def test_strategy_without_entries_is_still_zero(self):
        self.entry.delete()

        self._assert_figures(self.strategy, TOTAL_FIGURES, ("0", "0", "0"))

    def test_same_currency_is_unchanged(self):
        strategy = self._strategy(self.usd)
        entry = self._entry("100", "80", strategy=strategy)

        self._assert_figures(entry, ENTRY_FIGURES, ("0", "-100", "-100"))
        self._assert_figures(strategy, TOTAL_FIGURES, ("0", "-100", "-100"))
