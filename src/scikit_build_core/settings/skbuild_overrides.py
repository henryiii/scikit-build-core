from __future__ import annotations

__lazy_modules__ = {
    "packaging.specifiers",
    "pathlib",
    "platform",
    "re",
    "typing",
    f"{(__spec__.parent or '').rsplit('.', 1)[0]}",
    f"{(__spec__.parent or '').rsplit('.', 1)[0]}._logging",
    f"{(__spec__.parent or '').rsplit('.', 1)[0]}.builder._known_wheels",
    f"{(__spec__.parent or '').rsplit('.', 1)[0]}.builder.sysconfig",
    f"{(__spec__.parent or '').rsplit('.', 1)[0]}.cmake",
    f"{(__spec__.parent or '').rsplit('.', 1)[0]}.errors",
}

import dataclasses
import os
import platform
import re
import sys
from pathlib import Path
from typing import Any, Literal

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from .. import __version__
from .._logging import logger
from ..builder._known_wheels import is_known_platform, known_wheels
from ..builder.sysconfig import get_abi_flags
from ..cmake import CMake
from ..errors import CMakeNotFoundError

__all__ = ["OverrideRecord", "process_overrides"]


def __dir__() -> list[str]:
    return __all__


TYPE_CHECKING = False
if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclasses.dataclass
class OverrideRecord:
    """
    Record of the override action.

    Saves the original and final values, and the override reasons.
    """

    key: str
    """Settings key that is overridden."""

    original_value: Any | None
    """
    Original value in the pyproject table.

    If the pyproject table did not have the key, this is a ``None``.
    """

    value: Any
    """Final value."""

    passed_all: dict[str, str] | None
    """All if statements that passed (except the effective ``match_any``)."""

    passed_any: dict[str, str] | None
    """All if.any statements that passed."""

    passed_not: dict[str, str] | None
    """All if.not statements that passed, that is, that did not match."""


def strtobool(value: str) -> bool:
    """
    Converts a environment variable string into a boolean value.
    """
    if not value:
        return False
    value = value.lower()
    if value.isdigit():
        return bool(int(value))
    return value not in {"n", "no", "off", "false", "f"}


def specifier_set(match: str, key: str) -> SpecifierSet:
    """
    Parses the version specifier of the override condition ``key``.
    """
    if isinstance(match, str):
        try:
            return SpecifierSet(match)
        except InvalidSpecifier:
            pass
    msg = f"{key!r} override must be a version specifier like '>=3.12', not {match!r}"
    raise TypeError(msg)


def version_match(value: str, match: str, name: str, key: str) -> str:
    """
    Returns a non-empty string if a version matches a specifier.
    """
    matcher = specifier_set(match, key)
    did_match = matcher.contains(value)
    return f"{match!r} matched {name} {value}" if did_match else ""


def regex_compile(match: str, key: str) -> re.Pattern[str]:
    """
    Compiles the regex of the override condition ``key``.
    """
    if not isinstance(match, str):
        msg = f"{key!r} override must be a regex string, not {match!r}"
        raise TypeError(msg)
    try:
        return re.compile(match)
    except re.error as err:
        msg = f"{key!r} override is not a valid regex: {match!r} ({err})"
        raise TypeError(msg) from None


def regex_match(value: str, match: str, key: str) -> str:
    """
    Returns a non-empty string if a value matches a regex.
    """
    did_match = regex_compile(match, key).search(value) is not None
    return f"{match!r} matched {value!r}" if did_match else ""


