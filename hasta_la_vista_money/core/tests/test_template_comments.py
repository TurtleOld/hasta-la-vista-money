import re
from pathlib import Path

from django.test import SimpleTestCase

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE_COMMENT = re.compile(r'\{#|#\}|\{%\s*(?:end)?comment\b')


class NoTemplateCommentsTest(SimpleTestCase):
    def test_html_templates_have_no_template_comments(self) -> None:
        offenders = sorted(
            f'{path.relative_to(PROJECT_ROOT)}:{number}'
            for root in ('hasta_la_vista_money', 'theme')
            for path in (PROJECT_ROOT / root).rglob('*.html')
            for number, line in enumerate(
                path.read_text(encoding='utf-8').splitlines(),
                start=1,
            )
            if TEMPLATE_COMMENT.search(line)
        )
        self.assertEqual(offenders, [])


class TemplateCommentPatternTest(SimpleTestCase):
    def test_pattern_matches_all_comment_forms(self) -> None:
        for sample in ('{# note #}', '{% comment %}', '{% endcomment %}'):
            with self.subTest(sample=sample):
                self.assertRegex(sample, TEMPLATE_COMMENT)
