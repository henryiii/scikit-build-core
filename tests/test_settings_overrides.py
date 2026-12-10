from __future__ import annotations

import logging
import sysconfig
import typing
from pathlib import Path
from textwrap import dedent

import packaging.tags
import pytest

import scikit_build_core.settings.skbuild_overrides
from scikit_build_core.settings.skbuild_overrides import regex_match
from scikit_build_core.settings.skbuild_read_settings import SettingsReader

TYPE_CHECKING = False

if TYPE_CHECKING:
    from pytest_subprocess import FakeProcess


class VersionInfo(typing.NamedTuple):
    major: int
    minor: int
    micro: int
    releaselevel: str = "final"


@pytest.fixture(autouse=True)
def _no_entrypoint_config(monkeypatch: pytest.MonkeyPatch) -> None:
    # Several tests here patch sys.version_info to exercise override matching.
    # That patch must not reach the version-sensitive entry-point metadata shim
    # via config-provider discovery, which is unrelated to override resolution.
    monkeypatch.setattr(
        "scikit_build_core.settings.skbuild_read_settings.load_config_providers",
        lambda **_: [],
    )


def test_disallow_hardcoded(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
):
    caplog.set_level(logging.WARNING)
    pyproject_toml = tmp_path / "pyproject.toml"
    template = dedent(
        """\
        [tool.scikit-build]
        strict-config = {strict_config}
        fail = false
        """
    )

    # First check without strict-config to make sure all fields are disallowed
    strict_config = "false"
    pyproject_toml.write_text(
        template.format(strict_config=strict_config),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings_reader.validate_may_exit()
    assert caplog.records
    for idx, key in enumerate(["fail"]):
        assert (
            f"{key} is not allowed to be hard-coded in the pyproject.toml file"
            in str(caplog.records[idx].msg)
        )

    # Next check that this exits if strict-config is set
    strict_config = "true"
    pyproject_toml.write_text(
        template.format(strict_config=strict_config),
        encoding="utf-8",
    )
    # Flush the capsys just in case
    capsys.readouterr()
    settings_reader = SettingsReader.from_file(pyproject_toml)
    with pytest.raises(SystemExit) as exc:
        settings_reader.validate_may_exit()
    assert exc.value.code == 7
    out, _ = capsys.readouterr()
    assert "is not allowed to be hard-coded in the pyproject.toml file" in out


def test_override_only_allowed_dynamically(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
):
    """override_only fields are allowed via config-settings / env vars (#1261)."""
    caplog.set_level(logging.WARNING)
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build]
            strict-config = true
            """
        ),
        encoding="utf-8",
    )

    # Via PEP 517 config-settings
    settings_reader = SettingsReader.from_file(
        pyproject_toml,
        {"cmake.toolchain-file": "foo.cmake", "wheel.tags": "cp312-abi3-win_amd64"},
        state="wheel",
    )
    settings_reader.validate_may_exit()
    assert settings_reader.settings.cmake.toolchain_file == Path("foo.cmake")
    assert settings_reader.settings.wheel.tags == ["cp312-abi3-win_amd64"]
    assert not [r for r in caplog.records if "hard-coded" in str(r.msg)]

    # Via environment variables
    monkeypatch.setenv("SKBUILD_CMAKE_TOOLCHAIN_FILE", "bar.cmake")
    settings_reader = SettingsReader.from_file(pyproject_toml, {}, state="wheel")
    settings_reader.validate_may_exit()
    assert settings_reader.settings.cmake.toolchain_file == Path("bar.cmake")
    assert not [r for r in caplog.records if "hard-coded" in str(r.msg)]


@pytest.mark.parametrize(
    ("key", "config_settings", "env"),
    [
        ("generate", {"generate": "x"}, {}),
        ("generate", {}, {"SKBUILD_GENERATE": "x"}),
        ("metadata", {"metadata.version.provider": "x"}, {}),
    ],
    ids=["generate-config-settings", "generate-env", "metadata-config-settings"],
)
def test_static_disallows_dynamic(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    config_settings: dict[str, str],
    env: dict[str, str],
):
    msg = f"{key} can only be set in configuration files"
    caplog.set_level(logging.WARNING)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text("[tool.scikit-build]\nstrict-config = false\n")

    reader = SettingsReader.from_file(pyproject_toml, config_settings)
    reader.validate_may_exit()
    assert [r for r in caplog.records if msg in str(r.msg)]
    assert not getattr(reader.settings, key)

    pyproject_toml.write_text("[tool.scikit-build]\nstrict-config = true\n")
    capsys.readouterr()
    reader = SettingsReader.from_file(pyproject_toml, config_settings)
    with pytest.raises(SystemExit) as exc:
        reader.validate_may_exit()
    assert exc.value.code == 7
    assert msg in capsys.readouterr().out


def test_static_allows_toml(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.WARNING)
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build]
            strict-config = true
            generate = [{path = "a.py", template = "a"}]

            [[tool.scikit-build.overrides]]
            if.state = "wheel"
            generate = [{path = "b.py", template = "b"}]
            """
        )
    )
    reader = SettingsReader.from_file(pyproject_toml, {}, state="wheel")
    reader.validate_may_exit()
    assert [g.template for g in reader.settings.generate] == ["b"]
    assert not caplog.records


