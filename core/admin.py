
from django.contrib import admin
from .models import Department, Requirement, Document


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ('name', 'employee')


@admin.register(Requirement)
class RequirementAdmin(admin.ModelAdmin):
    list_display = ('title', 'department')
    list_filter = ('department',)


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = (
        'welder',
        'requirement',
        'status',
        'reviewer',
        'uploaded_at',
    )
    list_filter = ('status', 'requirement')
