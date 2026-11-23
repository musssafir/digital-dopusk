from base64 import b64decode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.crypto import constant_time_compare

from .models import Department, Document, Requirement, WelderVerification
from .validators import MAX_DOCUMENT_SIZE, validate_document_file


PDF = b'%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n'
JPEG = b'\xff\xd8\xff\xe0\x00\x07JFIF\x00\xff\xd9'
PNG = b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aZhgAAAAASUVORK5CYII='
)


class DocumentWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        welders = Group.objects.create(name='Сварщики')
        employees = Group.objects.create(name='Сотрудники отделов')
        cls.welder = User.objects.create_user('welder', password='test-password')
        cls.other_welder = User.objects.create_user('other-welder')
        welders.user_set.add(cls.welder, cls.other_welder)

        cls.employee = User.objects.create_user('employee')
        cls.other_employee = User.objects.create_user('other-employee')
        cls.unassigned_employee = User.objects.create_user('unassigned-employee')
        employees.user_set.add(cls.employee, cls.other_employee, cls.unassigned_employee)
        cls.admin = User.objects.create_superuser('admin', '', 'test-password')

        first_department = Department.objects.create(name='Первый', employee=cls.employee)
        second_department = Department.objects.create(name='Второй', employee=cls.employee)
        third_department = Department.objects.create(name='Третий', employee=cls.other_employee)
        cls.first = Requirement.objects.create(title='Первое требование', department=first_department)
        cls.second = Requirement.objects.create(title='Второе требование', department=second_department)
        cls.third = Requirement.objects.create(title='Третье требование', department=third_department)

    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        media_settings = self.settings(MEDIA_ROOT=media.name)
        media_settings.enable()
        self.addCleanup(media_settings.disable)
        self.media_root = Path(media.name)

        self.client.force_login(self.welder)
        self.reviewer = Client()
        self.reviewer.force_login(self.employee)

    def upload(self, requirement=None, name='document.pdf', content=PDF):
        requirement = requirement or self.first
        return self.client.post(
            reverse('upload_document', args=[requirement.pk]),
            {'file': SimpleUploadedFile(name, content)},
        )

    def upload_document(self, requirement=None):
        requirement = requirement or self.first
        response = self.upload(requirement)
        self.assertRedirects(response, reverse('dashboard'))
        return Document.objects.get(welder=self.welder, requirement=requirement)

    def review(self, document, decision='approved', comment='', client=None):
        return (client or self.reviewer).post(
            reverse('review_document', args=[document.pk]),
            {'decision': decision, 'comment': comment, 'version': document.review_version},
        )

    def test_login_logout_and_anonymous_access(self):
        document = self.upload_document()
        anonymous = Client()
        for name, args, method in (
            ('dashboard', [], anonymous.get),
            ('download_document', [document.pk], anonymous.get),
            ('upload_document', [self.first.pk], anonymous.post),
            ('review_document', [document.pk], anonymous.post),
        ):
            with self.subTest(name=name):
                url = reverse(name, args=args)
                self.assertRedirects(method(url), f"{reverse('login')}?next={url}")

        response = anonymous.post(reverse('login'), {
            'username': self.welder.username, 'password': 'test-password',
        })
        self.assertRedirects(response, reverse('dashboard'))
        self.assertRedirects(anonymous.post(reverse('logout')), reverse('login'))
        self.assertNotIn('_auth_user_id', anonymous.session)

    def test_employee_sees_documents_in_all_assigned_departments(self):
        first = self.upload_document(self.first)
        second = self.upload_document(self.second)
        self.upload_document(self.third)
        response = self.reviewer.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.context['department_documents'], [first, second])
        self.assertContains(response, f'name="version" value="{second.review_version}"')

    def test_employee_status_filters_keep_totals_scoped_to_assigned_departments(self):
        pending = self.upload_document(self.first)
        approved = self.upload_document(self.second)
        self.upload_document(self.third)
        self.review(approved)

        dashboard = reverse('dashboard')
        response = self.reviewer.get(dashboard, {'status': 'approved'})
        self.assertEqual(list(response.context['department_documents']), [approved])
        self.assertEqual(
            {status['code']: status['count'] for status in response.context['document_statuses']},
            {'pending': 1, 'approved': 1, 'rejected': 0},
        )
        self.assertContains(response, 'aria-current="page"', count=1)
        self.assertContains(response, reverse('download_document', args=[approved.pk]) + '?preview=1')

        response = self.reviewer.get(dashboard, {'status': 'rejected'})
        self.assertContains(response, 'Документов с этим статусом нет')
        response = self.reviewer.get(dashboard, {'status': 'invalid'})
        self.assertCountEqual(response.context['department_documents'], [pending, approved])

    def test_role_and_department_permissions(self):
        document = self.upload_document()
        upload_url = reverse('upload_document', args=[self.first.pk])
        download_url = reverse('download_document', args=[document.pk])

        self.assertEqual(self.reviewer.post(upload_url, {}).status_code, 403)
        self.assertEqual(self.review(document, client=self.client).status_code, 403)
        self.assertEqual(self.client.get(upload_url).status_code, 405)
        self.assertEqual(self.reviewer.get(reverse('review_document', args=[document.pk])).status_code, 405)

        for user in (self.other_welder, self.other_employee, self.unassigned_employee):
            with self.subTest(user=user):
                client = Client()
                client.force_login(user)
                self.assertEqual(client.get(download_url).status_code, 403)
                self.assertEqual(self.review(document, client=client).status_code, 403)

        unassigned = Client()
        unassigned.force_login(self.unassigned_employee)
        self.assertEqual(unassigned.get(reverse('dashboard')).status_code, 403)
        document.refresh_from_db()
        self.assertEqual(document.status, 'pending')

    def test_download_is_available_to_owner_assigned_employee_and_admin(self):
        document = self.upload_document(self.second)
        url = reverse('download_document', args=[document.pk])
        admin = Client()
        admin.force_login(self.admin)
        self.assertRedirects(admin.get(reverse('dashboard')), reverse('admin:index'))

        for client in (self.client, self.reviewer, admin):
            response = client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response['Content-Disposition'].startswith('attachment'))
            self.assertEqual(b''.join(response.streaming_content), PDF)
            response.close()

        self.welder.groups.clear()
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_welder_can_view_uploaded_document_in_every_status(self):
        filename = 'inspection-report.pdf'
        self.upload(name=filename)
        document = Document.objects.get(welder=self.welder, requirement=self.first)
        preview_url = reverse('download_document', args=[document.pk]) + '?preview=1'

        for status in ('pending', 'rejected', 'approved'):
            with self.subTest(status=status):
                if status != 'pending':
                    self.review(document, status, 'Повторная проверка')
                    document.refresh_from_db()
                self.assertEqual(document.status, status)

                dashboard = self.client.get(reverse('dashboard'))
                self.assertContains(dashboard, filename)
                self.assertContains(dashboard, document.uploaded_at.strftime('%d.%m.%Y %H:%M'))
                self.assertContains(dashboard, f'href="{preview_url}"')
                self.assertContains(dashboard, 'target="_blank" rel="noopener"')
                self.assertContains(dashboard, 'Просмотреть документ')
                if status == 'approved':
                    self.assertNotContains(dashboard, f'id="file-{self.first.pk}"')
                else:
                    self.assertContains(dashboard, f'id="file-{self.first.pk}"')

                response = self.client.get(preview_url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Content-Disposition'], f'inline; filename="{filename}"')
                self.assertEqual(response['Content-Type'], 'application/pdf')
                self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
                self.assertIn('no-store', response['Cache-Control'])
                self.assertEqual(b''.join(response.streaming_content), PDF)
                response.close()

    def test_preview_serves_jpeg_and_png_inline(self):
        for name, content, content_type in (
            ('scan.JPG', JPEG, 'image/jpeg'),
            ('scan.jpeg', JPEG, 'image/jpeg'),
            ('scan.png', PNG, 'image/png'),
        ):
            with self.subTest(name=name):
                self.upload(name=name, content=content)
                document = Document.objects.get(welder=self.welder, requirement=self.first)
                url = reverse('download_document', args=[document.pk])
                response = self.client.get(url, {'preview': '1'})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Content-Disposition'], f'inline; filename="{name}"')
                self.assertEqual(response['Content-Type'], content_type)
                self.assertEqual(b''.join(response.streaming_content), content)
                response.close()

    def test_preview_denies_anonymous_users_and_other_welders(self):
        document = self.upload_document()
        url = reverse('download_document', args=[document.pk]) + '?preview=1'
        anonymous = Client()
        login_url = f"{reverse('login')}?{urlencode({'next': url})}"
        self.assertRedirects(anonymous.get(url), login_url)
        self.assertEqual(anonymous.get(document.file.url).status_code, 404)

        other = Client()
        other.force_login(self.other_welder)
        self.assertEqual(other.get(url).status_code, 403)
        self.assertNotContains(other.get(reverse('dashboard')), url)

    def test_employee_can_preview_only_documents_from_assigned_departments(self):
        assigned = self.upload_document(self.second)
        outside = self.upload_document(self.third)

        response = self.reviewer.get(reverse('download_document', args=[assigned.pk]), {'preview': '1'})
        self.assertTrue(response['Content-Disposition'].startswith('inline;'))
        self.assertEqual(b''.join(response.streaming_content), PDF)
        response.close()
        response = self.reviewer.get(reverse('download_document', args=[outside.pk]), {'preview': '1'})
        self.assertEqual(response.status_code, 403)

    def test_login_shows_error_and_preserves_protected_preview_destination(self):
        document = self.upload_document()
        destination = reverse('download_document', args=[document.pk]) + '?preview=1'
        login = reverse('login')
        anonymous = Client()
        failed = anonymous.post(login, {
            'username': self.welder.username, 'password': 'wrong-password', 'next': destination,
        })
        self.assertContains(failed, 'Проверьте логин и пароль')
        self.assertContains(failed, 'for="id_username"')
        self.assertContains(failed, 'for="id_password"')
        self.assertContains(failed, f'name="next" value="{destination}"')
        response = anonymous.post(login, {
            'username': self.welder.username, 'password': 'test-password', 'next': destination,
        })
        self.assertRedirects(response, destination, fetch_redirect_response=False)

    def test_preview_does_not_render_invalid_legacy_file_inline(self):
        document = self.upload_document()
        content = b'<html><body>Not a PDF</body></html>'
        Path(document.file.path).write_bytes(content)

        response = self.client.get(
            reverse('download_document', args=[document.pk]), {'preview': '1'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response['Content-Disposition'].startswith('attachment;'))
        self.assertEqual(response['Content-Type'], 'application/octet-stream')
        self.assertEqual(b''.join(response.streaming_content), content)
        response.close()

    def test_replacement_of_pending_and_rejected_document(self):
        document = self.upload_document()
        for status in ('pending', 'rejected'):
            with self.subTest(status=status):
                if status == 'rejected':
                    self.review(document, 'rejected', 'Исправьте документ')
                    document.refresh_from_db()
                self.assertEqual(document.status, status)
                old_date = document.uploaded_at
                old_file = Path(document.file.path)

                updated = self.upload_document()
                self.assertEqual(updated.pk, document.pk)
                self.assertEqual(updated.status, 'pending')
                self.assertIsNone(updated.reviewer)
                self.assertEqual(updated.comment, '')
                self.assertGreater(updated.uploaded_at, old_date)
                self.assertNotEqual(Path(updated.file.path), old_file)
                self.assertTrue(old_file.is_file())
                document = updated

    def test_approval_preserves_file_and_upload_date_and_blocks_replacement(self):
        document = self.upload_document()
        uploaded_at = document.uploaded_at
        file_name = document.file.name
        self.assertRedirects(self.review(document), reverse('dashboard'))
        document.refresh_from_db()
        self.assertEqual(document.status, 'approved')
        self.assertEqual(document.reviewer, self.employee)
        self.assertEqual(document.uploaded_at, uploaded_at)
        self.assertEqual(document.file.name, file_name)

        response = self.client.post(reverse('upload_document', args=[self.first.pk]), {
            'file': SimpleUploadedFile('replacement.pdf', PDF),
            'status': 'pending',
        }, follow=True)
        self.assertContains(response, 'Подтверждённый документ нельзя заменить')
        document.refresh_from_db()
        self.assertEqual(document.status, 'approved')
        self.assertEqual(document.file.name, file_name)
        self.assertEqual(document.uploaded_at, uploaded_at)
        self.assertEqual(list(self.media_root.rglob('*.pdf')), [Path(document.file.path)])

    def test_rejection_requires_reason_and_preserves_upload_date(self):
        document = self.upload_document()
        original_date = document.uploaded_at
        for decision in ('rejected', 'invalid'):
            self.review(document, decision, '  ')
            document.refresh_from_db()
            self.assertEqual(document.status, 'pending')

        self.review(document, 'rejected', '  Нечитаемый скан  ')
        document.refresh_from_db()
        self.assertEqual(document.status, 'rejected')
        self.assertEqual(document.reviewer, self.employee)
        self.assertEqual(document.comment, 'Нечитаемый скан')
        self.assertEqual(document.uploaded_at, original_date)
        self.assertContains(self.client.get(reverse('dashboard')), 'Нечитаемый скан')

    def test_employee_can_change_both_decisions_and_edit_comment(self):
        document = self.upload_document(self.second)
        self.review(document, comment='Проверен оригинал')
        document.refresh_from_db()
        self.assertEqual(document.status, 'approved')
        self.assertEqual(document.comment, 'Проверен оригинал')
        response = self.reviewer.get(reverse('dashboard'))
        self.assertContains(response, 'Изменить решение')
        self.assertContains(response, 'value="approved" selected')
        self.assertContains(response, 'Проверен оригинал')

        self.review(document, 'rejected', '  ')
        document.refresh_from_db()
        self.assertEqual(document.status, 'approved')
        self.assertEqual(document.comment, 'Проверен оригинал')

        self.review(document, 'rejected', 'Требуется оригинал')
        document.refresh_from_db()
        self.assertEqual(document.status, 'rejected')
        self.assertEqual(document.comment, 'Требуется оригинал')
        self.review(document, 'rejected', 'Уточнённая причина')
        document.refresh_from_db()
        self.assertEqual(document.comment, 'Уточнённая причина')
        self.assertContains(self.client.get(reverse('dashboard')), 'Уточнённая причина')

        self.review(document)
        document.refresh_from_db()
        self.assertEqual(document.status, 'approved')
        self.assertEqual(document.comment, '')
        self.assertEqual(document.reviewer, self.employee)

    def test_decision_edit_rejects_unauthorized_users_and_preserves_file_and_date(self):
        document = self.upload_document()
        self.review(document)
        document.refresh_from_db()
        file_name = document.file.name
        uploaded_at = document.uploaded_at

        for client in (self.client, self._other_department_client()):
            with self.subTest(client=client):
                response = self.review(document, 'rejected', 'Причина', client=client)
                self.assertEqual(response.status_code, 403)
        document.refresh_from_db()
        self.assertEqual(document.status, 'approved')

        response = self.reviewer.post(reverse('review_document', args=[document.pk]), {
            'version': document.review_version,
            'decision': 'rejected',
            'comment': 'Требуется новый скан',
            'file': SimpleUploadedFile('replacement.pdf', PDF + b' '),
            'uploaded_at': '1999-01-01',
        })
        self.assertRedirects(response, reverse('dashboard'))
        document.refresh_from_db()
        self.assertEqual(document.status, 'rejected')
        self.assertEqual(document.uploaded_at, uploaded_at)
        self.assertEqual(document.file.name, file_name)
        self.assertEqual(Path(document.file.path).read_bytes(), PDF)
        self.assertEqual(list(self.media_root.rglob('*.pdf')), [Path(document.file.path)])

    def test_edit_from_stale_decision_does_not_override_new_comment(self):
        document = self.upload_document()
        self.review(document, 'rejected', 'Первоначальная причина')
        stale = Document.objects.get(pk=document.pk)
        self.review(stale, 'rejected', 'Уточнённая причина')

        self.review(stale)
        stale.refresh_from_db()
        self.assertEqual(stale.status, 'rejected')
        self.assertEqual(stale.comment, 'Уточнённая причина')

    def test_rejected_version_cannot_be_approved_after_replacement(self):
        document = self.upload_document()
        self.review(document, 'rejected', 'Нужен другой скан')
        document.refresh_from_db()
        replacement = self.upload_document()

        self.review(document)
        replacement.refresh_from_db()
        self.assertEqual(replacement.status, 'pending')
        self.assertIsNone(replacement.reviewer)

    def test_welder_sees_preview_only_for_files_that_can_be_uploaded(self):
        document = self.upload_document(self.first)
        self.review(document)
        rejected = self.upload_document(self.second)
        self.review(rejected, 'rejected', 'Требуется замена')

        response = self.client.get(reverse('dashboard'))
        self.assertNotContains(response, f'id="file-{self.first.pk}"')
        self.assertContains(response, f'id="file-{self.second.pk}"')
        self.assertContains(response, f'id="file-{self.third.pk}"')
        self.assertContains(response, 'accept=".pdf,.jpg,.jpeg,.png"', count=2)
        self.assertContains(response, 'type="application/pdf"', count=2)

    def test_review_from_old_page_or_without_version_is_rejected(self):
        old = self.upload_document()
        updated = self.upload_document()
        self.review(old)
        self.reviewer.post(reverse('review_document', args=[updated.pk]), {'decision': 'approved'})
        updated.refresh_from_db()
        self.assertEqual(updated.status, 'pending')
        self.assertIsNone(updated.reviewer)

    def test_approval_during_upload_blocks_the_replacement(self):
        document = self.upload_document()

        def approve_during_validation(file):
            validate_document_file(file)
            self.review(document)

        with patch('core.views.validate_document_file', side_effect=approve_during_validation):
            self.upload(name='replacement.pdf')

        updated = Document.objects.get(pk=document.pk)
        self.assertEqual(updated.status, 'approved')
        self.assertEqual(updated.file.name, document.file.name)
        self.assertEqual(updated.uploaded_at, document.uploaded_at)
        self.assertFalse(list(self.media_root.rglob('replacement.pdf')))

    def test_replacement_during_review_does_not_receive_old_decision(self):
        document = self.upload_document()

        def replace_after_document_read(posted_version, current_version):
            self.upload(name='replacement.pdf')
            return constant_time_compare(posted_version, current_version)

        with patch('core.views.constant_time_compare', side_effect=replace_after_document_read):
            self.review(document)

        updated = Document.objects.get(pk=document.pk)
        self.assertNotEqual(updated.file.name, document.file.name)
        self.assertEqual(updated.status, 'pending')
        self.assertIsNone(updated.reviewer)

    def test_accepts_supported_extensions_case_insensitively(self):
        for name, content in (
            ('scan.PDF', PDF), ('scan.JPG', JPEG), ('scan.jpeg', JPEG), ('scan.PNG', PNG),
        ):
            with self.subTest(name=name):
                self.upload(name=name, content=content)
                document = Document.objects.get(welder=self.welder, requirement=self.first)
                self.assertEqual(Path(document.file.name).name, name)
                self.assertEqual(Path(document.file.path).read_bytes(), content)

    def test_invalid_files_leave_previous_document_unchanged(self):
        document = self.upload_document()
        for name, content in (
            ('scan.txt', PDF),
            ('scan.pdf', b'not a PDF'),
            ('scan.pdf', PDF[:-6]),
            ('scan.jpg', PNG),
            ('scan.jpeg', JPEG[:-2]),
            ('scan.png', PNG[:-12]),
            ('scan.png', b''),
        ):
            with self.subTest(name=name, size=len(content)):
                self.upload(name=name, content=content)
                updated = Document.objects.get(pk=document.pk)
                self.assertEqual(updated.file.name, document.file.name)
                self.assertEqual(updated.uploaded_at, document.uploaded_at)
        self.assertEqual(list(self.media_root.rglob('*.*')), [Path(document.file.path)])

    def test_accepts_exact_size_limit_and_rejects_one_byte_more(self):
        pdf_at_limit = PDF[:-6].ljust(MAX_DOCUMENT_SIZE - 7, b' ') + b'\n%%EOF\n'
        self.assertEqual(len(pdf_at_limit), MAX_DOCUMENT_SIZE)
        self.upload(content=pdf_at_limit)
        document = Document.objects.get(welder=self.welder, requirement=self.first)
        self.assertEqual(document.file.size, MAX_DOCUMENT_SIZE)
        self.upload(name='too-large.pdf', content=pdf_at_limit + b' ')
        updated = Document.objects.get(pk=document.pk)
        self.assertEqual(updated.file.name, document.file.name)
        self.assertFalse(list(self.media_root.rglob('too-large.pdf')))

    def test_admission_requires_all_requirements_to_be_approved(self):
        dashboard = reverse('dashboard')
        first = self.upload_document(self.first)
        second = self.upload_document(self.second)
        third = self.upload_document(self.third)
        self.review(first)
        self.review(second)
        self.review(third, 'rejected', 'Исправьте документ', client=self._other_department_client())

        response = self.client.get(dashboard)
        self.assertFalse(response.context['is_admitted'])
        self.assertEqual(response.context['approved_documents'], 2)
        self.assertEqual(response.context['total_requirements'], 3)

        third = self.upload_document(self.third)
        self.review(third, client=self._other_department_client())
        response = self.client.get(dashboard)
        self.assertTrue(response.context['is_admitted'])
        self.assertEqual(response.context['approved_documents'], 3)

    def test_edited_decision_revokes_and_restores_admission(self):
        dashboard = reverse('dashboard')
        first = self.upload_document(self.first)
        self.review(first)
        self.review(self.upload_document(self.second))
        self.review(self.upload_document(self.third), client=self._other_department_client())
        self.assertTrue(self.client.get(dashboard).context['is_admitted'])

        first.refresh_from_db()
        self.review(first, 'rejected', 'Требуется повторная проверка')
        response = self.client.get(dashboard)
        self.assertFalse(response.context['is_admitted'])
        self.assertEqual(response.context['approved_documents'], 2)

        first.refresh_from_db()
        self.review(first)
        response = self.client.get(dashboard)
        self.assertTrue(response.context['is_admitted'])
        self.assertEqual(response.context['approved_documents'], 3)

    def _other_department_client(self):
        client = Client()
        client.force_login(self.other_employee)
        return client

    def test_no_requirements_does_not_grant_admission(self):
        Requirement.objects.all().delete()
        response = self.client.get(reverse('dashboard'))
        self.assertFalse(response.context['is_admitted'])
        self.assertEqual(response.context['total_requirements'], 0)

    def test_welders_have_distinct_persistent_random_tokens(self):
        dashboard = reverse('dashboard')
        first = self.client.get(dashboard)
        token = WelderVerification.objects.get(welder=self.welder).token
        self.assertEqual(token.version, 4)
        self.assertEqual(self.client.get(dashboard).context['verification_url'], first.context['verification_url'])
        self.assertContains(first, 'Проверить допуск')
        self.assertTrue(b64decode(first.context['verification_qr']).startswith(b'\x89PNG\r\n\x1a\n'))

        other = Client()
        other.force_login(self.other_welder)
        response = other.get(dashboard)
        self.assertNotEqual(WelderVerification.objects.get(welder=self.other_welder).token, token)
        self.assertNotEqual(response.context['verification_url'], first.context['verification_url'])
        self.assertNotContains(self.reviewer.get(dashboard), 'Проверить допуск')

    def test_qr_uses_the_allowed_lan_host_and_port(self):
        host = '192.168.1.42'
        with self.settings(ALLOWED_HOSTS=[host]):
            response = self.client.get(reverse('dashboard'), HTTP_HOST=f'{host}:8000')
        token = WelderVerification.objects.get(welder=self.welder).token
        expected_url = f'http://{host}:8000' + reverse('verify_admission', args=[token])
        self.assertEqual(response.context['verification_url'], expected_url)

    def test_verification_is_public_and_discloses_only_status_and_check_time(self):
        self.upload(name='private-medical-report.pdf')
        document = Document.objects.get(welder=self.welder, requirement=self.first)
        self.review(document, 'rejected', 'Конфиденциальный комментарий')
        token = WelderVerification.objects.create(welder=self.welder).token
        url = reverse('verify_admission', args=[token])

        anonymous = Client()
        public = anonymous.get(url)
        self.assertContains(public, 'Цифровой допуск')
        self.assertContains(public, 'Не допущен')
        self.assertContains(public, '<time datetime=')
        self.assertIn('no-store', public['Cache-Control'])
        self.assertEqual(public['Referrer-Policy'], 'no-referrer')

        download_url = reverse('download_document', args=[document.pk])
        for response in (public, self.client.get(url)):
            self.assertNotContains(response, 'private-medical-report.pdf')
            self.assertNotContains(response, 'Конфиденциальный комментарий')
            self.assertNotContains(response, self.welder.username)
            self.assertNotContains(response, download_url)
        attempted_preview = download_url + '?preview=1&token=' + str(token)
        self.assertEqual(anonymous.get(attempted_preview).status_code, 302)
        self.assertEqual(anonymous.get(document.file.url).status_code, 404)

    def test_public_status_updates_without_changing_qr_after_decision_edit(self):
        first = self.upload_document(self.first)
        self.review(first)
        self.review(self.upload_document(self.second))
        self.review(self.upload_document(self.third), client=self._other_department_client())
        before = self.client.get(reverse('dashboard'))
        token = WelderVerification.objects.get(welder=self.welder).token
        url = reverse('verify_admission', args=[token])
        anonymous = Client()
        self.assertContains(anonymous.get(url), '>Допущен<')

        first.refresh_from_db()
        self.review(first, 'rejected', 'Требуется повторная проверка')
        self.assertContains(anonymous.get(url), '>Не допущен<')
        after = self.client.get(reverse('dashboard'))
        self.assertEqual(after.context['verification_url'], before.context['verification_url'])
        self.assertEqual(after.context['verification_qr'], before.context['verification_qr'])

    def test_public_status_requires_all_requirements_and_at_least_one(self):
        self.review(self.upload_document(self.first))
        token = WelderVerification.objects.get(welder=self.welder).token
        url = reverse('verify_admission', args=[token])
        anonymous = Client()
        self.assertContains(anonymous.get(url), '>Не допущен<')
        Requirement.objects.all().delete()
        self.assertContains(anonymous.get(url), '>Не допущен<')

    def test_public_verification_returns_404_for_unknown_token_and_user_id(self):
        response = self.client.get(reverse('verify_admission', args=[uuid4()]))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get(f'/verify/{self.welder.pk}/').status_code, 404)

    def test_revoked_welder_role_disables_public_verification(self):
        token = WelderVerification.objects.create(welder=self.welder).token
        self.welder.groups.clear()
        self.assertEqual(Client().get(reverse('verify_admission', args=[token])).status_code, 404)

    def test_superuser_can_open_summary_from_admin_index_and_filter_documents(self):
        own_document = self.upload_document(self.first)
        Document.objects.create(
            welder=self.other_welder, requirement=self.first, file=own_document.file.name,
        )
        admin = Client()
        admin.force_login(self.admin)
        summary_url = reverse('admin_admission_summary')
        self.assertContains(admin.get(reverse('admin:index')), f'href="{summary_url}"')
        response = admin.get(summary_url)
        self.assertContains(response, 'Сводка допусков')

        documents_url = reverse('admin:core_document_changelist')
        self.assertContains(response, f'href="{documents_url}?welder__id__exact={self.welder.pk}"')
        details = admin.get(documents_url, {'welder__id__exact': self.welder.pk})
        self.assertEqual(details.status_code, 200)
        self.assertEqual(list(details.context['cl'].result_list), [own_document])

    def test_admission_summary_is_restricted_to_superusers(self):
        url = reverse('admin_admission_summary')
        login = reverse('admin:login')
        for client in (Client(), self.client, self.reviewer):
            self.assertRedirects(client.get(url), f'{login}?next={url}')

        staff = Client()
        self.employee.is_staff = True
        self.employee.save(update_fields=['is_staff'])
        staff.force_login(self.employee)
        self.assertEqual(staff.get(url).status_code, 403)
        self.assertNotContains(staff.get(reverse('admin:index')), 'Сводка допусков')

    def test_admission_summary_counts_approved_requirements_and_updates_after_review(self):
        first = self.upload_document(self.first)
        self.review(first)
        self.review(self.upload_document(self.second))
        third = self.upload_document(self.third)
        admin = Client()
        admin.force_login(self.admin)
        url = reverse('admin_admission_summary')

        incomplete = admin.get(url)
        rows = {row['welder'].pk: row for row in incomplete.context['rows']}
        self.assertEqual(set(rows), {self.welder.pk, self.other_welder.pk})
        self.assertEqual(rows[self.welder.pk]['approved_documents'], 2)
        self.assertEqual(rows[self.welder.pk]['total_requirements'], 3)
        self.assertFalse(rows[self.welder.pk]['is_admitted'])
        self.assertEqual(rows[self.other_welder.pk]['approved_documents'], 0)
        self.assertEqual(incomplete.context['not_admitted_count'], 2)

        self.review(third, client=self._other_department_client())
        self.assertEqual(admin.get(url).context['admitted_count'], 1)

        first.refresh_from_db()
        self.review(first, 'rejected', 'Повторная проверка')
        updated = admin.get(url)
        self.assertEqual(updated.context['admitted_count'], 0)
        self.assertEqual(updated.context['not_admitted_count'], 2)

    def test_admission_summary_without_requirements_and_with_username_search(self):
        Requirement.objects.all().delete()
        self.other_welder.username = 'ДругойСварщик'
        self.other_welder.save(update_fields=['username'])
        admin = Client()
        admin.force_login(self.admin)
        url = reverse('admin_admission_summary')
        response = admin.get(url, {'q': '  СВАРЩИК  '})
        rows = response.context['rows']
        self.assertEqual([row['welder'] for row in rows], [self.other_welder])
        self.assertEqual(rows[0]['total_requirements'], 0)
        self.assertFalse(rows[0]['is_admitted'])
        self.assertEqual(response.context['not_admitted_count'], 2)
        self.assertContains(response, 'Не допущен')
        self.assertContains(admin.get(url, {'q': 'unknown'}), 'Сварщики с таким именем не найдены')

    def test_admin_status_change_preserves_upload_date_and_protects_approved_file(self):
        document = self.upload_document()
        admin = Client()
        admin.force_login(self.admin)
        url = reverse('admin:core_document_change', args=[document.pk])
        form = {
            'welder': self.welder.pk,
            'requirement': self.first.pk,
            'status': 'approved',
            'reviewer': self.admin.pk,
            'comment': '',
        }
        self.assertEqual(admin.post(url, form).status_code, 302)
        approved = Document.objects.get(pk=document.pk)
        self.assertEqual(approved.status, 'approved')
        self.assertEqual(approved.uploaded_at, document.uploaded_at)

        form['file'] = SimpleUploadedFile('replacement.pdf', PDF)
        self.assertEqual(admin.post(url, form).status_code, 302)
        approved.refresh_from_db()
        self.assertEqual(approved.file.name, document.file.name)
        self.assertEqual(approved.uploaded_at, document.uploaded_at)
