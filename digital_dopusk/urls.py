
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path

from core import views
from core.admin import admission_summary

urlpatterns = [
    path('admin/admissions/', admin.site.admin_view(admission_summary), name='admin_admission_summary'),
    path('admin/', admin.site.urls),

    path(
        'login/',
        auth_views.LoginView.as_view(
            template_name='registration/login.html'
        ),
        name='login'
    ),

    path(
        'logout/',
        auth_views.LogoutView.as_view(),
        name='logout'
    ),

    path('dashboard/', views.dashboard, name='dashboard'),
    path('verify/<uuid:token>/', views.verify_admission, name='verify_admission'),

    path(
        'upload/<int:requirement_id>/',
        views.upload_document,
        name='upload_document'
    ),

    path(
        'document/<int:document_id>/download/',
        views.download_document,
        name='download_document'
    ),

    path(
        'document/<int:document_id>/review/',
        views.review_document,
        name='review_document'
    ),

]
