"""A share must not recursively copy its own output back into its input."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import make_share_copy


class ShareDestinationTests(unittest.TestCase):
    def test_main_rejects_output_beneath_copied_sources_before_creating_it(self):
        for folder in make_share_copy.ROOT_FOLDERS:
            with self.subTest(folder=folder), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root/'build').mkdir()
                (root/'build/index.html').write_text('synthetic screen',encoding='utf-8')
                (root/folder).mkdir(exist_ok=True)
                output = root/folder/'share'
                with patch.object(make_share_copy,'ROOT',root), \
                     patch.object(make_share_copy,'validate_share_inputs'), \
                     patch.object(make_share_copy,'bundled_bridge_files',return_value=[]), \
                     patch.object(make_share_copy,'copy_tree',side_effect=AssertionError('Copy started before path validation')) as copy, \
                     patch('sys.argv',['make_share_copy.py','--no-audio','--out',str(output)]):
                    self.assertEqual(make_share_copy.main(),1)
                copy.assert_not_called()
                self.assertFalse(output.exists(),'Rejected output must not leave files in a source folder')

    def test_copy_tree_rejects_self_and_nested_targets_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'source'
            source.mkdir()
            (source/'keep.txt').write_text('original',encoding='utf-8')
            for target in (source,source/'share'):
                with self.subTest(target=target), \
                     patch.object(make_share_copy.shutil,'copy2',side_effect=AssertionError('A write was attempted')) as copy:
                    with self.assertRaisesRegex(ValueError,'복사 원본'):
                        make_share_copy.copy_tree(source,target)
                    copy.assert_not_called()
            self.assertEqual([path.name for path in source.iterdir()],['keep.txt'])

    def test_copy_tree_keeps_separate_share_destination_working(self):
        with tempfile.TemporaryDirectory() as directory:
            source,target = Path(directory)/'source',Path(directory)/'share'
            (source/'nested').mkdir(parents=True)
            (source/'nested/keep.txt').write_text('original',encoding='utf-8')
            self.assertEqual(make_share_copy.copy_tree(source,target),1)
            self.assertEqual((target/'nested/keep.txt').read_text(encoding='utf-8'),'original')
            self.assertEqual((source/'nested/keep.txt').read_text(encoding='utf-8'),'original')


if __name__ == '__main__':
    unittest.main()
