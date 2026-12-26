#!/usr/bin/env bash
# Rebuild the firmware and refresh prebuilt/. Only needed after a change to the source:
# flash.py uses the images in prebuilt/, so flashing needs no ESP-IDF.
#
# Uses idf.py if ESP-IDF is active in this shell, otherwise Docker.
set -euo pipefail
cd "$(dirname "$0")"

IDF_VERSION=v5.4.2
if command -v idf.py > /dev/null; then
  idf.py -B build -D SDKCONFIG=build/sdkconfig build
else
  docker run --rm -v "$PWD:/project" -w /project "espressif/idf:${IDF_VERSION}" \
    idf.py -B build -D SDKCONFIG=build/sdkconfig build
fi

mkdir -p prebuilt
cp build/bootloader/bootloader.bin build/partition_table/partition-table.bin \
   build/csi_node.bin prebuilt/
# tests/test_csi_node.py compares these with the source, so a forgotten rebuild shows up
sha256sum CMakeLists.txt sdkconfig.defaults main/* > prebuilt/SOURCE.sha256
echo "Updated prebuilt/. Flash a node with: python firmware/flash.py --port PORT --node-id 1"
