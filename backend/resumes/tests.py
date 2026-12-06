from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from zipfile import ZipFile
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from datetime import timedelta
from django.utils import timezone
from .services import (
    ResumeFeedbackError,
    create_file_data,
    get_resume_feedback,
)
from .models import Resume, ResumeAIUsage


MAX_RESUME_SIZE = 5 * 1024 * 1024


class ResumeUploadTests(TestCase):
    def setUp(self):
        self.media_dir = TemporaryDirectory()
        self.settings_override = override_settings(MEDIA_ROOT=self.media_dir.name)
        self.settings_override.enable()

        self.user = self.create_user("resume-owner")
        self.url = reverse("resumes:upload")

    def tearDown(self):
        self.settings_override.disable()
        self.media_dir.cleanup()
        super().tearDown()

    def create_user(self, username):
        return get_user_model().objects.create_user(
            username=username,
            password="test-password-123",
            first_name="Test",
            last_name="User",
            email=f"{username}@example.com",
        )

    def sign_in(self):
        self.client.force_login(self.user)

    def create_resume(self, owner=None, filename="resume.pdf"):
        """
        Creates a resume that can be reused by feedback tests
        """

        return Resume.objects.create(
            owner=owner or self.user,
            file=SimpleUploadedFile(
                filename,
                b"%PDF-1.4 test file",
                content_type="application/pdf",
            ),
        )

    def post_upload(self, filename, content, content_type, follow=False):
        uploaded_file = SimpleUploadedFile(
            filename,
            content,
            content_type=content_type,
        )
        return self.client.post(self.url, {"file": uploaded_file}, follow=follow)

    def test_upload_page_requires_login(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 401)

    def test_resume_stores_editable_profile_fields(self):
        resume = Resume.objects.create(
            owner=self.user,
            file=SimpleUploadedFile(
                "parsed-resume.pdf",
                b"%PDF-1.4 parsed resume",
                content_type="application/pdf",
            ),
            skills="Python, Django",
            experience="Built a job search project",
            education="Software engineering student",
        )

        self.assertEqual(resume.skills, "Python, Django")
        self.assertEqual(
            resume.experience,
            "Built a job search project",
        )
        self.assertEqual(
            resume.education,
            "Software engineering student",
        )

    @patch("resumes.services.OpenAI")
    def test_user_can_parse_resume_into_editable_fields(
        self,
        openai_class,
    ):
        resume = self.create_resume(
            filename="resume-to-parse.pdf",
        )

        fake_response = MagicMock()
        fake_response.output_text = (
            '{"skills": "Python, Django", '
            '"experience": "Built a job search project", '
            '"education": "Software engineering student"}'
        )
        openai_class.return_value.responses.create.return_value = (
            fake_response
        )

        self.sign_in()

        parse_url = reverse(
            "resumes:parse",
            args=[resume.id],
        )

        response = self.client.post(parse_url)

        resume.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(resume.skills, "Python, Django")
        self.assertEqual(
            resume.experience,
            "Built a job search project",
        )
        self.assertEqual(
            resume.education,
            "Software engineering student",
        )
        self.assertEqual(
            response.json()["skills"],
            "Python, Django",
        )

    def test_user_can_edit_parsed_resume_fields(self):
        resume = self.create_resume(
            filename="editable-resume.pdf",
        )
        resume.skills = "Old skills"
        resume.experience = "Old experience"
        resume.education = "Old education"
        resume.save(
            update_fields=[
                "skills",
                "experience",
                "education",
            ]
        )

        self.sign_in()

        fields_url = reverse(
            "resumes:update_fields",
            args=[resume.id],
        )

        response = self.client.post(
            fields_url,
            {
                "skills": "Python, Django, Git",
                "experience": "Built and tested Pathfinder",
                "education": "Software engineering student",
            },
        )

        resume.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            resume.skills,
            "Python, Django, Git",
        )
        self.assertEqual(
            resume.experience,
            "Built and tested Pathfinder",
        )
        self.assertEqual(
            resume.education,
            "Software engineering student",
        )

    @patch("resumes.api.parse_resume_fields")
    def test_user_cannot_parse_or_edit_another_users_resume(
        self,
        parse_function,
    ):
        other_user = self.create_user("parse-other-user")
        other_resume = self.create_resume(
            owner=other_user,
            filename="private-resume.pdf",
        )

        self.sign_in()

        parse_url = reverse(
            "resumes:parse",
            args=[other_resume.id],
        )
        fields_url = reverse(
            "resumes:update_fields",
            args=[other_resume.id],
        )

        parse_response = self.client.post(parse_url)
        fields_response = self.client.post(
            fields_url,
            {
                "skills": "Changed skills",
                "experience": "Changed experience",
                "education": "Changed education",
            },
        )

        other_resume.refresh_from_db()

        self.assertEqual(parse_response.status_code, 404)
        self.assertEqual(fields_response.status_code, 404)
        self.assertEqual(other_resume.skills, "")
        self.assertEqual(other_resume.experience, "")
        self.assertEqual(other_resume.education, "")
        parse_function.assert_not_called()

    def test_pdf_upload_sets_the_logged_in_user_as_owner(self):
        self.sign_in()

        response = self.post_upload(
            "resume.pdf",
            b"%PDF-1.4 test file",
            "application/pdf",
        )

        resume = Resume.objects.get()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(resume.owner, self.user)
        self.assertTrue(response.json()["name"].startswith("resume"))
        listed = self.client.get(self.url).json()["results"]
        self.assertEqual([r["id"] for r in listed], [resume.id])

    @override_settings(RESUME_MAX_FILES=1)
    def test_user_cannot_upload_above_resume_limit(self):
        self.sign_in()

        first_response = self.post_upload(
            "first-resume.pdf",
            b"%PDF-1.4 first resume",
            "application/pdf",
        )
        second_response = self.post_upload(
            "second-resume.pdf",
            b"%PDF-1.4 second resume",
            "application/pdf",
        )

        self.assertEqual(first_response.status_code, 201)
        self.assertEqual(second_response.status_code, 409)
        self.assertEqual(Resume.objects.filter(owner=self.user).count(), 1)

    @override_settings(RESUME_MAX_FILES=1)
    def test_resume_limit_is_per_account(self):
        other_user = self.create_user("other-upload-owner")
        self.create_resume(owner=other_user)
        self.sign_in()

        response = self.post_upload(
            "my-resume.pdf",
            b"%PDF-1.4 my resume",
            "application/pdf",
        )

        self.assertEqual(response.status_code, 201)

    @override_settings(RESUME_MAX_FILES=1)
    def test_user_can_replace_and_delete_at_resume_limit(self):
        resume = self.create_resume()
        self.sign_in()

        replace_url = reverse("resumes:replace", args=[resume.id])
        replacement = SimpleUploadedFile(
            "replacement.pdf",
            b"%PDF-1.4 replacement resume",
            content_type="application/pdf",
        )
        replace_response = self.client.post(replace_url, {"file": replacement})
        self.assertEqual(replace_response.status_code, 200)

        delete_url = reverse("resumes:delete", args=[resume.id])
        delete_response = self.client.delete(delete_url)
        self.assertEqual(delete_response.status_code, 204)

        upload_response = self.post_upload(
            "new-resume.pdf",
            b"%PDF-1.4 new resume",
            "application/pdf",
        )
        self.assertEqual(upload_response.status_code, 201)

    def test_first_uploaded_resume_becomes_default(self):
        self.sign_in()

        response = self.post_upload(
            "first-resume.pdf",
            b"%PDF-1.4 first resume",
            "application/pdf",
        )

        resume = Resume.objects.get()

        self.assertEqual(response.status_code, 201)
        self.assertTrue(resume.is_default)
        self.assertTrue(response.json()["is_default"])

    def test_additional_resume_does_not_replace_default(self):
        self.sign_in()

        self.post_upload(
            "first-resume.pdf",
            b"%PDF-1.4 first resume",
            "application/pdf",
        )

        response = self.post_upload(
            "second-resume.pdf",
            b"%PDF-1.4 second resume",
            "application/pdf",
        )

        first_resume, second_resume = Resume.objects.order_by("id")

        self.assertTrue(first_resume.is_default)
        self.assertFalse(second_resume.is_default)
        self.assertFalse(response.json()["is_default"])

    def test_user_can_set_another_resume_as_default(self):
        first_resume = self.create_resume(
            filename="first-resume.pdf",
        )
        first_resume.is_default = True
        first_resume.save(update_fields=["is_default"])

        second_resume = self.create_resume(
            filename="second-resume.pdf",
        )

        self.sign_in()

        set_default_url = reverse(
            "resumes:set_default",
            args=[second_resume.id],
        )

        response = self.client.post(set_default_url)

        first_resume.refresh_from_db()
        second_resume.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertFalse(first_resume.is_default)
        self.assertTrue(second_resume.is_default)
        self.assertTrue(response.json()["is_default"])

    def test_user_cannot_set_another_users_resume_as_default(self):
        other_user = self.create_user("default-other-user")
        other_resume = self.create_resume(
            owner=other_user,
            filename="other-resume.pdf",
        )
        other_resume.is_default = True
        other_resume.save(update_fields=["is_default"])

        self.sign_in()

        set_default_url = reverse(
            "resumes:set_default",
            args=[other_resume.id],
        )

        response = self.client.post(set_default_url)

        other_resume.refresh_from_db()

        self.assertEqual(response.status_code, 404)
        self.assertTrue(other_resume.is_default)

    def test_setting_default_requires_login(self):
        resume = self.create_resume()
        set_default_url = reverse(
            "resumes:set_default",
            args=[resume.id],
        )

        response = self.client.post(set_default_url)

        resume.refresh_from_db()

        self.assertEqual(response.status_code, 401)
        self.assertFalse(resume.is_default)

    def test_upload_checks_word_file_formats(self):
        self.sign_in()

        word_archive = BytesIO()
        with ZipFile(word_archive, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types />")
            archive.writestr("word/document.xml", "<document />")

        other_archive = BytesIO()
        with ZipFile(other_archive, "w") as archive:
            archive.writestr("notes.txt", "Plain text")

        docx_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        legacy_header = bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1")

        cases = [
            ("resume.docx", word_archive.getvalue(), docx_type, 201),
            ("notes.docx", other_archive.getvalue(), docx_type, 400),
            ("resume.doc", legacy_header + b"test data", "application/msword", 201),
            ("notes.doc", b"Plain text", "application/msword", 400),
        ]

        for filename, contents, content_type, expected_status in cases:
            with self.subTest(filename=filename):
                response = self.post_upload(filename, contents, content_type)
                self.assertEqual(response.status_code, expected_status)

    def test_replacement_rejects_unexpected_file_format(self):
        resume = self.create_resume()
        original_name = resume.file.name
        self.sign_in()

        replace_url = reverse("resumes:replace", args=[resume.id])
        replacement = SimpleUploadedFile(
            "replacement.pdf",
            b"This is plain text",
            content_type="application/pdf",
        )

        response = self.client.post(replace_url, {"file": replacement})

        self.assertEqual(response.status_code, 400)
        resume.refresh_from_db()
        self.assertEqual(resume.file.name, original_name)
        self.assertTrue(resume.file.storage.exists(original_name))

    def test_upload_rejects_text_named_as_pdf(self):
        self.sign_in()

        response = self.post_upload(
            "resume.pdf",
            b"This is plain text",
            "application/pdf",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("file", response.json()["errors"])
        self.assertFalse(Resume.objects.filter(owner=self.user).exists())

    def test_invalid_uploads_are_rejected_and_not_saved(self):
        self.sign_in()

        invalid_uploads = (
            ("not-a-resume.txt", b"This should be rejected", "text/plain"),
            (
                "large-resume.pdf",
                b"x" * (MAX_RESUME_SIZE + 1),
                "application/pdf",
            ),
        )

        for filename, content, content_type in invalid_uploads:
            with self.subTest(filename=filename):
                response = self.post_upload(filename, content, content_type)

                self.assertEqual(response.status_code, 400)
                self.assertIn("file", response.json()["errors"])
                self.assertFalse(Resume.objects.exists())

    def test_user_cannot_see_another_users_resume(self):
        other_user = self.create_user("other-user")

        Resume.objects.create(
            owner=other_user,
            file=SimpleUploadedFile(
                "private-resume.pdf",
                b"%PDF-1.4 private file",
                content_type="application/pdf",
            ),
        )

        self.sign_in()

        response = self.client.get(self.url)

        self.assertEqual(
            response.json()["results"],
            [],
        )

    def test_user_can_download_their_resume(self):
        resume = self.create_resume()
        self.sign_in()

        download_url = reverse(
            "resumes:download",
            args=[resume.id],
        )

        listed_resume = self.client.get(self.url).json()["results"][0]
        self.assertEqual(listed_resume["url"], download_url)

        response = self.client.get(listed_resume["url"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            b"".join(response.streaming_content),
            b"%PDF-1.4 test file",
        )
        self.assertIn("attachment;", response["Content-Disposition"])

    def test_download_requires_login(self):
        resume = self.create_resume()
        download_url = reverse(
            "resumes:download",
            args=[resume.id],
        )

        response = self.client.get(download_url)

        self.assertEqual(response.status_code, 401)

    def test_user_cannot_download_another_users_resume(self):
        other_user = self.create_user("other-download-owner")
        resume = self.create_resume(owner=other_user)
        self.sign_in()
        download_url = reverse(
            "resumes:download",
            args=[resume.id],
        )

        response = self.client.get(download_url)

        self.assertEqual(response.status_code, 404)

    def test_user_can_delete_their_resume(self):
        resume = self.create_resume()

        stored_file_name = resume.file.name
        storage = resume.file.storage
        delete_url = reverse(
            "resumes:delete",
            args=[resume.id],
        )

        self.sign_in()

        self.assertTrue(
            storage.exists(stored_file_name)
        )

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(delete_url)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(
            Resume.objects.filter(id=resume.id).exists()
        )
        self.assertFalse(
            storage.exists(stored_file_name)
        )

    def test_delete_waits_for_database_commit_before_deleting_file(self):
        resume = self.create_resume()

        stored_file_name = resume.file.name
        storage = resume.file.storage
        delete_url = reverse(
            "resumes:delete",
            args=[resume.id],
        )

        self.sign_in()

        with patch.object(storage, "delete") as delete_file:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                response = self.client.delete(delete_url)

                self.assertEqual(response.status_code, 204)
                self.assertFalse(delete_file.called)

            self.assertEqual(len(callbacks), 1)

            callbacks[0]()

            delete_file.assert_called_once_with(stored_file_name)

    def test_deleting_default_resume_promotes_another_resume(self):
        default_resume = self.create_resume(
            filename="default-resume.pdf",
        )
        default_resume.is_default = True
        default_resume.save(update_fields=["is_default"])

        remaining_resume = self.create_resume(
            filename="remaining-resume.pdf",
        )

        delete_url = reverse(
            "resumes:delete",
            args=[default_resume.id],
        )

        self.sign_in()

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(delete_url)

        remaining_resume.refresh_from_db()

        self.assertEqual(response.status_code, 204)
        self.assertTrue(remaining_resume.is_default)

    def test_user_cannot_delete_another_users_resume(self):
        other_user = self.create_user("other-user")
        resume = self.create_resume(
            owner=other_user,
            filename="private-resume.pdf",
        )

        stored_file_name = resume.file.name
        storage = resume.file.storage
        delete_url = reverse(
            "resumes:delete",
            args=[resume.id],
        )

        self.sign_in()

        response = self.client.delete(delete_url)

        self.assertEqual(response.status_code, 404)
        self.assertTrue(
            Resume.objects.filter(id=resume.id).exists()
        )
        self.assertTrue(
            storage.exists(stored_file_name)
        )

    def test_delete_requires_login(self):
        resume = self.create_resume()

        stored_file_name = resume.file.name
        storage = resume.file.storage
        delete_url = reverse(
            "resumes:delete",
            args=[resume.id],
        )

        response = self.client.delete(delete_url)

        self.assertEqual(response.status_code, 401)
        self.assertTrue(
            Resume.objects.filter(id=resume.id).exists()
        )
        self.assertTrue(
            storage.exists(stored_file_name)
        )

    def test_user_can_replace_their_resume(self):
        resume = self.create_resume()

        old_file_name = resume.file.name
        storage = resume.file.storage
        replace_url = reverse(
            "resumes:replace",
            args=[resume.id],
        )

        replacement_file = SimpleUploadedFile(
            "updated-resume.pdf",
            b"%PDF-1.4 updated resume",
            content_type="application/pdf",
        )

        self.sign_in()

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                replace_url,
                {"file": replacement_file},
            )

        resume.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(resume.owner, self.user)
        self.assertIn(
            "updated-resume",
            resume.file.name,
        )
        self.assertFalse(
            storage.exists(old_file_name)
        )
        self.assertTrue(
            storage.exists(resume.file.name)
        )

    def test_replace_waits_for_database_commit_before_deleting_old_file(self):
        resume = self.create_resume()

        old_file_name = resume.file.name
        storage = resume.file.storage
        replace_url = reverse(
            "resumes:replace",
            args=[resume.id],
        )

        replacement_file = SimpleUploadedFile(
            "updated-resume.pdf",
            b"%PDF-1.4 updated resume",
            content_type="application/pdf",
        )

        self.sign_in()

        with patch.object(storage, "delete") as delete_file:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                response = self.client.post(
                    replace_url,
                    {"file": replacement_file},
                )

                self.assertEqual(response.status_code, 200)
                self.assertFalse(delete_file.called)

            self.assertEqual(len(callbacks), 1)

            callbacks[0]()

            delete_file.assert_called_once_with(old_file_name)

    def test_replacement_requires_a_file(self):
        resume = self.create_resume()

        old_file_name = resume.file.name
        storage = resume.file.storage
        replace_url = reverse(
            "resumes:replace",
            args=[resume.id],
        )

        self.sign_in()

        response = self.client.post(replace_url)

        resume.refresh_from_db()

        self.assertEqual(response.status_code, 400)
        self.assertIn(
            "file",
            response.json()["errors"],
        )
        self.assertEqual(
            resume.file.name,
            old_file_name,
        )
        self.assertTrue(
            storage.exists(old_file_name)
        )

    def test_invalid_replacement_keeps_original_resume(self):
        resume = self.create_resume()

        old_file_name = resume.file.name
        storage = resume.file.storage
        replace_url = reverse(
            "resumes:replace",
            args=[resume.id],
        )

        invalid_file = SimpleUploadedFile(
            "not-a-resume.txt",
            b"This file should be rejected",
            content_type="text/plain",
        )

        self.sign_in()

        response = self.client.post(
            replace_url,
            {"file": invalid_file},
        )

        resume.refresh_from_db()

        self.assertEqual(response.status_code, 400)
        self.assertIn(
            "file",
            response.json()["errors"],
        )
        self.assertEqual(
            resume.file.name,
            old_file_name,
        )
        self.assertTrue(
            storage.exists(old_file_name)
        )

    def test_oversized_replacement_keeps_original_resume(self):
        resume = self.create_resume()

        old_file_name = resume.file.name
        storage = resume.file.storage
        replace_url = reverse(
            "resumes:replace",
            args=[resume.id],
        )

        oversized_file = SimpleUploadedFile(
            "large-resume.pdf",
            b"x" * (MAX_RESUME_SIZE + 1),
            content_type="application/pdf",
        )

        self.sign_in()

        response = self.client.post(
            replace_url,
            {"file": oversized_file},
        )

        resume.refresh_from_db()

        self.assertEqual(response.status_code, 400)
        self.assertIn(
            "file",
            response.json()["errors"],
        )
        self.assertEqual(
            resume.file.name,
            old_file_name,
        )
        self.assertTrue(
            storage.exists(old_file_name)
        )

    def test_user_cannot_replace_another_users_resume(self):
        other_user = self.create_user("replace-other-user")
        resume = self.create_resume(
            owner=other_user,
            filename="other-users-resume.pdf",
        )

        old_file_name = resume.file.name
        storage = resume.file.storage
        replace_url = reverse(
            "resumes:replace",
            args=[resume.id],
        )

        replacement_file = SimpleUploadedFile(
            "attempted-replacement.pdf",
            b"%PDF-1.4 replacement attempt",
            content_type="application/pdf",
        )

        self.sign_in()

        response = self.client.post(
            replace_url,
            {"file": replacement_file},
        )

        resume.refresh_from_db()

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            resume.file.name,
            old_file_name,
        )
        self.assertTrue(
            storage.exists(old_file_name)
        )

    def test_replace_requires_login(self):
        resume = self.create_resume()

        old_file_name = resume.file.name
        storage = resume.file.storage
        replace_url = reverse(
            "resumes:replace",
            args=[resume.id],
        )

        replacement_file = SimpleUploadedFile(
            "updated-resume.pdf",
            b"%PDF-1.4 updated resume",
            content_type="application/pdf",
        )

        response = self.client.post(
            replace_url,
            {"file": replacement_file},
        )

        resume.refresh_from_db()

        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            resume.file.name,
            old_file_name,
        )
        self.assertTrue(
            storage.exists(old_file_name)
        )

    def test_feedback_requires_login(self):
        resume = self.create_resume()
        feedback_url = reverse(
            "resumes:feedback",
            args=[resume.id],
        )

        response = self.client.post(feedback_url)

        self.assertEqual(response.status_code, 401)

    @override_settings(RESUME_AI_DAILY_LIMIT=1)
    @patch("resumes.api.parse_resume_fields")
    @patch("resumes.api.get_resume_feedback", return_value="Add more detail")
    def test_feedback_and_parsing_share_daily_limit(
        self,
        feedback_function,
        parse_function,
    ):
        resume = self.create_resume()
        self.sign_in()

        feedback_url = reverse("resumes:feedback", args=[resume.id])
        parse_url = reverse("resumes:parse", args=[resume.id])

        parse_function.return_value = {
            "skills": "",
            "experience": "",
            "education": "",
        }

        feedback_response = self.client.post(feedback_url)
        parse_response = self.client.post(parse_url)

        self.assertEqual(feedback_response.status_code, 200)
        self.assertEqual(parse_response.status_code, 429)
        feedback_function.assert_called_once_with(resume)
        parse_function.assert_not_called()

    @override_settings(RESUME_AI_DAILY_LIMIT=1)
    @patch("resumes.api.get_resume_feedback", return_value="Add more detail")
    def test_daily_limit_is_per_account(self, feedback_function):
        resume = self.create_resume()
        second_resume = self.create_resume(filename="second-resume.pdf")
        self.sign_in()

        feedback_url = reverse("resumes:feedback", args=[resume.id])
        second_url = reverse("resumes:feedback", args=[second_resume.id])

        self.assertEqual(self.client.post(feedback_url).status_code, 200)
        self.assertEqual(self.client.post(second_url).status_code, 429)
        feedback_function.assert_called_once_with(resume)

        other_user = self.create_user("other-ai-user")
        other_resume = self.create_resume(owner=other_user)
        self.client.force_login(other_user)

        other_url = reverse("resumes:feedback", args=[other_resume.id])
        self.assertEqual(self.client.post(other_url).status_code, 200)

    @override_settings(RESUME_AI_DAILY_LIMIT=1)
    @patch("resumes.api.get_resume_feedback", return_value="Add more detail")
    def test_daily_limit_resets_next_day(self, feedback_function):
        yesterday = timezone.now().date() - timedelta(days=1)
        ResumeAIUsage.objects.create(
            owner=self.user,
            day=yesterday,
            requests_used=1,
        )
        resume = self.create_resume()
        self.sign_in()

        feedback_url = reverse("resumes:feedback", args=[resume.id])
        response = self.client.post(feedback_url)

        self.assertEqual(response.status_code, 200)
        feedback_function.assert_called_once_with(resume)

    @patch("resumes.api.get_resume_feedback")
    def test_user_receives_feedback_for_their_resume(
        self,
        feedback_function,
    ):
        resume = self.create_resume()
        feedback_url = reverse(
            "resumes:feedback",
            args=[resume.id],
        )
        feedback_function.return_value = (
            "- Add numbers to show your results"
        )
        self.sign_in()

        response = self.client.post(feedback_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["suggestions"],
            ["- Add numbers to show your results"],
        )
        feedback_function.assert_called_once_with(resume)

    @patch("resumes.api.get_resume_feedback")
    def test_user_cannot_request_feedback_for_another_resume(
        self,
        feedback_function,
    ):
        other_user = self.create_user("other-user")
        other_resume = self.create_resume(
            owner=other_user,
            filename="private-resume.pdf",
        )
        feedback_url = reverse(
            "resumes:feedback",
            args=[other_resume.id],
        )
        self.sign_in()

        response = self.client.post(feedback_url)

        self.assertEqual(response.status_code, 404)
        feedback_function.assert_not_called()

    @patch("resumes.api.get_resume_feedback")
    def test_ai_error_returns_503_json(
        self,
        feedback_function,
    ):
        resume = self.create_resume()
        feedback_url = reverse(
            "resumes:feedback",
            args=[resume.id],
        )
        feedback_function.side_effect = ResumeFeedbackError(
            "AI provider failed"
        )
        self.sign_in()

        response = self.client.post(feedback_url)

        self.assertEqual(response.status_code, 503)
        self.assertIn(
            "AI feedback is unavailable right now",
            response.json()["detail"],
        )

    @patch("resumes.api.get_resume_feedback")
    def test_feedback_rejects_get_requests(
        self,
        feedback_function,
    ):
        resume = self.create_resume()
        feedback_url = reverse(
            "resumes:feedback",
            args=[resume.id],
        )
        self.sign_in()

        response = self.client.get(feedback_url)

        self.assertEqual(response.status_code, 405)
        feedback_function.assert_not_called()

    def test_list_includes_own_resume_fields(self):
        resume = self.create_resume()
        self.sign_in()

        item = self.client.get(self.url).json()["results"][0]

        self.assertEqual(item["id"], resume.id)
        self.assertIn("url", item)
        self.assertIn("uploaded_at", item)

    def test_resume_file_is_prepared_for_openai(self):
        resume = self.create_resume()

        file_data = create_file_data(resume)

        self.assertTrue(
            file_data.startswith(
                "data:application/pdf;base64,"
            )
        )

    @patch("resumes.services.OpenAI")
    def test_service_returns_openai_feedback(
        self,
        openai_class,
    ):
        resume = self.create_resume()
        fake_response = MagicMock()
        fake_response.output_text = (
            "- Make your experience more specific"
        )
        openai_class.return_value.responses.create.return_value = (
            fake_response
        )

        feedback = get_resume_feedback(resume)

        self.assertEqual(
            feedback,
            "- Make your experience more specific",
        )
        openai_class.return_value.responses.create.assert_called_once()

    @patch("resumes.services.OpenAI")
    def test_service_rejects_empty_feedback(
        self,
        openai_class,
    ):
        resume = self.create_resume()
        fake_response = MagicMock()
        fake_response.output_text = "   "
        openai_class.return_value.responses.create.return_value = (
            fake_response
        )

        with self.assertRaises(ResumeFeedbackError):
            get_resume_feedback(resume)

    @patch("resumes.services.OpenAI")
    def test_service_handles_openai_errors(
        self,
        openai_class,
    ):
        resume = self.create_resume()
        openai_class.return_value.responses.create.side_effect = (
            RuntimeError("Provider failed")
        )

        with self.assertRaises(ResumeFeedbackError):
            get_resume_feedback(resume)


