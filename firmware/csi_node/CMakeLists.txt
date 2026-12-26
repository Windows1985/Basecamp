cmake_minimum_required(VERSION 3.16)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
# Build only what this firmware needs
set(COMPONENTS main)
set(PROJECT_VER "1.0")
project(csi_node)
