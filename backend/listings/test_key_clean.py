from django.test import SimpleTestCase

from pathfinder.settings.base import clean_jobdatalake_key

KEY = "jdl_" + "a1B2c3D4" * 6  # 52 characters, like a real key


class CleanJobDataLakeKeyTests(SimpleTestCase):
    """The prod secret once held the key pasted twice (104 characters); JobDataLake then treated every
    call as anonymous and returned jobs with no IDs, so nothing imported."""

    def test_a_good_key_is_unchanged(self):
        self.assertEqual(clean_jobdatalake_key(KEY), KEY)

    def test_key_pasted_twice_becomes_one_copy(self):
        self.assertEqual(clean_jobdatalake_key(KEY * 2), KEY)

    def test_key_pasted_three_times_becomes_one_copy(self):
        self.assertEqual(clean_jobdatalake_key(KEY * 3), KEY)

    def test_whitespace_and_quotes_are_stripped(self):
        self.assertEqual(clean_jobdatalake_key(f'  "{KEY}"\n'), KEY)
        self.assertEqual(clean_jobdatalake_key(f"'{KEY}'"), KEY)

    def test_name_equals_value_paste_keeps_just_the_key(self):
        self.assertEqual(clean_jobdatalake_key(f"JOBDATALAKE_API_KEY={KEY}"), KEY)

    def test_a_key_that_merely_repeats_inside_itself_is_left_alone(self):
        odd = "jdl_" + "ab" * 10 + "jdl_" + "cd" * 3  # contains jdl_ twice but is not a repeated copy
        self.assertEqual(clean_jobdatalake_key(odd), odd)

    def test_empty_and_none(self):
        self.assertEqual(clean_jobdatalake_key(""), "")
        self.assertEqual(clean_jobdatalake_key(None), "")

    def test_unresolved_key_vault_reference_is_left_for_the_existing_guard(self):
        ref = "@Microsoft.KeyVault(VaultName=v;SecretName=JOBDATALAKE-API-KEY)"
        self.assertEqual(clean_jobdatalake_key(ref), ref)

    def test_key_without_the_prefix_is_only_trimmed(self):
        self.assertEqual(clean_jobdatalake_key("  some-other-format-key  "), "some-other-format-key")
