cmake_minimum_required(VERSION 3.15...4.4)
project(${SKBUILD_PROJECT_NAME} LANGUAGES C)

find_package(
  Python
  COMPONENTS Interpreter Development.SABIModule
  REQUIRED)

# On CPython 3.15+, FindPython can pick abi3t or a platform-tagged suffix that
# older CPython cannot import. Use the suffix scikit-build-core selected.
if(SKBUILD_SABI_VERSION
   AND SKBUILD_SOABI
   AND Python_SOSABI)
  set(Python_SOSABI "${SKBUILD_SOABI}")
endif()

python_add_library(_core MODULE src/${SKBUILD_PROJECT_NAME}/_core.c WITH_SOABI
                   USE_SABI 3.10)

install(TARGETS _core DESTINATION ${SKBUILD_PROJECT_NAME})
