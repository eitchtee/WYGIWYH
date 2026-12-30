from datetime import date, datetime, timezone

from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from apps.accounts.models import Account
from apps.currencies.models import Currency, ExchangeRate
from apps.dca.models import DCAEntry, DCAStrategy
from apps.splits.models import SplitEvent
from apps.transactions.models import Transaction

ROWS = 30


class StablePagingTests(APITestCase):
    """Rows that tie on the ordering must still show up on exactly one page."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(email="me@example.com", password="x")
        self.client.force_login(self.user)
        self.brl = Currency.objects.create(code="BRL", name="Real", decimal_places=2)
        self.usd = Currency.objects.create(code="USD", name="Dollar", decimal_places=2)
        self.account = Account.objects.create(name="Checking", currency=self.brl, owner=self.user)

    def _shuffle(self, rows, **unchanged):
        """Rewrites some rows so that their order on disk doesn't match their ids."""
        ids = list(rows.order_by("id").values_list("id", flat=True))
        self.assertEqual(len(ids), ROWS)
        rows.filter(id__in=ids[5:15]).update(**unchanged)
        return ids

    def _paged_ids(self, path, **query):
        found, page = [], 1
        while True:
            data = self.client.get(path, {**query, "page": page, "page_size": 7}).json()
            found += [row["id"] for row in data["results"]]
            if not data["next"]:
                return found
            page += 1

    def test_ordering_chosen_by_the_client(self):
        Transaction.objects.bulk_create(
            [
                Transaction(
                    account=self.account,
                    type="EX",
                    amount=1,
                    date=date(2026, 5, 5),
                    reference_date=date(2026, 5, 1),
                    owner=self.user,
                )
                for _ in range(ROWS)
            ],
            emit_signal=False,
        )
        ids = self._shuffle(Transaction.userless_all_objects.all(), emit_signal=False, notes="x")

        for ordering, expected in (
            ("date", ids),
            ("-date", ids[::-1]),
            ("-date,type", ids[::-1]),
            ("-date,id", ids),
            ("-id", ids[::-1]),
        ):
            with self.subTest(ordering=ordering):
                self.assertEqual(self._paged_ids("/api/transactions/", ordering=ordering), expected)

    def test_dca_strategies_default(self):
        DCAStrategy.all_objects.bulk_create(
            DCAStrategy(name="Same", target_currency=self.usd, payment_currency=self.brl, owner=self.user)
            for _ in range(ROWS)
        )
        rows = DCAStrategy.all_objects.all()
        rows.update(created_at=datetime(2026, 5, 5, tzinfo=timezone.utc))
        ids = self._shuffle(rows, notes="x")
        self.assertEqual(self._paged_ids("/api/dca/strategies/"), ids[::-1])

    def test_dca_entries_default(self):
        strategy = DCAStrategy.all_objects.create(
            name="Buys", target_currency=self.usd, payment_currency=self.brl, owner=self.user
        )
        DCAEntry.objects.bulk_create(
            DCAEntry(strategy=strategy, date=date(2026, 5, 5), amount_paid=1, amount_received=1)
            for _ in range(ROWS)
        )
        ids = self._shuffle(DCAEntry.objects.all(), notes="x")
        self.assertEqual(self._paged_ids("/api/dca/entries/"), ids[::-1])

    def test_split_events_default(self):
        SplitEvent.objects.bulk_create(
            SplitEvent(name="Trip", currency=self.brl, creator=self.user) for _ in range(ROWS)
        )
        rows = SplitEvent.objects.all()
        rows.update(created_at=datetime(2026, 5, 5, tzinfo=timezone.utc))
        ids = self._shuffle(rows, description="x")
        self.assertEqual(self._paged_ids("/api/splits/events/"), ids[::-1])

    def test_quick_transactions_default(self):
        # PostgreSQL's plan for this DISTINCT query happens to sort ties by id, so paging can't show the problem
        view = self.client.get("/api/quick-transactions/").renderer_context["view"]
        self.assertEqual(view.filter_queryset(view.get_queryset()).query.order_by, ("name", "id"))

    def test_exchange_rates_default(self):
        ExchangeRate.objects.bulk_create(
            ExchangeRate(
                from_currency=self.usd, to_currency=self.brl, rate=5, date=datetime(2026, 5, day, tzinfo=timezone.utc)
            )
            for day in range(1, ROWS + 1)
        )
        ids = self._shuffle(ExchangeRate.objects.all(), automatic=True)
        self.assertEqual(self._paged_ids("/api/exchange-rates/"), ids)
