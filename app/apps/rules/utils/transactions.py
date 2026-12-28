import logging
from decimal import Decimal

from django.core.exceptions import FieldDoesNotExist
from django.db.models import Sum, Value, DecimalField, Case, When, F
from django.db.models.functions import Coalesce

from apps.accounts.models import Account
from apps.transactions.models import (
    Transaction,
    TransactionCategory,
)

logger = logging.getLogger(__name__)

# Relations a rule expression may traverse. The manager only scopes the starting
# Transaction rows, so any other hop (owner, shared_with, reverse relations...)
# could join into data outside the rule owner's visibility. A relation not listed
# here may still be compared directly (e.g. owner=1, installment_plan__isnull=True).
ALLOWED_RELATIONS = {
    Transaction: {"account", "category", "tags", "entities"},
    Account: {"group", "currency", "exchange_currency"},
    TransactionCategory: {"parent"},
}


def _check_lookup(lookup):
    model = Transaction
    parts = lookup.split("__")
    for i, part in enumerate(parts):
        try:
            field = model._meta.get_field(
                model._meta.pk.name if part == "pk" else part
            )
        except FieldDoesNotExist:
            return  # Django treats the rest as lookups/transforms, not fields
        if not field.is_relation:
            continue
        if part in ALLOWED_RELATIONS.get(model, ()):
            model = field.related_model
            continue
        # Disallowed relation: only a direct comparison/lookup on it is allowed.
        rest = parts[i + 1 :]
        if rest:
            try:
                field.related_model._meta.get_field(rest[0])
            except FieldDoesNotExist:
                return
            raise ValueError(f"Lookup '{lookup}' is not allowed in rules")
        return


class TransactionsGetter:
    def __init__(self, **filters):
        for lookup in filters:
            _check_lookup(lookup)
        self.__queryset = Transaction.objects.filter(**filters)

    def exclude(self, **exclude_filters):
        for lookup in exclude_filters:
            _check_lookup(lookup)
        self.__queryset = self.__queryset.exclude(**exclude_filters)

        return self

    @property
    def sum(self):
        return self.__queryset.aggregate(
            total=Coalesce(
                Sum("amount"), Value(Decimal("0")), output_field=DecimalField()
            )
        )["total"]

    @property
    def balance(self):
        return abs(
            self.__queryset.aggregate(
                balance=Coalesce(
                    Sum(
                        Case(
                            When(type=Transaction.Type.EXPENSE, then=-F("amount")),
                            default=F("amount"),
                            output_field=DecimalField(),
                        )
                    ),
                    Value(Decimal("0")),
                    output_field=DecimalField(),
                )
            )["balance"]
        )

    @property
    def raw_balance(self):
        return self.__queryset.aggregate(
            balance=Coalesce(
                Sum(
                    Case(
                        When(type=Transaction.Type.EXPENSE, then=-F("amount")),
                        default=F("amount"),
                        output_field=DecimalField(),
                    )
                ),
                Value(Decimal("0")),
                output_field=DecimalField(),
            )
        )["balance"]


def serialize_transaction(sender: Transaction, deleted: bool):
    category_parent = sender.category.parent if sender.category else None
    return {
        "id": sender.id,
        "account": (sender.account.id, sender.account.name),
        "account_group": (
            sender.account.group.id if sender.account.group else None,
            sender.account.group.name if sender.account.group else None,
        ),
        "type": str(sender.type),
        "is_paid": sender.is_paid,
        "is_asset": sender.account.is_asset,
        "is_archived": sender.account.is_archived,
        "category": (
            sender.category.id if sender.category else None,
            sender.category.name if sender.category else None,
        ),
        "category_parent": (
            category_parent.id if category_parent else None,
            category_parent.name if category_parent else None,
        ),
        "date": sender.date.isoformat(),
        "reference_date": sender.reference_date.isoformat(),
        "amount": str(sender.amount),
        "description": sender.description,
        "notes": sender.notes,
        "tags": list(sender.tags.values_list("id", "name")),
        "entities": list(sender.entities.values_list("id", "name")),
        "sub_transactions": [
            {"name": name, "amount": str(amount)}
            for name, amount in sender.sub_transactions.values_list("name", "amount")
        ],
        "deleted": deleted,
        "internal_note": sender.internal_note,
        "internal_id": sender.internal_id,
        "mute": sender.mute,
        "installment_id": sender.installment_id if sender.installment_plan else None,
        "installment_total": (
            sender.installment_plan.number_of_installments
            if sender.installment_plan is not None
            else None
        ),
        "installment": sender.installment_plan is not None,
        "recurring_transaction": sender.recurring_transaction is not None,
    }
