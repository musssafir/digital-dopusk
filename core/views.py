
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render

from .models import Department


@login_required
def dashboard(request):
    user = request.user

    # Администратор
    if user.is_superuser:
        return redirect('/admin/')

    # Сварщик
    if user.groups.filter(name='Сварщики').exists():
        role = 'Сварщик'

    # Сотрудник отдела
    elif (
        user.groups.filter(name='Сотрудники отделов').exists()
        and Department.objects.filter(employee=user).exists()
    ):
        role = 'Сотрудник отдела'

    else:
        return HttpResponseForbidden('Доступ запрещён')

    return render(request, 'core/dashboard.html', {
        'role': role
    })
