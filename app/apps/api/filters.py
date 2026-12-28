from django.db.models import Q
from django_filters.rest_framework import DjangoFilterBackend, FilterSet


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
