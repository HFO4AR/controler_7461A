#!/usr/bin/env bash
# 下载固定版本的 DSView 源码中本项目需要的部分到 third_party/DSView（不含 .git，不提交到仓库）。
#   libsigrok4DSL      —— 设备驱动（编译成 native/build/libdslcap.so）
#   common/            —— minizip、日志
#   libsigrokdecode4DSL/decoders —— 协议解码器（Python）
#   DSView/res         —— DSLogic 固件 / FPGA 位流
# DSView 为 GPLv3 许可，见 third_party/DSView/COPYING。
set -euo pipefail
cd "$(dirname "$0")/.."
COMMIT="${DSVIEW_COMMIT:-2e9e2c8e726df4ef5687d39b83d4f797cc44b574}"
URL="https://codeload.github.com/DreamSourceLab/DSView/tar.gz/$COMMIT"
DEST=third_party/DSView
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
echo "下载 DSView $COMMIT …"
curl -fL --retry 3 -o "$TMP/dsview.tgz" "$URL"
mkdir -p "$TMP/x"
tar xzf "$TMP/dsview.tgz" -C "$TMP/x"
SRC=$(find "$TMP/x" -maxdepth 1 -mindepth 1 -type d | head -1)
rm -rf "$DEST"
mkdir -p "$DEST/DSView/res" "$DEST/libsigrokdecode4DSL"
cp -r "$SRC/libsigrok4DSL" "$SRC/common" "$DEST/"
cp -r "$SRC/libsigrokdecode4DSL/decoders" "$DEST/libsigrokdecode4DSL/"
cp "$SRC/libsigrokdecode4DSL/COPYING" "$DEST/libsigrokdecode4DSL/" 2>/dev/null || true
cp "$SRC/COPYING" "$SRC/README.md" "$DEST/"
cp "$SRC"/DSView/res/DSLogic*.bin "$SRC"/DSView/res/*.fw "$SRC"/DSView/res/*.dsc "$SRC"/DSView/res/license.txt "$DEST/DSView/res/" 2>/dev/null || true
echo "$COMMIT" > "$DEST/COMMIT"
echo "完成：$DEST（$(du -sh "$DEST" | cut -f1)）。接着运行：bash tools/build_dslogic.sh"
