from django.db.models import Q
from django_filters.rest_framework import DjangoFilterBackend, FilterSet
from rest_framework.filters import OrderingFilter


def filter_by_category(queryset, name, category):
    return queryset.filter(Q(category=category) | Q(category__parent=category))


class SubcategoryFilterSet(FilterSet):
    """Filtering by a parent `category` also returns what's in its subcategories, like in the app."""

    @classmethod
    def filter_for_field(cls, field, field_name, lookup_expr=None):
        result = super().filter_for_field(field, field_name, lookup_expr)
        if field_name == "category" and lookup_expr == "exact":
            result.method = filter_by_category
        return result


class SubcategoryFilterBackend(DjangoFilterBackend):
    filterset_base = SubcategoryFilterSet


class StableOrderingFilter(OrderingFilter):
    """Ends every ordering in the primary key: rows that tie could otherwise be repeated or skipped between pages."""

    def get_ordering(self, request, queryset, view):
        ordering = super().get_ordering(request, queryset, view)
        pk = queryset.model._meta.pk.name
        if not ordering or pk in ordering or f"-{pk}" in ordering:
            return ordering
        return [*ordering, f"-{pk}" if ordering[0].startswith("-") else pk]
