# SPDX-FileCopyrightText: 2026 MindOne Contributors
# SPDX-License-Identifier: MIT

SDK := $(shell xcrun --sdk iphoneos --show-sdk-path)
CC := $(shell xcrun --sdk iphoneos -f clang)
OUT_DIR ?= ../out/display
TARGET := $(OUT_DIR)/MindOneDisplay.dylib
INSTALL_NAME := /var/jb/usr/lib/MindOneDisplay.dylib

CFLAGS := -target arm64-apple-ios16.0 -isysroot $(SDK) -fobjc-arc -O2 -g \
	-Wall -Wextra -Werror -dynamiclib \
	-install_name $(INSTALL_NAME) \
	-current_version 1.0 -compatibility_version 1.0

LDFLAGS := -framework Foundation -framework CoreGraphics -framework IOKit

.PHONY: all clean verify

all: $(TARGET)

$(TARGET): MindOneDisplay.m
	@mkdir -p $(dir $@)
	$(CC) $(CFLAGS) $< -o $@ $(LDFLAGS)
	codesign -s - -f $@

verify: $(TARGET)
	lipo -info $(TARGET)
	otool -hv $(TARGET)
	otool -L $(TARGET)
	codesign -dv --verbose=4 $(TARGET) 2>&1

clean:
	rm -f $(TARGET)
