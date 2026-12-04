# Path helps us read the file extension, such as ".pdf"
from pathlib import Path
from zipfile import BadZipFile, ZipFile

# Django form tools build and validate HTML forms
from django import forms

# ValidationError lets us show a clear message when a file is not allowed
from django.core.exceptions import ValidationError

# Import the database model this form will create
from .models import Resume


class ResumeUploadForm(forms.ModelForm):
    """
    Handles validation for a resume upload.

    This form only validates the file the user chooses.
    The view will assign the resume to the logged in user.
    """

    # Keep the first version simple and safe
    ALLOWED_EXTENSIONS = {".pdf", ".doc", ".docx"}

    # Limits uploads to 5 MB
    MAX_FILE_SIZE = 5 * 1024 * 1024

    class Meta:
        # This form creates a Resume database record
        model = Resume

        # The user chooses only the file
        # Set the owner in the view so users cannot claim another user's resume
        fields = ("file",)

        # The browser will suggest these file types in its file picker
        widgets = {
            "file": forms.ClearableFileInput(
                attrs={"accept": ".pdf,.doc,.docx"}
            )
        }

    def clean_file(self):
        """
        Rejects unsupported or overly large files before saving them.
        """
        uploaded_file = self.cleaned_data["file"]

        # Get the extension from the uploaded filename
        extension = Path(uploaded_file.name).suffix.lower()

        if extension not in self.ALLOWED_EXTENSIONS:
            raise ValidationError(
                "Please upload a PDF, DOC, or DOCX resume file."
            )

        if uploaded_file.size > self.MAX_FILE_SIZE:
            raise ValidationError(
                "Please upload a file smaller than 5 MB."
            )

        if not self.has_expected_format(uploaded_file, extension):
            raise ValidationError(
                "The file contents do not match its extension. "
                "Please upload a PDF, DOC, or DOCX resume."
            )

        # Returning the file means it passed validation
        return uploaded_file

    def has_expected_format(self, uploaded_file, extension):
        try:
            if extension == ".docx":
                with ZipFile(uploaded_file) as archive:
                    names = archive.namelist()
                    return (
                        "[Content_Types].xml" in names
                        and "word/document.xml" in names
                    )

            header = uploaded_file.read(8)

            if extension == ".pdf":
                return header.startswith(b"%PDF-")

            if extension == ".doc":
                return header == bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1")

            return False
        except (BadZipFile, OSError, UnicodeError):
            return False
        finally:
            uploaded_file.seek(0)


class ResumeFieldsForm(forms.ModelForm):
    class Meta:
        model = Resume
        fields = (
            "skills",
            "experience",
            "education",
        )
