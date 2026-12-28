from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Account
from apps.currencies.models import Currency
from apps.transactions.models import (
    InstallmentPlan,
    QuickTransaction,
    RecurringTransaction,
    Transaction,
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
class EndedShareTests(TestCase):
    """Templates the guest saved while they could see the owner's account."""

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(email="owner@test.com", password="x")
        self.guest = User.objects.create_user(email="guest@test.com", password="x")
        currency = Currency.objects.create(code="USD", name="US Dollar", decimal_places=2)
        self.private = Account.all_objects.create(
            name="Private", currency=currency, owner=self.owner
        )
        self.own = Account.all_objects.create(name="Own", currency=currency, owner=self.guest)
        self.other = Account.all_objects.create(name="Other", currency=currency, owner=self.guest)
        self.private.shared_with.add(self.guest)
        self.api = APIClient()
        self.api.force_authenticate(user=self.guest)
        self.client.force_login(self.guest)
        self.today = timezone.localdate()

    def _end_share(self):
        self.private.shared_with.remove(self.guest)

    def _quick(self, **data):
        response = self.api.post(
            "/api/quick-transactions/",
            {"name": "Q", "account": self.private.id, "type": "EX", "amount": "1", **data},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        return QuickTransaction.all_objects.get(pk=response.data["id"])

    def _recurring(self, **data):
        """A daily transfer with one occurrence, today's."""
        response = self.api.post(
            "/api/recurring-transactions/",
            {
                "account": self.own.id,
                "to_account": self.private.id,
                "type": "TR",
                "amount": "5",
                "description": "R",
                "start_date": self.today,
                "end_date": self.today,
                "recurrence_type": "day",
                "recurrence_interval": 1,
                **data,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        return RecurringTransaction.all_objects.get(pk=response.data["id"])

    def _extend(self, recurring, days=3):
        RecurringTransaction.all_objects.filter(pk=recurring.pk).update(
            end_date=self.today + timedelta(days=days)
        )

    def _count(self, account=None):
        return Transaction.userless_all_objects.filter(account=account or self.private).count()

    def _use(self, quick):
        return (
            self.api.post(f"/api/quick-transactions/{quick.id}/use/"),
            self.client.get(
                reverse("quick_transaction_add_as_transaction", args=[quick.id]),
                HTTP_HX_REQUEST="true",
            ),
        )

    def test_quick_transactions_need_every_account_they_write_to(self):
        cases = (
            {"name": "single"},
            {"name": "to", "account": self.own.id, "type": "TR", "to_account": self.private.id},
            {"name": "from", "type": "TR", "to_account": self.own.id},
        )
        quicks = [self._quick(**case) for case in cases]
        for quick in quicks:
            api, web = self._use(quick)
            self.assertEqual((api.status_code, web.status_code), (201, 204))
        self._end_share()
        before = self._count(), self._count(self.own)

        for quick in quicks:
            with self.subTest(quick.name):
                api, web = self._use(quick)
                self.assertEqual((api.status_code, web.status_code), (403, 403))
        self.assertEqual((self._count(), self._count(self.own)), before)

    def test_quick_transaction_works_again_once_moved_to_a_visible_account(self):
        quick = self._quick()
        # Not a transfer, so its leftover "to" account isn't used
        leftover = self._quick(name="L", account=self.own.id, to_account=self.private.id)
        self._end_share()

        response = self.api.patch(
            f"/api/quick-transactions/{quick.id}/", {"account": self.own.id}
        )

        self.assertEqual(response.status_code, 200)
        for template in (quick, leftover):
            api, web = self._use(template)
            self.assertEqual((api.status_code, web.status_code), (201, 204))
        self.assertEqual(self._count(), 0)

    def test_quick_transaction_keeps_working_in_public_and_ownerless_accounts(self):
        quick = self._quick()
        self._end_share()
        for change in ({"visibility": "public"}, {"visibility": "private", "owner": None}):
            with self.subTest(change):
                Account.all_objects.filter(pk=self.private.pk).update(**change)
                api, web = self._use(quick)
                self.assertEqual((api.status_code, web.status_code), (201, 204))

    def test_recurring_transfer_cannot_be_edited_into_a_hidden_account(self):
        recurring = self._recurring()
        single = self._recurring(type="EX")
        self._end_share()
        url = f"/api/recurring-transactions/{recurring.id}/"
        end_date = self.today + timedelta(days=4)

        for data in ({"end_date": end_date}, {"amount": "9"}):
            with self.subTest(data):
                response = self.api.patch(url, data, format="json")
                self.assertEqual(response.status_code, 400)
                self.assertIn("to_account", response.data)
        response = self.api.patch(
            f"/api/recurring-transactions/{single.id}/", {"type": "TR"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._count(), 1)

        response = self.api.patch(
            url, {"to_account": self.other.id, "end_date": end_date}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._count(), 1)
        self.assertEqual(self._count(self.other), 4)

    def test_schedule_pauses_a_transfer_nobody_can_see_both_sides_of(self):
        to_private = self._recurring()
        from_private = self._recurring(account=self.private.id, to_account=self.own.id)
        untouched = self._recurring(to_account=self.other.id)
        self._end_share()
        for recurring in (to_private, from_private, untouched):
            self._extend(recurring)
        before = self._count()

        RecurringTransaction.generate_upcoming_transactions()

        self.assertEqual(self._count(), before)
        self.assertEqual(self._count(self.other), 4)
        for recurring, paused in ((to_private, True), (from_private, True), (untouched, False)):
            recurring.refresh_from_db()
            self.assertEqual(recurring.is_paused, paused)

    def test_schedule_keeps_transfers_somebody_can_see_both_sides_of(self):
        recurring = self._recurring()
        self._end_share()
        third = get_user_model().objects.create_user(email="third@test.com", password="x")

        def share_both():
            self.private.shared_with.add(third)
            self.own.shared_with.add(third)

        def make_public():
            self.private.shared_with.clear()
            self.own.shared_with.clear()
            Account.all_objects.filter(pk=self.private.pk).update(visibility="public")

        def make_ownerless():
            Account.all_objects.filter(pk=self.private.pk).update(
                visibility="private", owner=None
            )

        for days, change in enumerate((share_both, make_public, make_ownerless), 1):
            with self.subTest(change.__name__):
                change()
                self._extend(recurring, days)
                RecurringTransaction.generate_upcoming_transactions()
                self.assertEqual(self._count(), 1 + days)

    def test_someone_elses_edit_still_generates_transfers_they_cannot_see(self):
        """Saving any recurrence generates everybody's."""
        recurring = self._recurring(to_account=self.other.id)
        self._extend(recurring)
        api = APIClient()
        api.force_authenticate(user=self.owner)

        response = api.post(
            "/api/recurring-transactions/",
            {
                "account": self.private.id,
                "type": "EX",
                "amount": "5",
                "description": "Mine",
                "start_date": self.today,
                "recurrence_type": "day",
                "recurrence_interval": 1,
            },
            format="json",
        )
        api.patch(f"/api/recurring-transactions/{response.data['id']}/", {"amount": "6"})

        self.assertEqual(self._count(self.other), 4)

    def test_unpausing_a_transfer_needs_both_accounts(self):
        recurring = self._recurring()
        url = reverse("recurring_transaction_toggle_pause", args=[recurring.id])
        self._end_share()

        # Stopping it is always possible, starting it again isn't
        for status_code in (204, 403):
            response = self.client.get(url, HTTP_HX_REQUEST="true")
            self.assertEqual(response.status_code, status_code)
            recurring.refresh_from_db()
            self.assertTrue(recurring.is_paused)

        self.private.shared_with.add(self.guest)
        self.assertEqual(self.client.get(url, HTTP_HX_REQUEST="true").status_code, 204)

    def test_deleting_a_recurring_transfer_leaves_a_hidden_account_alone(self):
        for method in ("api", "web", "account"):
            with self.subTest(method):
                self.private.shared_with.add(self.guest)
                recurring = self._recurring()
                self._end_share()
                before = self._count()

                if method == "api":
                    self.api.delete(f"/api/recurring-transactions/{recurring.id}/")
                else:
                    url = (
                        reverse("recurring_transaction_delete", args=[recurring.id])
                        if method == "web"
                        else reverse("account_delete", args=[self.own.id])
                    )
                    self.client.delete(url, HTTP_HX_REQUEST="true")

                self.assertFalse(RecurringTransaction.all_objects.filter(pk=recurring.pk).exists())
                self.assertEqual(self._count(), before)
                self.assertEqual(self._count(self.own), 0)

    def test_deleting_a_plan_leaves_installments_moved_to_a_hidden_account(self):
        plan = InstallmentPlan.all_objects.create(
            account=self.own,
            type="EX",
            description="P",
            number_of_installments=2,
            start_date=self.today,
            installment_amount=Decimal("5"),
        )
        plan.create_transactions()
        Transaction.userless_all_objects.filter(installment_id=1).update(
            emit_signal=False, account=self.private
        )
        self._end_share()

        response = self.api.delete(f"/api/installment-plans/{plan.id}/")

        self.assertEqual(response.status_code, 204)
        self.assertEqual(self._count(), 1)
