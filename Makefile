# Vinyl Bar: install without pip.
#
#   make install                      # into ~/.local (no sudo)
#   make install PREFIX=/usr/local    # system wide (needs sudo)
#   make uninstall [PREFIX=...]       # use the same PREFIX as install
#   make test                         # run the test suite
#
# Layout:
#   $(PREFIX)/share/vinyl-bar/vinyl_bar/    the Python package
#   $(PREFIX)/share/vinyl-bar/bin/vinyl-bar the launcher (bin/vinyl-bar)
#   $(PREFIX)/share/vinyl-bar/contrib/      Waybar and Hyprland snippets
#   $(PREFIX)/bin/vinyl-bar                 symlink to the launcher
#
# DESTDIR is supported for packagers. System dependencies (PyGObject, GTK 4,
# libadwaita, gtk4-layer-shell, requests) are not installed by this file;
# see packaging/DEPENDENCIES.md.

PREFIX ?= $(HOME)/.local
DESTDIR ?=
PYTHON ?= python3

BINDIR = $(DESTDIR)$(PREFIX)/bin
SHAREDIR = $(DESTDIR)$(PREFIX)/share/vinyl-bar
MARKER = .installed-by-vinyl-bar-make

.PHONY: all install uninstall test help

all: help

help:
	@echo "make install [PREFIX=~/.local]    install Vinyl Bar"
	@echo "make uninstall [PREFIX=~/.local]  remove it again"
	@echo "make test                         run the tests"

install:
	@if [ -e "$(SHAREDIR)/.git" ]; then \
		echo "make: $(SHAREDIR) is a git clone (the old install way)."; \
		echo "make: move it away first, e.g. mv $(SHAREDIR) $(SHAREDIR).old"; \
		exit 1; \
	fi
	@if [ -d "$(SHAREDIR)" ] && [ "$$(cd "$(SHAREDIR)" && pwd -P)" = "$$(pwd -P)" ]; then \
		echo "make: cannot install into the source folder itself."; exit 1; \
	fi
	@if [ -e "$(SHAREDIR)" ] && [ ! -e "$(SHAREDIR)/$(MARKER)" ]; then \
		echo "make: $(SHAREDIR) exists and was not made by 'make install'. Not touching it."; \
		exit 1; \
	fi
	rm -rf "$(SHAREDIR)/vinyl_bar" "$(SHAREDIR)/contrib"
	install -d "$(SHAREDIR)/bin" "$(BINDIR)"
	find vinyl_bar -name __pycache__ -prune -o -type f \( -name '*.py' -o -name '*.css' \) -print | \
		while read -r f; do install -D -m 644 "$$f" "$(SHAREDIR)/$$f" || exit 1; done
	find contrib -type f -print | \
		while read -r f; do install -D -m 644 "$$f" "$(SHAREDIR)/$$f" || exit 1; done
	install -m 755 bin/vinyl-bar "$(SHAREDIR)/bin/vinyl-bar"
	install -m 644 LICENSE "$(SHAREDIR)/LICENSE"
	touch "$(SHAREDIR)/$(MARKER)"
	ln -sfn ../share/vinyl-bar/bin/vinyl-bar "$(BINDIR)/vinyl-bar"
	@echo "Installed. Run: $(PREFIX)/bin/vinyl-bar --version"
	@case ":$$PATH:" in *":$(PREFIX)/bin:"*) ;; \
		*) echo "Note: $(PREFIX)/bin is not in your PATH." ;; esac

uninstall:
	@if [ -e "$(SHAREDIR)" ] && [ ! -e "$(SHAREDIR)/$(MARKER)" ]; then \
		echo "make: $(SHAREDIR) was not made by 'make install'. Not removing it."; \
		exit 1; \
	fi
	@if [ -L "$(BINDIR)/vinyl-bar" ]; then \
		case "$$(readlink "$(BINDIR)/vinyl-bar")" in \
			*share/vinyl-bar/bin/vinyl-bar) rm -f "$(BINDIR)/vinyl-bar" ;; \
			*) echo "make: $(BINDIR)/vinyl-bar points elsewhere; left alone." ;; \
		esac; \
	fi
	rm -rf "$(SHAREDIR)"
	@echo "Removed. Your login and settings stay in ~/.config/vinyl-bar and ~/.cache/vinyl-bar."

test:
	$(PYTHON) -m unittest discover -s tests -v
