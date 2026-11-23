from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.http import FileResponse, Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.http import require_GET, require_POST

from .models import Department, Document, Requirement
from .validators import validate_document_file


def is_department_employee(user, department_id):
    return (
        user.groups.filter(name='Сотрудники отделов').exists()
        and Department.objects.filter(pk=department_id, employee=user).exists()
    )


@login_required
def dashboard(request):
    user = request.user

    # Администратор
    if user.is_superuser:
        return redirect('/admin/')

    if user.groups.filter(name='Сварщики').exists():
        role = 'Сварщик'

        requirements = Requirement.objects.select_related('department')
        documents = Document.objects.filter(welder=user)

        document_map = {
            doc.requirement_id: doc
            for doc in documents
        }

        requirement_list = []

        for requirement in requirements:
            document = document_map.get(requirement.id)

            requirement_list.append({
                'id': requirement.id,
                'title': requirement.title,
                'department': requirement.department.name,
                'status': document.get_status_display()
                if document else 'Не загружен',
                'status_code': document.status if document else 'empty',
                'document_id': document.id if document else None,
                'comment': document.comment
                if document and document.status == 'rejected'
                else '',
            })

        # Автоматическое определение допуска
        total_requirements = len(requirement_list)
        approved_documents = sum(
            item['status_code'] == 'approved' for item in requirement_list
        )

        is_admitted = (
                total_requirements > 0
                and approved_documents == total_requirements
        )



    # Сотрудник отдела

    elif (
            user.groups.filter(name='Сотрудники отделов').exists()
            and Department.objects.filter(employee=user).exists()
    ):
        role = 'Сотрудник отдела'

        department_documents = Document.objects.filter(
            requirement__department__employee=user
        ).select_related('welder', 'requirement')


    else:
        return HttpResponseForbidden('Доступ запрещён')

    return render(request, 'core/dashboard.html', {
        'role': role,
        'requirement_list': requirement_list
        if role == 'Сварщик' else [],
        'department_documents': department_documents
        if role == 'Сотрудник отдела' else [],
        'is_admitted': is_admitted
        if role == 'Сварщик' else False,
        'approved_documents': approved_documents
        if role == 'Сварщик' else 0,
        'total_requirements': total_requirements
        if role == 'Сварщик' else 0,
    })


@login_required
@require_POST
def upload_document(request, requirement_id):
    if not request.user.groups.filter(name='Сварщики').exists():
        return HttpResponseForbidden('Доступ запрещён')

    requirement = get_object_or_404(Requirement, pk=requirement_id)
    documents = Document.objects.filter(welder=request.user, requirement=requirement)
    if documents.filter(status='approved').exists():
        messages.error(request, 'Подтверждённый документ нельзя заменить')
        return redirect('dashboard')

    uploaded_file = request.FILES.get('file')
    if not uploaded_file:
        messages.error(request, 'Выберите файл')
        return redirect('dashboard')

    try:
        validate_document_file(uploaded_file)
    except ValidationError as error:
        messages.error(request, error.message)
        return redirect('dashboard')

    upload = Document()
    upload.file.save(f'{uuid4().hex}/{uploaded_file.name}', uploaded_file, save=False)
    try:
        _, created = Document.objects.get_or_create(
            welder=request.user,
            requirement=requirement,
            defaults={'file': upload.file.name},
        )
        # SQLite проверяет статус в том же UPDATE, который записывает файл.
        accepted = created or (
            documents.filter(status__in=('pending', 'rejected')).update(
                file=upload.file.name,
                status='pending',
                reviewer=None,
                comment='',
                uploaded_at=timezone.now(),
            )
        )
    except DatabaseError:
        upload.file.delete(save=False)
        raise

    if not accepted:
        upload.file.delete(save=False)
        messages.error(request, 'Подтверждённый документ нельзя заменить')
        return redirect('dashboard')

    messages.success(request, 'Документ отправлен на проверку')

    return redirect('dashboard')


@login_required
@require_GET
def download_document(request, document_id):
    document = get_object_or_404(Document, id=document_id)
    user = request.user

    # Проверяем права доступа
    is_admin = user.is_superuser

    is_owner = (
        document.welder_id == user.id
        and user.groups.filter(name='Сварщики').exists()
    )
    is_employee = is_department_employee(user, document.requirement.department_id)

    if not (is_admin or is_owner or is_employee):
        return HttpResponseForbidden('Доступ запрещён')

    # Проверяем наличие файла
    if not document.file:
        raise Http404('Файл не найден')

    # Отправляем файл пользователю
    try:
        return FileResponse(
            document.file.open('rb'),
            as_attachment=True
        )
    except OSError:
        raise Http404('Файл не найден')


@login_required
@require_POST
def review_document(request, document_id):
    document = get_object_or_404(Document, id=document_id)
    user = request.user

    if not (user.is_superuser or is_department_employee(user, document.requirement.department_id)):
        return HttpResponseForbidden('Доступ запрещён')

    if not constant_time_compare(request.POST.get('version', ''), document.review_version):
        messages.error(request, 'Файл изменился. Скачайте актуальную версию перед проверкой')
        return redirect('dashboard')

    decision = request.POST.get('decision')
    comment = request.POST.get('comment', '').strip()

    if decision == 'approved':
        comment = ''
        success_message = 'Документ подтверждён'
    elif decision == 'rejected':
        if not comment:
            messages.error(request, 'Укажите причину отклонения')
            return redirect('dashboard')
        success_message = 'Документ отклонён'
    else:
        messages.error(request, 'Неверное действие')
        return redirect('dashboard')

    reviewed = Document.objects.filter(
        pk=document.pk,
        status='pending',
        uploaded_at=document.uploaded_at,
        file=document.file.name,
    ).update(status=decision, reviewer=user, comment=comment)

    if reviewed:
        messages.success(request, success_message)
    else:
        messages.error(request, 'Документ изменился или уже проверен. Обновите список')

    return redirect('dashboard')