def override_match(
    *,
    current_env: Mapping[str, str] | None,
    current_state: Literal[
        "sdist", "wheel", "editable", "metadata_wheel", "metadata_editable"
    ],
    has_dist_info: bool,
    retry: bool,
    where: str = "if",
    current_config_settings: Mapping[str, str | bool | None] | None = None,
    python_version: str | None = None,
    implementation_name: str | None = None,
    implementation_version: str | None = None,
    platform_system: str | None = None,
    platform_machine: str | None = None,
    platform_node: str | None = None,
    env: dict[str, str] | None = None,
    config_setting: dict[str, str | bool] | None = None,
    state: str | None = None,
    from_sdist: bool | None = None,
    failed: bool | None = None,
    system_cmake: str | None = None,
    cmake_wheel: bool | None = None,
    abi_flags: str | None = None,
    scikit_build_version: str | None = None,
    **unknown: Any,
) -> tuple[dict[str, str], set[str], dict[str, Any]]:
    """
    Check if the current environment matches the overrides. Returns a dict of
    passed matches, with reasons for values, and a set of non-matches.
    ``where`` is the location of the conditions, used in error messages.
    """

    passed_dict = {}
    failed_set: set[str] = set()

    if current_env is None:
        current_env = os.environ

    if scikit_build_version is not None:
        current_version = __version__
        match_msg = version_match(
            current_version,
            scikit_build_version,
            "scikit-build-core",
            f"{where}.scikit-build-version",
        )
        if match_msg:
            passed_dict["scikit-build-version"] = match_msg
        else:
            failed_set.add("scikit-build-version")

    if python_version is not None:
        current_python_version = ".".join(str(x) for x in sys.version_info[:2])
        match_msg = version_match(
            current_python_version, python_version, "Python", f"{where}.python-version"
        )
        if match_msg:
            passed_dict["python-version"] = match_msg
        else:
            failed_set.add("python-version")

    if implementation_name is not None:
        current_implementation_name = sys.implementation.name
        match_msg = regex_match(
            current_implementation_name,
            implementation_name,
            f"{where}.implementation-name",
        )
        if match_msg:
            passed_dict["implementation-name"] = match_msg
        else:
            failed_set.add("implementation-name")

    if implementation_version is not None:
        info = sys.implementation.version
        version = f"{info.major}.{info.minor}.{info.micro}"
        kind = info.releaselevel
        if kind != "final":
            version += f"{kind[0]}{info.serial}"
        match_msg = version_match(
            version,
            implementation_version,
            "Python implementation",
            f"{where}.implementation-version",
        )
        if match_msg:
            passed_dict["implementation-version"] = match_msg
        else:
            failed_set.add("implementation-version")

    if platform_system is not None:
        current_platform_system = sys.platform
        match_msg = regex_match(
            current_platform_system, platform_system, f"{where}.platform-system"
        )
        if match_msg:
            passed_dict["platform-system"] = match_msg
        else:
            failed_set.add("platform-system")

    if platform_machine is not None:
        current_platform_machine = platform.machine()
        match_msg = regex_match(
            current_platform_machine, platform_machine, f"{where}.platform-machine"
        )
        if match_msg:
            passed_dict["platform-machine"] = match_msg
        else:
            failed_set.add("platform-machine")

    if platform_node is not None:
        current_platform_node = platform.node()
        match_msg = regex_match(
            current_platform_node, platform_node, f"{where}.platform-node"
        )
        if match_msg:
            passed_dict["platform-node"] = match_msg
        else:
            failed_set.add("platform-node")

    if state is not None:
        match_msg = regex_match(current_state, state, f"{where}.state")
        if match_msg:
            passed_dict["state"] = match_msg
        else:
            failed_set.add("state")

    if failed is not None:
        if failed and retry:
            passed_dict["failed"] = "Previous run failed"
        elif not failed and not retry:
            passed_dict["failed"] = "Running on a fresh run"
        else:
            failed_set.add("failed")

    if from_sdist is not None:
        if has_dist_info:
            if from_sdist:
                passed_dict["from-sdist"] = "from sdist due to PKG-INFO"
            else:
                failed_set.add("from-sdist")
        elif not from_sdist:
            passed_dict["from-sdist"] = "not from sdist, no PKG-INFO"
        else:
            failed_set.add("from-sdist")

    if system_cmake is not None:
        try:
            cmake = CMake.default_search(
                version=specifier_set(system_cmake, f"{where}.system-cmake"),
                module=False,
                env=current_env,
            )
            passed_dict["system-cmake"] = (
                f"system cmake {cmake.version} found at {cmake.cmake_path} passing {system_cmake}"
            )
        except CMakeNotFoundError:
            failed_set.add("system-cmake")

    if cmake_wheel is not None:
        if is_known_platform(known_wheels("cmake")):
            passed_dict["cmake-wheel"] = "cmake wheel available on this platform"
        else:
            failed_set.add("cmake-wheel")

    if abi_flags is not None:
        current_abi_flags = get_abi_flags()
        match_msg = regex_match(current_abi_flags, abi_flags, f"{where}.abi-flags")
        if match_msg:
            passed_dict["abi-flags"] = match_msg
        else:
            failed_set.add("abi-flags")

    if env:
        for key, value in env.items():
            if isinstance(value, bool):
                if strtobool(current_env.get(key, "")) == value:
                    passed_dict[f"env.{key}"] = f"env {key} is {value}"
                else:
                    failed_set.add(f"env.{key}")
                continue
            # Check the regex before the presence check so that a bad value
            # fails on all machines.
            regex_compile(value, f"{where}.env.{key}")
            if key not in current_env:
                failed_set.add(f"env.{key}")
                continue
            match_msg = regex_match(current_env[key], value, f"{where}.env.{key}")
            if match_msg:
                passed_dict[f"env.{key}"] = f"env {key}: {match_msg}"
            else:
                failed_set.add(f"env.{key}")

    if config_setting:
        for cs_key, cs_match in config_setting.items():
            if current_config_settings is None or cs_key not in current_config_settings:
                msg = (
                    f"{where}.config-setting {cs_key!r} is not declared in"
                    " tool.scikit-build.config-setting"
                )
                raise TypeError(msg)
            cs_value = current_config_settings[cs_key]
            if isinstance(cs_match, bool):
                cs_bool = (
                    cs_value
                    if isinstance(cs_value, bool)
                    else strtobool(cs_value or "")
                )
                if cs_bool == cs_match:
                    passed_dict[f"config-setting.{cs_key}"] = (
                        f"config-setting {cs_key} is {cs_match}"
                    )
                else:
                    failed_set.add(f"config-setting.{cs_key}")
                continue
            regex_compile(cs_match, f"{where}.config-setting.{cs_key}")
            if cs_value is None:
                failed_set.add(f"config-setting.{cs_key}")
                continue
            cs_str = (
                ("true" if cs_value else "false")
                if isinstance(cs_value, bool)
                else cs_value
            )
            match_msg = regex_match(
                cs_str, cs_match, f"{where}.config-setting.{cs_key}"
            )
            if match_msg:
                passed_dict[f"config-setting.{cs_key}"] = (
                    f"config-setting {cs_key}: {match_msg}"
                )
            else:
                failed_set.add(f"config-setting.{cs_key}")

    if len(passed_dict) + len(failed_set) + len(unknown) < 1:
        msg = "At least one override must be provided"
        raise ValueError(msg)

    return passed_dict, failed_set, unknown


