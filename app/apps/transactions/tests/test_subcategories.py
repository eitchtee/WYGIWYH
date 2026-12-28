import io
import zipfile
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Account
from apps.common.middleware.thread_local import delete_current_user, write_current_user
from apps.currencies.models import Currency
from apps.export_app.resources.transactions import TransactionCategoyResource
from apps.export_app.views import process_imports
from apps.insights.utils.category_explorer import get_category_sums_by_account
from apps.insights.utils.month_by_month import get_month_by_month_data
from apps.insights.utils.overview import get_grouped_totals
from apps.insights.utils.year_by_year import get_year_by_year_data
from apps.investments.services import _result_ids
from apps.transactions.forms import TransactionCategoryForm
from apps.transactions.models import Transaction, TransactionCategory, TransactionTag


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    },
    WHITENOISE_AUTOREFRESH=True,
)
class SubcategoryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="sub@test.com", password="pw"
        )
        self.other = get_user_model().objects.create_user(
            email="other@test.com", password="pw"
        )
        self.client.force_login(self.user)
        write_current_user(self.user)
        self.addCleanup(delete_current_user)

        # "Zoo" sorts after "Car" by name, so order has to come from the parent
        self.car = TransactionCategory.objects.create(name="Zoo car")
        self.fuel = TransactionCategory.objects.create(name="Fuel", parent=self.car)
        self.rent = TransactionCategory.objects.create(name="Rent")

        currency = Currency.objects.create(code="BRL", name="Real", decimal_places=2)
        self.account = Account.objects.create(name="Wallet", currency=currency)
        self.make("wash", 10, self.car)
        self.make("gas", 20, self.fuel)
        self.make("rent", 40, self.rent).tags.add(
            TransactionTag.objects.create(name="home")
        )
        self.make("gift", 80, None)

    def make(self, description, amount, category):
        today = timezone.localdate(timezone.now())
        return Transaction.objects.create(
            account=self.account,
            type=Transaction.Type.EXPENSE,
            is_paid=True,
            date=today,
            reference_date=today.replace(day=1),
            amount=Decimal(amount),
            description=description,
            category=category,
        )

    def expenses(self, nodes):
        return {
            node["name"]: sum(c["total_expense"] for c in node["currencies"].values())
            for node in nodes.values()
        }

    def test_parents_are_listed_right_before_their_subcategories(self):
        self.assertEqual(
            [str(c) for c in TransactionCategory.objects.all()],
            ["Rent", "Zoo car", "Zoo car › Fuel"],
        )

    def test_filtering_by_a_parent_covers_its_subcategories(self):
        cases = [
            ({"category": ["Zoo car"]}, ["gas", "wash"]),
            ({"category": ["Fuel"]}, ["gas"]),
            ({"exclude_category": ["Zoo car"]}, ["gift", "rent"]),
            ({"exclude_category": ["Fuel"]}, ["gift", "rent", "wash"]),
        ]
        for params, expected in cases:
            with self.subTest(params):
                response = self.client.get(
                    reverse("transactions_all_list"), params, HTTP_HX_REQUEST="true"
                )
                page = response.context["page_obj"]
                late = response.context["late_transactions"] or []
                self.assertEqual(
                    sorted(t.description for t in [*page, *late]), expected
                )

    def test_overview_rolls_up_and_breaks_out(self):
        totals = get_grouped_totals(
            Transaction.objects.all(), ["categories", "subcategories"], depth=2
        )
        self.assertEqual(
            self.expenses(totals), {"Zoo car": 30, "Rent": 40, None: 80}
        )
        self.assertEqual(
            self.expenses(totals[self.car.pk]["children"]), {None: 10, "Fuel": 20}
        )
        self.assertEqual(
            self.expenses(totals[self.rent.pk]["children"]), {None: 40}
        )

    def test_overview_page_keeps_levels_below_a_missing_subcategory(self):
        levels = ["categories", "subcategories", "tags", "entities"]
        response = self.client.get(
            reverse("insights_overview_results"),
            {"chain": levels, "level": levels, "view_type": "table"},
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(response, "Fuel")
        # Rent has no subcategories, its tag still has to show
        self.assertContains(response, "home")

    def test_other_insights_roll_up(self):
        for data in (get_month_by_month_data(self.user), get_year_by_year_data(self.user)):
            self.assertEqual(
                {item["name"] for item in data["items"].values()},
                {"Zoo car", "Rent", None},
            )
            self.assertEqual(
                [
                    c["final_total"]
                    for c in data["items"][self.car.pk]["total"]["currencies"].values()
                ],
                [-30],
            )

        for category, expected in ((self.car, -30), (self.fuel, -20), (None, -80)):
            sums = get_category_sums_by_account(Transaction.objects.all(), category)
            self.assertEqual(sums["datasets"][1]["data"], [expected])

    def test_income_category_covers_its_subcategories(self):
        self.account.income_categories.add(self.car)
        self.assertEqual(
            _result_ids(self.account),
            set(
                Transaction.objects.filter(
                    description__in=["wash", "gas"]
                ).values_list("id", flat=True)
            ),
        )

    def test_invalid_parents_are_refused(self):
        theirs = TransactionCategory.objects.create(
            name="Theirs", owner=self.other, visibility="public"
        )
        api = APIClient()
        api.force_authenticate(self.user)
        api.force_login(self.user)

        for category, parent in (
            (self.car, self.car),
            (self.car, self.rent),
            (self.rent, self.fuel),
            (self.rent, theirs),
        ):
            with self.subTest(category=category.name, parent=parent.name):
                form = TransactionCategoryForm(
                    {"name": category.name, "parent": parent.pk},
                    instance=TransactionCategory.objects.get(pk=category.pk),
                )
                self.assertIn("parent", form.errors)
                response = api.patch(
                    f"/api/categories/{category.pk}/",
                    {"parent": parent.pk},
                    format="json",
                )
                self.assertContains(response, "parent", status_code=400)

    def test_valid_parents_are_saved(self):
        form = TransactionCategoryForm({"name": "Tires", "parent": self.car.pk})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().parent, self.car)

        api = APIClient()
        api.force_authenticate(self.user)
        api.force_login(self.user)
        response = api.post(
            "/api/categories/", {"name": "Tolls", "parent": self.car.pk}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["parent"], self.car.pk)

    def test_deleting_a_parent_keeps_subcategories_and_transactions(self):
        self.car.delete()
        self.fuel.refresh_from_db()
        self.assertIsNone(self.fuel.parent)
        self.assertEqual(Transaction.objects.count(), 4)

    def test_taking_ownership_moves_the_whole_family(self):
        TransactionCategory.all_objects.update(owner=None)
        self.client.get(
            reverse("category_take_ownership", args=[self.fuel.pk]),
            HTTP_HX_REQUEST="true",
        )
        owners = dict(TransactionCategory.all_objects.values_list("name", "owner"))
        self.assertEqual(
            owners, {"Zoo car": self.user.pk, "Fuel": self.user.pk, "Rent": None}
        )

    def test_changing_the_owner_moves_the_whole_family(self):
        def share(category):
            return self.client.post(
                reverse("category_share_settings", args=[category.pk]),
                {"owner": self.other.pk, "visibility": "private"},
                HTTP_HX_REQUEST="true",
            )

        def owners():
            return dict(TransactionCategory.all_objects.values_list("pk", "owner"))

        taken = TransactionCategory.objects.create(name="Fuel", owner=self.other)
        before = owners()
        self.assertContains(share(self.car), "already has a category")
        self.assertEqual(owners(), before)

        taken.delete()
        self.assertEqual(share(self.fuel).status_code, 204)
        self.assertEqual(
            owners(),
            {
                self.car.pk: self.other.pk,
                self.fuel.pk: self.other.pk,
                self.rent.pk: self.user.pk,
            },
        )

    def test_backup_round_trip_keeps_every_users_parents(self):
        # The child has the lower id, so restoring in id order would fail
        child = TransactionCategory.objects.create(name="A", owner=self.other)
        child.parent = TransactionCategory.objects.create(name="B", owner=self.other)
        child.save()

        backup = io.BytesIO()
        with zipfile.ZipFile(backup, "w") as z:
            z.writestr(
                "transactions_categories.csv", TransactionCategoyResource().export().csv
            )
        TransactionCategory.all_objects.all().delete()
        backup.seek(0)
        process_imports(None, {"zip_file": backup})

        self.assertEqual(
            set(TransactionCategory.all_objects.values_list("name", "parent__name")),
            {("Zoo car", None), ("Fuel", "Zoo car"), ("Rent", None), ("A", "B"), ("B", None)},
        )

    def test_category_pages_render(self):
        for url in (
            reverse("categories_table_active"),
            reverse("category_edit", args=[self.fuel.pk]),
        ):
            response = self.client.get(url, HTTP_HX_REQUEST="true")
            self.assertContains(response, "Zoo car")

    def test_category_table_nests_only_under_a_listed_parent(self):
        url = reverse("categories_table_active")
        response = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertContains(response, "tree-child", count=1)
        self.assertNotContains(response, "Zoo car › Fuel")

        self.car.active = False
        self.car.save()
        response = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertNotContains(response, "tree-child")
        self.assertContains(response, "Zoo car › Fuel")

    def test_pickers_mark_subcategories_for_the_tree(self):
        for name in ("transactions_all_index", "transaction_add"):
            with self.subTest(name):
                response = self.client.get(reverse(name), HTTP_HX_REQUEST="true")
                self.assertContains(response, 'data-parent="Zoo car"')
                self.assertContains(response, 'data-name="Fuel"')
