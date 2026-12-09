# Vinyl Bar: install without pip.
#
#   make install                      # into ~/.local (no sudo)
#   make install PREFIX=/usr/local    # system wide (needs sudo)
#   make install NATIVE=0             # without the native Waybar module
#   make uninstall [PREFIX=...]       # use the same PREFIX as install
#   make native                       # only build the Waybar module
#   make test                         # run the test suite
#   make test-native                  # build and run the C tests
#
# Layout:
#   $(PREFIX)/share/vinyl-bar/vinyl_bar/    the Python package
#   $(PREFIX)/share/vinyl-bar/bin/vinyl-bar the launcher (bin/vinyl-bar)
#   $(PREFIX)/share/vinyl-bar/contrib/      Waybar and Hyprland snippets
#   $(PREFIX)/bin/vinyl-bar                 symlink to the launcher
#   $(PREFIX)/lib/vinyl-bar/vinyl_bar_waybar.so   native Waybar module
#
# DESTDIR is supported for packagers. System dependencies (PyGObject, GTK 4,
# libadwaita, gtk4-layer-shell, requests; to build the module: a C compiler,
# meson, pkg-config and GTK 3 headers) are not installed by this file; see
# packaging/DEPENDENCIES.md.

PREFIX ?= $(HOME)/.local
DESTDIR ?=
PYTHON ?= python3
MESON ?= meson
NATIVE ?= 1
NATIVE_BUILD ?= build/native

BINDIR = $(DESTDIR)$(PREFIX)/bin
SHAREDIR = $(DESTDIR)$(PREFIX)/share/vinyl-bar
LIBDIR = $(DESTDIR)$(PREFIX)/lib/vinyl-bar
MODULE = vinyl_bar_waybar.so
MARKER = .installed-by-vinyl-bar-make

ifeq ($(NATIVE),1)
BUILD_NATIVE = native
INSTALL_NATIVE = install-native
else
BUILD_NATIVE =
INSTALL_NATIVE =
endif

.PHONY: all install install-files install-native uninstall native test test-native help

all: help

help:
	@echo "make install [PREFIX=~/.local]    install Vinyl Bar and the Waybar module"
	@echo "make install NATIVE=0             install without the Waybar module"
	@echo "make uninstall [PREFIX=~/.local]  remove it again"
	@echo "make native                       build the Waybar module only"
	@echo "make test                         run the tests"
	@echo "make test-native                  run the C tests"

native:
	@command -v $(MESON) >/dev/null 2>&1 || { \
		echo "make: meson is missing. Install meson, a C compiler, pkg-config and the GTK 3"; \
		echo "make: headers (see packaging/DEPENDENCIES.md), or use: make install NATIVE=0"; \
		exit 1; }
	@if [ ! -f "$(NATIVE_BUILD)/build.ninja" ]; then \
		$(MESON) setup "$(NATIVE_BUILD)" native --buildtype=release || { \
			echo "make: cannot configure the Waybar module (see packaging/DEPENDENCIES.md),"; \
			echo "make: or install without it: make install NATIVE=0"; exit 1; }; \
	fi
	$(MESON) compile -C "$(NATIVE_BUILD)"

test-native: native
	$(MESON) test -C "$(NATIVE_BUILD)" --print-errorlogs

install: $(BUILD_NATIVE) install-files $(INSTALL_NATIVE)
	@echo "Installed. Run: $(PREFIX)/bin/vinyl-bar --version"
	@case ":$$PATH:" in *":$(PREFIX)/bin:"*) ;; \
		*) echo "Note: $(PREFIX)/bin is not in your PATH." ;; esac

install-native: native
	install -D -m 755 "$(NATIVE_BUILD)/$(MODULE)" "$(LIBDIR)/$(MODULE)"
	@echo "Waybar module: $(PREFIX)/lib/vinyl-bar/$(MODULE)"

install-files:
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
	rm -f "$(LIBDIR)/$(MODULE)"
	@if [ -d "$(LIBDIR)" ]; then rmdir "$(LIBDIR)" 2>/dev/null || \
		echo "make: $(LIBDIR) holds other files; left alone."; fi
	@echo "Removed. Your login and settings stay in ~/.config/vinyl-bar and ~/.cache/vinyl-bar."

test:
	$(PYTHON) -m unittest discover -s tests -v
