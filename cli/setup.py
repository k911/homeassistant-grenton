"""Include the integration's protocol when building a standalone CLI."""

from pathlib import Path
from shutil import copyfile

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist

PROJECT = Path(__file__).resolve().parent
INTEGRATION = PROJECT.parent / "custom_components" / "homeassistant_grenton"
PROTOCOL = Path("grenton_cli/_protocol")


def bundle_protocol(destination: Path) -> None:
    """Copy the source needed by an installed CLI into a build directory."""
    if (PROJECT / "src" / PROTOCOL / "domain").is_dir():
        # A source distribution already contains the protocol package.
        return

    sources = [
        INTEGRATION / "clu_settings.py",
        INTEGRATION / "read_policy.py",
        INTEGRATION / "state.py",
        *(INTEGRATION / "domain").rglob("*.py"),
        *(INTEGRATION / "dto").rglob("*.py"),
    ]
    for source in sources:
        target = destination / source.relative_to(INTEGRATION)
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(source, target)


class BuildCli(build_py):
    def run(self) -> None:
        super().run()
        if not self.editable_mode:
            bundle_protocol(Path(self.build_lib) / PROTOCOL)


class CliSourceDistribution(sdist):
    def make_release_tree(self, base_dir, files) -> None:
        super().make_release_tree(base_dir, files)
        bundle_protocol(Path(base_dir) / "src" / PROTOCOL)


setup(cmdclass={"build_py": BuildCli, "sdist": CliSourceDistribution})
