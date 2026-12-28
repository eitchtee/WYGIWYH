from django.db.models.functions import Coalesce


def with_top_category(queryset):
    """Annotates transactions with their category's parent, or the category itself if it has none."""
    return queryset.annotate(
        top_category=Coalesce("category__parent_id", "category_id"),
        top_category_name=Coalesce("category__parent__name", "category__name"),
    )