@pytest.mark.parametrize("python_version", ["3.9", "3.10"])
def test_skbuild_overrides_pyver(
    python_version: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("sys.version_info", (*map(int, python_version.split(".")), 0))
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if = {python-version = ">=3.10"}
            cmake.args = ["-DFOO=BAR"]
            experimental = true
            cmake.define.SPAM = "EGGS"
            sdist.cmake = true
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings

    if python_version == "3.10":
        assert settings.cmake.args == ["-DFOO=BAR"]
        assert settings.cmake.define == {"SPAM": "EGGS"}
        assert settings.experimental
        assert settings.sdist.cmake
        assert len(settings_reader.overridden_items) == 4
    else:
        assert not settings.cmake.args
        assert not settings.cmake.define
        assert not settings.experimental
        assert not settings_reader.overridden_items


@pytest.mark.parametrize("implementation_version", ["7.3.14", "7.3.15"])
def test_skbuild_overrides_implver(
    implementation_version: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("sys.implementation.name", "pypy")
    monkeypatch.setattr(
        "sys.implementation.version",
        VersionInfo(*(int(x) for x in implementation_version.split("."))),  # type: ignore[arg-type]
    )
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.implementation-name = "pypy"
            if.implementation-version = ">=7.3.15"
            experimental = true
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings

    if implementation_version == "7.3.15":
        assert settings.experimental
        assert len(settings_reader.overridden_items) == 1
        override_item = settings_reader.overridden_items["experimental"]
        assert override_item.original_value is None
        assert isinstance(override_item.value, bool)
        assert override_item.value
        assert override_item.passed_any is None
        assert override_item.passed_all
        assert len(override_item.passed_all) == 2
        assert "implementation-name" in override_item.passed_all
        assert "implementation-version" in override_item.passed_all
    else:
        assert not settings.experimental
        assert not settings_reader.overridden_items


@pytest.mark.parametrize("implementation_name", ["cpython", "pypy"])
@pytest.mark.parametrize("platform_system", ["darwin", "linux"])
def test_skbuild_overrides_dual(
    implementation_name: str,
    platform_system: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "sys.implementation", type("Mock", (), {"name": implementation_name})
    )
    monkeypatch.setattr("sys.platform", platform_system)

    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if = {implementation-name = "pypy", platform-system = "darwin"}
            editable.verbose = false
            install.components = ["headers"]

            [[tool.scikit-build.overrides]]
            if.implementation-name = "cpython"
            if.platform-system = "darwin"
            install.components = ["bindings"]
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings
    print(settings_reader.overrides)

    if implementation_name == "pypy" and platform_system == "darwin":
        assert not settings.editable.verbose
        assert settings.install.components == ["headers"]
        assert len(settings_reader.overridden_items) == 2
        assert "editable.verbose" in settings_reader.overridden_items
        assert "install.components" in settings_reader.overridden_items
    elif implementation_name == "cpython" and platform_system == "darwin":
        assert settings.editable.verbose
        assert settings.install.components == ["bindings"]
        assert len(settings_reader.overridden_items) == 1
        assert "install.components" in settings_reader.overridden_items
    else:
        assert settings.editable.verbose
        assert not settings.install.components
        assert not settings_reader.overridden_items


@pytest.mark.parametrize("implementation_name", ["cpython", "pypy"])
@pytest.mark.parametrize("platform_system", ["darwin", "linux"])
def test_skbuild_overrides_any(
    implementation_name: str,
    platform_system: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "sys.implementation", type("Mock", (), {"name": implementation_name})
    )
    monkeypatch.setattr("sys.platform", platform_system)

    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.any = {implementation-name = "pypy", platform-system = "darwin"}
            editable.verbose = false
            install.components = ["headers"]

            [[tool.scikit-build.overrides]]
            if.any.implementation-name = "cpython"
            if.any.platform-system = "darwin"
            install.components = ["bindings"]
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings

    if implementation_name == "cpython" or platform_system == "darwin":
        assert settings.editable.verbose == (
            platform_system == "linux" and implementation_name == "cpython"
        )
        assert settings.install.components == ["bindings"]
    elif implementation_name == "pypy" or platform_system == "darwin":
        assert not settings.editable.verbose
        assert settings.install.components == ["headers"]
    else:
        assert settings.editable.verbose
        assert not settings.install.components
        assert not settings_reader.overridden_items


@pytest.mark.parametrize("python_version", ["3.9", "3.10"])
@pytest.mark.parametrize("implementation_name", ["cpython", "pypy"])
@pytest.mark.parametrize("platform_system", ["darwin", "linux"])
def test_skbuild_overrides_any_mixed(
    implementation_name: str,
    platform_system: str,
    python_version: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "sys.implementation", type("Mock", (), {"name": implementation_name})
    )
    monkeypatch.setattr("sys.platform", platform_system)
    monkeypatch.setattr("sys.version_info", (*map(int, python_version.split(".")), 0))

    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.any = {implementation-name = "pypy", platform-system = "darwin"}
            if.python-version = ">=3.10"
            editable.verbose = false
            install.components = ["headers"]
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings

    if python_version == "3.10" and (
        implementation_name == "pypy" or platform_system == "darwin"
    ):
        assert not settings.editable.verbose
        assert settings.install.components == ["headers"]
    else:
        assert settings.editable.verbose
        assert not settings.install.components
        assert not settings_reader.overridden_items


@pytest.mark.parametrize("implementation_name", ["cpython", "pypy"])
@pytest.mark.parametrize("platform_system", ["darwin", "linux"])
def test_skbuild_overrides_not(
    implementation_name: str,
    platform_system: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "sys.implementation", type("Mock", (), {"name": implementation_name})
    )
    monkeypatch.setattr("sys.platform", platform_system)

    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.not.implementation-name = "pypy"
            if.not.platform-system = "darwin"
            install.components = ["headers"]
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings

    if implementation_name == "cpython" and platform_system == "linux":
        assert settings.install.components == ["headers"]
        record = settings_reader.overridden_items["install.components"]
        assert record.passed_all is None
        assert record.passed_any is None
        assert record.passed_not is not None
        assert set(record.passed_not) == {"implementation-name", "platform-system"}
    else:
        assert not settings.install.components
        assert not settings_reader.overridden_items


@pytest.mark.parametrize("python_version", ["3.9", "3.10"])
@pytest.mark.parametrize("platform_system", ["darwin", "linux"])
def test_skbuild_overrides_not_mixed(
    platform_system: str,
    python_version: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("sys.platform", platform_system)
    monkeypatch.setattr("sys.version_info", (*map(int, python_version.split(".")), 0))

    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.python-version = ">=3.10"
            if.not.platform-system = "darwin"
            install.components = ["headers"]
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings

    if python_version == "3.10" and platform_system == "linux":
        assert settings.install.components == ["headers"]
    else:
        assert not settings.install.components
        assert not settings_reader.overridden_items


def test_skbuild_overrides_not_config_setting(tmp_path: Path):
    # if.not must resolve if.config-setting against the same declared
    # config-settings that if and if.any see; otherwise every declared key
    # looks undeclared and the override raises instead of matching.
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build.config-setting."zmq.debug"]
            type = "bool"
            default = false

            [[tool.scikit-build.overrides]]
            if.not.config-setting = {"zmq.debug" = true}
            install.components = ["headers"]
            """
        ),
        encoding="utf-8",
    )

    # The condition matches, so if.not rejects the override.
    settings_reader = SettingsReader.from_file(pyproject_toml, {"zmq.debug": "true"})
    assert not settings_reader.settings.install.components
    assert not settings_reader.overridden_items

    # The condition does not match, so if.not applies it.
    settings_reader = SettingsReader.from_file(pyproject_toml, {"zmq.debug": "false"})
    assert settings_reader.settings.install.components == ["headers"]


def test_skbuild_overrides_not_unknown(tmp_path: Path):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.not.not-real = true
            install.components = ["headers"]
            """
        ),
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match="Unknown overrides: not_real"):
        SettingsReader.from_file(pyproject_toml)


