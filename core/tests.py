from base64 import b64decode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.crypto import constant_time_compare

from .models import Department, Document, Requirement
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

    def _other_department_client(self):
        client = Client()
        client.force_login(self.other_employee)
        return client

    def test_no_requirements_does_not_grant_admission(self):
        Requirement.objects.all().delete()
        response = self.client.get(reverse('dashboard'))
        self.assertFalse(response.context['is_admitted'])
        self.assertEqual(response.context['total_requirements'], 0)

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
