from django.db import transaction
from django.db.models import Count, Q

from .models import Requirement


@transaction.atomic
def admission_rows(welders):
    total = Requirement.objects.count()
    welders = welders.annotate(
        approved_count=Count('documents', filter=Q(documents__status='approved')),
    )
    return [
        {
            'welder': welder,
            'total_requirements': total,
            'approved_documents': welder.approved_count,
            'is_admitted': total > 0 and welder.approved_count == total,
        }
        for welder in welders
    ]
