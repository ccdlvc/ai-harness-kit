import unittest

from slugs import slug


class SlugTest(unittest.TestCase):
    def test_words(self):  # AC-1
        self.assertEqual(slug("Hello World"), "hello-world")

    def test_spaces(self):  # AC-2
        self.assertEqual(slug(" Two  words "), "two-words")
