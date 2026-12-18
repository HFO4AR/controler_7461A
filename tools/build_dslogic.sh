#!/usr/bin/env bash
# 编译 DreamSourceLab 逻辑分析仪（DSLogic Plus 等）驱动：
#   third_party/DSView/libsigrok4DSL（DSView 官方，GPLv3）+ native/dslcap.c → native/build/libdslcap.so
# 依赖（Fedora）：sudo dnf install gcc glib2-devel libusb1-devel zlib-ng-compat-devel pkgconf
# 依赖（Debian/Ubuntu）：sudo apt install gcc libglib2.0-dev libusb-1.0-0-dev zlib1g-dev pkg-config
# 源码不存在时先运行 tools/fetch_dsview.sh 下载固定版本。
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)
DSV="$ROOT/third_party/DSView"
OUT="$ROOT/native/build"
RES="$ROOT/native/res"

if [ ! -f "$DSV/libsigrok4DSL/lib_main.c" ]; then
  echo "未找到 $DSV/libsigrok4DSL，先下载源码：bash tools/fetch_dsview.sh" >&2
  exit 1
fi
for p in glib-2.0 libusb-1.0 zlib; do
  pkg-config --exists "$p" || { echo "缺少开发包：$p（见脚本开头的安装命令）" >&2; exit 1; }
done

L="$DSV/libsigrok4DSL"
SRC=(
  "$L/version.c" "$L/strutil.c" "$L/std.c" "$L/session_driver.c" "$L/session.c" "$L/log.c"
  "$L/hwdriver.c" "$L/error.c" "$L/backend.c" "$L/output/output.c" "$L/input/input.c"
  "$L/hardware/demo/demo.c" "$L/input/in_binary.c" "$L/input/in_vcd.c" "$L/input/in_wav.c"
  "$L/output/csv.c" "$L/output/gnuplot.c" "$L/output/srzip.c" "$L/output/vcd.c"
  "$L/hardware/DSL/dslogic.c" "$L/hardware/common/usb.c" "$L/hardware/common/ezusb.c"
  "$L/trigger.c" "$L/dsdevice.c" "$L/hardware/DSL/dscope.c" "$L/hardware/DSL/command.c"
  "$L/hardware/DSL/dsl.c" "$L/lib_main.c"
  "$DSV/common/minizip/zip.c" "$DSV/common/minizip/unzip.c" "$DSV/common/minizip/ioapi.c"
  "$DSV/common/log/xlog.c"
)
# 有的系统在 /usr/local/include 里留着旧版 libusb.h（没有热插拔接口），会遮住系统版本；
# 这里生成一个转发头文件，强制使用 pkg-config 指向的 libusb。
mkdir -p "$OUT/inc/libusb-1.0"
USBH="$(pkg-config --variable=includedir libusb-1.0)/libusb-1.0/libusb.h"
[ -f "$USBH" ] || USBH="$(pkg-config --cflags-only-I libusb-1.0 | sed 's/-I//;s/ .*//')/libusb.h"
echo "#include \"$USBH\"" > "$OUT/inc/libusb-1.0/libusb.h"
echo "#include \"$USBH\"" > "$OUT/inc/libusb.h"
CFLAGS="-O2 -fPIC -fvisibility=default -w -std=gnu11 -D_GNU_SOURCE -I$OUT/inc -I$L -I$DSV/common $(pkg-config --cflags glib-2.0 libusb-1.0 zlib)"
LIBS="-L$(pkg-config --variable=libdir libusb-1.0) $(pkg-config --libs glib-2.0 libusb-1.0 zlib) -lpthread -lm -Wl,-rpath,$(pkg-config --variable=libdir libusb-1.0)"

mkdir -p "$OUT/obj" "$RES"
objs=()
for f in "${SRC[@]}"; do
  o="$OUT/obj/$(echo "${f#$DSV/}" | tr '/' '_' ).o"
  if [ ! -f "$o" ] || [ "$f" -nt "$o" ]; then
    echo "  CC  ${f#$ROOT/}"
    gcc $CFLAGS -c "$f" -o "$o"
  fi
  objs+=("$o")
done
echo "  CC  native/dslcap.c"
gcc $CFLAGS -Wall -c "$ROOT/native/dslcap.c" -o "$OUT/obj/dslcap.o"
echo "  LD  native/build/libdslcap.so"
gcc -shared -o "$OUT/libdslcap.so" "${objs[@]}" "$OUT/obj/dslcap.o" $LIBS -Wl,--no-undefined

# 固件 / FPGA 位流
cp -f "$DSV"/DSView/res/DSLogic*.bin "$DSV"/DSView/res/*.fw "$RES"/ 2>/dev/null || true
cp -f "$DSV"/DSView/res/*.dsc "$RES"/ 2>/dev/null || true
echo "完成：$OUT/libdslcap.so；资源文件在 $RES"
ls "$RES"
