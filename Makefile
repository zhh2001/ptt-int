.PHONY: all build test integration check clean t1
T1_PYTHON ?= $(CURDIR)/.venv/bin/python

all: build
build:
	bash scripts/build.sh
test:
	python3 -m unittest discover -s tests -p 'test_*.py' -v
integration: build
	python3 -m unittest discover -s tests -p 'bmv2_*.py' -v
check: test integration
build/bin/p4ctl:
	GOBIN="$(CURDIR)/build/bin" go install github.com/zhh2001/p4runtime-go-controller/v2/cmd/p4ctl@v2.0.1
t1: export PATH := $(dir $(T1_PYTHON)):$(PATH)
t1: build build/bin/p4ctl
	@run=$$(mktemp -d build/t1-XXXXXXXX) && \
		sudo "$(T1_PYTHON)" -B -m experiments.t1 "$$run"
clean:
	rm -rf build