@pytest.mark.parametrize("platform_node", ["thismatch", "matchthat"])
def test_skbuild_overrides_platnode(
    platform_node: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("platform.node", lambda: platform_node)
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.platform-node = "^match"
            experimental = true
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings

    if platform_node == "matchthat":
        assert settings.experimental
    else:
        assert not settings.experimental
        assert not settings_reader.overridden_items


@pytest.mark.parametrize("platform_machine", ["x86_64", "x86_32", "other"])
def test_skbuild_overrides_regex(
    platform_machine: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("platform.machine", lambda: platform_machine)

    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build]
            install.components = ["default"]

            [[tool.scikit-build.overrides]]
            if = {platform_machine = "x86_.*"}
            install.components = ["headers"]

            [[tool.scikit-build.overrides]]
            if = {platform_machine = "x86_32"}
            install.components = ["headers_32"]
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings
    overridden_item = settings_reader.overridden_items.get("install.components")

    if platform_machine == "x86_64":
        assert settings.install.components == ["headers"]
        assert len(settings_reader.overridden_items) == 1
        assert overridden_item
        assert overridden_item.key == "components"
        assert overridden_item.original_value == ["default"]
        assert overridden_item.value == ["headers"]
    elif platform_machine == "x86_32":
        assert settings.install.components == ["headers_32"]
        assert len(settings_reader.overridden_items) == 1
        assert overridden_item
        assert overridden_item.key == "components"
        assert overridden_item.original_value == ["default"]
        assert overridden_item.value == ["headers_32"]
    else:
        assert settings.install.components == ["default"]
        assert not settings_reader.overridden_items


def test_skbuild_overrides_no_if(
    tmp_path: Path,
):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            minimum-version="0.1"
            """
        ),
        encoding="utf-8",
    )

    with pytest.raises(KeyError, match="At least one 'if' override must be provided"):
        SettingsReader.from_file(pyproject_toml)


@pytest.mark.parametrize(
    ("toml", "match"),
    [
        (
            '[tool.scikit-build.overrides]\nif.platform-system = "darwin"\n',
            r"'overrides' must be an array of tables",
        ),
        (
            '[[tool.scikit-build.overrides]]\nif = "darwin"\n',
            r"'if' override must be a table",
        ),
    ],
    ids=["table", "if-string"],
)
def test_skbuild_overrides_wrong_shape(tmp_path: Path, toml: str, match: str):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(toml + 'build-dir = "build-mac"\n', encoding="utf-8")

    with pytest.raises(TypeError, match=match):
        SettingsReader.from_file(pyproject_toml)


@pytest.mark.parametrize(
    ("condition", "match"),
    [
        (
            'python-version = "3.12"',
            r"'overrides\[0\]\.if\.python-version' override must be a version specifier like '>=3\.12', not '3\.12'",
        ),
        (
            "python-version = 3.12",
            r"'overrides\[0\]\.if\.python-version' override must be a version specifier like '>=3\.12', not 3\.12",
        ),
        (
            'system-cmake = "3.15"',
            r"'overrides\[0\]\.if\.system-cmake' override must be a version specifier",
        ),
        (
            'platform-system = "*linux*"',
            r"'overrides\[0\]\.if\.platform-system' override is not a valid regex: '\*linux\*'",
        ),
        (
            'platform-system = ["linux", "darwin"]',
            r"'overrides\[0\]\.if\.platform-system' override must be a regex string, not \['linux', 'darwin'\]",
        ),
        (
            "env.SKB_TEST_VAR = 3",
            r"'overrides\[0\]\.if\.env\.SKB_TEST_VAR' override must be a regex string, not 3",
        ),
        (
            'env.SKB_TEST_VAR = "*"',
            r"'overrides\[0\]\.if\.env\.SKB_TEST_VAR' override is not a valid regex",
        ),
        (
            'any.platform-system = "*linux*"',
            r"'overrides\[0\]\.if\.any\.platform-system' override is not a valid regex",
        ),
        (
            'not.platform-system = "*linux*"',
            r"'overrides\[0\]\.if\.not\.platform-system' override is not a valid regex",
        ),
    ],
    ids=[
        "bare-version",
        "float",
        "system-cmake",
        "glob",
        "list",
        "env-int",
        "env-glob",
        "any",
        "not",
    ],
)
@pytest.mark.parametrize("env_set", [True, False], ids=["env-set", "env-unset"])
def test_skbuild_overrides_bad_condition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    condition: str,
    match: str,
    env_set: bool,
):
    if env_set:
        monkeypatch.setenv("SKB_TEST_VAR", "1")
    else:
        monkeypatch.delenv("SKB_TEST_VAR", raising=False)
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        f'[[tool.scikit-build.overrides]]\nif.{condition}\nbuild-dir = "build"\n',
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match=match):
        SettingsReader.from_file(pyproject_toml)


def test_skbuild_overrides_bad_condition_index(tmp_path: Path):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.platform-system = ".*"
            build-dir = "build"

            [[tool.scikit-build.overrides]]
            if.any.platform-system = "*linux*"
            build-dir = "build2"
            """
        ),
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match=r"'overrides\[1\]\.if\.any\.platform-system'"):
        SettingsReader.from_file(pyproject_toml)


