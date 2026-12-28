from datetime import date

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.accounts.models import Account
from apps.common.middleware.thread_local import delete_current_user, write_current_user
from apps.currencies.models import Currency
from apps.import_app.models import ImportProfile, ImportRun
from apps.import_app.services.v1 import ImportService
from apps.transactions.models import Transaction, TransactionCategory


class ImportSubcategoryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="import@test.com", password="pw"
        )
        write_current_user(self.user)
        self.addCleanup(delete_current_user)

    def run_import(self, importing, mapping, rows):
        fields = "".join(
            f"  {name}: {{source: {name}, target: {target}{extra}}}\n"
            for name, (target, extra) in mapping.items()
        )
        profile = ImportProfile(
            name=importing,
            version=ImportProfile.Versions.VERSION_1,
            yaml_config=(
                f"settings: {{file_type: csv, importing: {importing}}}\nmapping:\n{fields}"
            ),
        )
        profile.full_clean(exclude=["owner"])
        profile.save()
        service = ImportService(
            ImportRun.objects.create(profile=profile, file_name="test.csv")
        )
        for number, row in enumerate(rows, start=1):
            service._process_row(dict(zip(mapping, row)), number)

    def parents(self):
        return dict(TransactionCategory.objects.values_list("name", "parent__name"))

    def test_categories_in_any_order(self):
        self.run_import(
            "categories",
            {
                "name": ("category_name", ""),
                "parent": ("category_parent", ""),
                "mute": ("category_mute", ""),
            },
            [
                ("Fuel", "Transport", "no"),
                ("Transport", "", "yes"),
                ("Parking", "Transport", "no"),
                ("Rent", "Rent", "no"),
            ],
        )
        self.assertEqual(
            self.parents(),
            {"Fuel": "Transport", "Parking": "Transport", "Transport": None, "Rent": None},
        )
        self.assertTrue(TransactionCategory.objects.get(name="Transport").mute)

    def test_nesting_deeper_is_refused(self):
        with self.assertRaises(ValidationError):
            self.run_import(
                "categories",
                {"name": ("category_name", ""), "parent": ("category_parent", "")},
                [("Fuel", "Transport"), ("Diesel", "Fuel")],
            )

    def test_transactions(self):
        currency = Currency.objects.create(code="USD", name="Dollar", decimal_places=2)
        Account.objects.create(name="Wallet", currency=currency)
        TransactionCategory.objects.create(name="Existing")
        self.run_import(
            "transactions",
            {
                "account": ("account", ", type: name"),
                "date": ("date", ", format: '%Y-%m-%d'"),
                "type": ("type", ", detection_method: always_expense"),
                "amount": ("amount", ""),
                "subcategory": ("category", ""),
                "category": ("category_parent", ""),
            },
            [
                ("Wallet", "2026-01-01", "", "1", "Fuel", "Transport"),
                ("Wallet", "2026-01-02", "", "2", "", "Transport"),
                ("Wallet", "2026-01-03", "", "3", "Existing", "Transport"),
                ("Wallet", "2026-01-04", "", "4", "", ""),
            ],
        )
        self.assertEqual(
            self.parents(), {"Fuel": "Transport", "Transport": None, "Existing": None}
        )
        self.assertEqual(
            list(
                Transaction.objects.order_by("date").values_list(
                    "date", "category__name"
                )
            ),
            [
                (date(2026, 1, 1), "Fuel"),
                (date(2026, 1, 2), "Transport"),
                (date(2026, 1, 3), "Existing"),
                (date(2026, 1, 4), None),
            ],
        )
