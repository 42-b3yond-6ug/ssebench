"""The scripts that prepare an image for the unprivileged runner."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

COMMON = Path(__file__).resolve().parents[2] / "images" / "common"
SHARE = COMMON / "share-build-caches.sh"


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def share(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    for name in ("CARGO_HOME", "RUSTUP_HOME", "GOPATH"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    _ = subprocess.run(["sh", str(SHARE)], check=True, capture_output=True)


@pytest.fixture
def cargo_home(tmp_path: Path) -> Path:
    """A registry with a crate that was unpacked as `fnv` is: files nobody but the owner and group can read."""
    crate = tmp_path / "cargo" / "registry" / "src" / "index" / "fnv-1.0.7"
    crate.mkdir(parents=True)
    _ = (crate / "lib.rs").write_text("pub struct FnvHasher;\n")
    _ = (crate / "Cargo.toml").write_text("[package]\n")
    crate.chmod(0o750)
    (crate / "lib.rs").chmod(0o640)
    (crate / "Cargo.toml").chmod(0o644)
    return tmp_path / "cargo"


def test_crate_files_become_readable_to_every_user(monkeypatch: pytest.MonkeyPatch, cargo_home: Path) -> None:
    crate = cargo_home / "registry" / "src" / "index" / "fnv-1.0.7"

    share(monkeypatch, CARGO_HOME=str(cargo_home))

    assert mode(crate / "lib.rs") == 0o644
    assert mode(crate) == 0o755
    assert mode(crate / "Cargo.toml") == 0o644


def test_only_read_access_is_added(monkeypatch: pytest.MonkeyPatch, cargo_home: Path) -> None:
    private = cargo_home / "registry" / "token"
    _ = private.write_text("secret\n")
    private.chmod(0o600)

    share(monkeypatch, CARGO_HOME=str(cargo_home))

    assert mode(private) == 0o604
    assert not mode(private) & stat.S_IWOTH


def test_every_named_directory_is_covered(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    files: dict[str, Path] = {}
    for name in ("RUSTUP_HOME", "GOPATH"):
        directory = tmp_path / name
        directory.mkdir()
        files[name] = directory / "file"
        _ = files[name].write_text("x")
        files[name].chmod(0o640)

    share(monkeypatch, **{name: str(path.parent) for name, path in files.items()})

    assert [mode(path) for path in files.values()] == [0o644, 0o644]


def test_other_directories_are_left_alone(monkeypatch: pytest.MonkeyPatch, cargo_home: Path, tmp_path: Path) -> None:
    other = tmp_path / "home"
    other.mkdir()
    secret = other / "id_rsa"
    _ = secret.write_text("key\n")
    secret.chmod(0o600)

    share(monkeypatch, CARGO_HOME=str(cargo_home))

    assert mode(secret) == 0o600


def test_no_toolchain_variable_is_no_error(monkeypatch: pytest.MonkeyPatch) -> None:
    share(monkeypatch)


def test_setup_source_shares_the_caches() -> None:
    assert "share-build-caches.sh" in (COMMON / "setup-source.sh").read_text()
    assert os.access(SHARE, os.X_OK)


@pytest.mark.parametrize("image", ["sandbox", "sidecar-case"])
def test_the_images_bring_the_whole_setup_directory(image: str) -> None:
    dockerfile = (COMMON.parent / image / "Dockerfile").read_text()

    assert "COPY --chmod=755 images/common/ /tmp/image-setup/" in dockerfile
    assert "/tmp/image-setup/setup-source.sh" in dockerfile


def git(repo: Path, *args: str) -> str:
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(repo), "PATH": os.environ["PATH"]}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env).stdout


def test_tracked_node_modules_are_found_at_any_depth_and_as_links(tmp_path: Path) -> None:
    repo = tmp_path / "src"
    for path in (
        "packages/app/package.json",
        "packages/app/node_modules/dep/index.js",
        "tools/node_modules/.bin/tool",
        "ignored/node_modules/dep/index.js",
        "src/node_modules_util.js",
        "README.md",
    ):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        _ = (repo / path).write_text("x\n")
    (repo / "node_modules").symlink_to("packages/app/node_modules")
    _ = (repo / ".gitignore").write_text("/ignored/node_modules/\n")
    _ = git(repo, "init", "-q")
    _ = git(repo, "add", "-A")

    out = subprocess.run(
        ["sh", str(COMMON / "tracked-node-modules.sh"), str(repo)], check=True, capture_output=True, text=True
    ).stdout

    assert sorted(out.splitlines()) == [
        "node_modules",
        "packages/app/node_modules/dep/index.js",
        "tools/node_modules/.bin/tool",
    ]


def node_path_shims(source: str) -> list[str]:
    out = subprocess.run(["sh", str(COMMON / "node-path-shims.sh"), source], check=True, capture_output=True, text=True)
    return sorted(out.stdout.splitlines())


@pytest.fixture
def node_tree(tmp_path: Path) -> Path:
    """A source tree with every kind of command in node_modules/.bin, and launchers outside it."""
    source = tmp_path / "src" / "app"
    outside = tmp_path / "opt"
    files = {
        # pnpm's shims with extend-node-path on, at the top and in a workspace package
        "node_modules/.bin/vitest": f'export NODE_PATH="{source}/node_modules/.pnpm/node_modules"\nexec node x\n',
        "packages/a/node_modules/.bin/tsc": f'NODE_PATH="{source}/node_modules/.pnpm/node_modules:$NODE_PATH"\n',
        # with it off
        "node_modules/.bin/unbuild": 'basedir=$(dirname "$0")\nexec node "$basedir/../unbuild/dist/cli.mjs"\n',
        # NODE_PATH set to the source directory itself
        "node_modules/.bin/exact": f"NODE_PATH={source} exec node x\n",
        # NODE_PATH elsewhere: a sibling, a longer name, the path under another root
        "node_modules/.bin/other": 'export NODE_PATH="/opt/lib"\n',
        "node_modules/.bin/sibling": f'export NODE_PATH="{source}2/lib:{source}.bak"\n',
        "node_modules/.bin/versioned": f'export NODE_PATH="{source}@1.0.0/lib:{source}-old:{source}_x/lib"\n',
        "node_modules/.bin/rooted": f'export NODE_PATH="/opt{source}"\n',
        # the source path without NODE_PATH
        "node_modules/.bin/named": f"# installed in {source}/\n",
        # launchers that npm and Yarn Classic link to from .bin
        "node_modules/dep/cli.js": f'process.env.NODE_PATH = "{source}/lib";\n',
        "node_modules/clean/cli.js": "require('./main');\n",
        "tools/bin/tool": f'export NODE_PATH="{source}/tools/lib"\n',
        "tools/bin/plain": "exec node main.js\n",
    }
    for path, text in {**files, "../../opt/cli.js": f'process.env.NODE_PATH = "{source}/lib";\n'}.items():
        (source / path).parent.mkdir(parents=True, exist_ok=True)
        _ = (source / path).write_text(text)
    bin_dir = source / "node_modules" / ".bin"
    (bin_dir / "dep").symlink_to("../dep/cli.js")
    (bin_dir / "clean").symlink_to("../clean/cli.js")
    (bin_dir / "outside").symlink_to(outside / "cli.js")
    (source / "packages" / "b" / "node_modules").mkdir(parents=True)
    (source / "packages" / "b" / "node_modules" / ".bin").symlink_to("../../../tools/bin")
    (source / "packages" / "c" / "node_modules").mkdir(parents=True)
    (source / "packages" / "c" / "node_modules" / ".bin").symlink_to(outside)
    return source


@pytest.mark.parametrize("form", ["{}", "{}/", "{}//", "{}/.", "{}/../app"])
def test_commands_that_set_node_path_to_the_source_are_found(node_tree: Path, form: str) -> None:
    assert node_path_shims(form.format(node_tree)) == [
        str(node_tree / "node_modules/.bin/dep"),
        str(node_tree / "node_modules/.bin/exact"),
        str(node_tree / "node_modules/.bin/vitest"),
        str(node_tree / "packages/a/node_modules/.bin/tsc"),
        str(node_tree / "tools/bin/tool"),
    ]


def tracked_build_output(repo: Path, language: str = "java") -> list[str]:
    out = subprocess.run(
        ["sh", str(COMMON / "tracked-build-output.sh"), str(repo), language],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return sorted(out.splitlines())


def test_tracked_java_build_output_is_found_next_to_its_build_file(tmp_path: Path) -> None:
    repo = tmp_path / "src"
    for path in (
        "pom.xml",
        "target/classes/App.class",
        "core/pom.xml",
        "core/target/surefire-reports/TEST-AppTest.xml",
        "ignored/pom.xml",
        "ignored/target/x.jar",
        "lib/build.gradle.kts",
        "lib/build/libs/lib.jar",
        "app/build.gradle",
        "app/build/classes/Main.class",
        "app/src/main/java/target/Target.java",
        ".gradle/8.5/checksums/x.bin",
        "tools/.gradle/x.lock",
        "docs/build/index.md",
        "src/main/resources/target/data.txt",
        "src/main/java/build/Builder.java",
        "weird name/pom.xml",
        "weird name/target/a b.class",
    ):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        _ = (repo / path).write_text("x\n")
    _ = (repo / ".gitignore").write_text("/ignored/target/\n")
    _ = git(repo, "init", "-q")
    _ = git(repo, "add", "-A")

    assert tracked_build_output(repo) == [
        ".gradle/8.5/checksums/x.bin",
        "app/build/classes/Main.class",
        "core/target/surefire-reports/TEST-AppTest.xml",
        "lib/build/libs/lib.jar",
        "target/classes/App.class",
        "tools/.gradle/x.lock",
        "weird name/target/a b.class",
    ]


def test_ignored_java_build_output_is_not_listed(tmp_path: Path) -> None:
    repo = tmp_path / "src"
    for path in ("pom.xml", "target/classes/App.class", "src/main/java/App.java"):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        _ = (repo / path).write_text("x\n")
    _ = (repo / ".gitignore").write_text("target/\n")
    _ = git(repo, "init", "-q")
    _ = git(repo, "add", "-A")

    assert tracked_build_output(repo) == []


def test_tracked_csharp_build_output_is_found_next_to_its_project_file(tmp_path: Path) -> None:
    repo = tmp_path / "src"
    for path in (
        "src/Lib/Lib.csproj",
        "src/Lib/bin/Debug/net8.0/Lib.dll",
        "src/Lib/obj/project.assets.json",
        "src/Fs/Fs.fsproj",
        "src/Fs/obj/Debug/Fs.AssemblyInfo.fs",
        "src/Vb/Vb.vbproj",
        "src/Vb/bin/Vb.dll",
        "tests/Lib.Tests/Lib.Tests.csproj",
        "tests/Lib.Tests/TestResults/run.trx",
        "TestResults/coverage.xml",
        "ignored/Ignored.csproj",
        "ignored/obj/x.json",
        "tools/bin/run.sh",
        "src/Lib/Models/obj/Shape.cs",
        "weird name/W.csproj",
        "weird name/obj/a b.json",
        "lib/pom.xml",
        "lib/target/lib.jar",
    ):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        _ = (repo / path).write_text("x\n")
    _ = (repo / ".gitignore").write_text("/ignored/obj/\n")
    _ = git(repo, "init", "-q")
    _ = git(repo, "add", "-A")

    assert tracked_build_output(repo, "csharp") == [
        "TestResults/coverage.xml",
        "src/Fs/obj/Debug/Fs.AssemblyInfo.fs",
        "src/Lib/bin/Debug/net8.0/Lib.dll",
        "src/Lib/obj/project.assets.json",
        "src/Vb/bin/Vb.dll",
        "tests/Lib.Tests/TestResults/run.trx",
        "weird name/obj/a b.json",
    ]


def test_ignored_csharp_build_output_is_not_listed(tmp_path: Path) -> None:
    repo = tmp_path / "src"
    for path in ("App.csproj", "bin/Debug/App.dll", "obj/project.assets.json", "Program.cs"):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        _ = (repo / path).write_text("x\n")
    _ = (repo / ".gitignore").write_text("bin/\nobj/\nTestResults/\n")
    _ = git(repo, "init", "-q")
    _ = git(repo, "add", "-A")

    assert tracked_build_output(repo, "csharp") == []


def test_tracked_python_build_output_is_found(tmp_path: Path) -> None:
    repo = tmp_path / "src"
    for path in (
        "pyproject.toml",
        "pkg/__init__.py",
        "pkg/__pycache__/__init__.cpython-312.pyc",
        "pkg.egg-info/PKG-INFO",
        "build/lib/pkg/__init__.py",
        "build/lib.linux-x86_64-cpython-312/pkg/_speed.so",
        "build/temp.linux-x86_64-cpython-312/speed.o",
        "build/release.sh",
        "libs/a/setup.py",
        "libs/a/src/a.egg-info/SOURCES.txt",
        "ignored/setup.cfg",
        "ignored/x.egg-info/PKG-INFO",
        "tests/data/old.egg-info/PKG-INFO",
        "docs/build/lib/index.md",
        "env/pyvenv.cfg",
        "env/bin/activate",
        "env/lib/python3.12/site-packages/six.py",
        "tests/data/venv/pyvenv.cfg",
        "weird name/__pycache__/a b.pyc",
    ):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        _ = (repo / path).write_text("x\n")
    _ = (repo / ".gitignore").write_text("/ignored/*.egg-info/\n")
    _ = git(repo, "init", "-q")
    _ = git(repo, "add", "-A")

    assert tracked_build_output(repo, "python") == [
        "build/lib.linux-x86_64-cpython-312/pkg/_speed.so",
        "build/lib/pkg/__init__.py",
        "build/temp.linux-x86_64-cpython-312/speed.o",
        "env/pyvenv.cfg",
        "libs/a/src/a.egg-info/SOURCES.txt",
        "pkg.egg-info/PKG-INFO",
        "pkg/__pycache__/__init__.cpython-312.pyc",
        "weird name/__pycache__/a b.pyc",
    ]


def test_ignored_python_build_output_is_not_listed(tmp_path: Path) -> None:
    repo = tmp_path / "src"
    for path in ("pyproject.toml", "src/a/__pycache__/x.pyc", "src/a.egg-info/PKG-INFO", ".venv/pyvenv.cfg"):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        _ = (repo / path).write_text("x\n")
    _ = (repo / ".gitignore").write_text("__pycache__/\n*.egg-info/\n.venv/\n")
    _ = git(repo, "init", "-q")
    _ = git(repo, "add", "-A")

    assert tracked_build_output(repo, "python") == []


@pytest.mark.parametrize(
    ("name", "content", "found"),
    [
        ("__editable__.app-1.0.pth", "{}/src\n", True),
        ("_app.pth", "{}", True),
        ("app.egg-link", "{}/\n.", True),
        ("__editable___app_1_0_finder.py", "MAPPING: dict[str, str] = {{'app': '{}/app'}}\n", True),
        ("_app_editable_loader.py", 'install({{"app"}}, "{}/build/cp312")\n', True),
        ("hook.pth", "import sys; sys.path.insert(0, 'file://{}')\n", True),
        ("other.pth", "{}2/src\n", False),
        ("other.pth", "{}-tools\n", False),
        ("other.pth", "{}.old\n", False),
        ("other.pth", "/mnt{}\n", False),
        ("app.py", "SOURCE = '{}'\n", False),
    ],
)
def test_editable_installs_of_the_source_are_found(tmp_path: Path, name: str, content: str, found: bool) -> None:
    source = tmp_path / "src" / "app+x"
    source.mkdir(parents=True)
    site = tmp_path / "root" / "usr" / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True)
    _ = (site / name).write_text(content.format(source))
    for form in (source, f"{source}/", f"{source}/../app+x"):
        out = subprocess.run(
            ["sh", str(COMMON / "python-source-paths.sh"), str(form), str(tmp_path / "root")],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert out.splitlines() == ([str(site / name)] if found else [])


def test_an_editable_install_through_a_link_to_the_source_is_found(tmp_path: Path) -> None:
    source = tmp_path / "src" / "app"
    source.mkdir(parents=True)
    link = tmp_path / "app"
    link.symlink_to(source)
    site = tmp_path / "root" / "env" / "lib" / "python3.12" / "site-packages"
    cache = tmp_path / "root" / "cache"
    for directory in (site, cache):
        directory.mkdir(parents=True)
        _ = (directory / "app.pth").write_text(f"{source}\n")
    out = subprocess.run(
        ["sh", str(COMMON / "python-source-paths.sh"), str(link), str(tmp_path / "root")],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert out.splitlines() == [str(site / "app.pth")]


def test_setup_source_checks_tasks_by_their_validated_language() -> None:
    script = (COMMON / "setup-source.sh").read_text()

    assert 'LANGUAGE="${2:-}"' in script
    assert 'case "${LANGUAGE}" in\njava | csharp | python)' in script
    assert 'case "${LANGUAGE}" in\npython)' in script
    assert "tracked-build-output.sh' '${SOURCE_DIR}' '${LANGUAGE}'" in script
    assert "\ntypescript | javascript)" in script
    assert "/ssebench/config.yaml" not in script
    for helper in (
        "tracked-node-modules.sh",
        "node-path-shims.sh",
        "tracked-build-output.sh",
        "python-source-paths.sh",
    ):
        assert helper in script
        assert os.access(COMMON / helper, os.X_OK)
    for image in ("sandbox", "sidecar-case"):
        dockerfile = (COMMON.parent / image / "Dockerfile").read_text()
        assert 'setup-source.sh "${SOURCE_DIR}" "${LANGUAGE}"' in dockerfile


def test_the_plugin_sdk_is_pinned_to_the_opencode_version() -> None:
    sandbox = COMMON.parent / "sandbox"
    version = re.search(r"^ARG OPENCODE_VERSION=(\S+)$", (sandbox / "Dockerfile").read_text(), re.MULTILINE)
    package = json.loads((sandbox / "opencode" / "package.json").read_text())
    lock = json.loads((sandbox / "opencode" / "package-lock.json").read_text())

    assert version is not None
    assert package["dependencies"] == {"@opencode-ai/plugin": version[1]}
    assert lock["packages"][""]["dependencies"] == package["dependencies"]
    assert lock["packages"]["node_modules/@opencode-ai/plugin"]["version"] == version[1]