@pytest.mark.parametrize("value", [None, "bundled"], ids=["unset", "set"])
def test_skbuild_overrides_bad_config_setting_regex(tmp_path: Path, value: str | None):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build.config-setting."zmq.prefix"]
            help = "Prefix"

            [[tool.scikit-build.overrides]]
            if.config-setting."zmq.prefix" = "*opt*"
            build-dir = "build"
            """
        ),
        encoding="utf-8",
    )

    config_settings = {} if value is None else {"zmq.prefix": value}
    with pytest.raises(
        TypeError,
        match=r"'overrides\[0\]\.if\.config-setting\.zmq\.prefix' override is not a valid regex",
    ):
        SettingsReader.from_file(pyproject_toml, config_settings)


def test_skbuild_overrides_empty_if(
    tmp_path: Path,
):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if = {}
            minimum-version="0.1"
            """
        ),
        encoding="utf-8",
    )

    with pytest.raises(KeyError, match="At least one 'if' override must be provided"):
        SettingsReader.from_file(pyproject_toml)


def test_skbuild_overrides_invalid_key(
    tmp_path: Path,
):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if = {python_version = ">=3"}
            invalid-key = "Hi"
            """
        ),
        encoding="utf-8",
    )

    settings = SettingsReader.from_file(pyproject_toml)
    with pytest.raises(SystemExit):
        settings.validate_may_exit()


@pytest.mark.parametrize("regex", ["is", "this", "^this", "string$"])
def test_regex_match(regex: str):
    assert regex_match("this_is_a_string", regex, "if.state")


@pytest.mark.parametrize("regex", ["^string", "this$", "other"])
def test_not_regex_match(regex: str):
    assert not regex_match("this_is_a_string", regex, "if.state")


@pytest.mark.parametrize("envvar", ["BAR", "", None])
def test_skbuild_env(
    envvar: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    if envvar is None:
        monkeypatch.delenv("FOO", raising=False)
    else:
        monkeypatch.setenv("FOO", envvar)

    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.env.FOO = "BAR"
            sdist.cmake = true
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings

    if envvar == "BAR":
        assert settings.sdist.cmake
    else:
        assert not settings.sdist.cmake


@pytest.mark.parametrize("envvar", ["tRUE", "3", "0", "", None])
def test_skbuild_env_bool(
    envvar: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    if envvar is None:
        monkeypatch.delenv("FOO", raising=False)
    else:
        monkeypatch.setenv("FOO", envvar)

    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.env.FOO = true
            sdist.cmake = true
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings

    if envvar in {"tRUE", "3"}:
        assert settings.sdist.cmake
    else:
        assert not settings.sdist.cmake


@pytest.mark.parametrize("envvar", ["random", "FalSE", "", "0", None])
def test_skbuild_env_negative_bool(
    envvar: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    if envvar is None:
        monkeypatch.delenv("FOO", raising=False)
    else:
        monkeypatch.setenv("FOO", envvar)

    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.env.FOO = false
            sdist.cmake = true
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings

    if envvar == "random":
        assert not settings.sdist.cmake
    else:
        assert settings.sdist.cmake


@pytest.mark.parametrize("foo", ["true", "false"])
@pytest.mark.parametrize("bar", ["true", "false"])
@pytest.mark.parametrize("use_any", [True, False])
def test_skbuild_env_bool_all_any(
    foo: str, bar: str, use_any: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FOO", foo)
    monkeypatch.setenv("BAR", bar)

    any_str = ".any" if use_any else ""
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            f"""\
            [[tool.scikit-build.overrides]]
            if{any_str}.env.FOO = true
            if{any_str}.env.BAR = true
            sdist.cmake = true
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml)
    settings = settings_reader.settings

    if (foo == "true" and bar == "true") or (
        use_any and (foo == "true" or bar == "true")
    ):
        assert settings.sdist.cmake
    else:
        assert not settings.sdist.cmake
        assert not settings_reader.overridden_items


