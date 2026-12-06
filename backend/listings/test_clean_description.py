from django.test import SimpleTestCase

from .jobdatalake import clean_description

SAMPLE = (
    "<h1>PNT Engineer</h1><p><strong>Location:</strong> NJ, USA</p><p><br></p>"
    "<p><strong>KEY RESPONSIBILITIES</strong></p><p>? Architect tests &amp; run them.</p>"
    "<p>? Analyze telemetry.</p><ul><li>One</li><li>Two</li></ul><script>alert(1)</script>"
)


class CleanDescriptionTests(SimpleTestCase):
    def test_html_becomes_markdown_without_tags(self):
        out = clean_description(SAMPLE)
        self.assertNotIn("<", out)
        self.assertNotIn("alert(1)", out)
        self.assertIn("# PNT Engineer", out)
        self.assertIn("**Location:** NJ, USA", out)
        self.assertIn("- Architect tests & run them.", out)
        self.assertIn("- One\n- Two", out)
        self.assertNotIn("\n\n\n", out)

    def test_plain_text_and_non_strings(self):
        text = "Just text. 5 < 6 and 7 > 3"
        self.assertEqual(clean_description(text), text)
        self.assertEqual(clean_description(None), "")
