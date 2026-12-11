cmake_minimum_required(VERSION 3.15...4.4)

project(
  ${SKBUILD_PROJECT_NAME}
  LANGUAGES C
  VERSION ${SKBUILD_PROJECT_VERSION})

find_package(
  Python
  COMPONENTS Interpreter Development.SABIModule
  REQUIRED)

# On CPython 3.15+, FindPython can pick abi3t or a platform-tagged suffix that
# older CPython cannot import. Use the suffix scikit-build-core selected.
# Setuptools mode leaves SKBUILD_SABI_VERSION empty.
if(SKBUILD_SOABI AND Python_SOSABI)
  set(Python_SOSABI "${SKBUILD_SOABI}")
endif()

python_add_library(abi3_example MODULE abi3_example.c WITH_SOABI USE_SABI 3.10)

install(TARGETS abi3_example DESTINATION .)
