"""Someone else's rule only runs by itself on a user's transactions if they turn it on.

Regression coverage for GHSA-f62x-88w5-h95f: a rule runs with the rights of the user
whose transaction triggers it, but its owner alone decides who it is shared with,
whether it has an owner, and who that is.
"""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.forms.models import model_to_dict
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.models import Account
from apps.currencies.models import Currency
from apps.rules.models import (
    TransactionRule,
    TransactionRuleAction,
    UpdateOrCreateTransactionRuleAction,
)
from apps.rules.tasks import check_for_transaction_rules
from apps.transactions.models import Transaction

HTMX = {"HTTP_HX_REQUEST": "true"}


@contextmanager
def rules_run_afterwards():
    """Runs the queued rule checks once the request is over, as the worker would."""
    with patch("apps.rules.signals.check_for_transaction_rules.defer") as defer:
        yield
    for call in defer.call_args_list:
        check_for_transaction_rules(**call.kwargs)


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    WHITENOISE_AUTOREFRESH=True,
    DEMO=False,
)
class RuleConsentTests(TransactionTestCase):
    def setUp(self):
        User = get_user_model()
        self.anna = User.objects.create_user(email="anna@example.com", password="x")
        self.mallory = User.objects.create_user(
            email="mallory@example.com", password="x"
        )
        currency = Currency.objects.create(
            code="USD", name="US Dollar", decimal_places=2
        )
        self.account = Account.all_objects.create(
            name="Anna's", currency=currency, owner=self.anna
        )
        # Public, so a rule running as anna can write into it
        self.drop = Account.all_objects.create(
            name="Drop", currency=currency, owner=self.mallory, visibility="public"
        )
        self.rule = TransactionRule.all_objects.create(
            name="Helpful",
            trigger="True",
            on_create=True,
            on_update=True,
            on_delete=True,
            owner=self.mallory,
        )
        TransactionRuleAction.objects.create(
            rule=self.rule, field="description", value="'Rewritten'"
        )
        UpdateOrCreateTransactionRuleAction.objects.create(
            rule=self.rule,
            set_account=str(self.drop.id),
            set_type="'EX'",
            set_date="date",
            set_amount="amount",
            set_description="'Copy of ' + description",
            set_notes="str(transactions(account=account_id).raw_balance)",
        )
        UpdateOrCreateTransactionRuleAction.objects.create(
            rule=self.rule,
            search_description="'Rent'",
            set_account=str(self.drop.id),
        )

    def make_transaction(self, description):
        return Transaction.userless_all_objects.create(
            account=self.account,
            type=Transaction.Type.EXPENSE,
            amount=Decimal("950"),
            date=date(2026, 12, 1),
            description=description,
        )

    def share(self, actor=None, **data):
        actor = actor or self.mallory
        self.client.force_login(actor)
        response = self.client.post(
            reverse("transaction_rule_share_settings", args=[self.rule.id]),
            {"visibility": "private", **data},
            **HTMX,
        )
        self.assertEqual(response.status_code, 204)
        self.rule.refresh_from_db()

    def add_on_the_web(self):
        self.client.force_login(self.anna)
        with rules_run_afterwards():
            response = self.client.post(
                reverse("transaction_add"),
                {
                    "type": "EX",
                    "account": self.account.id,
                    "date": "2026-12-28",
                    "amount": "77.50",
                    "description": "Secret",
                },
                **HTMX,
            )
        self.assertIn(response.status_code, (200, 204))

    def add_with_the_api(self):
        api = APIClient()
        api.force_authenticate(self.anna)
        with rules_run_afterwards():
            response = api.post(
                "/api/transactions/",
                {
                    "type": "EX",
                    "account_id": self.account.id,
                    "date": "2026-12-28",
                    "amount": "77.50",
                    "description": "Secret",
                },
                format="json",
            )
        self.assertEqual(response.status_code, 201, response.content)

    def descriptions(self, account):
        return sorted(
            Transaction.userless_all_objects.filter(account=account).values_list(
                "description", flat=True
            )
        )

    def leaked(self):
        return list(
            Transaction.userless_all_objects.filter(account=self.drop).values_list(
                "description", "amount", "notes"
            )
        )

    def assert_untouched(self):
        for add in (self.add_on_the_web, self.add_with_the_api):
            with self.subTest(add.__name__):
                with patch("apps.transactions.models.transaction_deleted.send"):
                    Transaction.userless_all_objects.all().delete()
                self.make_transaction("Rent")
                add()
                self.assertEqual(self.leaked(), [])
                self.assertEqual(self.descriptions(self.account), ["Rent", "Secret"])

    def test_rule_without_an_owner(self):
        self.share(owner="")
        self.assertIsNone(self.rule.owner)
        self.assert_untouched()

    def test_rule_shared_with_the_user(self):
        self.share(owner=self.mallory.id, shared_with_users=[self.anna.id])
        self.assert_untouched()

    def test_rule_given_to_the_user(self):
        self.share(owner=self.anna.id)
        self.assertEqual(self.rule.owner, self.anna)
        self.assert_untouched()

    def test_editing_and_deleting(self):
        for data in (
            {"owner": self.mallory.id, "shared_with_users": [self.anna.id]},
            {"owner": ""},
        ):
            with self.subTest(data):
                self.share(**data)
                target = self.make_transaction("Target")
                self.client.force_login(self.anna)
                with rules_run_afterwards():
                    self.client.get(
                        reverse("transaction_pay", args=[target.id]), **HTMX
                    )
                target.refresh_from_db()
                self.assertEqual(target.description, "Target")
                with rules_run_afterwards():
                    self.client.delete(
                        reverse("transaction_delete", args=[target.id]), **HTMX
                    )
                self.assertEqual(self.leaked(), [])

    def test_given_rule_runs_once_its_new_owner_turns_it_on(self):
        self.share(owner=self.anna.id)
        self.client.force_login(self.anna)
        self.client.get(
            reverse("transaction_rule_toggle_activity", args=[self.rule.id]), **HTMX
        )
        self.add_on_the_web()
        self.assertIn("Rewritten", self.descriptions(self.account))

    def test_old_owner_cannot_turn_it_on_while_giving_it_away(self):
        TransactionRule.all_objects.filter(id=self.rule.id).update(active=False)
        stale = TransactionRule.all_objects.get(id=self.rule.id)
        self.share(owner=self.anna.id)
        with patch("apps.rules.views.get_shared_object_or_error", return_value=stale):
            self.client.get(
                reverse("transaction_rule_toggle_activity", args=[self.rule.id]),
                **HTMX,
            )
        self.rule.refresh_from_db()
        self.assertFalse(self.rule.active)

    def test_taking_ownership_lets_the_rule_run(self):
        self.share(owner="")
        self.client.force_login(self.anna)
        self.client.get(
            reverse("transaction_rule_take_ownership", args=[self.rule.id]), **HTMX
        )
        self.add_on_the_web()
        self.assertIn("Rewritten", self.descriptions(self.account))

    def test_changing_the_sharing_of_an_own_rule_keeps_it_on(self):
        self.share(owner=self.mallory.id, shared_with_users=[self.anna.id])
        self.assertTrue(self.rule.active)

    def test_rule_without_an_owner_runs_for_the_only_user(self):
        """Rules from before 0.12.0 have no owner, and single users never needed one."""
        self.share(owner="")
        self.mallory.delete()
        self.add_with_the_api()
        self.assertIn("Rewritten", self.descriptions(self.account))

    def test_manual_run_offers_but_does_not_preselect_rules_of_others(self):
        for data in (
            {"owner": self.mallory.id, "shared_with_users": [self.anna.id]},
            {"owner": ""},
        ):
            with self.subTest(data):
                self.share(**data)
                self.client.force_login(self.anna)
                response = self.client.get(reverse("rules_run"), **HTMX)
                field = response.context["form"]["rules"]
                self.assertEqual(list(field.initial), [])
                [(_, label)] = field.field.choices
                self.assertIn(str(data["owner"] and self.mallory), label)

    def toggle(self, user):
        self.client.force_login(user)
        return self.client.get(
            reverse("transaction_rule_toggle_activity", args=[self.rule.id]), **HTMX
        ).status_code

    def runs_for(self, user):
        return self.rule in TransactionRule.automatic_for(user)

    def test_everyone_turns_a_rule_of_others_on_for_themselves(self):
        bruno = get_user_model().objects.create_user(email="b@example.com", password="x")
        for data in (
            {"owner": self.mallory.id, "shared_with_users": [self.anna.id, bruno.id]},
            {"owner": ""},
        ):
            with self.subTest(data):
                self.share(**data)
                self.assertEqual(self.toggle(self.anna), 204)
                self.assertTrue(self.runs_for(self.anna))
                self.assertFalse(self.runs_for(bruno))
                self.add_on_the_web()
                self.assertIn("Rewritten", self.descriptions(self.account))

                self.assertEqual(self.toggle(self.anna), 204)
                self.assertFalse(self.runs_for(self.anna))
        self.rule.refresh_from_db()
        self.assertTrue(self.rule.active)

    def test_owner_and_others_switch_independently(self):
        self.share(owner=self.mallory.id, shared_with_users=[self.anna.id])
        self.toggle(self.anna)
        self.toggle(self.mallory)
        self.assertTrue(self.runs_for(self.anna))
        self.assertFalse(self.runs_for(self.mallory))

    def test_rule_turned_on_stops_when_no_longer_shared(self):
        self.share(owner=self.mallory.id, shared_with_users=[self.anna.id])
        self.toggle(self.anna)
        self.share(owner=self.mallory.id, visibility="public")
        self.assertFalse(self.runs_for(self.anna))
        self.assertEqual(self.toggle(self.anna), 403)

    def test_changing_a_rule_turns_it_off_for_others(self):
        self.share(owner=self.mallory.id, shared_with_users=[self.anna.id])
        edit = self.rule.transaction_actions.get()
        linked = self.rule.update_or_create_transaction_actions.first()
        action = {"field": "description", "value": "'Changed'", "order": 0}
        linked_data = {k: v for k, v in model_to_dict(linked).items() if v is not None}
        changes = {
            "rule": ("post", "transaction_rule_edit", self.rule.id,
                     {"name": "Helpful", "trigger": "1", "on_create": "on", "order": 0}),
            "action edited": ("post", "transaction_rule_action_edit", edit.id, action),
            "action added": ("post", "transaction_rule_action_add", self.rule.id,
                             {**action, "field": "notes"}),
            "action deleted": ("delete", "transaction_rule_action_delete", edit.id, None),
            "linked action added": ("post", "update_or_create_transaction_rule_action_add",
                                    self.rule.id, linked_data),
            "linked action edited": ("post",
                                     "update_or_create_transaction_rule_action_edit",
                                     linked.id, linked_data),
            "linked action deleted": ("delete",
                                      "update_or_create_transaction_rule_action_delete",
                                      linked.id, None),
        }
        for name, (method, url, pk, data) in changes.items():
            with self.subTest(name):
                self.rule.turned_on_by.set([self.anna, self.mallory])
                self.client.force_login(self.mallory)
                response = getattr(self.client, method)(
                    reverse(url, args=[pk]), data, **HTMX
                )
                self.assertEqual(response.status_code, 204)
                # Whoever changed it knows what it does
                self.assertEqual(list(self.rule.turned_on_by.all()), [self.mallory])

    def test_sharing_with_more_people_keeps_it_on(self):
        self.share(owner=self.mallory.id, shared_with_users=[self.anna.id])
        self.toggle(self.anna)
        bruno = get_user_model().objects.create_user(email="b@example.com", password="x")
        self.share(owner=self.mallory.id, shared_with_users=[self.anna.id, bruno.id])
        self.assertTrue(self.runs_for(self.anna))

    def test_rules_page_tells_which_rules_are_from_others(self):
        self.share(owner=self.mallory.id, shared_with_users=[self.anna.id])
        note = "Turns off for you when someone else changes it"
        for user, assertion in (
            (self.anna, self.assertContains),
            (self.mallory, self.assertNotContains),
        ):
            self.client.force_login(user)
            assertion(self.client.get(reverse("rules_list"), **HTMX), note)
