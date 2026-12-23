import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ID_USE = re.compile(r"""(?:\bbyId|getElementById)\(\s*(['"])([^'"]+)\1\s*\)""")
ID_DEF = re.compile(r"""\bid\s*=\s*(['"])([^'"]+)\1""")
SCRIPT = re.compile(r"""<script\b([^>]*)>""", re.I)
SRC = re.compile(r"""\bsrc\s*=\s*(['"])([^'"]+)\1""")


def pages():
    return sorted(path for path in ROOT.glob('*.html') if '<html' in path.read_text(encoding='utf-8').lower())


def page_html(path):
    html = path.read_text(encoding='utf-8')
    for name in ('video-frame-dialog', 'actor-generation-dialog'):
        marker = f'<!-- {name} -->'
        if marker in html:
            html = html.replace(marker, (ROOT / f'{name}.html').read_text(encoding='utf-8'))
    return html


def scripts(html):
    found = []
    for attrs in SCRIPT.findall(html):
        match = SRC.search(attrs)
        if match:
            found.append(match.group(2))
    return found


class FrontendAssetTests(unittest.TestCase):
    def test_every_script_is_strict(self):
        missing = [path.name for path in sorted(ROOT.glob('*.js'))
                   if not path.read_text(encoding='utf-8').lstrip().startswith("'use strict'")]
        self.assertEqual(missing, [])

    def test_pages_load_ui_first_and_resolve_ids(self):
        for path in pages():
            html = page_html(path)
            loaded = scripts(html)
            self.assertTrue(loaded, f'{path.name} loads no scripts')
            self.assertEqual(loaded[0], '/ui.js', f'{path.name} must load ui.js before other scripts')
            defined = {value for _, value in ID_DEF.findall(html)}
            for src in loaded:
                script = ROOT / src.lstrip('/')
                self.assertTrue(script.is_file(), f'{path.name} loads missing {src}')
                used = {value for _, value in ID_USE.findall(script.read_text(encoding='utf-8'))}
                missing = sorted(used - defined)
                self.assertEqual(missing, [], f'{path.name} script {src} uses missing ids {missing}')
