from datetime import datetime, timezone
from itertools import permutations

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.currencies.models import Currency, ExchangeRate


class ExchangeRateListTests(TestCase):
    def test_all_tab_pages_do_not_overlap_when_dates_repeat(self):
        self.client.force_login(get_user_model().objects.create_user(email="me@example.com", password="x"))
        currencies = [
            Currency.objects.create(code=f"C{i}", name=f"Currency {i}", decimal_places=2) for i in range(12)
        ]
        ExchangeRate.objects.bulk_create(
            ExchangeRate(from_currency=a, to_currency=b, rate=1, date=datetime(2026, 5, 5, tzinfo=timezone.utc))
            for a, b in permutations(currencies, 2)
        )
        ids = list(ExchangeRate.objects.order_by("id").values_list("id", flat=True))
        # Rewrite some rows so that their order on disk doesn't match their ids
        ExchangeRate.objects.filter(id__in=ids[20:60]).update(automatic=True)

        found = []
        for page in (1, 2):
            response = self.client.get(
                reverse("exchange_rates_list_pair"), {"page": page}, HTTP_HX_REQUEST="true"
            )
            found += [rate.id for rate in response.context["page_obj"]]
        self.assertEqual(found, ids[::-1])