@pytest.mark.parametrize("state", ["wheel", "sdist"])
def test_skbuild_overrides_state(state: str, tmp_path: Path):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            f"""\
            [[tool.scikit-build.overrides]]
            if.state = "{state}"
            experimental = true
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml, state="wheel")
    settings = settings_reader.settings

    if state == "wheel":
        assert settings.experimental
    else:
        assert not settings.experimental
        assert not settings_reader.overridden_items


@pytest.mark.parametrize("inherit", ["none", "append", "prepend"])
def test_skbuild_overrides_inherit(inherit: str, tmp_path: Path):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            f"""\
            [tool.scikit-build]
            cmake.args = ["a", "b"]
            build.targets = ["a", "b"]
            wheel.packages = ["a", "b"]
            wheel.license-files = ["a.txt", "b.txt"]
            wheel.exclude = ["x", "y"]
            install.components = ["a", "b"]
            cmake.define = {{a="A", b="B"}}

            [[tool.scikit-build.overrides]]
            if.state = "wheel"
            inherit.cmake.args = "{inherit}"
            inherit.build.targets = "{inherit}"
            inherit.wheel.packages = "{inherit}"
            inherit.wheel.license-files = "{inherit}"
            inherit.wheel.exclude = "{inherit}"
            inherit.install.components = "{inherit}"
            inherit.cmake.define = "{inherit}"
            cmake.args = ["c", "d"]
            build.targets = ["c", "d"]
            wheel.packages = ["c", "d"]
            wheel.license-files = ["c.txt", "d.txt"]
            wheel.exclude = ["xx", "yy"]
            install.components = ["c", "d"]
            cmake.define = {{b="X", c="C"}}
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml, state="wheel")
    settings = settings_reader.settings

    if inherit == "none":
        assert settings.cmake.args == ["c", "d"]
        assert settings.build.targets == ["c", "d"]
        assert settings.wheel.packages == ["c", "d"]
        assert settings.wheel.license_files == ["c.txt", "d.txt"]
        assert settings.wheel.exclude == ["xx", "yy"]
        assert settings.install.components == ["c", "d"]
        assert settings.cmake.define == {"b": "X", "c": "C"}
    elif inherit == "append":
        assert settings.cmake.args == ["a", "b", "c", "d"]
        assert settings.build.targets == ["a", "b", "c", "d"]
        assert settings.wheel.packages == ["a", "b", "c", "d"]
        assert settings.wheel.license_files == ["a.txt", "b.txt", "c.txt", "d.txt"]
        assert settings.wheel.exclude == ["x", "y", "xx", "yy"]
        assert settings.install.components == ["a", "b", "c", "d"]
        assert settings.cmake.define == {"a": "A", "b": "X", "c": "C"}
    elif inherit == "prepend":
        assert settings.cmake.args == ["c", "d", "a", "b"]
        assert settings.build.targets == ["c", "d", "a", "b"]
        assert settings.wheel.packages == ["c", "d", "a", "b"]
        assert settings.wheel.license_files == ["c.txt", "d.txt", "a.txt", "b.txt"]
        assert settings.wheel.exclude == ["xx", "yy", "x", "y"]
        assert settings.install.components == ["c", "d", "a", "b"]
        assert settings.cmake.define == {"a": "A", "b": "B", "c": "C"}


