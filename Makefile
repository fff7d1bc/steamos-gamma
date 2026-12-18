PYTHON ?= python3

.PHONY: all build test integration clean

all: build

build:
	$(PYTHON) -ISB steamos_gamma/release.py

test:
	$(PYTHON) -ISB -m unittest discover -s tests -t . -b

integration:
	$(PYTHON) -ISB tests/integration/gamescope.py

clean:
	@test ! -f build/steamos-gamma.pyz || unlink build/steamos-gamma.pyz
	@test ! -f build/steamos-gamma.pyz.sha256 || unlink build/steamos-gamma.pyz.sha256
	@rmdir build 2>/dev/null || true
