import datetime
from decimal import Decimal
from unittest.mock import patch, MagicMock

from django.test import TestCase
from django.utils import timezone

from apps.currencies.models import Currency, ExchangeRate, ExchangeRateService
from apps.currencies.exchange_rates.fetcher import ExchangeRateFetcher
from apps.currencies.forms import ExchangeRateForm
from apps.currencies.utils.convert import convert


class ExchangeRateServiceFailureTrackingTests(TestCase):
    """Tests for the failure count tracking functionality."""

    def setUp(self):
        """Set up test data."""
        self.usd = Currency.objects.create(
            code="USD", name="US Dollar", decimal_places=2, prefix="$ "
        )
        self.eur = Currency.objects.create(
            code="EUR", name="Euro", decimal_places=2, prefix="€ "
        )
        self.eur.exchange_currency = self.usd
        self.eur.save()

        self.service = ExchangeRateService.objects.create(
            name="Test Service",
            service_type=ExchangeRateService.ServiceType.FRANKFURTER,
            is_active=True,
        )
        self.service.target_currencies.add(self.eur)

    def test_failure_count_increments_on_provider_error(self):
        """Test that failure_count increments when provider raises an exception."""
        self.assertEqual(self.service.failure_count, 0)

        with patch.object(
            self.service, "get_provider", side_effect=Exception("API Error")
        ):
            ExchangeRateFetcher._fetch_service_rates(self.service)

        self.service.refresh_from_db()
        self.assertEqual(self.service.failure_count, 1)

    def test_failure_count_resets_on_success(self):
        """Test that failure_count resets to 0 on successful fetch."""
        # Set initial failure count
        self.service.failure_count = 5
        self.service.save()

        # Mock a successful provider
        mock_provider = MagicMock()
        mock_provider.requires_api_key.return_value = False
        mock_provider.get_rates.return_value = [(self.usd, self.eur, Decimal("0.85"))]
        mock_provider.rates_inverted = False

        with patch.object(self.service, "get_provider", return_value=mock_provider):
            ExchangeRateFetcher._fetch_service_rates(self.service)

        self.service.refresh_from_db()
        self.assertEqual(self.service.failure_count, 0)

    def test_failure_count_accumulates_across_fetches(self):
        """Test that failure_count accumulates with consecutive failures."""
        self.assertEqual(self.service.failure_count, 0)

        with patch.object(
            self.service, "get_provider", side_effect=Exception("API Error")
        ):
            ExchangeRateFetcher._fetch_service_rates(self.service)
            self.service.refresh_from_db()
            self.assertEqual(self.service.failure_count, 1)

            ExchangeRateFetcher._fetch_service_rates(self.service)
            self.service.refresh_from_db()
            self.assertEqual(self.service.failure_count, 2)

            ExchangeRateFetcher._fetch_service_rates(self.service)
            self.service.refresh_from_db()
            self.assertEqual(self.service.failure_count, 3)

    def test_last_fetch_not_updated_on_failure(self):
        """Test that last_fetch is NOT updated when a failure occurs."""
        original_last_fetch = self.service.last_fetch
        self.assertIsNone(original_last_fetch)

        with patch.object(
            self.service, "get_provider", side_effect=Exception("API Error")
        ):
            ExchangeRateFetcher._fetch_service_rates(self.service)

        self.service.refresh_from_db()
        self.assertIsNone(self.service.last_fetch)
        self.assertEqual(self.service.failure_count, 1)

    def test_last_fetch_updated_on_success(self):
        """Test that last_fetch IS updated when fetch succeeds."""
        self.assertIsNone(self.service.last_fetch)

        mock_provider = MagicMock()
        mock_provider.requires_api_key.return_value = False
        mock_provider.get_rates.return_value = [(self.usd, self.eur, Decimal("0.85"))]
        mock_provider.rates_inverted = False

        with patch.object(self.service, "get_provider", return_value=mock_provider):
            ExchangeRateFetcher._fetch_service_rates(self.service)

        self.service.refresh_from_db()
        self.assertIsNotNone(self.service.last_fetch)
        self.assertEqual(self.service.failure_count, 0)