@pytest.mark.parametrize("inherit", ["none", "append", "prepend"])
def test_skbuild_overrides_inherit_force_include(inherit: str, tmp_path: Path):
    """Free-form dicts (force-include, whose keys are file paths with dots and
    slashes) follow the same inherit rules as cmake.define: append/prepend merge
    the base and override tables, while none replaces the base outright."""
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            f"""\
            [tool.scikit-build.sdist.force-include]
            "a/b.txt" = "A"
            "c.d.txt" = "B"

            [tool.scikit-build.wheel.force-include]
            "a/b.txt" = "A"
            "c.d.txt" = "B"

            [[tool.scikit-build.overrides]]
            if.state = "wheel"
            inherit.sdist.force-include = "{inherit}"
            inherit.wheel.force-include = "{inherit}"
            sdist.force-include."c.d.txt" = "X"
            sdist.force-include."e/f.txt" = "C"
            wheel.force-include."c.d.txt" = "X"
            wheel.force-include."e/f.txt" = "C"
            """
        ),
        encoding="utf-8",
    )

    settings = SettingsReader.from_file(pyproject_toml, state="wheel").settings

    if inherit == "none":
        # The whole table is replaced; the base "a/b.txt" entry is dropped.
        expected = {"c.d.txt": "X", "e/f.txt": "C"}
    elif inherit == "append":
        # Merged, with the override winning the "c.d.txt" conflict.
        expected = {"a/b.txt": "A", "c.d.txt": "X", "e/f.txt": "C"}
    else:  # prepend
        # Merged, with the base winning the "c.d.txt" conflict.
        expected = {"a/b.txt": "A", "c.d.txt": "B", "e/f.txt": "C"}

    assert settings.sdist.force_include == expected
    assert settings.wheel.force_include == expected


def test_skbuild_overrides_force_include_default_replaces(tmp_path: Path):
    """Without an inherit entry the override replaces the whole force-include
    table rather than merging into it (the default mode is "none")."""
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build.wheel.force-include]
            "a/b.txt" = "A"
            "c.d.txt" = "B"

            [[tool.scikit-build.overrides]]
            if.state = "wheel"
            wheel.force-include."e/f.txt" = "C"
            """
        ),
        encoding="utf-8",
    )

    settings = SettingsReader.from_file(pyproject_toml, state="wheel").settings
    assert settings.wheel.force_include == {"e/f.txt": "C"}


def test_skbuild_overrides_inherit_with_scalar_key(tmp_path: Path):
    """An override mixing inherit.<table>.<key> with a top-level scalar key
    must not crash (previously asserted the whole inherit table was empty)."""
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build]
            cmake.args = ["a", "b"]

            [[tool.scikit-build.overrides]]
            if.state = "wheel"
            inherit.cmake.args = "append"
            build-dir = "mybuild"
            cmake.args = ["c", "d"]
            """
        ),
        encoding="utf-8",
    )

    settings_reader = SettingsReader.from_file(pyproject_toml, state="wheel")
    settings = settings_reader.settings
    assert settings.cmake.args == ["a", "b", "c", "d"]
    assert settings.build_dir == "mybuild"


def test_skbuild_overrides_in_extra_settings(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
):
    """An override-only field set via an [[overrides]] block in extra_settings
    must validate just like the equivalent override in pyproject.toml (#1261)."""
    caplog.set_level(logging.WARNING)
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build]
            strict-config = true
            """
        ),
        encoding="utf-8",
    )

    extra_settings = {
        "overrides": [
            {
                "if": {"state": "wheel"},
                "wheel": {"tags": ["cp312-abi3-win_amd64"]},
            }
        ]
    }

    settings_reader = SettingsReader.from_file(
        pyproject_toml,
        state="wheel",
        extra_settings=extra_settings,
    )
    settings_reader.validate_may_exit()
    assert settings_reader.settings.wheel.tags == ["cp312-abi3-win_amd64"]
    assert not [r for r in caplog.records if "hard-coded" in str(r.msg)]


@pytest.mark.parametrize("from_sdist", [True, False])
def test_skbuild_overrides_from_sdist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, from_sdist: bool
):
    pyproject_toml = (
        tmp_path / ("from_sdist" if from_sdist else "not_from_sdist") / "pyproject.toml"
    )
    pyproject_toml.parent.mkdir(exist_ok=True)

    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build]
            cmake.version = ">=3.15"
            wheel.cmake = false
            sdist.cmake = false

            [[tool.scikit-build.overrides]]
            if.from-sdist = false
            wheel.cmake = true

            [[tool.scikit-build.overrides]]
            if.from-sdist = true
            sdist.cmake = true
            """
        ),
        encoding="utf-8",
    )

    if from_sdist:
        pyproject_toml.parent.joinpath("PKG-INFO").touch(exist_ok=True)

    monkeypatch.chdir(pyproject_toml.parent)

    settings_reader = SettingsReader.from_file(pyproject_toml, state="wheel")
    settings = settings_reader.settings

    assert settings.wheel.cmake != from_sdist
    assert settings.sdist.cmake == from_sdist


def test_failed_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build]
            wheel.cmake = false
            sdist.cmake = false

            [[tool.scikit-build.overrides]]
            if.failed = true
            wheel.cmake = true

            [[tool.scikit-build.overrides]]
            if.failed = false
            sdist.cmake = true
            """
        ),
        encoding="utf-8",
    )

    monkeypatch.chdir(tmp_path)

    settings_reader = SettingsReader.from_file(pyproject_toml, retry=False)
    settings = settings_reader.settings
    assert not settings.wheel.cmake
    assert settings.sdist.cmake

    settings_reader = SettingsReader.from_file(pyproject_toml, retry=True)
    settings = settings_reader.settings
    assert settings.wheel.cmake
    assert not settings.sdist.cmake


@pytest.mark.parametrize("sys_tag", ["win32", "linux"])
def test_wheel_platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sys_tag: str):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build]
            wheel.cmake = false

            [[tool.scikit-build.overrides]]
            if.cmake-wheel = true
            wheel.cmake = true
            """
        ),
        encoding="utf-8",
    )

    monkeypatch.chdir(tmp_path)

    monkeypatch.setattr(
        "packaging.tags.sys_tags",
        lambda: [packaging.tags.Tag("cp313", "cp313", sys_tag)],
    )

    settings_reader = SettingsReader.from_file(pyproject_toml, retry=False)
    settings = settings_reader.settings
    assert settings.wheel.cmake == (sys_tag == "win32")


