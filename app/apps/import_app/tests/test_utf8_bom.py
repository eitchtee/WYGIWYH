import os

from django.conf import settings
from django.test import TestCase

from apps.accounts.models import Account
from apps.common.middleware.thread_local import delete_current_user, write_current_user
from apps.currencies.models import Currency
from apps.import_app.models import ImportProfile, ImportRun
from apps.import_app.services.v1 import ImportService
from apps.transactions.models import Transaction
from apps.users.models import User

PROFILE = """
settings:
  file_type: csv
  importing: transactions
  trigger_transaction_rules: false
mapping:
  date:
    target: date
    source: Date
    format: "%Y-%m-%d"
    required: true
  account:
    target: account
    source: Account
    type: name
  type:
    target: type
    source: Amount
    detection_method: sign
  amount:
    target: amount
    source: Amount
"""


class Utf8BomImportTests(TestCase):
    """https://github.com/eitchtee/WYGIWYH/issues/136"""

    def setUp(self):
        user = User.objects.create_user(email="bom@test.com", password="password")
        write_current_user(user)
        self.addCleanup(delete_current_user)
        currency = Currency.objects.create(code="EUR", name="Euro")
        Account.objects.create(name="Bank", currency=currency, owner=user)

    def test_csv_with_bom_and_default_encoding(self):
        profile = ImportProfile.objects.create(
            name="bom", version=1, yaml_config=PROFILE
        )
        run = ImportRun.objects.create(profile=profile, file_name="bom.csv")
        os.makedirs(settings.IMPORT_TEMP_ROOT, exist_ok=True)
        path = os.path.join(settings.IMPORT_TEMP_ROOT, "bom.csv")
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write("Date,Account,Amount\n2025-02-05,Bank,-10.50\n")

        ImportService(run).process_file(path)

        self.assertEqual(Transaction.objects.count(), 1)
