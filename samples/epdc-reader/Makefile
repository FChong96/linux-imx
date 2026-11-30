# SPDX-License-Identifier: MIT
CC ?= cc
libreader-kms.so: kms.c
	$(CC) $(CPPFLAGS) $(CFLAGS) -O2 -Wall -Wextra -fPIC -shared -o $@ $< $(shell pkg-config --cflags --libs libdrm) $(LDFLAGS)
