'test import paths'
import ast
import importlib.machinery
import importlib.util
import py_compile
import shutil
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path


class SweepImports(unittest.TestCase):
    def test_root_loader_and_script_imports(self):
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "sweep"
            folder.mkdir()
            for name in ("sweep.py", "gather_host.py"):
                copy = shutil.copyfile(source / name, folder / name)
                py_compile.compile(str(copy), doraise=True)

            spec = importlib.util.spec_from_file_location("smoke_import", root / "sweep/sweep.py")
            sibling = Path(spec.origin).resolve().parent / "gather_host.py"
            self.assertTrue(sibling.is_file())


            stdlib = sysconfig.get_path("stdlib")
            for base in (root, folder):
                search = [str(base), stdlib, str(Path(stdlib) / "lib-dynload")]
                for path in (Path(spec.origin), sibling):
                    for node in ast.parse(path.read_text()).body:
                        if isinstance(node, ast.ImportFrom):
                            self.assertEqual(node.level, 0)
                            names = [node.module]
                        elif isinstance(node, ast.Import):
                            names = [alias.name for alias in node.names]
                        else:
                            continue
                        for name in names:
                            top = name.split(".")[0]
                            if top not in sys.builtin_module_names:
                                self.assertIsNotNone(importlib.machinery.PathFinder.find_spec(top, search),
                                                     f"{path.name} cannot resolve {name} from {base}")
