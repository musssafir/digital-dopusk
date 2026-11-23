from uuid import uuid4

from django.db import models
from django.conf import settings
from django.utils.crypto import salted_hmac


class WelderVerification(models.Model):
    welder = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    token = models.UUIDField(default=uuid4, unique=True, editable=False)


class Department(models.Model):
    name = models.CharField(max_length=100, verbose_name='Название отдела')
    employee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Ответственный сотрудник'
    )

    def __str__(self):
        return self.name


class Requirement(models.Model):
    title = models.CharField(max_length=200, verbose_name='Название требования')
    department = models.ForeignKey(
        Department,
        on_delete=models.CASCADE,
        verbose_name='Ответственный отдел'
    )

    def __str__(self):
        return self.title


class Document(models.Model):
    STATUS_CHOICES = [
        ('pending', 'На проверке'),
        ('approved', 'Подтвержден'),
        ('rejected', 'Отклонен'),
    ]

    welder = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='documents',
        verbose_name='Сварщик'
    )

    requirement = models.ForeignKey(
        Requirement,
        on_delete=models.CASCADE,
        verbose_name='Требование'
    )

    file = models.FileField(
        upload_to='documents/',
        verbose_name='Файл документа'
    )

    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default='pending',
        verbose_name='Статус'
    )

    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_documents',
        verbose_name='Проверяющий'
    )

    comment = models.TextField(
        blank=True,
        verbose_name='Комментарий'
    )

    uploaded_at = models.DateTimeField(
        auto_now=True,
        verbose_name='Дата загрузки'
    )

    class Meta:
        unique_together = ('welder', 'requirement')

    @property
    def review_version(self):
        state = (
            self.pk, self.uploaded_at.isoformat(), self.file.name,
            self.status, self.reviewer_id, self.comment,
        )
        return salted_hmac('core.document.review', repr(state)).hexdigest()

    def __str__(self):
        return f'{self.welder} - {self.requirement}'