def inherit_join(
    value: list[str] | dict[str, str] | str | int | bool,
    previous: list[str] | dict[str, str] | str | int | bool | None,
    mode: str,
) -> list[str] | dict[str, str] | str | int | bool:
    if mode not in {"none", "append", "prepend"}:
        msg = "Only 'none', 'append', and 'prepend' supported for inherit"
        raise TypeError(msg)
    if mode == "none" or previous is None:
        return value
    if isinstance(previous, list) and isinstance(value, list):
        return [*previous, *value] if mode == "append" else [*value, *previous]
    if isinstance(previous, dict) and isinstance(value, dict):
        return previous | value if mode == "append" else value | previous
    msg = "Append/prepend modes can only be used on lists or dicts"
    raise TypeError(msg)


def record_override(
    *keys: str,
    value: Any,
    tool_skb: dict[str, Any],
    overridden_items: dict[str, OverrideRecord],
    passed_all: dict[str, str] | None,
    passed_any: dict[str, str] | None,
    passed_not: dict[str, str] | None,
) -> None:
    full_key = ".".join(keys)
    # Get the original_value to construct the record
    if full_key in overridden_items:
        # We found the original value from a previous override record
        original_value = overridden_items[full_key].original_value
    else:
        # Otherwise navigate the original pyproject table until we resolved all keys
        _dict_or_value = tool_skb
        keys_list = [*keys]
        while keys_list:
            k = keys_list.pop(0)
            if k not in _dict_or_value:
                # We hit a dead end so we imply the original_value was not set (`None`)
                original_value = None
                break
            _dict_or_value = _dict_or_value[k]
            if isinstance(_dict_or_value, dict):
                # If the value is a dict it is either the final value or we continue
                # to navigate it
                continue
            # Otherwise it should be the final value
            original_value = _dict_or_value
            if keys_list:
                msg = f"Could not navigate to the key {full_key} because {k} is a {type(_dict_or_value)}"
                raise TypeError(msg)
            break
        else:
            # We exhausted all keys so the current value should be the table key we are
            # interested in
            original_value = _dict_or_value
    # Now save the override record
    overridden_items[full_key] = OverrideRecord(
        key=keys[-1],
        original_value=original_value,
        value=value,
        passed_any=passed_any,
        passed_all=passed_all,
        passed_not=passed_not,
    )


