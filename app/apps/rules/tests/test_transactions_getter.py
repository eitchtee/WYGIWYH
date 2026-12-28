from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.accounts.models import Account
from apps.common.middleware.thread_local import write_current_user
from apps.currencies.models import Currency
from apps.rules.models import TransactionRule, TransactionRuleAction
from apps.rules.tasks import check_for_transaction_rules
from apps.rules.utils.transactions import TransactionsGetter
from apps.transactions.models import Transaction, TransactionCategory


class TransactionsGetterLookupScopeTests(TestCase):
    """Rule expressions must not use ORM lookups to reach rows outside the
    rule owner's visibility (GHSA-f56q-6ffm-ffx6)."""

    def setUp(self):
        User = get_user_model()
        self.victim = User.objects.create_user(email="victim@example.com", password="x")
        self.attacker = User.objects.create_user(email="attacker@example.com", password="x")
        currency = Currency.objects.create(code="USD", name="USD", decimal_places=2)

        write_current_user(self.victim)
        private = Account.objects.create(name="Private", currency=currency, owner=self.victim)
        Transaction.objects.create(
            account=private, type=Transaction.Type.EXPENSE, amount=Decimal("5"),
            date=date(2026, 1, 1), description="secret-payroll", owner=self.victim,
        )

        write_current_user(self.attacker)
        self.shared = Account.objects.create(name="Shared", currency=currency, owner=self.attacker)
        self.shared.shared_with.add(self.victim)
        self.category = TransactionCategory.objects.create(name="Food", owner=self.attacker)
        self.base = Transaction.objects.create(
            account=self.shared, type=Transaction.Type.EXPENSE, amount=Decimal("1"),
            date=date(2026, 1, 1), description="base", category=self.category,
            owner=self.attacker,
        )

    def tearDown(self):
        write_current_user(None)

    def test_rejects_lookups_traversing_to_other_users_transactions(self):
        with self.assertRaises(ValueError):
            TransactionsGetter(
                account__shared_with__account_owned__transactions__description__startswith="secret"
            ).sum

    def test_rejects_lookups_reaching_user_records(self):
        for lookup in (
            "account__shared_with__password__startswith",
            "account__owner__email",
            "owner__password__startswith",
            "category__owner__is_superuser",
            "category__parent__owner__email",
        ):
            with self.subTest(lookup=lookup), self.assertRaises(ValueError):
                TransactionsGetter(**{lookup: "x"})
            with self.subTest(lookup=lookup, method="exclude"), self.assertRaises(ValueError):
                TransactionsGetter().exclude(**{lookup: "x"})

    def test_plain_lookups_still_work(self):
        self.assertEqual(TransactionsGetter(description="base").sum, Decimal("1"))
        self.assertEqual(TransactionsGetter(account=self.shared.id, category__name="Food").sum, Decimal("1"))
        self.assertEqual(TransactionsGetter(account__name="Shared", date__year=2026, pk__gt=0).sum, Decimal("1"))
        self.assertEqual(TransactionsGetter(account__currency__code="USD").sum, Decimal("1"))
        self.assertEqual(TransactionsGetter(owner=self.attacker.id, category__isnull=False).sum, Decimal("1"))
        self.assertEqual(TransactionsGetter().exclude(description="base").sum, Decimal("0"))

    def test_matches_by_parent_category_name(self):
        self.base.category = TransactionCategory.objects.create(
            name="Dining", owner=self.attacker, parent=self.category
        )
        self.base.save()
        self.assertEqual(TransactionsGetter(category__parent__name="Food").sum, Decimal("1"))
        self.assertEqual(TransactionsGetter(category__parent__name="Dining").sum, Decimal("0"))

    @patch("apps.rules.signals.check_for_transaction_rules.defer")
    def test_rule_oracle_does_not_fire(self, _defer):
        rule = TransactionRule.objects.create(
            active=True, on_create=True, name="oracle", owner=self.attacker,
            trigger='transactions(account__shared_with__account_owned__transactions'
                    '__description__startswith="secret").sum > 0',
        )
        TransactionRuleAction.objects.create(
            rule=rule, field=TransactionRuleAction.Field.notes, value='"HIT"'
        )
        task = getattr(check_for_transaction_rules.func, "__wrapped__", check_for_transaction_rules.func)
        try:
            task(instance_id=self.base.id, user_id=self.attacker.id, signal="transaction_created")
        except Exception:
            pass
        self.base.refresh_from_db()
        self.assertNotEqual(self.base.notes, "HIT")
