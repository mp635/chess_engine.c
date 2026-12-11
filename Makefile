CC ?= cc
CFLAGS ?= -O2 -Wall -Wextra -std=c11 -D_POSIX_C_SOURCE=200809L
PYTHON ?= python3
PREFIX ?= $(HOME)/.local
# App files go to lib/; saved games live in ~/.local/share/kestrel, so uninstall never touches them.
APPDIR = $(PREFIX)/lib/kestrel

VERSION := $(shell cat VERSION)
ICON_SIZES = 32 48 64 128 256 512

kestrel: engine.c polyglot_keys.h VERSION
	$(CC) $(CFLAGS) -DKESTREL_VERSION='"$(VERSION)"' -o $@ engine.c -lpthread -lm $(LDFLAGS)

test: kestrel
	./test.sh
	$(PYTHON) book/test_book.py

# Rebuild the opening book from book/src/*.tsv (needs python-chess; evaluations are cached in book/evals.tsv)
book: kestrel
	$(PYTHON) book/build_book.py

install: kestrel
	install -d $(APPDIR)/pieces $(APPDIR)/book $(APPDIR)/assets $(PREFIX)/bin $(PREFIX)/share/applications
	install -m 755 kestrel gui.py $(APPDIR)/
	install -m 644 VERSION CREDITS.txt LICENSE $(APPDIR)/
	for d in pieces/*/; do install -d $(APPDIR)/$$d && install -m 644 $$d*.png $$d/LICENSE $(APPDIR)/$$d; done
	install -m 644 assets/kestrel-*.png $(APPDIR)/assets/
	for f in book/book.bin book/openings.tsv; do [ ! -f $$f ] || install -m 644 $$f $(APPDIR)/book/; done
	printf '#!/bin/sh\nexec python3 "%s/gui.py" "$$@"\n' "$(APPDIR)" > $(PREFIX)/bin/kestrel-chess
	chmod 755 $(PREFIX)/bin/kestrel-chess
	install -m 644 kestrel.desktop $(PREFIX)/share/applications/kestrel.desktop
	for n in $(ICON_SIZES); do install -Dm 644 assets/kestrel-$$n.png $(PREFIX)/share/icons/hicolor/$${n}x$${n}/apps/kestrel.png; done
	install -Dm 644 assets/kestrel.svg $(PREFIX)/share/icons/hicolor/scalable/apps/kestrel.svg
	-update-desktop-database -q $(PREFIX)/share/applications 2>/dev/null
	-gtk-update-icon-cache -q -t $(PREFIX)/share/icons/hicolor 2>/dev/null
	@echo "Installed. Open 'Kestrel' from your app menu, or run: kestrel-chess"

uninstall:
	rm -rf $(APPDIR) $(PREFIX)/bin/kestrel-chess $(PREFIX)/share/applications/kestrel.desktop
	rm -f $(PREFIX)/share/icons/hicolor/*/apps/kestrel.png $(PREFIX)/share/icons/hicolor/scalable/apps/kestrel.svg

# Standalone app for this OS, bundling Python and its libraries (see packaging/README.md)
dist: kestrel
	$(PYTHON) packaging/build.py

clean:
	rm -f kestrel

.PHONY: test book install uninstall dist clean

