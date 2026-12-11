CC ?= cc
CFLAGS ?= -O2 -Wall -Wextra -std=c11 -D_POSIX_C_SOURCE=200809L

kestrel: engine.c
	$(CC) $(CFLAGS) -o $@ engine.c -lpthread

test: kestrel
	./test.sh

clean:
	rm -f kestrel
