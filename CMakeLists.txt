# AVUI top-level build — convenience superbuild that delegates to cpp/.
cmake_minimum_required(VERSION 3.20)
project(avui VERSION 0.0.0 LANGUAGES CXX)

# Testing is enabled at the root so `ctest --test-dir build` sees the
# cpp/tests registrations.
enable_testing()

add_subdirectory(cpp)
