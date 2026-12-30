from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import Account, AccountGroup
from apps.currencies.models import Currency
from apps.transactions.models import (
    TransactionCategory,
    TransactionEntity,
    TransactionTag,
)

ENDPOINTS = {
    "/api/account-groups/": AccountGroup,
    "/api/accounts/": Account,
    "/api/categories/": TransactionCategory,
    "/api/tags/": TransactionTag,
    "/api/entities/": TransactionEntity,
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
class UniqueNameAPITests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(email="u@test.com", password="pw")
        self.other = User.objects.create_user(email="o@test.com", password="pw")
        self.currency = Currency.objects.create(
            code="BRL", name="Real", decimal_places=2
        )
        # A crash should read as a 500 here, as it does for API clients
        self.api = APIClient(raise_request_exception=False)
        self.api.force_authenticate(self.user)

    def send(self, method, path, **data):
        if path.startswith("/api/accounts/") and method != "patch":
            data["currency_id"] = self.currency.id
        # The savepoint keeps a database error from breaking the next requests
        with transaction.atomic():
            return getattr(self.api, method)(path, data, format="json")

    def make(self, model, name, owner, **kwargs):
        if model is Account:
            kwargs["currency"] = self.currency
        obj = model.all_objects.create(name=name, owner=owner, **kwargs)
        if owner is None:  # save() gave it an owner if there was a current user
            model.all_objects.filter(pk=obj.pk).update(owner=None)
        return obj

    def assertNameRejected(self, response):
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["name"])

    def test_create_with_a_used_name(self):
        for path in ENDPOINTS:
            with self.subTest(path):
                self.assertEqual(self.send("post", path, name="Dup").status_code, 201)
                self.assertNameRejected(self.send("post", path, name="Dup"))

    def test_rename_to_a_used_name(self):
        for path, model in ENDPOINTS.items():
            self.make(model, "Taken", self.user)
            obj = self.make(model, "Mine", self.user)
            for method in ("put", "patch"):
                with self.subTest(path, method=method):
                    self.assertNameRejected(
                        self.send(method, f"{path}{obj.pk}/", name="Taken")
                    )

    def test_keeping_the_current_name(self):
        for path, model in ENDPOINTS.items():
            obj = self.make(model, "Mine", self.user)
            for method in ("put", "patch"):
                with self.subTest(path, method=method):
                    response = self.send(method, f"{path}{obj.pk}/", name="Mine")
                    self.assertEqual(response.status_code, 200, response.content)

    def test_names_of_other_owners_are_free(self):
        for path, model in ENDPOINTS.items():
            with self.subTest(path):
                self.make(model, "Theirs", self.other)
                self.make(model, "Shared", self.other).shared_with.add(self.user)
                self.make(model, "Public", self.other, visibility="public")
                self.make(model, "Nobody's", None)
                for name in ("Theirs", "Shared", "Public", "Nobody's"):
                    response = self.send("post", path, name=name)
                    self.assertEqual(response.status_code, 201, response.content)

    def test_renaming_checks_the_objects_owner_not_the_caller(self):
        for path, model in ENDPOINTS.items():
            with self.subTest(path):
                self.make(model, "Taken", self.user)
                unowned = self.make(model, "Nobody's", None)
                response = self.send("patch", f"{path}{unowned.pk}/", name="Taken")
                self.assertEqual(response.status_code, 200, response.content)

    def test_transactions_take_names_that_several_visible_objects_share(self):
        account = self.make(Account, "Wallet", self.user)
        for field, model in (
            ("category", TransactionCategory),
            ("tags", TransactionTag),
            ("entities", TransactionEntity),
        ):
            first = self.make(model, "Dup", self.other, visibility="public")
            self.make(model, "Dup", None)

            def picked(name):
                response = self.send(
                    "post",
                    "/api/transactions/",
                    account_id=account.pk,
                    type="EX",
                    date="2026-01-01",
                    amount="1",
                    description="x",
                    **{field: name if field == "category" else [name]},
                )
                self.assertEqual(response.status_code, 201, response.content)
                value = response.json()[field]
                return (value if field == "category" else value[0])["id"]

            with self.subTest(field, own=False):
                self.assertEqual(picked("Dup"), first.pk)
            with self.subTest(field, own=True):
                mine = self.make(model, "Dup", self.user)
                self.assertEqual(picked("Dup"), mine.pk)
            with self.subTest(field, missing=True):
                created = model.all_objects.get(pk=picked("New"))
                self.assertEqual((created.name, created.owner), ("New", self.user))
