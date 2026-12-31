from django.db.models import F
from import_export import fields, resources
from import_export.widgets import ForeignKeyWidget

from apps.currencies.models import Currency
from apps.export_app.resources.transactions import AnyOwnerForeignKeyWidget
from apps.export_app.widgets.numbers import UniversalDecimalWidget
from apps.splits.models import (
    SplitEvent,
    SplitExpense,
    SplitExpenseShare,
    SplitParticipant,
    SplitPayment,
    SplitTransactionLink,
)
from apps.transactions.models import Transaction


class SplitEventResource(resources.ModelResource):
    currency = fields.Field(
        attribute="currency",
        column_name="currency",
        widget=ForeignKeyWidget(Currency, "name"),
    )

    class Meta:
        model = SplitEvent

    def get_queryset(self):
        return SplitEvent.objects.select_related("currency")


class SplitParticipantResource(resources.ModelResource):
    class Meta:
        model = SplitParticipant

    def get_queryset(self):
        # Whoever settles for others must exist before the people they cover are restored
        return SplitParticipant.objects.order_by(
            F("covered_by").asc(nulls_first=True), "id"
        )


class SplitExpenseResource(resources.ModelResource):
    amount = fields.Field(
        attribute="amount",
        column_name="amount",
        widget=UniversalDecimalWidget(),
    )

    class Meta:
        model = SplitExpense


class SplitExpenseShareResource(resources.ModelResource):
    amount = fields.Field(
        attribute="amount",
        column_name="amount",
        widget=UniversalDecimalWidget(),
    )
    percentage = fields.Field(
        attribute="percentage",
        column_name="percentage",
        widget=UniversalDecimalWidget(),
    )
    shares = fields.Field(
        attribute="shares",
        column_name="shares",
        widget=UniversalDecimalWidget(),
    )

    class Meta:
        model = SplitExpenseShare


class SplitPaymentResource(resources.ModelResource):
    amount = fields.Field(
        attribute="amount",
        column_name="amount",
        widget=UniversalDecimalWidget(),
    )

    class Meta:
        model = SplitPayment


class SplitTransactionLinkResource(resources.ModelResource):
    # By id across every user: the restoring admin can't see the others' transactions
    transaction = fields.Field(
        attribute="transaction",
        column_name="transaction",
        widget=AnyOwnerForeignKeyWidget(Transaction),
    )

    class Meta:
        model = SplitTransactionLink

    def get_queryset(self):
        return SplitTransactionLink.objects.select_related("transaction")
