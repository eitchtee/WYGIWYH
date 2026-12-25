from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import Account
from apps.currencies.models import Currency
from apps.transactions.models import Transaction
from apps.transactions.tasks import cleanup_deleted_transactions


@override_settings(ENABLE_SOFT_DELETE=True)
class CleanupDeletedTransactionsTests(TestCase):
    def test_retention_period(self):
        user = get_user_model().objects.create_user(
            email="user@example.com", password="password"
        )
        currency = Currency.objects.create(code="USD", name="Dollar", decimal_places=2)
        account = Account.objects.create(name="Cash", currency=currency, owner=user)
        for age in (10, 60):
            Transaction.objects.create(
                owner=user,
                account=account,
                type=Transaction.Type.EXPENSE,
                amount=1,
                date=date(2025, 1, 1),
                reference_date=date(2025, 1, 1),
                description=str(age),
                deleted=True,
                deleted_at=timezone.now() - timedelta(days=age),
            )

        # The keep-everything values go first: the last one really deletes
        for days, kept in ((0, {"10", "60"}), (-1, {"10", "60"}), (30, {"10"})):
            with (
                self.subTest(days=days),
                self.settings(KEEP_DELETED_TRANSACTIONS_FOR=days),
            ):
                cleanup_deleted_transactions()
                self.assertEqual(
                    set(
                        Transaction.userless_deleted_objects.values_list(
                            "description", flat=True
                        )
                    ),
                    kept,
                )