class ResumeRaceTests(TestCase):
    """Another request changes the resume between this view's lookup and its write."""

    def setUp(self):
        self.media_dir = TemporaryDirectory()
        self.settings_override = override_settings(MEDIA_ROOT=self.media_dir.name)
        self.settings_override.enable()
        self.addCleanup(self.media_dir.cleanup)
        self.addCleanup(self.settings_override.disable)
        self.user = get_user_model().objects.create_user(
            username="racer", password="test-password-123", first_name="T", last_name="U", email="racer@example.com")

    def sign_in(self):
        self.client.force_login(self.user)

    create_resume = ResumeUploadTests.create_resume

    def test_field_edit_keeps_default_set_by_a_concurrent_request(self):
        resume = self.create_resume()
        self.sign_in()
        from .forms import ResumeFieldsForm
        real = ResumeFieldsForm.is_valid

        def valid_after_other_request(form):
            Resume.objects.filter(pk=resume.pk).update(is_default=True)
            return real(form)

        with patch.object(ResumeFieldsForm, "is_valid", valid_after_other_request):
            response = self.client.post(reverse("resumes:update_fields", args=[resume.id]), {"skills": "Go", "experience": "", "education": ""})
        self.assertEqual(response.status_code, 200)
        resume.refresh_from_db()
        self.assertEqual((resume.skills, resume.is_default), ("Go", True))

    def test_field_edit_does_not_resurrect_a_deleted_resume(self):
        resume = self.create_resume()
        self.sign_in()
        from .forms import ResumeFieldsForm
        real = ResumeFieldsForm.is_valid

        def valid_after_delete(form):
            Resume.objects.filter(pk=resume.pk).delete()
            return real(form)

        with patch.object(ResumeFieldsForm, "is_valid", valid_after_delete):
            response = self.client.post(reverse("resumes:update_fields", args=[resume.id]), {"skills": "Go", "experience": "", "education": ""})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Resume.objects.exists())


class SetDefaultRaceTests(TestCase):
    def test_set_default_of_a_resume_deleted_meanwhile_keeps_the_old_default(self):
        with TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            user = get_user_model().objects.create_user(
                username="racer", password="pw", first_name="R", last_name="C", email="racer@example.com")

            def pdf(name):
                return SimpleUploadedFile(name, b"%PDF-1.4 x", content_type="application/pdf")

            old = Resume.objects.create(owner=user, file=pdf("old.pdf"), is_default=True)
            gone = Resume.objects.create(owner=user, file=pdf("gone.pdf"))
            self.client.force_login(user)

            def delete_it(owner):  # the other tab's delete lands just before our lock
                Resume.objects.filter(pk=gone.pk).delete()

            with patch("resumes.api._lock_owner", side_effect=delete_it):
                response = self.client.post(reverse("resumes:set_default", args=[gone.id]))
            self.assertEqual(response.status_code, 404)
            old.refresh_from_db()
            self.assertTrue(old.is_default)  # the old code cleared it, then committed the 404
