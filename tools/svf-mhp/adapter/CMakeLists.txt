cmake_minimum_required(VERSION 3.20)
project(fm_function_mhp LANGUAGES C CXX)

find_package(SVF CONFIG REQUIRED)

add_executable(fm-function-mhp fm_function_mhp.cpp)
target_compile_features(fm-function-mhp PRIVATE cxx_std_17)
target_link_libraries(fm-function-mhp PRIVATE SVF::SvfCore SVF::SvfLLVM)
set_target_properties(
  fm-function-mhp
  PROPERTIES INSTALL_RPATH "$ORIGIN/../lib"
)

install(TARGETS fm-function-mhp RUNTIME DESTINATION bin)
