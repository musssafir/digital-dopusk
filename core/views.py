from base64 import b64encode
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import qrcode
from qrcode.image.pure import PyPNGImage

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .models import Department, Document, Requirement, WelderVerification
from .validators import validate_document_file


def is_department_employee(user, department_id):
    return (
        user.groups.filter(name='Сотрудники отделов').exists()
        and Department.objects.filter(pk=department_id, employee=user).exists()
    )


def admission_progress(welder_id):
    counts = Requirement.objects.aggregate(
        total=Count('pk', distinct=True),
        approved=Count('pk', filter=Q(document__welder_id=welder_id, document__status='approved')),
    )
    return {
        'total_requirements': counts['total'],
        'approved_documents': counts['approved'],
        'is_admitted': counts['total'] > 0 and counts['approved'] == counts['total'],
    }


@login_required
@never_cache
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
                'document_name': Path(document.file.name).name
                if document and document.file else '',
                'uploaded_at': document.uploaded_at if document else None,
                'comment': document.comment
                if document and document.status == 'rejected'
                else '',
            })

        verification, _ = WelderVerification.objects.get_or_create(welder=user)
        verification_url = request.build_absolute_uri(
            reverse('verify_admission', args=[verification.token])
        )
        image = BytesIO()
        qrcode.make(verification_url, image_factory=PyPNGImage, box_size=5).save(image)

        return render(request, 'core/dashboard.html', {
            'role': role,
            'requirement_list': requirement_list,
            'verification_url': verification_url,
            'verification_qr': b64encode(image.getvalue()).decode('ascii'),
            **admission_progress(user.pk),
        })

    # Сотрудник отдела

    elif (
            user.groups.filter(name='Сотрудники отделов').exists()
            and Department.objects.filter(employee=user).exists()
    ):
        role = 'Сотрудник отдела'

        documents = Document.objects.filter(
            requirement__department__employee=user
        )
        counts = {
            row['status']: row['total']
            for row in documents.values('status').annotate(total=Count('pk'))
        }
        selected_status = request.GET.get('status', '')
        if selected_status not in dict(Document.STATUS_CHOICES):
            selected_status = ''

        document_statuses = [
            {'code': code, 'label': label, 'count': counts.get(code, 0)}
            for code, label in Document.STATUS_CHOICES
        ]
        if selected_status:
            documents = documents.filter(status=selected_status)
        department_documents = documents.select_related('welder', 'requirement').order_by('-uploaded_at', '-pk')


    else:
        return HttpResponseForbidden('Доступ запрещён')

    return render(request, 'core/dashboard.html', {
        'role': role,
        'department_documents': department_documents,
        'document_statuses': document_statuses,
        'selected_status': selected_status,
    })


@require_GET
@never_cache
def verify_admission(request, token):
    verification = get_object_or_404(
        WelderVerification,
        token=token,
        welder__is_active=True,
        welder__groups__name='Сварщики',
    )
    response = render(request, 'core/verify_admission.html', {
        'is_admitted': admission_progress(verification.welder_id)['is_admitted'],
        'checked_at': timezone.now(),
        'public_check': True,
    })
    response['Referrer-Policy'] = 'no-referrer'
    response['X-Robots-Tag'] = 'noindex, nofollow'
    return response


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
        file = document.file.open('rb')
    except OSError:
        raise Http404('Файл не найден')

    if request.GET.get('preview') != '1':
        return FileResponse(file, as_attachment=True)

    try:
        content_type = validate_document_file(file)
    except ValidationError:
        # Старые или неподдерживаемые файлы доступны только для скачивания.
        response = FileResponse(file, as_attachment=True, content_type='application/octet-stream')
    except OSError:
        file.close()
        raise Http404('Файл не найден')
    else:
        response = FileResponse(file, filename=Path(file.name).name, content_type=content_type)

    response['X-Content-Type-Options'] = 'nosniff'
    add_never_cache_headers(response)
    return response


@login_required
@require_POST
def review_document(request, document_id):
    document = get_object_or_404(Document, id=document_id)
    user = request.user

    if not (user.is_superuser or is_department_employee(user, document.requirement.department_id)):
        return HttpResponseForbidden('Доступ запрещён')

    if not constant_time_compare(request.POST.get('version', ''), document.review_version):
        messages.error(request, 'Файл или решение изменились. Обновите список перед проверкой')
        return redirect('dashboard')

    decision = request.POST.get('decision')
    comment = request.POST.get('comment', '').strip()

    if decision == 'approved':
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
        uploaded_at=document.uploaded_at,
        file=document.file.name,
        status=document.status,
        reviewer_id=document.reviewer_id,
        comment=document.comment,
    ).update(status=decision, reviewer=user, comment=comment)

    if reviewed:
        messages.success(request, success_message)
    else:
        messages.error(request, 'Файл или решение изменились. Обновите список перед проверкой')

    return redirect('dashboard')
