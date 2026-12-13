import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from person_package import REFERENCE_VIEWS, PackageError, export_person, import_person, reference_package_paths

ROOT = Path(__file__).resolve().parents[1]
FRONT = 'stills/z-front.png'
PROFILE = 'stills/a-profile.jpg'


class PersonPackageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / 'incoming'
        self.library = self.root / 'library'
        self.destination = self.root / 'outgoing'
        self.manifest = {
            'schema_version': 1, 'id': 'person-mara', 'name': 'Mára',
            'description': '映画', 'canonical_still': PROFILE, 'stills': [FRONT, PROFILE],
        }
        (self.source / 'stills').mkdir(parents=True)
        (self.source / FRONT).write_bytes(b'front\x00')
        (self.source / PROFILE).write_bytes(b'profile\xff')
        self.write_manifest()

    def write_manifest(self, **changes):
        (self.source / 'person.json').write_text(
            json.dumps(self.manifest | changes, ensure_ascii=False), encoding='utf-8',
        )

    def snapshot(self, folder):
        return {
            path.relative_to(folder).as_posix(): path.read_bytes()
            for path in folder.rglob('*') if path.is_file()
        }

    def assert_package(self, folder):
        files = self.snapshot(folder)
        self.assertEqual(json.loads(files.pop('person.json')), self.manifest)
        self.assertEqual(files, {FRONT: b'front\x00', PROFILE: b'profile\xff'})

    def assert_rejected_import(self):
        with self.assertRaises(PackageError):
            import_person(self.source, self.library)
        self.assertFalse(self.library.exists() and any(self.library.iterdir()))

    def test_round_trip_preserves_order_canonical_and_bytes(self):
        stored = import_person(self.source, self.library)
        self.assertEqual(stored, self.library / 'person-mara')
        self.assert_package(stored)
        (self.source / FRONT).write_bytes(b'modified source')
        self.assertEqual(export_person('person-mara', self.library, self.destination), self.destination)
        self.assert_package(self.destination)
        (self.destination / PROFILE).write_bytes(b'modified export')
        self.assert_package(stored)
        self.assertEqual((self.source / PROFILE).read_bytes(), b'profile\xff')

    def test_rejects_unsafe_layout(self):
        outside = self.root / 'outside.png'
        outside.write_bytes(b'not a package still')
        for path in (str(outside), 'stills/../outside.png', r'stills\z-front.png', 'stills/missing.png'):
            with self.subTest(path=path):
                self.write_manifest(stills=[path, PROFILE])
                self.assert_rejected_import()
        self.write_manifest()
        extra = self.source / 'stills/model.safetensors'
        extra.touch()
        self.assert_rejected_import()
        extra.unlink()
        still = self.source / FRONT
        still.unlink()
        still.symlink_to(outside)
        self.assert_rejected_import()
        still.unlink()
        still.write_bytes(b'front\x00')
        stills = self.source / 'stills'
        moved = stills.rename(self.root / 'moved')
        stills.symlink_to(moved, target_is_directory=True)
        self.assert_rejected_import()

    def test_rejects_nonportable_names_and_metadata(self):
        for changes in (
            {'id': '../person-mara'}, {'id': 'con'},
            {'stills': [FRONT, FRONT, PROFILE]},
        ):
            with self.subTest(changes=changes):
                self.write_manifest(**changes)
                self.assert_rejected_import()
        (self.source / FRONT).rename(self.source / 'stills/COM1.png')
        self.write_manifest(stills=['stills/COM1.png', PROFILE])
        self.assert_rejected_import()
        (self.source / 'stills/COM1.png').rename(self.source / FRONT)
        uppercase = self.source / 'stills/Z-FRONT.PNG'
        uppercase.touch()
        self.write_manifest(stills=[FRONT, 'stills/Z-FRONT.PNG', PROFILE])
        self.assert_rejected_import()
        uppercase.unlink()
        self.write_manifest()
        path = self.source / 'person.json'
        path.write_text('{"id":"wrong",' + path.read_text(encoding='utf-8')[1:], encoding='utf-8')
        self.assert_rejected_import()

    def test_rejects_invalid_manifest(self):
        for changes in (
            {'canonical_still': 'stills/missing.png'}, {'name': 5}, {'name': ' '},
            {'description': None}, {'unknown': 'field'}, {'stills': []},
            {'schema_version': 2}, {'schema_version': True},
        ):
            with self.subTest(changes=changes):
                self.write_manifest(**changes)
                self.assert_rejected_import()
        (self.source / 'person.json').write_bytes(b'\xff')
        self.assert_rejected_import()

    def test_refuses_destination_inside_source(self):
        with self.assertRaises(PackageError):
            import_person(self.source, self.source / 'local-library')
        self.assertEqual({path.name for path in self.source.iterdir()}, {'person.json', 'stills'})
        stored = import_person(self.source, self.library)
        with self.assertRaises(PackageError):
            export_person('person-mara', self.library, stored / 'nested')
        self.assertEqual({path.name for path in stored.iterdir()}, {'person.json', 'stills'})

    def test_export_rejects_invalid_or_mismatched_id(self):
        stored = import_person(self.source, self.library)
        with self.assertRaises(PackageError):
            export_person('../incoming', self.library, self.destination)
        stored.rename(self.library / 'someone-else')
        with self.assertRaises(PackageError):
            export_person('someone-else', self.library, self.destination)
        self.assertFalse(self.destination.exists())

    def test_refuses_existing_destinations(self):
        stored = import_person(self.source, self.library)
        (stored / FRONT).write_bytes(b'edited in library')
        self.destination.mkdir()
        (self.destination / 'keep.txt').write_bytes(b'existing export')
        before = self.snapshot(stored), self.snapshot(self.destination)
        with self.assertRaisesRegex(PackageError, 'already exists'):
            import_person(self.source, self.library)
        with self.assertRaisesRegex(PackageError, 'already exists'):
            export_person('person-mara', self.library, self.destination)
        self.assertEqual((self.snapshot(stored), self.snapshot(self.destination)), before)

    def test_failed_copy_removes_only_new_destination(self):
        sibling = self.library / 'keep'
        sibling.mkdir(parents=True)
        (sibling / 'file').write_bytes(b'keep')
        copy = shutil.copyfile

        def fail_on_profile(source, target, **kwargs):
            result = copy(source, target, **kwargs)
            if source.name == 'a-profile.jpg':
                raise OSError('simulated write failure')
            return result

        with (
            patch('shutil.copyfile', side_effect=fail_on_profile),
            self.assertRaisesRegex(PackageError, 'simulated write failure'),
        ):
            import_person(self.source, self.library)
        self.assertEqual(list(self.library.iterdir()), [sibling])
        self.assertEqual(self.snapshot(sibling), {'file': b'keep'})
        self.assert_package(self.source)

    def test_cli_round_trip_and_duplicate_error(self):
        def cli(*args):
            return subprocess.run(
                [sys.executable, ROOT / 'person_package_cli.py', '--library', self.library, *args],
                cwd=self.root, capture_output=True, text=True, timeout=30, check=False,
            )

        result = cli('import', self.source)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = cli('export', 'person-mara', self.destination)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(self.destination))
        self.assert_package(self.destination)
        result = cli('import', self.source)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('already exists', result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def _reference_root(self, **changes):
        root = self.root / 'refs'
        if root.exists():
            shutil.rmtree(root)
        set_id = 'cd' * 16
        folder = root / set_id
        folder.mkdir(parents=True)
        info = {
            'id': set_id, 'name': 'Sheet', 'created': '2026-01-01T00:00:00+00:00',
            'source_file': 'source.png',
            'views': [{'key': key, 'width': 10, 'height': 10} for key in REFERENCE_VIEWS],
        }
        info.update(changes)
        for name in ('source.png', 'close-up.png', 'front.png', 'side.png', 'back.png'):
            (folder / name).write_bytes(b'x')
        (folder / 'set.json').write_text(json.dumps(info))
        return root, folder, set_id

    def test_reference_package_paths_negatives_and_stale_staging(self):
        root, folder, set_id = self._reference_root()
        (root / '.split-leftover').mkdir()
        (root / '.staging').mkdir()
        self.assertEqual(len(reference_package_paths(root)), 6)

        root, folder, set_id = self._reference_root()
        (folder / 'front.png').unlink()
        (folder / 'front.png').symlink_to(folder / 'source.png')
        with self.assertRaisesRegex(PackageError, 'symlink'):
            reference_package_paths(root)

        root, folder, set_id = self._reference_root()
        (folder / 'set.json').write_text(
            f'{{"id": "{set_id}", "name": "Sheet", "name": "Other", "created": "2026-01-01T00:00:00+00:00", '
            '"source_file": "source.png", "views": []}')
        with self.assertRaisesRegex(PackageError, 'duplicate'):
            reference_package_paths(root)

        root, _, _ = self._reference_root(created='2026-01-01T00:00:00')
        with self.assertRaisesRegex(PackageError, 'invalid'):
            reference_package_paths(root)

        root, _, _ = self._reference_root(cuts=[10, 20, 30], face_bottom=900)
        with self.assertRaisesRegex(PackageError, 'invalid'):
            reference_package_paths(root)

    def test_interrupted_import_publishes_nothing(self):
        with (
            patch('pathlib.Path.rename', side_effect=OSError('interrupted')),
            self.assertRaisesRegex(PackageError, 'interrupted'),
        ):
            import_person(self.source, self.library)
        self.assertFalse((self.library / 'person-mara').exists())
        self.assertFalse(self.library.exists() and any(path.name.startswith('.import-') for path in self.library.iterdir()))
