CC ?= cc
CFLAGS ?= -O2 -Wall -Wextra -std=c11 -D_POSIX_C_SOURCE=200809L
PYTHON ?= python3
PREFIX ?= $(HOME)/.local
# App files go to lib/; saved games live in ~/.local/share/kestrel, so uninstall never touches them.
APPDIR = $(PREFIX)/lib/kestrel

kestrel: engine.c polyglot_keys.h
	$(CC) $(CFLAGS) -o $@ engine.c -lpthread -lm

test: kestrel
	./test.sh
	$(PYTHON) book/test_book.py

# Rebuild the opening book from book/src/*.tsv (needs python-chess; evaluations are cached in book/evals.tsv)
book: kestrel
	$(PYTHON) book/build_book.py

install: kestrel
	install -d $(APPDIR)/pieces $(APPDIR)/book $(PREFIX)/bin $(PREFIX)/share/applications
	install -m 755 kestrel gui.py $(APPDIR)/
	install -m 644 pieces/*.png pieces/LICENSE $(APPDIR)/pieces/
	for f in book/book.bin book/openings.tsv; do [ ! -f $$f ] || install -m 644 $$f $(APPDIR)/book/; done
	printf '#!/bin/sh\nexec python3 "%s/gui.py" "$$@"\n' "$(APPDIR)" > $(PREFIX)/bin/kestrel-chess
	chmod 755 $(PREFIX)/bin/kestrel-chess
	sed 's|@APPDIR@|$(APPDIR)|g' kestrel.desktop > $(PREFIX)/share/applications/kestrel.desktop
	@echo "Installed. Open 'Kestrel Chess' from your app menu, or run: kestrel-chess"

uninstall:
	rm -rf $(APPDIR) $(PREFIX)/bin/kestrel-chess $(PREFIX)/share/applications/kestrel.desktop

clean:
	rm -f kestrel

.PHONY: test book install uninstall clean