@pytest.mark.parametrize("cmake_version", ["3.21", "3.27"])
@pytest.mark.usefixtures("protect_get_requires")
def test_system_cmake(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cmake_version: str | None,
    fp: FakeProcess,
) -> None:
    if cmake_version:
        fp.register(
            [Path("cmake/path"), "-E", "capabilities"],
            stdout=f'{{"version":{{"string": "{cmake_version}"}}}}',
        )

    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build]
            wheel.cmake = false

            [[tool.scikit-build.overrides]]
            if.system-cmake = ">=3.24"
            wheel.cmake = true
            """
        ),
        encoding="utf-8",
    )

    monkeypatch.chdir(tmp_path)

    settings_reader = SettingsReader.from_file(pyproject_toml, retry=False)
    settings = settings_reader.settings
    assert settings.wheel.cmake == (cmake_version == "3.27")


def test_free_threaded_override(tmp_path: Path):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build]
            wheel.cmake = false

            [[tool.scikit-build.overrides]]
            if.abi-flags = "t"
            wheel.cmake = true
            """
        )
    )

    settings_reader = SettingsReader.from_file(pyproject_toml, state="wheel")
    settings = settings_reader.settings
    assert settings.wheel.cmake == bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


@pytest.mark.parametrize("version", ["0.9", "0.10"])
def test_skbuild_overrides_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str
):
    monkeypatch.setattr(
        scikit_build_core.settings.skbuild_overrides, "__version__", version
    )
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build]
            wheel.cmake = false

            [[tool.scikit-build.overrides]]
            if.scikit-build-version = ">=0.10"
            wheel.cmake = true
            """
        )
    )

    settings_reader = SettingsReader.from_file(pyproject_toml, state="wheel")
    settings = settings_reader.settings
    if version == "0.10":
        assert settings.wheel.cmake
    else:
        assert not settings.wheel.cmake


def test_skbuild_overrides_unmatched_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        scikit_build_core.settings.skbuild_overrides, "__version__", "0.10"
    )
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.scikit-build-version = "<0.10"
            if.is-not-real = true
            also-not-real = true
            """
        )
    )

    settings = SettingsReader.from_file(pyproject_toml)
    settings.validate_may_exit()


def test_skbuild_overrides_matched_version_if(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        scikit_build_core.settings.skbuild_overrides, "__version__", "0.10"
    )
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.scikit-build-version = ">=0.10"
            if.is-not-real = true
            """
        )
    )

    with pytest.raises(TypeError, match="is_not_real"):
        SettingsReader.from_file(pyproject_toml)


def test_skbuild_overrides_matched_version_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(
        scikit_build_core.settings.skbuild_overrides, "__version__", "0.10"
    )
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.scikit-build-version = ">=0.10"
            not-real = true
            """
        )
    )

    settings = SettingsReader.from_file(pyproject_toml)
    with pytest.raises(SystemExit):
        settings.validate_may_exit()

    assert "not-real" in capsys.readouterr().out


def test_skbuild_overrides_matched_version_if_any(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        scikit_build_core.settings.skbuild_overrides, "__version__", "0.9"
    )
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.any.scikit-build-version = ">=0.10"
            if.any.not-real = true
            also-not-real = true
            """
        )
    )

    settings = SettingsReader.from_file(pyproject_toml)
    settings.validate_may_exit()


def test_skbuild_overrides_matched_version_if_any_dual(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        scikit_build_core.settings.skbuild_overrides, "__version__", "0.9"
    )
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.scikit-build-version = ">=0.10"
            if.any.not-real = true
            if.any.python-version = ">=3.8"
            also-not-real = true
            """
        )
    )

    settings = SettingsReader.from_file(pyproject_toml)
    settings.validate_may_exit()


