
from django import forms
from django.contrib import admin
from django.core.files.uploadedfile import UploadedFile

from .models import Department, Requirement, Document
from .validators import validate_document_file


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