def process_overrides(
    tool_skb: dict[str, Any],
    *,
    state: Literal["sdist", "wheel", "editable", "metadata_wheel", "metadata_editable"],
    retry: bool,
    env: Mapping[str, str] | None = None,
    config_settings: Mapping[str, str | bool | None] | None = None,
) -> tuple[set[str], dict[str, OverrideRecord]]:
    """
    Process overrides into the main dictionary if they match. Modifies the input
    dictionary. Must be run from the package directory.

    :return: A tuple of the set of matching overrides and a dict of changed keys and
      override record
    """
    has_dist_info = Path("PKG-INFO").is_file()

    global_matched: set[str] = set()
    overridden_items: dict[str, OverrideRecord] = {}
    overrides = tool_skb.pop("overrides", [])
    if not isinstance(overrides, list):
        msg = "'overrides' must be an array of tables ([[overrides]]), not a table"
        raise TypeError(msg)
    for index, override in enumerate(overrides):
        passed_any: dict[str, str] | None = None
        passed_all: dict[str, str] | None = None
        passed_not: dict[str, str] | None = None
        unknown: set[str] = set()
        failed_any: set[str] = set()
        failed_all: set[str] = set()
        matched_not: dict[str, str] = {}
        failed_not: set[str] = set()
        if_override = override.pop("if", None)
        if not if_override:
            msg = "At least one 'if' override must be provided"
            raise KeyError(msg)
        if not isinstance(if_override, dict):
            msg = "'if' override must be a table"
            raise TypeError(msg)
        if "any" in if_override:
            any_override = if_override.pop("any")
            select = {k.replace("-", "_"): v for k, v in any_override.items()}
            passed_any, failed_any, unknown_any = override_match(
                current_env=env,
                current_state=state,
                has_dist_info=has_dist_info,
                retry=retry,
                where=f"overrides[{index}].if.any",
                current_config_settings=config_settings,
                **select,
            )
            unknown |= set(unknown_any)

        if "not" in if_override:
            not_override = if_override.pop("not")
            select = {k.replace("-", "_"): v for k, v in not_override.items()}
            matched_not, failed_not, unknown_not = override_match(
                current_env=env,
                current_state=state,
                has_dist_info=has_dist_info,
                retry=retry,
                where=f"overrides[{index}].if.not",
                current_config_settings=config_settings,
                **select,
            )
            unknown |= set(unknown_not)
            # An if.not passes only if none of its conditions match
            passed_not = {k: f"{k} did not match" for k in sorted(failed_not)}

        inherit_override = override.pop("inherit", {})
        if not isinstance(inherit_override, dict):
            msg = "'inherit' override must be a table"
            raise TypeError(msg)

        select = {k.replace("-", "_"): v for k, v in if_override.items()}
        if select:
            passed_all, failed_all, unknown_all = override_match(
                current_env=env,
                current_state=state,
                has_dist_info=has_dist_info,
                retry=retry,
                where=f"overrides[{index}].if",
                current_config_settings=config_settings,
                **select,
            )
            unknown |= set(unknown_all)

        # Verify no unknown options are present unless scikit-build-version is specified
        passed_or_failed = {
            *(passed_all or {}),
            *(passed_any or {}),
            *matched_not,
            *failed_all,
            *failed_any,
            *failed_not,
        }
        if "scikit-build-version" not in passed_or_failed and unknown:
            msg = f"Unknown overrides: {', '.join(unknown)}"
            raise TypeError(msg)

        # If no overrides are passed, do nothing
        if passed_any is None and passed_all is None and passed_not is None:
            continue

        # If normal overrides are passed and one or more fails, do nothing
        if passed_all is not None and failed_all:
            continue

        # If any is passed, at least one always needs to pass.
        if passed_any is not None and not passed_any:
            continue

        # If not is passed, none of the conditions are allowed to match.
        if matched_not:
            continue

        local_matched = (
            set(passed_any or []) | set(passed_all or []) | set(passed_not or [])
        )
        global_matched |= local_matched
        if local_matched:
            if unknown:
                msg = f"Unknown overrides: {', '.join(unknown)}"
                raise TypeError(msg)

            all_str = " and ".join(
                [
                    *(passed_all or {}).values(),
                    *([" or ".join(passed_any.values())] if passed_any else []),
                    *(passed_not or {}).values(),
                ]
            )
            logger.info("Overrides {}", all_str)

            for key, value in override.items():
                inherit1 = inherit_override.get(key, {})
                if isinstance(value, dict):
                    for key2, value2 in value.items():
                        record_override(
                            *[key, key2],
                            value=value2,
                            tool_skb=tool_skb,
                            overridden_items=overridden_items,
                            passed_all=passed_all,
                            passed_any=passed_any,
                            passed_not=passed_not,
                        )
                        inherit2 = inherit1.get(key2, "none")
                        inner = tool_skb.get(key, {})
                        inner[key2] = inherit_join(
                            value2, inner.get(key2, None), inherit2
                        )
                        tool_skb[key] = inner
                else:
                    record_override(
                        key,
                        value=value,
                        tool_skb=tool_skb,
                        overridden_items=overridden_items,
                        passed_all=passed_all,
                        passed_any=passed_any,
                        passed_not=passed_not,
                    )
                    # ``inherit`` is keyed per-table; a non-dict top-level key
                    # has no nested inherit entry, so any inherit for it must be
                    # a plain string (e.g. for a list-valued top-level field).
                    inherit_for_key = inherit_override.get(key, "none")
                    tool_skb[key] = inherit_join(
                        value, tool_skb.get(key), inherit_for_key
                    )
    return global_matched, overridden_items
