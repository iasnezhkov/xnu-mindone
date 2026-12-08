# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

SDK := $(shell xcrun --sdk iphoneos --show-sdk-path)
CC := $(shell xcrun --sdk iphoneos -f clang)
OUT_DIR ?= ../out/display
TARGET := $(OUT_DIR)/MindOneDisplay18.dylib
INSTALL_NAME := /var/jb/usr/lib/MindOneDisplay18.dylib

CFLAGS := -target arm64-apple-ios18.0 -isysroot $(SDK) -fobjc-arc -O2 -g \
	-Wall -Wextra -Werror -dynamiclib \
	-install_name $(INSTALL_NAME) \
	-current_version 1.0 -compatibility_version 1.0

LDFLAGS := -framework Foundation -framework CoreGraphics -framework IOKit

.PHONY: all clean verify

all: $(TARGET)

$(TARGET): MindOneDisplay18.m
	@mkdir -p $(dir $@)
	$(CC) $(CFLAGS) $< -o $@ $(LDFLAGS)
	codesign -s - -f $@

verify: $(TARGET)
	lipo -info $(TARGET)
	otool -hv $(TARGET)
	otool -L $(TARGET)
	@if otool -L $(TARGET) | grep -Eq '(UIKit|GameController|SpringBoard)'; then \
		echo "error: forbidden UIKit/GameController/SpringBoard link in $(TARGET)" >&2; \
		exit 1; \
	fi
	@if ! otool -hv $(TARGET) | awk '/ARM64/ { found = ($$3 == "ALL" || $$3 == "0") } END { exit(found ? 0 : 1) }'; then \
		echo "error: expected plain arm64 cpusubtype ALL in $(TARGET)" >&2; \
		exit 1; \
	fi
	codesign -dv --verbose=4 $(TARGET) 2>&1

clean:
	rm -f $(TARGET)
