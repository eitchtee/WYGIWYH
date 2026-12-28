from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Account
from apps.currencies.models import Currency
from apps.transactions.forms import TransactionForm
from apps.transactions.models import (
    RecurringTransaction,
    Transaction,
    TransactionCategory,
)
from apps.transactions.tests.test_transfers import TransferTestBase


@override_settings(ENABLE_SOFT_DELETE=True)
class HiddenSideTests(TransferTestBase):
    """A transfer into an account that was shared with the user and no longer is."""

    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_user(
            email="owner@test.com", password="testpass123"
        )
        currency = Currency.objects.create(code="EUR", name="Euro", decimal_places=2)
        self.mine = Account.objects.create(
            name="Mine", currency=currency, owner=self.user
        )
        self.mine_too = Account.objects.create(
            name="Mine too", currency=currency, owner=self.user
        )
        self.theirs = Account.objects.create(
            name="Secret stash", currency=currency, owner=self.owner
        )
        self.theirs.shared_with.add(self.user)

    def _pair(self, visible="from", **overrides):
        """(visible side, hidden side), after the share is gone."""
        accounts = {"from_account": self.mine.id, "to_account": self.theirs.id}
        if visible == "to":
            accounts = {"from_account": self.theirs.id, "to_account": self.mine.id}
        category = TransactionCategory.objects.create(
            name="Secret category", owner=self.owner, visibility="public"
        )
        hidden = "to" if visible == "from" else "from"
        from_t, to_t = self._transfer(
            **{
                f"{visible}_amount": "777",
                f"{hidden}_amount": "654.32",
                f"{hidden}_category": category.name,
                "mute": "",
                **accounts,
                **overrides,
            }
        )
        self.theirs.shared_with.clear()
        TransactionCategory.all_objects.update(visibility="private")
        return (from_t, to_t) if visible == "from" else (to_t, from_t)

    def _in_theirs(self):
        """Everything in the hidden account, whoever is asking."""
        return list(
            Transaction.userless_all_objects.filter(account=self.theirs)
            .order_by("id")
            .values("id", "type", "amount", "date", "is_paid", "mute", "deleted",
                    "description", "category", "linked_transaction")
        )

    def _get(self, name, **kwargs):
        return self.client.get(reverse(name, kwargs=kwargs), HTTP_HX_REQUEST="true")

    def _post(self, name, data, **kwargs):
        return self.client.post(
            reverse(name, kwargs=kwargs), data, HTTP_HX_REQUEST="true"
        )

    def _recurring_data(self, **overrides):
        today = timezone.localdate()
        return {
            "type": "TR",
            "account": self.mine.id,
            "to_account": self.mine_too.id,
            "amount": "5",
            "description": "Taken",
            "start_date": today.isoformat(),
            "reference_date": today.replace(day=1).isoformat(),
            "recurrence_interval": 1,
            "recurrence_type": "month",
            "keep_at_most": 1,
            **overrides,
        }

    def _recurring_into_theirs(self):
        today = timezone.localdate()
        recurring = RecurringTransaction.objects.create(
            account=self.mine,
            to_account=self.theirs,
            type="TR",
            amount=Decimal("10"),
            description="Allowance",
            start_date=today,
            recurrence_interval=1,
            recurrence_type="month",
            keep_at_most=2,
        )
        recurring.create_upcoming_transactions()
        self.theirs.shared_with.clear()
        return recurring

    def _assert_nothing_hidden(self, response):
        content = response.content.decode()
        for secret in ("Secret stash", "654.32", "Secret category"):
            self.assertNotIn(secret, content)

    # --- duplicate

    def test_duplicate_copies_only_the_visible_side(self):
        for visible in ("from", "to"):
            with self.subTest(visible=visible):
                Transaction.userless_all_objects.all().hard_delete()
                TransactionCategory.all_objects.all().delete()
                self.theirs.shared_with.add(self.user)
                mine, _ = self._pair(visible)
                before = self._in_theirs()

                response = self._get("transaction_clone", transaction_id=mine.id)

                self.assertEqual(response.status_code, 204)
                self.assertEqual(self._in_theirs(), before)
                copy = Transaction.objects.exclude(pk=mine.pk).get(account=self.mine)
                self.assertIsNone(copy.linked_transaction)
                self.assertEqual((copy.type, copy.amount), (mine.type, mine.amount))

    def test_bulk_duplicate_copies_only_the_visible_side(self):
        mine, _ = self._pair()
        before = self._in_theirs()

        response = self.client.get(
            reverse("transactions_bulk_clone") + f"?transactions={mine.id}",
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 204)
        self.assertEqual(self._in_theirs(), before)
        self.assertEqual(Transaction.objects.filter(account=self.mine).count(), 2)

    def test_user_who_can_see_both_sides_still_duplicates_the_pair(self):
        mine, _ = self._pair()
        self.theirs.shared_with.add(self.user)

        self._get("transaction_clone", transaction_id=mine.id)

        self.assertEqual(len(self._in_theirs()), 2)

    def test_strangers_sharing_with_the_same_user_cannot_reach_each_other(self):
        stranger = get_user_model().objects.create_user(
            email="stranger@test.com", password="testpass123"
        )
        shared = Account.objects.create(
            name="Shared", currency=self.mine.currency, owner=stranger
        )
        shared.shared_with.add(self.user)
        from_t, _ = self._transfer(
            from_account=shared.id, to_account=self.theirs.id
        )
        before = self._in_theirs()

        self.client.force_login(stranger)
        self._get("transaction_clone", transaction_id=from_t.id)

        self.assertEqual(self._in_theirs(), before)

    def test_other_side_of_a_public_account_stays_private(self):
        public = Account.objects.create(
            name="Public",
            currency=self.mine.currency,
            owner=self.owner,
            visibility="public",
        )
        from_t, _ = self._transfer(
            from_account=public.id, to_account=self.theirs.id
        )
        self.theirs.shared_with.clear()
        before = self._in_theirs()

        self._get("transaction_clone", transaction_id=from_t.id)

        self.assertEqual(self._in_theirs(), before)

    # --- convert

    def test_convert_to_recurring_is_refused(self):
        for visible in ("from", "to"):
            with self.subTest(visible=visible):
                Transaction.userless_all_objects.all().hard_delete()
                TransactionCategory.all_objects.all().delete()
                self.theirs.shared_with.add(self.user)
                mine, _ = self._pair(visible)
                before = self._in_theirs()
                url = "transaction_convert_to_recurring_transaction"

                self.assertEqual(self._get(url, transaction_id=mine.id).status_code, 404)
                for type_ in ("TR", "EX"):
                    response = self._post(
                        url, self._recurring_data(type=type_), transaction_id=mine.id
                    )
                    self.assertEqual(response.status_code, 404)
                self.assertEqual(self._in_theirs(), before)
                self.assertFalse(RecurringTransaction.all_objects.exists())

    def test_convert_to_quick_transaction_uses_only_the_visible_side(self):
        mine, _ = self._pair("to")

        response = self._get(
            "transaction_convert_to_quick_transaction", transaction_id=mine.id
        )

        self.assertEqual(response.status_code, 200)
        initial = response.context["form"].initial
        self.assertEqual(initial["account"], self.mine.id)
        self.assertEqual(initial["type"], "IN")
        self.assertEqual(initial["amount"], Decimal("777"))
        self.assertNotIn("to_amount", initial)
        self._assert_nothing_hidden(response)

    # --- edit

    def test_edit_opens_and_saves_only_the_visible_side(self):
        mine, hidden = self._pair()
        before = self._in_theirs()

        response = self._get("transaction_edit", transaction_id=mine.id)
        self.assertIsInstance(response.context["form"], TransactionForm)
        self._assert_nothing_hidden(response)

        response = self._post(
            "transaction_edit",
            {
                "account": self.mine.id,
                "type": "EX",
                "amount": "50",
                "date": "2026-04-02",
                "reference_date": "2026-04-01",
                "description": "Mine now",
                "is_paid": "true",
            },
            transaction_id=mine.id,
        )

        self.assertEqual(response.status_code, 204)
        mine.refresh_from_db()
        self.assertEqual(mine.amount, Decimal("50"))
        self.assertEqual(mine.linked_transaction_id, hidden.pk)
        self.assertEqual(self._in_theirs(), before)

    def test_transfer_form_is_not_served(self):
        mine, _ = self._pair()
        response = self._get("transaction_transfer_edit", transaction_id=mine.id)
        self.assertEqual(response.status_code, 404)

    # --- what the lists show

    def test_lists_show_only_the_visible_side(self):
        for visible in ("from", "to"):
            with self.subTest(visible=visible):
                Transaction.userless_all_objects.all().hard_delete()
                TransactionCategory.all_objects.all().delete()
                self.theirs.shared_with.add(self.user)
                mine, _ = self._pair(visible)

                response = self._get("monthly_transactions_list", month=3, year=2026)

                self.assertContains(response, f'data-transaction-id="{mine.id}"')
                self.assertContains(response, "777")
                self._assert_nothing_hidden(response)

    def test_changed_rows_point_at_the_row_the_list_shows(self):
        above = Transaction.objects.create(
            account=self.mine, type="IN", date=date(2026, 3, 10), amount=1
        )
        mine, _ = self._pair("to")
        response = self.client.get(
            reverse("monthly_transactions_list", kwargs={"month": 3, "year": 2026})
            + f"?only={above.id}",
            HTTP_HX_REQUEST="true",
        )
        (row,) = response.context["changed"]
        self.assertEqual(row["next_id"], mine.id)

    def test_trash_shows_only_the_visible_side(self):
        mine, _ = self._pair("to")
        mine.delete()

        response = self._get("transactions_trash_list")

        self.assertContains(response, f'data-transaction-id="{mine.id}"')
        self._assert_nothing_hidden(response)

    def test_investment_movements_do_not_name_the_hidden_account(self):
        self.mine.is_investment = True
        self.mine.save()
        self._pair("to")

        response = self._get("investment_detail", account_id=self.mine.id)

        self.assertContains(response, "Move money")
        self._assert_nothing_hidden(response)

    # --- actions that already stopped at the hidden side

    def test_other_actions_leave_the_hidden_side_alone(self):
        mine, _ = self._pair()
        before = self._in_theirs()

        self._get("transaction_pay", transaction_id=mine.id)
        self._get("transaction_mute", transaction_id=mine.id)
        self._get("transaction_change_month", transaction_id=mine.id, change_type="next")
        self._get("transaction_move_to_today", transaction_id=mine.id)
        for name in (
            "transactions_bulk_pay",
            "transactions_bulk_unpay",
            "transactions_bulk_mute",
            "transactions_bulk_move_to_today",
            "transactions_bulk_delete",
            "transactions_bulk_undelete",
        ):
            self.client.get(
                reverse(name) + f"?transactions={mine.id}", HTTP_HX_REQUEST="true"
            )
        self.client.delete(
            reverse("transaction_delete", kwargs={"transaction_id": mine.id}),
            HTTP_HX_REQUEST="true",
        )
        self._get("transaction_undelete", transaction_id=mine.id)

        self.assertEqual(self._in_theirs(), before)

    def test_api_leaves_the_hidden_side_alone(self):
        mine, hidden = self._pair()
        before = self._in_theirs()
        api = APIClient()
        api.force_authenticate(self.user)
        url = f"/api/transactions/{mine.id}/"

        response = api.patch(url, {"amount": "5", "is_paid": False}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(api.get(f"/api/transactions/{hidden.id}/").status_code, 404)
        self.assertEqual(api.delete(url).status_code, 204)

        self.assertEqual(self._in_theirs(), before)

    # --- recurrences that still point at the account

    def test_editing_a_recurrence_leaves_the_hidden_side_alone(self):
        recurring = self._recurring_into_theirs()
        before = self._in_theirs()

        response = self._post(
            "recurring_transaction_edit",
            self._recurring_data(),
            recurring_transaction_id=recurring.id,
        )

        self.assertEqual(response.status_code, 204)
        self.assertEqual(self._in_theirs(), before)
