"""Packaging checks: pyproject.toml, Makefile install/uninstall, PKGBUILD.

Runs from a git clone. Steps that need a tool (make, bash, pip with
setuptools) skip when the tool is missing.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKGBUILD = ROOT / "packaging/arch/PKGBUILD"
SRCINFO = ROOT / "packaging/arch/.SRCINFO"
WORKFLOW = ROOT / ".github/workflows/tests.yml"


def _version() -> str:
    text = (ROOT / "vinyl_bar/__init__.py").read_text()
    return re.search(r'^__version__ = "([^"]+)"$', text, re.M).group(1)


def _package_files() -> set[str]:
    out = set()
    for p in (ROOT / "vinyl_bar").rglob("*"):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix in (".py", ".css"):
            out.add(p.relative_to(ROOT).as_posix())
    return out


def _contrib_files() -> set[str]:
    return {p.relative_to(ROOT).as_posix() for p in (ROOT / "contrib").rglob("*") if p.is_file()}


class PyprojectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = tomllib.loads((ROOT / "pyproject.toml").read_text())

    def test_metadata(self):
        proj = self.data["project"]
        self.assertEqual(proj["name"], "vinyl-bar")
        self.assertEqual(proj["requires-python"], ">=3.11")
        self.assertEqual(proj["dependencies"], ["requests"])
        self.assertEqual(proj["scripts"], {"vinyl-bar": "vinyl_bar.cli:main"})
        self.assertIn("version", proj["dynamic"])
        self.assertEqual(self.data["tool"]["setuptools"]["dynamic"]["version"],
                         {"attr": "vinyl_bar.__version__"})

    def test_no_gi_on_pip(self):
        deps = " ".join(self.data["project"]["dependencies"]).lower()
        for name in ("pygobject", "gi", "pycairo"):
            self.assertNotIn(name, deps.split())

    def test_every_package_is_listed(self):
        listed = set(self.data["tool"]["setuptools"]["packages"])
        found = {p.parent.relative_to(ROOT).as_posix().replace("/", ".")
                 for p in (ROOT / "vinyl_bar").rglob("__init__.py")}
        self.assertEqual(listed, found)

    def test_package_data_and_contrib(self):
        tool = self.data["tool"]["setuptools"]
        self.assertIn("style.css", tool["package-data"]["vinyl_bar.panel"])
        listed = {f for files in tool["data-files"].values() for f in files}
        self.assertEqual(listed, _contrib_files())

    def test_cli_main_is_callable_entry(self):
        from vinyl_bar import cli
        self.assertTrue(callable(cli.main))


def _have_wheel_tools() -> bool:
    return all(importlib.util.find_spec(m) is not None for m in ("pip", "setuptools"))


@unittest.skipUnless(_have_wheel_tools(), "needs pip and setuptools")
class WheelTest(unittest.TestCase):
    def test_wheel_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            shutil.copytree(ROOT, src, ignore=shutil.ignore_patterns(
                ".git", "__pycache__", "build", "dist", "*.egg-info", ".venv"))
            res = subprocess.run(
                [sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
                 "-q", "-w", str(Path(tmp) / "out"), str(src)],
                capture_output=True, text=True, timeout=300)
            if res.returncode != 0 and "No module named" in res.stderr + res.stdout:
                self.skipTest("wheel backend not installed")
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            whl = next((Path(tmp) / "out").glob("vinyl_bar-*.whl"))
            self.assertIn(f"vinyl_bar-{_version()}-", whl.name)
            names = set(zipfile.ZipFile(whl).namelist())
        for f in _package_files():
            self.assertIn(f, names)
        data = f"vinyl_bar-{_version()}.data/data/share/vinyl-bar/"
        for f in _contrib_files():
            self.assertIn(data + f, names)
        ep = next(n for n in names if n.endswith("entry_points.txt"))
        self.assertTrue(ep)
        self.assertFalse(any("tests/" in n for n in names))


def _can_build_native() -> bool:
    if not (shutil.which("meson") and shutil.which("pkg-config")
            and (shutil.which("cc") or shutil.which("gcc"))):
        return False
    return subprocess.run(["pkg-config", "--exists", "gtk+-3.0"]).returncode == 0


@unittest.skipUnless(shutil.which("make"), "needs make")
class MakeInstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.prefix = Path(self.tmp.name) / "prefix with space"
        self.env = {**os.environ, "HOME": self.tmp.name}
        self.env.pop("PYTHONPATH", None)
        self.env.pop("VINYL_BAR_PYTHON", None)
        self.env["VINYL_BAR_PYTHON"] = sys.executable
        # Without a C toolchain and GTK 3 headers, test the install without
        # the Waybar module (CI has both, so there it is always built).
        self.native = _can_build_native()
        if os.environ.get("VINYL_BAR_NATIVE_REQUIRED") == "1":
            self.assertTrue(self.native, "meson, cc, pkg-config or GTK 3 headers missing")

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, *args, prefix=None):
        native = [] if self.native else ["NATIVE=0"]
        return subprocess.run(["make", "-s", "-C", str(ROOT), *args, *native,
                               f"PREFIX={prefix or self.prefix}"],
                              capture_output=True, text=True, env=self.env, timeout=600)

    def test_install_run_uninstall(self):
        res = self.make("install")
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        share = self.prefix / "share/vinyl-bar"
        for f in _package_files() | _contrib_files() | {"LICENSE", "bin/vinyl-bar"}:
            self.assertTrue((share / f).is_file(), f)
        module = self.prefix / "lib/vinyl-bar/vinyl_bar_waybar.so"
        if self.native:
            self.assertTrue(module.is_file())
            self.assertEqual(module.stat().st_mode & 0o777, 0o755)
        link = self.prefix / "bin/vinyl-bar"
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), "../share/vinyl-bar/bin/vinyl-bar")
        # Run from a folder outside the clone so the clone is not on sys.path.
        out = subprocess.run([str(link), "--version"], capture_output=True, text=True,
                             env=self.env, cwd=self.tmp.name, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), f"vinyl-bar {_version()}")
        # A second install over the first one works (upgrade).
        self.assertEqual(self.make("install").returncode, 0)
        res = self.make("uninstall")
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertFalse(share.exists())
        self.assertFalse(os.path.lexists(link))
        self.assertFalse((self.prefix / "lib/vinyl-bar").exists())
        self.assertTrue((self.prefix / "bin").is_dir())

    def test_install_without_native_module(self):
        res = subprocess.run(["make", "-s", "-C", str(ROOT), "install", "NATIVE=0",
                              f"PREFIX={self.prefix}"],
                             capture_output=True, text=True, env=self.env, timeout=120)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertTrue((self.prefix / "share/vinyl-bar/bin/vinyl-bar").is_file())
        self.assertFalse((self.prefix / "lib").exists())

    def test_uninstall_keeps_foreign_files_in_lib_folder(self):
        lib = self.prefix / "lib/vinyl-bar"
        lib.mkdir(parents=True)
        (lib / "mine.txt").write_text("keep")
        self.assertEqual(self.make("uninstall").returncode, 0)
        self.assertTrue((lib / "mine.txt").exists())

    def test_refuses_old_git_clone_install(self):
        share = self.prefix / "share/vinyl-bar"
        (share / ".git").mkdir(parents=True)
        (share / "keep.txt").write_text("mine")
        for target in ("install", "uninstall"):
            res = self.make(target)
            self.assertNotEqual(res.returncode, 0, target)
            self.assertTrue((share / "keep.txt").exists(), target)

    def test_refuses_foreign_folder(self):
        share = self.prefix / "share/vinyl-bar"
        share.mkdir(parents=True)
        (share / "keep.txt").write_text("mine")
        self.assertNotEqual(self.make("install").returncode, 0)
        self.assertNotEqual(self.make("uninstall").returncode, 0)
        self.assertTrue((share / "keep.txt").exists())

    def test_uninstall_leaves_foreign_launcher(self):
        bindir = self.prefix / "bin"
        bindir.mkdir(parents=True)
        (bindir / "vinyl-bar").symlink_to("/somewhere/else/vinyl-bar")
        self.assertEqual(self.make("uninstall").returncode, 0)
        self.assertTrue(os.path.lexists(bindir / "vinyl-bar"))

    def test_uninstall_when_not_installed(self):
        self.assertEqual(self.make("uninstall").returncode, 0)


class LauncherTest(unittest.TestCase):
    def test_clone_launcher_runs(self):
        env = {**os.environ, "VINYL_BAR_PYTHON": sys.executable}
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "vinyl-bar"
            link.symlink_to(ROOT / "bin/vinyl-bar")
            out = subprocess.run([str(link), "--version"], capture_output=True, text=True,
                                 env=env, cwd=tmp, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), f"vinyl-bar {_version()}")


def _bash_array(name: str) -> list[str]:
    res = subprocess.run(["bash", "-c", f'source "$1" && printf "%s\\n" "${{{name}[@]}}"',
                          "_", str(PKGBUILD)], capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        raise AssertionError(res.stderr)
    return [line for line in res.stdout.splitlines() if line]


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class PkgbuildTest(unittest.TestCase):
    def test_fields(self):
        self.assertEqual(_bash_array("pkgname"), ["vinyl-bar-git"])
        # compiled: the native Waybar module
        self.assertEqual(_bash_array("arch"), ["x86_64", "aarch64"])
        self.assertEqual(_bash_array("license"), ["Unlicense"])
        depends = set(_bash_array("depends"))
        self.assertTrue({"python", "python-requests", "python-gobject", "gtk4",
                         "libadwaita", "gtk4-layer-shell", "gtk3"} <= depends)
        self.assertTrue({"gcc", "meson", "pkgconf", "gtk3"} <= set(_bash_array("makedepends")))
        opt = {o.split(":")[0] for o in _bash_array("optdepends")}
        self.assertEqual(opt, {"spotifyd", "waybar", "playerctl"})

    def test_builds_tests_and_installs_the_module(self):
        text = PKGBUILD.read_text()
        self.assertIn("meson compile -C build-native", text)
        self.assertIn("meson test -C build-native", text)
        self.assertIn('meson install -C build-native --destdir "$pkgdir"', text)
        self.assertIn("install_dir: get_option('prefix') / 'lib' / 'vinyl-bar'",
                      (ROOT / "native/meson.build").read_text())

    def test_srcinfo_matches(self):
        """.SRCINFO must list the same depends as the PKGBUILD (AUR needs it)."""
        text = SRCINFO.read_text()
        for key in ("depends", "makedepends", "optdepends"):
            want = _bash_array(key)
            got = re.findall(rf"^\t{key} = (.+)$", text, re.M)
            self.assertEqual(got, want, key)
        self.assertIn("pkgname = vinyl-bar-git", text)


CI_SCRIPT = ROOT / "packaging/ci/run.sh"
DEPS_DOC = ROOT / "packaging/DEPENDENCIES.md"


def _ci_lists() -> dict[str, list[str]]:
    text = CI_SCRIPT.read_text()
    return {m.group(1): m.group(2).split()
            for m in re.finditer(r'^([A-Z]+_(?:RUNTIME|BUILD|TEST))="([^"]*)"$', text, re.M)}


class WorkflowTest(unittest.TestCase):
    def test_matrix(self):
        text = WORKFLOW.read_text()
        for image in ("archlinux:latest", "debian:trixie", "fedora:latest"):
            self.assertIn(image, text)
        self.assertIn("packaging/ci/run.sh all", text)
        script = CI_SCRIPT.read_text()
        self.assertIn("makepkg --printsrcinfo", script)
        self.assertIn("makepkg -si", script)
        self.assertIn("make install", script)
        self.assertIn("--system-site-packages", script)
        self.assertTrue(os.access(CI_SCRIPT, os.X_OK))

    def test_docs_match_ci_packages(self):
        """packaging/DEPENDENCIES.md shows the same runtime and build packages CI installs."""
        lists = _ci_lists()
        doc = DEPS_DOC.read_text()
        for distro in ("ARCH", "DEBIAN", "FEDORA"):
            for kind in ("RUNTIME", "BUILD"):
                packages = lists[f"{distro}_{kind}"]
                self.assertTrue(packages, (distro, kind))
                line = " ".join(packages)
                self.assertIn(line, doc, (distro, kind))
        self.assertEqual(set(lists["ARCH_RUNTIME"]), set(_bash_array("depends")))
        self.assertTrue(set(lists["ARCH_BUILD"]) <= set(_bash_array("makedepends")))

    def test_ci_builds_and_requires_the_native_module(self):
        script = CI_SCRIPT.read_text()
        self.assertIn("meson setup build/native native", script)
        self.assertIn("meson test -C build/native", script)
        self.assertIn("VINYL_BAR_NATIVE_REQUIRED=1", script)
        self.assertIn("test_native_module", script)  # counted: must run, not skip

    def test_ci_never_retries_failed_tests(self):
        """A test must pass on its first run in CI; no retry wrappers."""
        for path in (CI_SCRIPT, WORKFLOW):
            text = path.read_text().lower()
            for word in ("retry", "rerun", "continue-on-error"):
                self.assertFalse(word in text, f"{word!r} in {path}")

    def test_resource_warnings_are_errors_not_hidden(self):
        pkgbuild = (ROOT / "packaging/arch/PKGBUILD").read_text()
        for path, text in ((CI_SCRIPT, CI_SCRIPT.read_text()), (WORKFLOW, WORKFLOW.read_text()),
                           ("PKGBUILD", pkgbuild)):
            self.assertNotIn("ignore::ResourceWarning", text, path)
        self.assertIn('PYW="-W error::ResourceWarning"', CI_SCRIPT.read_text())
        self.assertIn("python -W error::ResourceWarning -m unittest", pkgbuild)


RELEASE_WORKFLOW = ROOT / ".github/workflows/release.yml"
DEV_REQUIREMENTS = ROOT / "requirements-dev.txt"


def _uses(text: str) -> list[str]:
    return re.findall(r"^\s*(?:-\s*)?uses:\s*(\S+)", text, re.M)


class CiPipelineTest(unittest.TestCase):
    """tests.yml (every push/PR, reusable) and release.yml (tags v*)."""

    def test_release_branches_run_ci(self):
        text = WORKFLOW.read_text()
        m = re.search(r"push:\s*\n\s*branches:\s*\[([^\]]*)\]", text)
        self.assertIsNotNone(m)
        branches = [b.strip().strip('"') for b in m.group(1).split(",")]
        self.assertIn("release-*", branches)
        self.assertIn("workflow_call:", text)  # release.yml re-runs it

    def test_dev_tools_are_pinned(self):
        pins = dict(re.findall(r"^([A-Za-z0-9_.-]+)==(\S+)$", DEV_REQUIREMENTS.read_text(), re.M))
        self.assertIn("ruff", pins)
        self.assertIn("build", pins)
        for line in DEV_REQUIREMENTS.read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                self.assertRegex(line, r"^[A-Za-z0-9_.-]+==[0-9][0-9A-Za-z.]*$")

    def test_lint_and_build_jobs(self):
        text = WORKFLOW.read_text()
        self.assertIn("pip install -r requirements-dev.txt", text)
        self.assertIn("python -m compileall", text)
        self.assertIn("ruff check", text)
        self.assertIn("python -m build", text)
        self.assertIn("ruff", tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"])

    def test_release_workflow_runs_only_on_version_tags_after_the_tests(self):
        text = RELEASE_WORKFLOW.read_text()
        on = re.search(r"^on:\n((?:[ \t].*\n)+)", text, re.M).group(1)
        self.assertRegex(on, r"tags:\s*\[\s*\"v\*\"\s*\]")
        self.assertNotIn("branches", on)
        self.assertNotIn("pull_request", on)
        self.assertIn("uses: ./.github/workflows/tests.yml", text)
        self.assertRegex(text, r"needs:\s*\[?\s*tests")
        self.assertIn("gh release create", text)
        self.assertIn("dist/*", text)

    def test_workflows_use_only_official_actions_pinned_by_major(self):
        for path in (WORKFLOW, RELEASE_WORKFLOW):
            for ref in _uses(path.read_text()):
                if ref.startswith("./.github/workflows/"):
                    continue
                self.assertRegex(ref, r"^actions/[a-z-]+@v\d+$", f"{path.name}: {ref}")

    def test_no_workflow_creates_tags(self):
        for path in (WORKFLOW, RELEASE_WORKFLOW):
            text = path.read_text()
            for bad in ("git tag", "push --tags", "git push"):
                self.assertNotIn(bad, text, path.name)


if __name__ == "__main__":
    unittest.main()