class ExchangeRateRetentionTests(TestCase):
    def setUp(self):
        self.usd = Currency.objects.create(code="USD", name="Dollar", decimal_places=2)
        self.eur = Currency.objects.create(
            code="EUR", name="Euro", decimal_places=2, exchange_currency=self.usd
        )
        self.service = ExchangeRateService.objects.create(
            name="S", service_type=ExchangeRateService.ServiceType.FRANKFURTER
        )

    def fetch(self, rate, when):
        with patch("django.utils.timezone.now", return_value=when):
            ExchangeRateFetcher._store_rate(self.service, self.eur, self.usd, Decimal(rate))

    def rates(self):
        return list(
            ExchangeRate.objects.order_by("date").values_list("rate", flat=True)
        )

    def test_keeps_every_fetch_by_default(self):
        for hour in (1, 2, 3):
            self.fetch(hour, timezone.now().replace(hour=hour))
        self.assertEqual(len(self.rates()), 3)

    def test_max_rates_deletes_the_oldest(self):
        self.service.max_rates = 2
        for hour in (1, 2, 3):
            self.fetch(hour, timezone.now().replace(hour=hour))
        self.assertEqual(self.rates(), [Decimal(2), Decimal(3)])

    def test_one_per_day_updates_the_days_rate(self):
        self.service.one_per_day = True
        day = timezone.localtime().replace(hour=10)
        self.fetch(1, day)
        self.fetch(2, day.replace(hour=11))
        self.fetch(3, day + datetime.timedelta(days=1))
        self.assertEqual(self.rates(), [Decimal(2), Decimal(3)])


class TransitiveServiceTests(TestCase):
    def setUp(self):
        self.usd = Currency.objects.create(code="USD", name="Dollar", decimal_places=2)
        self.brl = Currency.objects.create(code="BRL", name="Real", decimal_places=2)
        self.eur = Currency.objects.create(
            code="EUR", name="Euro", decimal_places=2, exchange_currency=self.usd
        )
        self.service = ExchangeRateService.objects.create(
            name="S", service_type=ExchangeRateService.ServiceType.TRANSITIVE
        )
        self.service.target_currencies.add(self.eur)
        self.add_rate(self.eur, self.brl, 6, days_ago=3)
        self.add_rate(self.usd, self.brl, 5, days_ago=3)

    def add_rate(self, from_currency, to_currency, rate, days_ago, automatic=False):
        ExchangeRate.objects.create(
            from_currency=from_currency,
            to_currency=to_currency,
            rate=Decimal(rate),
            date=timezone.now() - datetime.timedelta(days=days_ago),
            automatic=automatic,
        )

    def fetched_rate(self):
        ExchangeRateFetcher._fetch_service_rates(self.service)
        return convert(Decimal(1), self.eur, self.usd)[0]

    def test_rate_follows_the_rates_it_is_calculated_from(self):
        self.assertEqual(self.fetched_rate(), Decimal("1.2"))
        self.add_rate(self.usd, self.brl, 4, days_ago=1)
        self.assertEqual(self.fetched_rate(), Decimal("1.5"))

    def test_replaces_a_wrong_rate_stored_earlier(self):
        self.add_rate(self.eur, self.usd, "0.83", days_ago=2, automatic=True)
        self.assertEqual(self.fetched_rate(), Decimal("1.2"))


class ExchangeRateFormTests(TestCase):
    def test_rate_must_be_greater_than_zero(self):
        usd = Currency.objects.create(code="USD", name="Dollar", decimal_places=2)
        eur = Currency.objects.create(code="EUR", name="Euro", decimal_places=2)
        for rate, valid in (("0", False), ("-1", False), ("0.5", True)):
            with self.subTest(rate=rate):
                form = ExchangeRateForm(
                    {
                        "date": "2026-01-01 10:00",
                        "from_currency": eur.id,
                        "to_currency": usd.id,
                        "rate": rate,
                    }
                )
                self.assertEqual(form.is_valid(), valid, form.errors)
