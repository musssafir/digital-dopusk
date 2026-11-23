
from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import UploadedFile
from django.shortcuts import render
from django.views.decorators.http import require_safe

from .admission import admission_rows
from .models import Department, Requirement, Document
from .validators import validate_document_file


admin.site.index_template = 'admin/admission_index.html'


@require_safe
def admission_summary(request):
    if not request.user.is_superuser:
        raise PermissionDenied

    welders = get_user_model().objects.filter(groups__name='Сварщики').order_by('username')
    rows = admission_rows(welders)
    admitted_count = sum(row['is_admitted'] for row in rows)
    query = request.GET.get('q', '').strip()
    search_term = query.casefold()

    return render(request, 'admin/admission_summary.html', {
        **admin.site.each_context(request),
        'title': 'Сводка допусков',
        'rows': [row for row in rows if search_term in row['welder'].username.casefold()],
        'admitted_count': admitted_count,
        'not_admitted_count': len(rows) - admitted_count,
        'query': query,
    })


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ('name', 'employee')


@admin.register(Requirement)
class RequirementAdmin(admin.ModelAdmin):
    list_display = ('title', 'department')
    list_filter = ('department',)


class DocumentAdminForm(forms.ModelForm):
    def clean_file(self):
        file = self.cleaned_data['file']
        if isinstance(file, UploadedFile):
            validate_document_file(file)
        return file


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    form = DocumentAdminForm
    list_display = (
        'welder',
        'requirement',
        'status',
        'reviewer',
        'uploaded_at',
    )
    list_filter = ('status', 'requirement')

    def get_readonly_fields(self, request, obj=None):
        if obj and obj.status == 'approved':
            return ('file',)
        return super().get_readonly_fields(request, obj)

    def save_model(self, request, obj, form, change):
        if change and 'file' not in form.changed_data:
            obj.save(update_fields=form.changed_data)
        else:
            super().save_model(request, obj, form, change)
