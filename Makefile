# Shortcuts for the common tasks. Everything here can also be run by hand;
# see README.md.

PYTHON ?= python3

.PHONY: build test demo sweep analyze plots clean

build:
	docker compose build

test:
	go vet ./...
	go test ./...

# One run with the demo config (regions on, consistent hashing), 30 s.
demo:
	scripts/run_experiment.sh configs/demo.yaml results/demo

sweep:
	PYTHON=$(PYTHON) scripts/run_sweep.sh results/sweep

analyze:
	$(PYTHON) analysis/analyze_run.py results/sweep/*/

plots:
	$(PYTHON) analysis/plot_sweep.py results/sweep figures

clean:
	docker compose down --remove-orphans
