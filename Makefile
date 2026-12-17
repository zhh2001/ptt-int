.PHONY: ablate compare all build test integration check clean t1 t1-observe build-observe
T1_PYTHON ?= $(CURDIR)/.venv/bin/python

all: build
build:
	bash scripts/build.sh
build-observe:
	bash scripts/build.sh --observe
test:
	python3 -m unittest discover -s tests -p 'test_*.py' -v
integration: build
	python3 -m unittest discover -s tests -p 'bmv2_*.py' -v
check: test integration
build/bin/p4ctl:
	GOBIN="$(CURDIR)/build/bin" go install github.com/zhh2001/p4runtime-go-controller/v2/cmd/p4ctl@v2.0.1
t1: build
t1-observe: build-observe
t1-observe: T1_FLAGS = --observe
t1 t1-observe: export PATH := $(dir $(T1_PYTHON)):$(PATH)
t1 t1-observe: build/bin/p4ctl
	@run=$$(mktemp -d build/t1-XXXXXXXX) && \
		sudo "$(T1_PYTHON)" -B -m experiments.t1 "$$run" $(T1_FLAGS)
clean:
	rm -rf build

compare: export PATH := $(dir $(T1_PYTHON)):$(PATH)
compare: build-observe build/bin/p4ctl
	@run=$$(mktemp -d build/compare-XXXXXXXX) && \
		echo "T1 comparison in $$run" && \
		sudo "$(T1_PYTHON)" -B -m experiments.workload "$$run" && \
		"$(T1_PYTHON)" -m analysis.compare "$$run"

ablate: export PATH := $(dir $(T1_PYTHON)):$(PATH)
ablate: build/bin/p4ctl
	bash scripts/build.sh --observe config/change.yaml build/change
	@run=$$(mktemp -d build/ablation-XXXXXXXX) && \
		echo "T1 ablation in $$run" && \
		sudo "$(T1_PYTHON)" -B -m experiments.workload "$$run" --change && \
		"$(T1_PYTHON)" -m analysis.compare "$$run"