def test_skbuild_overrides_matched_version_if_any_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        scikit_build_core.settings.skbuild_overrides, "__version__", "0.10"
    )
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.any.scikit-build-version = ">=0.10"
            if.any.not-real = true
            if.python-version = ">=3.8"
            experimental = true
            """
        )
    )

    with pytest.raises(TypeError, match="not_real"):
        SettingsReader.from_file(pyproject_toml)


@pytest.mark.parametrize("from_sdist", [True, False])
def test_skbuild_overrides_force_include_from_sdist(
    from_sdist: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """wheel.force-include entries merge across a from-sdist override (the
    documented recipe for redirecting an external source to its vendored copy)."""
    monkeypatch.chdir(tmp_path)
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.from-sdist = false
            wheel.force-include."../outside.txt" = "pkg/blob.txt"

            [[tool.scikit-build.overrides]]
            if.from-sdist = true
            wheel.force-include."vendored/blob.txt" = "pkg/blob.txt"
            """
        ),
        encoding="utf-8",
    )
    if from_sdist:
        (tmp_path / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: pkg\n")

    settings = SettingsReader.from_file(pyproject_toml, state="wheel").settings

    if from_sdist:
        assert settings.wheel.force_include == {"vendored/blob.txt": "pkg/blob.txt"}
    else:
        assert settings.wheel.force_include == {"../outside.txt": "pkg/blob.txt"}


CONFIG_SETTING_PYPROJECT = dedent(
    """\
    [tool.scikit-build.config-setting."zmq.libzmq"]
    help = "Where libzmq comes from"
    env = "ZMQ_LIBZMQ"
    default = "system"

    [[tool.scikit-build.overrides]]
    if.config-setting."zmq.libzmq" = "bundled"
    cmake.define.ZMQ_LIBZMQ = "ON"
    """
)


@pytest.mark.parametrize("source", ["conf", "env"])
def test_override_config_setting(
    source: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """-C and the bound env var must behave identically in if.config-setting."""
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(CONFIG_SETTING_PYPROJECT, encoding="utf-8")

    config_settings = {}
    if source == "conf":
        config_settings["zmq.libzmq"] = "bundled"
    else:
        monkeypatch.setenv("ZMQ_LIBZMQ", "bundled")

    settings = SettingsReader.from_file(pyproject_toml, config_settings).settings
    assert settings.cmake.define["ZMQ_LIBZMQ"] == "ON"


def test_override_config_setting_default_no_match(tmp_path: Path):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(CONFIG_SETTING_PYPROJECT, encoding="utf-8")

    settings = SettingsReader.from_file(pyproject_toml).settings
    assert "ZMQ_LIBZMQ" not in settings.cmake.define


def test_override_config_setting_regex(tmp_path: Path):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build.config-setting."zmq.prefix"]
            help = "Prefix"

            [[tool.scikit-build.overrides]]
            if.config-setting."zmq.prefix" = "^/opt/"
            cmake.define.FROM_OPT = "ON"
            """
        ),
        encoding="utf-8",
    )

    settings = SettingsReader.from_file(
        pyproject_toml, {"zmq.prefix": "/opt/zmq"}
    ).settings
    assert settings.cmake.define["FROM_OPT"] == "ON"

    settings = SettingsReader.from_file(pyproject_toml, {"zmq.prefix": "/usr"}).settings
    assert "FROM_OPT" not in settings.cmake.define

    # Unset never matches a string condition
    settings = SettingsReader.from_file(pyproject_toml).settings
    assert "FROM_OPT" not in settings.cmake.define


@pytest.mark.parametrize(
    ("value", "condition", "matched"),
    [
        ("on", "true", True),
        ("off", "true", False),
        ("on", "false", False),
        ("off", "false", True),
        (None, "false", True),
        (None, "true", False),
    ],
)
def test_override_config_setting_bool(
    value: str | None, condition: str, matched: bool, tmp_path: Path
):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            f"""\
            [tool.scikit-build.config-setting."zmq.bundled"]
            type = "bool"

            [[tool.scikit-build.overrides]]
            if.config-setting."zmq.bundled" = {condition}
            cmake.define.ZMQ_BUNDLED = "ON"
            """
        ),
        encoding="utf-8",
    )

    config_settings = {} if value is None else {"zmq.bundled": value}
    settings = SettingsReader.from_file(pyproject_toml, config_settings).settings
    assert ("ZMQ_BUNDLED" in settings.cmake.define) == matched


def test_override_config_setting_any(tmp_path: Path):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build.config-setting."zmq.libzmq"]
            default = "system"

            [[tool.scikit-build.overrides]]
            if.any.config-setting."zmq.libzmq" = "bundled"
            if.any.env.ZMQ_FORCE_BUNDLED = true
            cmake.define.ZMQ_LIBZMQ = "ON"
            """
        ),
        encoding="utf-8",
    )

    settings = SettingsReader.from_file(
        pyproject_toml, {"zmq.libzmq": "bundled"}
    ).settings
    assert settings.cmake.define["ZMQ_LIBZMQ"] == "ON"

    settings = SettingsReader.from_file(pyproject_toml).settings
    assert "ZMQ_LIBZMQ" not in settings.cmake.define


def test_override_config_setting_undeclared(tmp_path: Path):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.config-setting."zmq.libzmq" = "bundled"
            cmake.define.ZMQ_LIBZMQ = "ON"
            """
        ),
        encoding="utf-8",
    )

    with pytest.raises(TypeError, match=r"zmq\.libzmq"):
        SettingsReader.from_file(pyproject_toml)


def test_override_contributed_define_reference(tmp_path: Path):
    """An override can contribute a {config-setting = ...} define reference."""
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [tool.scikit-build.config-setting."zmq.prefix"]
            help = "Prefix"

            [[tool.scikit-build.overrides]]
            if.state = "wheel"
            cmake.define.ZMQ_PREFIX = {config-setting = "zmq.prefix"}
            """
        ),
        encoding="utf-8",
    )

    settings = SettingsReader.from_file(
        pyproject_toml, {"zmq.prefix": "/foo"}, state="wheel"
    ).settings
    assert settings.cmake.define["ZMQ_PREFIX"] == "/foo"


def test_override_may_not_set_config_setting(tmp_path: Path):
    pyproject_toml = tmp_path / "pyproject.toml"
    pyproject_toml.write_text(
        dedent(
            """\
            [[tool.scikit-build.overrides]]
            if.state = "wheel"
            config-setting."zmq.prefix" = {help = "sneaky"}
            """
        ),
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as exc:
        SettingsReader.from_file(pyproject_toml, state="wheel")
    assert exc.value.code == 7
