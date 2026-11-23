from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render

from django.contrib import messages
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST
from django.http import FileResponse, Http404
from django.views.decorators.http import require_GET
from .models import Department, Requirement, Document

@login_required
def dashboard(request):
    user = request.user

    # Администратор
    if user.is_superuser:
        return redirect('/admin/')

    if user.groups.filter(name='Сварщики').exists():
        role = 'Сварщик'

        requirements = Requirement.objects.all()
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
        total_requirements = requirements.count()

        approved_documents = Document.objects.filter(
            welder=user,
            status='approved',
            requirement__in=requirements
        ).count()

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

        department = Department.objects.get(employee=user)

        department_documents = Document.objects.filter(
            requirement__department=department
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
    # Проверяем роль пользователя
    if not request.user.groups.filter(name='Сварщики').exists():
        return HttpResponseForbidden('Доступ запрещён')

    # Получаем требование
    requirement = get_object_or_404(
        Requirement,
        id=requirement_id
    )

    # Запрещаем замену подтверждённого документа
    if Document.objects.filter(
        welder=request.user,
        requirement=requirement,
        status='approved'
    ).exists():
        messages.error(
            request,
            'Подтверждённый документ нельзя заменить'
        )
        return redirect('dashboard')

    # Получаем загруженный файл
    uploaded_file = request.FILES.get('file')

    if not uploaded_file:
        messages.error(request, 'Выберите файл')
        return redirect('dashboard')

    # Проверяем формат файла
    allowed_extensions = ('.pdf', '.jpg', '.jpeg', '.png')

    if not uploaded_file.name.lower().endswith(allowed_extensions):
        messages.error(request, 'Допустимы только PDF, JPG и PNG')
        return redirect('dashboard')

    # Проверяем размер файла (до 5 МБ)
    if uploaded_file.size > 5 * 1024 * 1024:
        messages.error(request, 'Размер файла не должен превышать 5 МБ')
        return redirect('dashboard')

    # Создаём или обновляем документ
    Document.objects.update_or_create(
        welder=request.user,
        requirement=requirement,
        defaults={
            'file': uploaded_file,
            'status': 'pending',
            'reviewer': None,
            'comment': '',
        }
    )

    messages.success(request, 'Документ отправлен на проверку')

    return redirect('dashboard')


@login_required
@require_GET
def download_document(request, document_id):
    document = get_object_or_404(Document, id=document_id)
    user = request.user

    # Проверяем права доступа
    is_admin = user.is_superuser

    is_owner = document.welder_id == user.id

    is_employee = (
        user.groups.filter(
            name='Сотрудники отделов'
        ).exists()
        and Department.objects.filter(
            employee=user,
            id=document.requirement.department_id
        ).exists()
    )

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

    # Проверяем права сотрудника
    is_employee = (
        user.groups.filter(
            name='Сотрудники отделов'
        ).exists()
        and Department.objects.filter(
            employee=user,
            id=document.requirement.department_id
        ).exists()
    )

    if not (user.is_superuser or is_employee):
        return HttpResponseForbidden('Доступ запрещён')

    # Проверяем текущий статус
    if document.status != 'pending':
        messages.error(request, 'Документ уже проверен')
        return redirect('dashboard')

    decision = request.POST.get('decision')
    comment = request.POST.get('comment', '').strip()

    if decision == 'approved':
        document.status = 'approved'
        document.comment = ''
        messages.success(request, 'Документ подтверждён')

    elif decision == 'rejected':
        if not comment:
            messages.error(request, 'Укажите причину отклонения')
            return redirect('dashboard')

        document.status = 'rejected'
        document.comment = comment
        messages.success(request, 'Документ отклонён')

    else:
        messages.error(request, 'Неверное действие')
        return redirect('dashboard')

    # Сохраняем результат проверки
    document.reviewer = user
    document.save()

    return redirect('dashboard')
