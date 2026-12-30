from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import Account, AccountGroup
from apps.currencies.models import Currency
from apps.transactions.models import (
    QuickTransaction,
    TransactionCategory,
    TransactionEntity,
    TransactionTag,
)

SHARED_MODELS = {
    "account_group": AccountGroup,
    "account": Account,
    "category": TransactionCategory,
    "tag": TransactionTag,
    "entity": TransactionEntity,
}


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
class UniqueNameFormTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(email="u@test.com", password="pw")
        self.other = User.objects.create_user(email="o@test.com", password="pw")
        self.currency = Currency.objects.create(
            code="BRL", name="Real", decimal_places=2
        )
        self.account = Account.all_objects.create(
            name="Wallet", currency=self.currency, owner=self.user
        )
        # A crash should read as a 500 here, as it does in the browser
        self.client = Client(raise_request_exception=False)
        self.client.force_login(self.user)

    def make(self, model, name, owner):
        extra = {}
        if model is Account:
            extra = {"currency": self.currency}
        elif model is QuickTransaction:
            extra = {"account": self.account, "amount": 1}
        return model.all_objects.create(name=name, owner=owner, **extra)

    def submit(self, url_name, *args, **data):
        # The savepoint keeps a database error from breaking the next requests
        with transaction.atomic():
            return self.client.post(
                reverse(url_name, args=args), data, HTTP_HX_REQUEST="true"
            )

    def assertFieldRejected(self, response, field):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["form"].errors), [field])

    def test_add_and_edit(self):
        data = {
            "currency": self.currency.pk,
            "account": self.account.pk,
            "type": "EX",
            "amount": "1",
        }
        models = {**SHARED_MODELS, "quick_transaction": QuickTransaction}
        for prefix, model in models.items():
            self.make(model, "Taken", self.user)
            self.make(model, "Theirs", self.other)
            obj = self.make(model, "Mine", self.user)
            with self.subTest(prefix, action="add"):
                response = self.submit(f"{prefix}_add", name="Taken", **data)
                self.assertFieldRejected(response, "name")
                response = self.submit(f"{prefix}_add", name="Theirs", **data)
                self.assertEqual(response.status_code, 204)
            with self.subTest(prefix, action="edit"):
                response = self.submit(f"{prefix}_edit", obj.pk, name="Taken", **data)
                self.assertFieldRejected(response, "name")
                response = self.submit(f"{prefix}_edit", obj.pk, name="Mine", **data)
                self.assertEqual(response.status_code, 204)

    def test_giving_an_object_to_someone_who_uses_its_name(self):
        for prefix, model in SHARED_MODELS.items():
            with self.subTest(prefix):
                self.make(model, "Taken", self.other)
                for name, rejected in (("Taken", True), ("Free", False)):
                    obj = self.make(model, name, self.user)
                    response = self.submit(
                        f"{prefix}_share_settings",
                        obj.pk,
                        owner=self.other.pk,
                        visibility="private",
                    )
                    if rejected:
                        self.assertFieldRejected(response, "owner")
                    else:
                        self.assertEqual(response.status_code, 204)

    def take_ownership(self, prefix, obj):
        with transaction.atomic():
            response = self.client.get(
                reverse(f"{prefix}_take_ownership", args=[obj.pk]),
                HTTP_HX_REQUEST="true",
            )
        self.assertEqual(response.status_code, 204)
        obj = type(obj).all_objects.get(pk=obj.pk)
        # Unread messages pile up in the session, the last one is this request's
        *_, message = get_messages(response.wsgi_request)
        return obj.owner, obj.visibility, message.level_tag

    def test_taking_ownership(self):
        for prefix, model in SHARED_MODELS.items():
            self.make(model, "Taken", self.user)
            for name, expected in (
                ("Taken", (None, "public", "error")),
                ("Free", (self.user, "private", "success")),
            ):
                with self.subTest(prefix, name=name):
                    obj = self.make(model, name, self.other)
                    model.all_objects.filter(pk=obj.pk).update(
                        owner=None, visibility="public"
                    )
                    self.assertEqual(self.take_ownership(prefix, obj), expected)

    def test_taking_ownership_of_a_category_whose_subcategory_name_is_used(self):
        self.make(TransactionCategory, "Fuel", self.user)
        car = self.make(TransactionCategory, "Car", self.other)
        fuel = self.make(TransactionCategory, "Fuel", self.other)
        TransactionCategory.all_objects.filter(pk=fuel.pk).update(parent=car)
        TransactionCategory.all_objects.filter(owner=self.other).update(owner=None)

        self.assertEqual(
            self.take_ownership("category", car), (None, "private", "error")
        )
        fuel.refresh_from_db()
        self.assertIsNone(fuel.owner)
