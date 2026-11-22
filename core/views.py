from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render

from django.contrib import messages
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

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
            })

    # Сотрудник отдела
    elif (
        user.groups.filter(name='Сотрудники отделов').exists()
        and Department.objects.filter(employee=user).exists()
    ):
        role = 'Сотрудник отдела'

    else:
        return HttpResponseForbidden('Доступ запрещён')

    return render(request, 'core/dashboard.html', {
        'role': role,
        'requirement_list': requirement_list
        if role == 'Сварщик' else [],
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